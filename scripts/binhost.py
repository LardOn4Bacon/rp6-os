#!/usr/bin/env python3
"""Build and consume the P1-3 arm64 GPKG binhost.

`build` unpacks the pinned OpenRC stage root, emerges the pinned atoms
natively, and writes a binhost directory (GPKG files plus a Packages
index). `install` starts from that same stage root, with the compiler
binaries replaced, and installs the atoms with emerge -G.

The builder is meant to run on aarch64. qemu-user is only for a local
smoke test of the script (RP6_ALLOW_QEMU=1). CI uses a native arm64
runner. Binpkg signing is skipped; build/binhost.env says so.

Nothing here talks to a device.
"""

from __future__ import annotations

import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
ENV_PATH = REPO / "build" / "binhost.env"
STAGE_SCRIPT = REPO / "scripts" / "build_stage_root.py"
ROOTFS_NAME = "rp6-os-arm64-openrc-rootfs.tar.zst"
ENV_KEYS = (
    "COMMON_FLAGS",
    "GLOBAL_USE",
    "VIDEO_CARDS",
    "MESA_USE",
    "SMALL_ATOM",
    "MESA_ATOM",
    "DBUS_ATOM",
    "ELOGIND_ATOM",
    "PAMBASE_ATOM",
    "GAMESCOPE_ATOM",
    "ALSA_UTILS_ATOM",
    "ALSA_UCM_ATOM",
    "PIPEWIRE_ATOM",
    "WIREPLUMBER_ATOM",
    "NM_ATOM",
    "WPA_ATOM",
    "REGDB_ATOM",
    "LIBSDL_ATOM",
    "FEX_ATOM",
    "RETROARCH_ATOM",
    "SWIFTSHADER_ATOM",
    "BINPKG_FORMAT",
    "BINPKG_SIGNING",
)
COMPILER_NAMES = {
    "gcc",
    "g++",
    "cc",
    "c++",
    "cc1",
    "cc1plus",
    "clang",
    "clang++",
    "aarch64-unknown-linux-gnu-gcc",
    "aarch64-unknown-linux-gnu-g++",
    "aarch64-unknown-linux-gnu-cc",
    "aarch64-unknown-linux-gnu-c++",
}


class Fail(Exception):
    """A pin, emerge, or compiler check failed."""


def die(message: str) -> None:
    raise Fail(message)


def load_env(path: Path) -> dict[str, str]:
    pins: dict[str, str] = {}
    for lineno, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            die(f"{path}:{lineno}: expected KEY=VALUE")
        key, value = line.split("=", 1)
        if not key.isupper() or key in pins or not value:
            die(f"{path}:{lineno}: bad pin {key}")
        pins[key] = value
    missing = [key for key in ENV_KEYS if key not in pins]
    if missing:
        die(f"{path}: missing {', '.join(missing)}")
    if pins["BINPKG_FORMAT"] != "gpkg":
        die("BINPKG_FORMAT must be gpkg")
    if pins["BINPKG_SIGNING"] != "skipped":
        die("BINPKG_SIGNING must stay skipped until a key is pinned")
    if re.search(r"-march=armv9|\+sve", pins["COMMON_FLAGS"]):
        die(f"COMMON_FLAGS uses armv9 or sve: {pins['COMMON_FLAGS']}")
    if "armv9" in pins["COMMON_FLAGS"] or "-mcpu" in pins["COMMON_FLAGS"] or "-mtune" in pins["COMMON_FLAGS"]:
        die(f"COMMON_FLAGS is not the conservative baseline: {pins['COMMON_FLAGS']}")
    if pins["COMMON_FLAGS"] != "-O2 -pipe -march=armv8.2-a":
        die(f"COMMON_FLAGS changed: {pins['COMMON_FLAGS']}")
    return pins


def atoms(pins: dict[str, str]) -> list[str]:
    override = os.environ.get("RP6_BINHOST_ATOMS", "").strip()
    if override:
        return override.split()
    return [
        pins["SMALL_ATOM"],
        pins["MESA_ATOM"],
        pins["DBUS_ATOM"],
        pins["ELOGIND_ATOM"],
        pins["PAMBASE_ATOM"],
        pins["GAMESCOPE_ATOM"],
        pins["ALSA_UTILS_ATOM"],
        pins["ALSA_UCM_ATOM"],
        pins["PIPEWIRE_ATOM"],
        pins["WIREPLUMBER_ATOM"],
        pins["NM_ATOM"],
        pins["WPA_ATOM"],
        pins["REGDB_ATOM"],
        pins["LIBSDL_ATOM"],
        pins["FEX_ATOM"],
        pins["RETROARCH_ATOM"],
    ]


def ensure_root() -> None:
    if os.geteuid() == 0:
        return
    kept = "WORK_DIR,BINHOST_DIR,RP6_ALLOW_QEMU,RP6_BINHOST_ATOMS,ROOTFS,QEMU_LAVAPIPE_DIR"
    os.execvp(
        "sudo",
        ["sudo", f"--preserve-env={kept}", sys.executable, *sys.argv],
    )


def work_dir() -> Path:
    raw = os.environ.get("WORK_DIR", "/tmp/rp6-os-binhost")
    path = Path(raw).resolve()
    if path == REPO or REPO in path.parents or path in REPO.parents:
        die(f"WORK_DIR {path} must stay outside the git checkout")
    path.mkdir(parents=True, exist_ok=True)
    return path


def run(cmd: list[str], **kwargs) -> subprocess.CompletedProcess[str]:
    print("+ " + " ".join(cmd), flush=True)
    return subprocess.run(cmd, check=False, text=True, **kwargs)


def require(cmd: list[str], **kwargs) -> subprocess.CompletedProcess[str]:
    proc = run(cmd, **kwargs)
    if proc.returncode != 0:
        die(f"command failed ({proc.returncode}): {' '.join(cmd)}")
    return proc


class Mounts:
    def __init__(self) -> None:
        self.paths: list[Path] = []

    def add(self, source: str, target: Path, options: list[str]) -> None:
        target.mkdir(parents=True, exist_ok=True)
        require(["mount", *options, source, str(target)])
        self.paths.append(target)

    def bind_file(self, source: Path, target: Path) -> None:
        if not target.is_file() and not target.is_symlink():
            die(f"refusing to hide a non-file: {target}")
        require(["mount", "--bind", str(source), str(target)])
        self.paths.append(target)

    def close(self) -> None:
        for path in reversed(self.paths):
            proc = subprocess.run(["umount", str(path)], check=False, text=True, capture_output=True)
            if proc.returncode != 0:
                subprocess.run(["umount", "-l", str(path)], check=False)


def prepare_root(root: Path, qemu: bool) -> Mounts:
    mounts = Mounts()
    mounts.add("proc", root / "proc", ["-t", "proc"])
    mounts.add("sysfs", root / "sys", ["-t", "sysfs"])
    mounts.add("/dev", root / "dev", ["--rbind"])
    if (root / "dev/pts").exists():
        mounts.add("devpts", root / "dev/pts", ["-t", "devpts"])
    resolv = root / "etc/resolv.conf"
    if resolv.is_symlink():
        resolv.unlink()
    resolv.write_text(Path("/etc/resolv.conf").read_text(encoding="utf-8"), encoding="utf-8")
    if qemu:
        src = shutil.which("qemu-aarch64-static")
        if src is None:
            die("RP6_ALLOW_QEMU=1 but qemu-aarch64-static is not installed")
        dest = root / "usr/bin/qemu-aarch64-static"
        shutil.copy2(src, dest)
        dest.chmod(0o755)
        print("RP6_BUILD_ARCH=qemu-user", flush=True)
    else:
        print("RP6_BUILD_ARCH=aarch64", flush=True)
    return mounts


def mount_overlay(root: Path, mounts: Mounts) -> None:
    source = REPO / "overlay"
    if not (source / "profiles" / "repo_name").is_file():
        die(f"overlay is missing at {source}")
    dest = root / "var/db/repos/rp6-os"
    dest.mkdir(parents=True, exist_ok=True)
    mounts.add(str(source), dest, ["--bind"])


def install_overlay_repo(root: Path) -> None:
    repos = root / "etc/portage/repos.conf"
    snippet = "\n".join(
        [
            "[rp6-os]",
            "location = /var/db/repos/rp6-os",
            "priority = 100",
            "auto-sync = no",
            "",
        ]
    )
    if repos.is_dir():
        (repos / "rp6-os.conf").write_text(snippet, encoding="utf-8")
        return
    if repos.is_file():
        text = repos.read_text(encoding="utf-8")
        if "[rp6-os]" not in text:
            repos.write_text(text.rstrip() + "\n\n" + snippet, encoding="utf-8")
        return
    repos.parent.mkdir(parents=True, exist_ok=True)
    repos.mkdir()
    (repos / "rp6-os.conf").write_text(snippet, encoding="utf-8")


def vdb_counters(root: Path) -> dict[str, str]:
    """Installed CPV to the vdb COUNTER. A merge, including a rebuild, increments it."""
    found: dict[str, str] = {}
    vdb = root / "var/db/pkg"
    if not vdb.is_dir():
        return found
    for cat in vdb.iterdir():
        if not cat.is_dir() or cat.name.startswith("."):
            continue
        for pkg in cat.iterdir():
            if not pkg.is_dir() or not (pkg / "CONTENTS").is_file():
                continue
            counter = pkg / "COUNTER"
            text = counter.read_text(encoding="utf-8").strip() if counter.is_file() else ""
            found[f"{cat.name}/{pkg.name}"] = text
    return found


def cpvs_to_republish(
    needed: set[str], before: dict[str, str], after: dict[str, str], packaged: set[str]
) -> list[str]:
    """Runtime packages this job installed or rebuilt that are not already in PKGDIR.

    An untouched stage package has the same COUNTER and is skipped. The
    install root is that stage. A USE rebuild, such as pambase with
    elogind, keeps the same CPV and changes the COUNTER.
    """
    chosen: list[str] = []
    for cpv in sorted(needed & set(after)):
        if before.get(cpv) == after[cpv]:
            continue
        if cpv in packaged:
            continue
        chosen.append(cpv)
    return chosen


def gpkg_build_id(name: str, pf: str) -> int | None:
    """Build id of a gpkg filename for this exact PF, or None.

    ``mesa-26.2.7-1.gpkg.tar`` is build 1 of mesa-26.2.7. It is not a
    package of mesa-26.2, and ``libpng-1.6.59-r1-1`` is not libpng-1.6.59.
    """
    suffix = ".gpkg.tar"
    if not name.endswith(suffix) or name.endswith(".partial"):
        return None
    stem = name[: -len(suffix)]
    if stem == pf:
        return -1
    prefix = pf + "-"
    build_id = stem[len(prefix) :]
    if stem.startswith(prefix) and build_id.isdigit():
        return int(build_id)
    return None


def already_packaged(root: Path, cpv: str) -> bool:
    cat, pf = cpv.split("/", 1)
    base = root / "var/cache/binpkgs" / cat
    if not base.is_dir():
        return False
    for path in base.rglob("*"):
        if path.is_file() and gpkg_build_id(path.name, pf) is not None:
            return True
    return False


def cpv_from_pretend_line(line: str) -> str | None:
    """CPV from one emerge --pretend line.

    A binary line appends the binpkg build id, so pciutils-3.15.0 is shown
    as pciutils-3.15.0-1 and libepoxy-1.5.10-r3 as libepoxy-1.5.10-r3-9.
    The vdb directory does not include that id. Leaving it on makes the
    republish set miss every package that was installed from Gentoo's
    binhost, including pciutils.
    """
    if "]" not in line or "/" not in line:
        return None
    token = line.split("]", 1)[-1].strip().split()
    if not token:
        return None
    cpv = token[0].split("::", 1)[0].split(":", 1)[0]
    if "/" not in cpv or " " in cpv:
        return None
    if "[binary" in line:
        head, sep, tail = cpv.rpartition("-")
        if sep and tail.isdigit() and "/" in head:
            cpv = head
    return cpv


def runtime_cpvs(root: Path, wanted: list[str]) -> set[str]:
    """CPVs emerge would install for the atoms, without build dependencies."""
    script = (
        "NOCOLOR=1 emerge --pretend --with-bdeps=n --emptytree --color=n --ask=n "
        + " ".join(wanted)
    )
    proc = chroot(root, script, capture_output=True)
    if proc.returncode != 0:
        die(f"emerge --pretend failed\n{proc.stdout}\n{proc.stderr}")
    found: set[str] = set()
    for line in proc.stdout.splitlines():
        cpv = cpv_from_pretend_line(line)
        if cpv:
            found.add(cpv)
    if not found:
        die("emerge --pretend listed no packages")
    return found


def cached_gentoo_gpkg(root: Path, cpv: str) -> Path | None:
    """The gpkg Portage downloaded for this CPV, highest build id."""
    cat, pf = cpv.split("/", 1)
    base = root / "var/cache/binhost/gentoo" / cat
    if not base.is_dir():
        return None
    found: list[tuple[int, Path]] = []
    for path in base.rglob("*.gpkg.tar"):
        build_id = gpkg_build_id(path.name, pf)
        if build_id is not None:
            found.append((build_id, path))
    if not found:
        return None
    return max(found)[1]


def reuse_gentoo_gpkg(root: Path, cpv: str) -> bool:
    """Copy Gentoo's downloaded gpkg into PKGDIR.

    The file in ``/var/cache/binhost/gentoo`` is the package Gentoo
    built, including preinst inputs such as xkeyboard-config's
    ``xkb.workaround``. Repacking the installed tree with quickpkg drops
    those inputs and the next ``emerge -G`` dies in preinst.
    """
    src = cached_gentoo_gpkg(root, cpv)
    if src is None:
        return False
    rel = src.relative_to(root / "var/cache/binhost/gentoo")
    dest = root / "var/cache/binpkgs" / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dest)
    os.chmod(dest, 0o644)
    os.chmod(dest.parent, dest.parent.stat().st_mode | 0o755)
    return True


def republish(root: Path, needed: set[str], before: dict[str, str]) -> None:
    """Publish runtime packages that are not already a real gpkg.

    Packages this job compiles are written by ``FEATURES=buildpkg`` at
    build time and are left alone. Packages installed from Gentoo's
    binhost are published by copying that downloaded gpkg. quickpkg is
    not used: it repacks the installed tree, which is what made
    pciutils, pambase, the acct-group permissions, and xkeyboard-config
    fail on ``emerge -G``.
    """
    after = vdb_counters(root)
    packaged = {cpv for cpv in needed if already_packaged(root, cpv)}
    reused: list[str] = []
    for cpv in cpvs_to_republish(needed, before, after, packaged):
        if not reuse_gentoo_gpkg(root, cpv):
            die(
                f"{cpv} has no Gentoo gpkg in /var/cache/binhost/gentoo and "
                "FEATURES=buildpkg did not write one. Refusing to quickpkg."
            )
        print(f"RP6_REUSE_GPKG {cpv}", flush=True)
        reused.append(cpv)
    print("RP6_QUICKPKG_NONE", flush=True)
    print(f"RP6_REUSE_GPKG_COUNT={len(reused)}", flush=True)


def write_make_conf(root: Path, pins: dict[str, str], *, buildpkg: bool) -> None:
    features = "-sandbox -usersandbox -userpriv -binpkg-signing"
    if buildpkg:
        # getbinpkg pulls Gentoo's arm64 binpkgs for dependencies whose USE
        # matches. Packages we compile are still written to PKGDIR.
        features = "buildpkg getbinpkg " + features
    else:
        # The binhost is unsigned. Ignore signatures so emerge -G does not
        # reject the packages. Signing stays skipped.
        features = (
            "getbinpkg binpkg-ignore-signature -binpkg-request-signature -buildpkg "
            + features
        )
    block = "\n".join(
        [
            "",
            "# rp6-os binhost. Last assignment wins over the stage defaults.",
            f'COMMON_FLAGS="{pins["COMMON_FLAGS"]}"',
            'CFLAGS="${COMMON_FLAGS}"',
            'CXXFLAGS="${COMMON_FLAGS}"',
            'FCFLAGS="${COMMON_FLAGS}"',
            'FFLAGS="${COMMON_FLAGS}"',
            f'USE="${{USE}} {pins["GLOBAL_USE"]}"',
            f'VIDEO_CARDS="{pins["VIDEO_CARDS"]}"',
            f'BINPKG_FORMAT="{pins["BINPKG_FORMAT"]}"',
            'PKGDIR="/var/cache/binpkgs"',
            f'FEATURES="${{FEATURES}} {features}"',
            'MAKEOPTS="-j4"',
            "",
        ]
    )
    path = root / "etc/portage/make.conf"
    path.write_text(path.read_text(encoding="utf-8") + block, encoding="utf-8")
    use = root / "etc/portage/package.use"
    use.mkdir(parents=True, exist_ok=True)
    cards = " ".join(f"video_cards_{card}" for card in pins["VIDEO_CARDS"].split())
    (use / "rp6-os").write_text(
        "\n".join(
            [
                f"media-libs/mesa {pins['MESA_USE']} {cards}",
                # gamescope 3.17.1 has no elogind USE. systemd is automagic;
                # -systemd and no sys-apps/systemd installed leaves it off.
                # pipewire is the audio path PLATFORM.md asks for.
                "gui-wm/gamescope -systemd pipewire -sdl -avif -libei -gui -test",
                # The profile leaves X off. gamescope 3.17.1 requires
                # wlroots:0.20[libinput,X]. These flags match a Gentoo arm64 binpkg.
                "gui-libs/wlroots X libinput drm session lcms vulkan x11-backend",
                # xwayland requires these. The profile leaves X off.
                "media-libs/libglvnd X",
                "media-libs/libepoxy X",
                # The gtk plugin pulls gtk+, which wants cairo[X]. Gamescope
                # does not need that plugin. The profile has no X stack for it.
                "gui-libs/libdecor -gtk",
                # libdecor always depends on pango, and pango requires this.
                "media-libs/freetype harfbuzz",
                "sys-auth/pambase elogind -systemd",
                "sys-auth/elogind -systemd",
                # sound-server is pipewire and pipewire-pulse. pipewire-alsa
                # needs that flag. system-service and systemd would install
                # a system unit. Bluetooth, JACK, and the extra DSP plugins
                # are left off so the root stays a Gamescope image.
                "media-video/pipewire sound-server pipewire-alsa dbus elogind "
                "-systemd -system-service -bluetooth -ffmpeg -fftw -flatpak "
                "-gstreamer -gsettings -jack-client -jack-sdk -libcamera -lv2 "
                "-modemmanager -readline -roc -ssl -X -zeroconf -echo-cancel "
                "-extra -ieee1394 -v4l pulseaudio -man -doc -test -selinux "
                "-sofa -loudness",
                "media-video/wireplumber elogind -systemd -system-service -doc -selinux -test",
                "media-sound/alsa-utils -bat -doc -ieee1394 -libsamplerate -ncurses -selinux",
                # elogind session tracking, policykit so gamer can change
                # Wi-Fi, and nmcli. modemmanager, ppp, bluetooth, and
                # introspection are the heavy desktop pieces.
                "net-misc/networkmanager elogind policykit wifi tools nss wext "
                "-systemd -modemmanager -ppp -bluetooth -introspection -concheck "
                "-connection-sharing -dhcpcd -dhclient -iwd -iptables -nftables "
                "-teamd -ovs -ofono -audit -selinux -syslog -resolvconf -test "
                "-vala -gtk-doc -gnutls",
                "net-wireless/wpa_supplicant dbus",
                # Wayland and a game controller for the Wi-Fi wizard.
                # RetroArch links this SDL for the gamepad and uses its own
                # Vulkan and ALSA. X and Pulse stay off. custom-cflags keeps
                # the armv8.2-a baseline.
                "media-libs/libsdl2 custom-cflags wayland gles2 joystick video udev "
                "-X -opengl -vulkan -alsa -pulseaudio -pipewire -jack -sndio -nas "
                "-libsamplerate -dbus -kms -sound",
                "sys-auth/polkit elogind -introspection -gtk -kde -systemd -examples -test",
                "",
            ]
        ),
        encoding="utf-8",
    )
    keywords = root / "etc/portage/package.accept_keywords"
    keywords.mkdir(parents=True, exist_ok=True)
    (keywords / "rp6-os").write_text(
        "\n".join(
            [
                "gui-wm/gamescope ~arm64",
                "app-emulation/FEX ~arm64",
                "media-libs/swiftshader ~arm64",
                "media-libs/libdisplay-info ~arm64",
                "media-video/pipewire ~arm64",
                "media-video/wireplumber ~arm64",
                "games-emulation/retroarch ~arm64",
                "net-wireless/wpa_supplicant ~arm64",
                "net-wireless/wireless-regdb ~arm64",
                "",
            ]
        ),
        encoding="utf-8",
    )
    install_overlay_repo(root)


def chroot(root: Path, script: str, **kwargs) -> subprocess.CompletedProcess[str]:
    return run(["chroot", str(root), "/bin/bash", "-lc", script], **kwargs)


def stream_chroot(root: Path, script: str, log: Path) -> int:
    print("+ chroot " + script, flush=True)
    proc = subprocess.Popen(
        ["chroot", str(root), "/bin/bash", "-lc", script],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    assert proc.stdout is not None
    with log.open("a", encoding="utf-8") as handle:
        for line in proc.stdout:
            sys.stdout.write(line)
            sys.stdout.flush()
            handle.write(line)
    return proc.wait()


def pretend_script(wanted: list[str]) -> str:
    # One resolution of the whole set, including build dependencies.
    # autounmask is off: a clean tree needs no keyword or USE edits.
    # wlroots' published arm64 binpkg is linked to libdisplay-info 0.3,
    # and gamescope 3.17.1 requires 0.4, so that binpkg is not a candidate.
    return (
        "NOCOLOR=1 emerge --pretend --verbose --with-bdeps=y --ask=n --autounmask=n "
        "--usepkg-exclude gui-libs/wlroots --color=n "
        + " ".join(wanted)
    )


def graph_problem(text: str) -> str | None:
    """Why a pretend log is not a clean resolution. None means it is clean."""
    lowered = text.lower()
    for needle in (
        "necessary to proceed",
        "slot conflict",
        "there are no ebuilds",
        "all ebuilds that could satisfy",
        "blocked packages",
    ):
        if needle in lowered:
            return needle
    if "these are the packages that would be merged" not in lowered:
        return "no merge list"
    return None


def resolve_graph(root: Path, wanted: list[str], log: Path) -> None:
    print("RP6_GRAPH_BEGIN", flush=True)
    log.write_text("", encoding="utf-8")
    code = stream_chroot(root, pretend_script(wanted), log)
    text = log.read_text(encoding="utf-8", errors="replace")
    problem = graph_problem(text)
    print(f"RP6_GRAPH_EXIT={code}", flush=True)
    if problem:
        print(f"RP6_GRAPH_PROBLEM={problem}", flush=True)
    for atom in wanted:
        needle = cpv_of(atom).split(":", 1)[0]
        name = needle.split("/")[-1]
        # Versioned atoms must show up. Unversioned atoms match the package name.
        if atom.startswith("="):
            if needle not in text:
                problem = problem or f"missing {needle}"
        elif f"{needle}-" not in text and f"{needle}:" not in text:
            problem = problem or f"missing {name}"
    if code != 0 or problem:
        die(f"package graph did not resolve ({problem or 'exit ' + str(code)})")
    print("RP6_GRAPH_OK", flush=True)


def emerge_one(root: Path, atom: str, log: Path) -> float:
    print(f"RP6_EMERGE_START atom={atom}", flush=True)
    start = time.monotonic()
    stop = threading.Event()

    def beat() -> None:
        while not stop.wait(60):
            print(
                f"RP6_EMERGE_STILL atom={atom} seconds={time.monotonic() - start:.0f}",
                flush=True,
            )

    thread = threading.Thread(target=beat, daemon=True)
    thread.start()
    code = stream_chroot(
        root,
        # wlroots' arm64 binpkg is built against libdisplay-info 0.3.
        # gamescope 3.17.1 requires libdisplay-info >= 0.4, so wlroots is
        # compiled from the ebuild and linked to 0.4 instead.
        "NOCOLOR=1 emerge --buildpkg --oneshot --verbose --ask=n --autounmask=n "
        "--usepkg-exclude gui-libs/wlroots " + atom,
        log,
    )
    stop.set()
    thread.join(timeout=2)
    elapsed = time.monotonic() - start
    print(f"RP6_EMERGE_DONE atom={atom} seconds={elapsed:.1f} exit={code}", flush=True)
    if code != 0:
        die(f"emerge failed for {atom}")
    return elapsed


def build_stage(work: Path) -> Path:
    stage_work = work / "stage"
    env = os.environ.copy()
    env["WORK_DIR"] = str(stage_work)
    print("RP6_STAGE_BUILD_BEGIN", flush=True)
    proc = run([sys.executable, str(STAGE_SCRIPT)], env=env)
    if proc.returncode != 0:
        die("stage root build failed")
    rootfs = stage_work / "out" / ROOTFS_NAME
    if not rootfs.is_file():
        die(f"missing {rootfs}")
    print("RP6_STAGE_BUILD_END", flush=True)
    return rootfs


def require_openrc(root: Path) -> None:
    pin = root / "etc/rp6-os-stage-pin"
    text = pin.read_text(encoding="utf-8") if pin.is_file() else ""
    if "init=openrc\n" not in text:
        die("unpacked root is not the OpenRC stage")


def unpack(rootfs: Path, root: Path) -> None:
    if root.exists():
        shutil.rmtree(root)
    root.mkdir(parents=True)
    print(f"unpack {rootfs}", flush=True)
    zstd = subprocess.Popen(["zstd", "-dc", "-q", str(rootfs)], stdout=subprocess.PIPE)
    assert zstd.stdout is not None
    tar = subprocess.run(
        ["tar", "-C", str(root), "-x", "--numeric-owner"],
        stdin=zstd.stdout,
        check=False,
    )
    zstd.stdout.close()
    zcode = zstd.wait()
    if tar.returncode != 0 or zcode != 0:
        die(f"unpack failed tar={tar.returncode} zstd={zcode}")


def host_arch_is_arm64() -> bool:
    return platform.machine() in {"aarch64", "arm64"}


def lavapipe_mesa_use(pins: dict[str, str]) -> str:
    """Mesa flags for the QEMU-only lavapipe driver.

    The device pin stays ``-llvm`` and ``video_cards_freedreno``. This
    string is written only into the test build's package.use and is
    published in a separate binhost.
    """
    flags = pins["MESA_USE"].replace("-llvm", "llvm")
    return flags + " video_cards_lavapipe -video_cards_freedreno"


def publish_qemu_lavapipe(root: Path, out: Path, log: Path, pins: dict[str, str]) -> None:
    """Build lavapipe Mesa into a binhost that is not the device one.

    Gentoo's llvm:22 binpkg supplies LLVM. This job compiles only Mesa.
    The device binhost directory has already been copied aside, and
    PKGDIR for this emerge is a different directory.
    """
    use = root / "etc/portage/package.use/rp6-os"
    rewritten = []
    for line in use.read_text(encoding="utf-8").splitlines():
        if line.startswith("media-libs/mesa "):
            rewritten.append("media-libs/mesa " + lavapipe_mesa_use(pins))
        else:
            rewritten.append(line)
    use.write_text("\n".join(rewritten) + "\n", encoding="utf-8")
    pkgdir = "/var/cache/binpkgs-qemu"
    code = stream_chroot(
        root,
        "PKGDIR="
        + pkgdir
        + " NOCOLOR=1 emerge --buildpkg --oneshot --getbinpkg --ask=n --autounmask=n "
        + pins["MESA_ATOM"],
        log,
    )
    if code != 0:
        die("qemu lavapipe mesa build failed")
    host_pkg = root / pkgdir.lstrip("/")
    for cpv in sorted(vdb_counters(root)):
        if not cpv.startswith("llvm-core/"):
            continue
        if cached_gentoo_gpkg(root, cpv) is None:
            die(f"lavapipe's {cpv} has no Gentoo gpkg to republish")
        src = cached_gentoo_gpkg(root, cpv)
        assert src is not None
        rel = src.relative_to(root / "var/cache/binhost/gentoo")
        dest = host_pkg / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dest)
        os.chmod(dest, 0o644)
    code = stream_chroot(root, "PKGDIR=" + pkgdir + " emaint --fix binhost", log)
    if code != 0:
        die("emaint failed for the qemu lavapipe binhost")
    index = (host_pkg / "Packages").read_text(encoding="utf-8")
    mesa_cpv = cpv_of(pins["MESA_ATOM"])
    if not any(atom_matches(pins["MESA_ATOM"], cpv) for cpv in cpvs(index)):
        die("qemu lavapipe binhost has no mesa")
    mesa_use = ""
    for cpv in cpvs(index):
        if atom_matches(pins["MESA_ATOM"], cpv):
            mesa_use = use_for(index, cpv)
    tokens = mesa_use.split()
    if "video_cards_lavapipe" not in tokens or "video_cards_freedreno" in tokens:
        die(f"qemu mesa USE is not lavapipe-only: {mesa_use}")
    if not any(cpv.startswith("llvm-core/llvm-") for cpv in cpvs(index)):
        die("qemu lavapipe binhost has no llvm")
    device_index = (out / "binhost" / "Packages").read_text(encoding="utf-8")
    for cpv in cpvs(device_index):
        if not atom_matches(pins["MESA_ATOM"], cpv):
            continue
        enabled = use_for(device_index, cpv).split()
        # IUSE names every VIDEO_CARDS flag, including lavapipe, even when
        # the device build left it off. Only an enabled flag is a leak.
        if "video_cards_lavapipe" in enabled or "llvm" in enabled:
            die(f"lavapipe leaked into the device binhost: {cpv} USE={enabled}")
    dest = out / "qemu-lavapipe"
    shutil.copytree(host_pkg, dest, ignore=shutil.ignore_patterns("*.lock", "tmp"))
    print("RP6_QEMU_LAVAPIPE_OK", flush=True)


def build() -> None:
    pins = load_env(ENV_PATH)
    work = work_dir()
    out = work / "out"
    if out.exists():
        shutil.rmtree(out)
    out.mkdir()
    log = out / "build-log.txt"
    rootfs = build_stage(work)
    root = work / "root"
    unpack(rootfs, root)
    require_openrc(root)
    qemu = False
    if not host_arch_is_arm64():
        if os.environ.get("RP6_ALLOW_QEMU") != "1":
            die("binhost build requires a native aarch64 host (or RP6_ALLOW_QEMU=1 for a smoke test)")
        qemu = True
    mounts = prepare_root(root, qemu)
    try:
        mount_overlay(root, mounts)
        write_make_conf(root, pins, buildpkg=True)
        before = vdb_counters(root)
        info = chroot(
            root,
            "portageq envvar CFLAGS; portageq envvar USE; portageq envvar VIDEO_CARDS; portageq envvar BINPKG_FORMAT",
            capture_output=True,
        )
        if info.returncode != 0:
            die(f"portageq failed\n{info.stderr}")
        print(info.stdout, end="", flush=True)
        if pins["COMMON_FLAGS"] not in info.stdout:
            die("chroot CFLAGS do not match the pin")
        resolve_graph(root, atoms(pins), out / "pretend.log")
        times: list[tuple[str, float]] = []
        for atom in atoms(pins):
            times.append((atom, emerge_one(root, atom, log)))
        needed = runtime_cpvs(root, atoms(pins))
        republish(root, needed, before)
        regen = chroot(root, "emaint --fix binhost", capture_output=True)
        if regen.returncode != 0:
            die(f"emaint --fix binhost failed\n{regen.stderr}")
        pkgdir = root / "var/cache/binpkgs"
        index = (pkgdir / "Packages").read_text(encoding="utf-8")
        built = cpvs(index)
        if not built:
            die("Packages index is empty")
        for atom in atoms(pins):
            if not any(atom_matches(atom, cpv) for cpv in built):
                die(f"Packages index has no {cpv_of(atom)}; have {built}")
        dest = out / "binhost"
        shutil.copytree(
            pkgdir,
            dest,
            ignore=shutil.ignore_patterns("*.lock", "tmp"),
        )
        rows = [
            ("binpkg_format", pins["BINPKG_FORMAT"]),
            ("binpkg_signing", pins["BINPKG_SIGNING"]),
            ("cflags", pins["COMMON_FLAGS"]),
            ("global_use", pins["GLOBAL_USE"]),
            ("video_cards", pins["VIDEO_CARDS"]),
            ("mesa_use", pins["MESA_USE"]),
            ("build_arch", "qemu-user" if qemu else "aarch64"),
            ("device_test", "not-run"),
        ]
        for atom, elapsed in times:
            rows.append((f"seconds_{cpv_of(atom)}", f"{elapsed:.1f}"))
        for cpv in built:
            use = use_for(index, cpv)
            rows.append((f"cpv_{cpv}", use))
        text = "".join(f"{key}={value}\n" for key, value in rows)
        (out / "manifest.txt").write_text(text, encoding="utf-8")
        publish_qemu_lavapipe(root, out, log, pins)
        make_world_readable(out)
        make_world_readable(rootfs)
        print("RP6_BINHOST_BUILD_BEGIN", flush=True)
        print(text, end="", flush=True)
        print("RP6_BINHOST_BUILD_END", flush=True)
    finally:
        mounts.close()


def make_world_readable(path: Path) -> None:
    """Let the CI runner read files this root build just wrote.

    upload-artifact runs as the runner user. Portage creates some
    category directories, including acct-group, as root mode 0700, and
    scandir fails on the first one.
    """
    if path.is_symlink() or not path.exists():
        return
    mode = path.stat().st_mode
    if path.is_dir():
        os.chmod(path, mode | 0o755)
        for child in path.iterdir():
            make_world_readable(child)
        return
    if path.is_file():
        extra = 0o555 if mode & 0o111 else 0o444
        os.chmod(path, mode | extra)


def cpv_of(atom: str) -> str:
    return atom[1:] if atom.startswith("=") else atom


def atom_matches(atom: str, cpv: str) -> bool:
    want = cpv_of(atom)
    if atom.startswith("="):
        return cpv == want
    return cpv == want or cpv.startswith(want + "-")


def cpvs(index: str) -> list[str]:
    return [line.split(":", 1)[1].strip() for line in index.splitlines() if line.startswith("CPV:")]


def use_for(index: str, cpv: str) -> str:
    blocks = index.split("\n\n")
    for block in blocks:
        if f"CPV: {cpv}" not in block.splitlines():
            continue
        for line in block.splitlines():
            if line.startswith("USE: "):
                return line.split(":", 1)[1].strip()
        return ""
    return ""


def compiler_targets(root: Path) -> list[Path]:
    found: list[Path] = []
    for base in (root / "usr/bin", root / "usr/libexec", root / "usr" / "aarch64-unknown-linux-gnu"):
        if not base.exists():
            continue
        for path in base.rglob("*"):
            if path.name in COMPILER_NAMES and (path.is_file() or path.is_symlink()):
                found.append(path)
    if not found:
        die("stage root has no compiler binaries to mask")
    return found


def resolve_inside(root: Path, path: Path) -> Path:
    """Follow symlinks without leaving the unpacked root.

    Stage symlinks point at absolute paths such as /usr/bin/gcc. Those are
    valid inside the chroot and dangling when the host resolves them.
    """
    seen: set[Path] = set()
    current = path
    while current.is_symlink():
        if current in seen:
            die(f"compiler symlink loop at {current}")
        seen.add(current)
        target = Path(os.readlink(current))
        if target.is_absolute():
            current = root / target.relative_to("/")
        else:
            current = current.parent / target
    if not current.is_file():
        die(f"compiler path {path} resolves to {current}, which is not a file")
    try:
        current.relative_to(root)
    except ValueError:
        die(f"compiler path escaped the root: {current}")
    return current


def pretend() -> None:
    """Resolve the full package set. This does not compile or install."""
    pins = load_env(ENV_PATH)
    work = work_dir()
    out = work / "out"
    out.mkdir(parents=True, exist_ok=True)
    rootfs = build_stage(work)
    root = work / "root"
    unpack(rootfs, root)
    require_openrc(root)
    qemu = False
    if not host_arch_is_arm64():
        if os.environ.get("RP6_ALLOW_QEMU") != "1":
            die("package graph resolve needs a native aarch64 host (or RP6_ALLOW_QEMU=1)")
        qemu = True
    mounts = prepare_root(root, qemu)
    try:
        mount_overlay(root, mounts)
        write_make_conf(root, pins, buildpkg=True)
        resolve_graph(root, atoms(pins), out / "pretend.log")
    finally:
        mounts.close()


def install() -> None:
    pins = load_env(ENV_PATH)
    work = work_dir()
    binhost = Path(os.environ.get("BINHOST_DIR", "")).resolve()
    if not (binhost / "Packages").is_file():
        die(f"BINHOST_DIR {binhost} has no Packages index")
    rootfs_raw = os.environ.get("ROOTFS", "")
    if not rootfs_raw:
        die("ROOTFS must point at the OpenRC stage-root archive")
    rootfs = Path(rootfs_raw).resolve()
    if not rootfs.is_file():
        die(f"missing rootfs {rootfs}")
    root = work / "root"
    unpack(rootfs, root)
    require_openrc(root)
    qemu = False
    if not host_arch_is_arm64():
        if os.environ.get("RP6_ALLOW_QEMU") != "1":
            die("binhost install requires a native aarch64 host (or RP6_ALLOW_QEMU=1)")
        qemu = True
    mounts = prepare_root(root, qemu)
    try:
        mount_overlay(root, mounts)
        write_make_conf(root, pins, buildpkg=False)
        # The stage ships a signed Gentoo binhost. Drop it so emerge -G can
        # only fetch the unsigned packages this job just built.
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
        log = work / "install-log.txt"
        atom_list = " ".join(atoms(pins))
        code = stream_chroot(
            root,
            "NOCOLOR=1 emerge --getbinpkgonly --oneshot --verbose --ask=n --autounmask=n "
            "--with-bdeps=n " + atom_list,
            log,
        )
        text = log.read_text(encoding="utf-8", errors="replace")
        plain = re.sub(r"\x1b\[[0-9;]*m", "", text)
        invoked = root / "tmp/rp6-compiler-invocations"
        invocations = invoked.read_text(encoding="utf-8") if invoked.exists() else ""
        print("RP6_BINHOST_INSTALL_BEGIN", flush=True)
        print(f"RP6_EMERGE_G_EXIT={code}", flush=True)
        print(f"RP6_COMPILER_INVOCATIONS={len(invocations.splitlines())}", flush=True)
        print("RP6_BINHOST_URI=http://127.0.0.1:8765", flush=True)
        print(f"RP6_BINPKG_SIGNING={pins['BINPKG_SIGNING']}", flush=True)
        print("RP6_BINHOST_INSTALL_END", flush=True)
        if code != 0:
            die("emerge -G failed")
        if invocations.strip():
            die("a compiler was invoked:\n" + invocations)
        if ">>> Compiling" in plain or ">>> Unpacking source" in plain:
            die("emerge log shows a source build")
        for atom in atoms(pins):
            needle = cpv_of(atom)
            found = any("Emerging binary" in line and needle in line for line in plain.splitlines())
            if not found:
                die(f"emerge log does not show a binary install of {needle}")
        lavapipe_dir = os.environ.get("QEMU_LAVAPIPE_DIR", "").strip()
        if lavapipe_dir:
            install_qemu_lavapipe(root, Path(lavapipe_dir), pins, log)
    finally:
        mounts.close()


def install_qemu_lavapipe(root: Path, binhost: Path, pins: dict[str, str], log: Path) -> None:
    """Replace the test root's Mesa with lavapipe. The device binhost is untouched."""
    if not (binhost / "Packages").is_file():
        die(f"QEMU_LAVAPIPE_DIR {binhost} has no Packages index")
    index = (binhost / "Packages").read_text(encoding="utf-8")
    if "lavapipe" not in index:
        die("qemu lavapipe binhost index does not mention lavapipe")
    use_file = root / "etc/portage/package.use/rp6-os"
    lines = []
    for line in use_file.read_text(encoding="utf-8").splitlines():
        if line.startswith("media-libs/mesa "):
            lines.append("media-libs/mesa " + lavapipe_mesa_use(pins))
        else:
            lines.append(line)
    use_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
    conf = root / "etc/portage/binrepos.conf/rp6-qemu.conf"
    conf.write_text(
        "\n".join(
            [
                "[rp6-qemu]",
                "priority = 10000",
                "sync-uri = http://127.0.0.1:8766",
                "verify-signature = false",
                "",
            ]
        ),
        encoding="utf-8",
    )
    handler = partial(SimpleHTTPRequestHandler, directory=str(binhost))
    try:
        server = ThreadingHTTPServer(("127.0.0.1", 8766), handler)
    except OSError as exc:
        die(f"lavapipe binhost http server failed: {exc}")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    code = stream_chroot(
        root,
        "NOCOLOR=1 emerge --getbinpkgonly --oneshot --verbose --ask=n --autounmask=n "
        "--with-bdeps=n " + pins["MESA_ATOM"],
        log,
    )
    server.shutdown()
    if code != 0:
        die("emerge -G of the qemu lavapipe mesa failed")
    icds = list((root / "usr/share/vulkan/icd.d").glob("lvp_icd*.json"))
    if not icds:
        die("lavapipe mesa did not install an lvp ICD")
    freedreno = list((root / "usr/share/vulkan/icd.d").glob("*freedreno*"))
    turnip = list((root / "usr/share/vulkan/icd.d").glob("*turnip*"))
    if freedreno or turnip:
        die(f"device ICD still installed in the qemu root: {freedreno + turnip}")
    print("RP6_QEMU_LAVAPIPE_INSTALLED", flush=True)


def self_test() -> None:
    pins = load_env(ENV_PATH)
    assert pins["COMMON_FLAGS"] == "-O2 -pipe -march=armv8.2-a"
    assert "elogind" in pins["GLOBAL_USE"].split()
    assert "-systemd" in pins["GLOBAL_USE"].split()
    assert pins["VIDEO_CARDS"] == "freedreno"
    assert "vulkan" in pins["MESA_USE"].split()
    assert "-llvm" in pins["MESA_USE"].split()
    assert pins["SMALL_ATOM"] == "=sys-apps/pciutils-3.15.0"
    assert pins["MESA_ATOM"] == "=media-libs/mesa-26.2.7"
    assert pins["DBUS_ATOM"] == "sys-apps/dbus"
    assert pins["DBUS_ATOM"] in atoms(pins)
    assert pins["ELOGIND_ATOM"] == "sys-auth/elogind"
    assert pins["PAMBASE_ATOM"] == "sys-auth/pambase"
    assert pins["GAMESCOPE_ATOM"] == "=gui-wm/gamescope-3.17.1"
    assert pins["NM_ATOM"] == "=net-misc/networkmanager-1.56.1"
    assert pins["WPA_ATOM"] == "net-wireless/wpa_supplicant"
    assert pins["REGDB_ATOM"] == "net-wireless/wireless-regdb"
    assert pins["LIBSDL_ATOM"] == "=media-libs/libsdl2-2.32.10"
    assert pins["NM_ATOM"] in atoms(pins)
    assert pins["WPA_ATOM"] in atoms(pins)
    assert pins["REGDB_ATOM"] in atoms(pins)
    assert pins["LIBSDL_ATOM"] in atoms(pins)
    assert pins["FEX_ATOM"] == "=app-emulation/FEX-2610"
    assert pins["RETROARCH_ATOM"] == "=games-emulation/retroarch-1.22.2"
    assert pins["RETROARCH_ATOM"] in atoms(pins)
    workflow = (REPO / ".github" / "workflows" / "binhost.yml").read_text(encoding="utf-8")
    if 'branches: [main, "cursor/**"]' not in workflow:
        die("binhost workflow does not run on cursor branches")
    assert pins["SWIFTSHADER_ATOM"] not in atoms(pins)
    assert "video_cards_lavapipe" in lavapipe_mesa_use(pins)
    assert "-video_cards_freedreno" in lavapipe_mesa_use(pins).split()
    assert "-llvm" not in lavapipe_mesa_use(pins).split()
    assert pins["BINPKG_SIGNING"] == "skipped"
    assert atom_matches("sys-auth/elogind", "sys-auth/elogind-255.17")
    assert not atom_matches("=gui-wm/gamescope-3.17.1", "gui-wm/gamescope-3.17.2")
    command = pretend_script(atoms(pins))
    assert "--with-bdeps=y" in command
    assert "--autounmask=n" in command
    assert "--usepkg-exclude gui-libs/wlroots" in command
    assert pins["GAMESCOPE_ATOM"] in command
    assert graph_problem("These are the packages that would be merged, in order:\n") is None
    assert graph_problem("slot conflict: media-libs/libdisplay-info") == "slot conflict"
    assert graph_problem("The following USE changes are necessary to proceed:") == "necessary to proceed"
    assert (
        cpv_from_pretend_line(
            "[binary  N g   ] sys-apps/pciutils-3.15.0-1::gentoo  USE=\"kmod\" 190 KiB"
        )
        == "sys-apps/pciutils-3.15.0"
    )
    assert (
        cpv_from_pretend_line(
            "[binary  N g   ] media-libs/libepoxy-1.5.10-r3-9::gentoo  USE=\"X\" 330 KiB"
        )
        == "media-libs/libepoxy-1.5.10-r3"
    )
    assert (
        cpv_from_pretend_line(
            "[ebuild  N     ] x11-libs/libXfont2-2.0.10::gentoo  USE=\"bzip2\" 468 KiB"
        )
        == "x11-libs/libXfont2-2.0.10"
    )
    assert (
        cpv_from_pretend_line(
            "[ebuild   R    ] sys-auth/pambase-20251104-r1::gentoo  USE=\"elogind*\""
        )
        == "sys-auth/pambase-20251104-r1"
    )
    assert (
        cpv_from_pretend_line(
            "[binary  N g   ] llvm-core/clang-linker-config-23-1:23::gentoo  USE=\"-default-lld\" 20 KiB"
        )
        == "llvm-core/clang-linker-config-23"
    )
    needed = {
        "sys-auth/pambase-20251104-r1",
        "sys-apps/pciutils-3.15.0",
        "media-libs/mesa-26.2.7",
        "app-shells/bash-5.2",
    }
    before = {"sys-auth/pambase-20251104-r1": "40", "app-shells/bash-5.2": "12"}
    after = {
        "sys-auth/pambase-20251104-r1": "90",
        "sys-apps/pciutils-3.15.0": "91",
        "media-libs/mesa-26.2.7": "92",
        "app-shells/bash-5.2": "12",
    }
    assert cpvs_to_republish(needed, before, after, {"media-libs/mesa-26.2.7"}) == [
        "sys-apps/pciutils-3.15.0",
        "sys-auth/pambase-20251104-r1",
    ]
    with tempfile.TemporaryDirectory() as tmp:
        tree = Path(tmp)
        locked = tree / "acct-group"
        locked.mkdir()
        os.chmod(locked, 0o700)
        blob = locked / "messagebus.gpkg.tar"
        blob.write_bytes(b"pkg")
        os.chmod(blob, 0o600)
        make_world_readable(tree)
        assert os.stat(locked).st_mode & 0o005 == 0o005
        assert os.stat(blob).st_mode & 0o004 == 0o004
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        cache = root / "var/cache/binhost/gentoo/x11-misc/xkeyboard-config"
        cache.mkdir(parents=True)
        (cache / "xkeyboard-config-2.48-1.gpkg.tar").write_bytes(b"old")
        (cache / "xkeyboard-config-2.48-3.gpkg.tar").write_bytes(b"gpkg")
        (cache / "xkeyboard-config-2.48-r1-4.gpkg.tar").write_bytes(b"rev")
        chosen = cached_gentoo_gpkg(root, "x11-misc/xkeyboard-config-2.48")
        assert chosen is not None and chosen.name == "xkeyboard-config-2.48-3.gpkg.tar"
        revised = cached_gentoo_gpkg(root, "x11-misc/xkeyboard-config-2.48-r1")
        assert revised is not None and revised.name == "xkeyboard-config-2.48-r1-4.gpkg.tar"
        assert reuse_gentoo_gpkg(root, "x11-misc/xkeyboard-config-2.48")
        copied = root / "var/cache/binpkgs/x11-misc/xkeyboard-config/xkeyboard-config-2.48-3.gpkg.tar"
        assert copied.read_bytes() == b"gpkg"
        assert not reuse_gentoo_gpkg(root, "x11-misc/xkeyboard-config-9")
        assert gpkg_build_id("mesa-26.2.7-1.gpkg.tar", "mesa-26.2.7") == 1
        assert gpkg_build_id("mesa-26.2.7-1.gpkg.tar", "mesa-26.2") is None
        assert gpkg_build_id("libpng-1.6.59-r1-1.gpkg.tar", "libpng-1.6.59") is None
        built = root / "var/cache/binpkgs/media-libs/mesa"
        built.mkdir(parents=True)
        (built / "mesa-26.2.7-1.gpkg.tar").write_bytes(b"built")
        assert already_packaged(root, "media-libs/mesa-26.2.7")
        assert not already_packaged(root, "media-libs/mesa-26.2")
    sample = "CPV: app-editors/nano-9.3\nUSE: ncurses nls\n\nCPV: media-libs/mesa-26.2.7\nUSE: vulkan\n"
    assert use_for(sample, "app-editors/nano-9.3") == "ncurses nls"
    assert use_for(sample, "missing") == ""
    assert "gcc" in COMPILER_NAMES
    assert "gcc-config" not in COMPILER_NAMES
    from fetch_fex_rootfs import self_test as fex_self_test
    from fetch_steam_client import self_test as steam_self_test

    steam_self_test()
    fex_self_test()
    print("self-test ok", flush=True)


def main() -> int:
    try:
        if "--self-test" in sys.argv[1:]:
            self_test()
            return 0
        if len(sys.argv) != 2 or sys.argv[1] not in {"build", "install", "pretend"}:
            die("usage: binhost.py build|install|pretend|--self-test")
        self_test()
        ensure_root()
        if sys.argv[1] == "build":
            build()
        elif sys.argv[1] == "pretend":
            pretend()
        else:
            install()
    except Fail as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
