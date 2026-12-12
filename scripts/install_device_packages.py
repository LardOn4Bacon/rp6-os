#!/usr/bin/env python3
"""Install gamescope and its device runtime into an unpacked stage root.

The binhost workflow builds the packages. The SD image used to ship the
stage root only, so /usr/bin/gamescope was absent and rp6-session logged
RP6OS_SESSION_DEFERRED reason=no-gamescope. This installs the device
atoms with emerge -G from that binhost: Mesa (Turnip / freedreno),
dbus, elogind, pambase, and gamescope, plus ALSA utilities, ALSA UCM
configs, PipeWire, and WirePlumber, and the runtime dependencies those
binpkgs pull. FEX host binaries and RetroArch are installed. The
FEX RootFS and the Steam client are not. The QEMU lavapipe Mesa is not
installed. The compiler is masked so a missing binpkg fails instead of
compiling.

The root must still contain the Portage tree. build_sd_image.py calls
this before it omits that tree.
"""

from __future__ import annotations

import os
import re
import sys
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from binhost import (  # noqa: E402
    ENV_PATH,
    compiler_targets,
    cpv_of,
    host_arch_is_arm64,
    load_env,
    mount_overlay,
    prepare_root,
    resolve_inside,
    stream_chroot,
    write_make_conf,
)

DEVICE_KEYS = (
    "MESA_ATOM",
    "DBUS_ATOM",
    "ELOGIND_ATOM",
    "PAMBASE_ATOM",
    "GAMESCOPE_ATOM",
    "ALSA_UTILS_ATOM",
    "ALSA_UCM_ATOM",
    "PIPEWIRE_ATOM",
    "WIREPLUMBER_ATOM",
    "FEX_ATOM",
    "RETROARCH_ATOM",
    "NM_ATOM",
    "WPA_ATOM",
    "REGDB_ATOM",
    "LIBSDL_ATOM",
)


class Fail(Exception):
    pass


def die(message: str) -> None:
    raise Fail(message)


def device_atoms(pins: dict[str, str]) -> list[str]:
    atoms = [pins[key] for key in DEVICE_KEYS]
    if pins["SWIFTSHADER_ATOM"] in atoms:
        die("device image atoms include SwiftShader")
    if pins["FEX_ATOM"] not in atoms:
        die("device image atoms omit FEX")
    if pins["RETROARCH_ATOM"] not in atoms:
        die("device image atoms omit RetroArch")
    if pins["GAMESCOPE_ATOM"] not in atoms:
        die("device image atoms omit gamescope")
    return atoms


def install(root: Path, binhost: Path) -> None:
    pins = load_env(ENV_PATH)
    if not host_arch_is_arm64():
        die("device package install needs a native aarch64 host")
    if not (binhost / "Packages").is_file():
        die(f"binhost {binhost} has no Packages index")
    if not (root / "var" / "db" / "repos" / "gentoo" / "profiles").exists():
        die("stage root has no portage tree; install packages before omitting it")
    atoms = device_atoms(pins)
    mounts = prepare_root(root, qemu=False)
    server = None
    try:
        mount_overlay(root, mounts)
        write_make_conf(root, pins, buildpkg=False)
        binrepos = root / "etc/portage/binrepos.conf"
        if binrepos.is_file():
            binrepos.unlink()
        binrepos.mkdir(parents=True, exist_ok=True)
        for stale in binrepos.glob("*.conf"):
            stale.unlink()
        (binrepos / "rp6-os.conf").write_text(
            "\n".join(
                [
                    "[rp6-os]",
                    "priority = 9999",
                    "sync-uri = http://127.0.0.1:8765",
                    "verify-signature = false",
                    "",
                ]
            ),
            encoding="utf-8",
        )
        wrapper = root / "usr/libexec/rp6-no-compiler"
        wrapper.parent.mkdir(parents=True, exist_ok=True)
        wrapper.write_text(
            "#!/bin/sh\nprintf '%s\\n' \"$0 $*\" >> /tmp/rp6-compiler-invocations\nexit 99\n",
            encoding="utf-8",
        )
        wrapper.chmod(0o755)
        masked: list[Path] = []
        for path in compiler_targets(root):
            real = resolve_inside(root, path)
            if real in masked:
                continue
            mounts.bind_file(wrapper, real)
            masked.append(real)
        print(f"RP6_COMPILERS_MASKED={len(masked)}", flush=True)
        handler = partial(SimpleHTTPRequestHandler, directory=str(binhost))
        try:
            server = ThreadingHTTPServer(("127.0.0.1", 8765), handler)
        except OSError as exc:
            die(f"binhost http server failed: {exc}")
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        log = root.parent / "device-package-install.log"
        code = stream_chroot(
            root,
            "NOCOLOR=1 emerge --getbinpkgonly --oneshot --verbose --ask=n --autounmask=n "
            "--with-bdeps=n " + " ".join(atoms),
            log,
        )
        text = log.read_text(encoding="utf-8", errors="replace") if log.is_file() else ""
        plain = re.sub(r"\x1b\[[0-9;]*m", "", text)
        invoked = root / "tmp/rp6-compiler-invocations"
        invocations = invoked.read_text(encoding="utf-8") if invoked.exists() else ""
        print(f"RP6_DEVICE_EMERGE_EXIT={code}", flush=True)
        if code != 0:
            die("emerge -G of the device packages failed")
        if invocations.strip():
            die("a compiler was invoked:\n" + invocations)
        if ">>> Compiling" in plain or ">>> Unpacking source" in plain:
            die("emerge log shows a source build")
        for atom in atoms:
            needle = cpv_of(atom)
            found = any("Emerging binary" in line and needle in line for line in plain.splitlines())
            if not found:
                die(f"emerge log does not show a binary install of {needle}")
        gamescope = root / "usr" / "bin" / "gamescope"
        if not gamescope.is_file():
            die("emerge -G did not install /usr/bin/gamescope")
        icd = root / "usr" / "share" / "vulkan" / "icd.d"
        turnip = list(icd.glob("*turnip*")) + list(icd.glob("*freedreno*"))
        if not turnip:
            die("device Mesa did not install a Turnip or freedreno ICD")
        if list(icd.glob("lvp_icd*")):
            die("lavapipe ICD was installed into the device root")
        elogind_bins = (
            root / "usr" / "libexec" / "elogind",
            root / "usr" / "lib" / "elogind" / "elogind",
        )
        if not any(path.is_file() for path in elogind_bins):
            die("elogind daemon was not installed")
        if not (root / "etc" / "init.d" / "elogind").is_file():
            die("elogind OpenRC service was not installed")
        dbus_daemon = root / "usr" / "bin" / "dbus-daemon"
        if not dbus_daemon.is_file() or not os.access(dbus_daemon, os.X_OK):
            die("sys-apps/dbus did not install /usr/bin/dbus-daemon")
        if not (root / "etc" / "init.d" / "dbus").is_file():
            die("sys-apps/dbus did not install /etc/init.d/dbus")
        for binary in ("aplay", "amixer", "pipewire", "wireplumber", "pactl", "alsatplg"):
            path = root / "usr" / "bin" / binary
            if not path.is_file() or not os.access(path, os.X_OK):
                die(f"{binary} was not installed")
        if not (root / "usr" / "share" / "pipewire" / "pipewire-pulse.conf").is_file():
            die("pipewire was built without the pulse compatibility config")
        if not (root / "usr" / "share" / "alsa" / "ucm2").is_dir():
            die("alsa-ucm-conf did not install /usr/share/alsa/ucm2")
        if (root / "usr" / "lib" / "systemd" / "systemd").exists():
            die("packages pulled systemd as pid 1")
        fex = root / "usr" / "bin" / "FEX"
        if not fex.is_file() or not os.access(fex, os.X_OK):
            die("FEX did not install /usr/bin/FEX")
        bash = root / "usr" / "bin" / "FEXBash"
        if not bash.is_file() or not os.access(bash, os.X_OK):
            die("FEX did not install /usr/bin/FEXBash")
        binfmt = root / "usr" / "lib" / "binfmt.d" / "FEX-x86_64.conf"
        if not binfmt.is_file() or b"/bin/FEX" not in binfmt.read_bytes():
            die("FEX did not install a binfmt registration for /usr/bin/FEX")
        retro = root / "usr" / "bin" / "retroarch"
        if not retro.is_file() or not os.access(retro, os.X_OK):
            die("RetroArch did not install /usr/bin/retroarch")
        for name in ("es-de", "emulationstation", "box64"):
            if (root / "usr" / "bin" / name).exists():
                die(f"{name} was installed")
        nmcli = root / "usr" / "bin" / "nmcli"
        if not nmcli.is_file() or not os.access(nmcli, os.X_OK):
            die("NetworkManager did not install /usr/bin/nmcli")
        if not (root / "etc" / "init.d" / "NetworkManager").is_file():
            die("NetworkManager did not install an OpenRC service")
        wpa = root / "usr" / "sbin" / "wpa_supplicant"
        if not wpa.is_file():
            wpa = root / "sbin" / "wpa_supplicant"
        if not wpa.is_file() or not os.access(wpa, os.X_OK):
            die("wpa_supplicant was not installed")
        regdb = [
            root / "lib" / "firmware" / "regulatory.db",
            root / "usr" / "lib" / "firmware" / "regulatory.db",
        ]
        if not any(path.is_file() for path in regdb):
            die("wireless-regdb did not install regulatory.db")
        sdl = list((root / "usr").glob("lib*/libSDL2-2.0.so*")) + list((root / "lib").glob("libSDL2-2.0.so*"))
        if not sdl:
            die("libsdl2 was not installed")
        passwd = (root / "etc" / "passwd").read_text(encoding="utf-8", errors="replace")
        if not any(line.startswith("messagebus:") for line in passwd.splitlines()):
            die("sys-apps/dbus did not create the messagebus user")
        print("RP6_DEVICE_PACKAGES_INSTALLED " + " ".join(atoms), flush=True)
    finally:
        if server is not None:
            server.shutdown()
        mounts.close()


def self_test() -> None:
    pins = load_env(ENV_PATH)
    atoms = device_atoms(pins)
    if atoms != [
        "=media-libs/mesa-26.2.7",
        "sys-apps/dbus",
        "sys-auth/elogind",
        "sys-auth/pambase",
        "=gui-wm/gamescope-3.17.1",
        "media-sound/alsa-utils",
        "media-libs/alsa-ucm-conf",
        "media-video/pipewire",
        "media-video/wireplumber",
        "=app-emulation/FEX-2610",
        "=games-emulation/retroarch-1.22.2",
        "=net-misc/networkmanager-1.56.1",
        "net-wireless/wpa_supplicant",
        "net-wireless/wireless-regdb",
        "=media-libs/libsdl2-2.32.10",
    ]:
        die(f"device atoms drifted: {atoms}")
    if pins["SWIFTSHADER_ATOM"] in atoms:
        die("device atoms include SwiftShader")
    print("self-test ok", flush=True)


def main() -> int:
    try:
        self_test()
        if "--self-test" in sys.argv[1:]:
            return 0
        if len(sys.argv) != 3:
            print("usage: install_device_packages.py ROOT BINHOST", file=sys.stderr)
            return 1
        install(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve())
    except Fail as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
