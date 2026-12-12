#!/usr/bin/env python3
"""Install the Gamescope session files into a root. No packages are emerged.

build_sd_image.py calls this after gamescope is installed from the binhost.
session_qemu.py calls it after emerge -G. The service still returns
immediately when /usr/bin/gamescope is absent.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


class Fail(Exception):
    pass


def die(message: str) -> None:
    raise Fail(message)


def run(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    print("+ " + " ".join(cmd), flush=True)
    return subprocess.run(cmd, check=False, text=True, capture_output=True)


def set_rc_assignment(text: str, key: str, value: str) -> str:
    """Set one rc.conf assignment. A commented copy of the same key is replaced."""
    assignment = f'{key}="{value}"'
    lines: list[str] = []
    found = False
    for line in text.splitlines():
        body = line.strip()
        if body.startswith("#"):
            body = body[1:].strip()
        if body.startswith(key + "=") or body.startswith(key + " ="):
            if not found:
                lines.append(assignment)
                found = True
            continue
        lines.append(line)
    if not found:
        if lines and lines[-1] != "":
            lines.append("")
        lines.append(assignment)
    out = "\n".join(lines)
    if not out.endswith("\n"):
        out += "\n"
    return out


def configure_rc(root: Path) -> None:
    """OpenRC 0.62+ starts user services from pam_openrc unless told not to.

    rc_autostart_user=NO keeps pam_openrc from spawning user.gamer before
    elogind has a seat. rc_logger=YES writes /var/log/rc.log.
    """
    path = root / "etc" / "rc.conf"
    if not path.is_file():
        die("root has no /etc/rc.conf")
    text = set_rc_assignment(path.read_text(encoding="utf-8"), "rc_autostart_user", "NO")
    text = set_rc_assignment(text, "rc_logger", "YES")
    path.write_text(text, encoding="utf-8")


def enable_runlevel(root: Path, level: str, name: str) -> None:
    script = root / "etc" / "init.d" / name
    if not script.is_file():
        die(f"no /etc/init.d/{name}; refusing to boot without it")
    directory = root / "etc" / "runlevels" / level
    if not directory.is_dir():
        die(f"root has no OpenRC {level} runlevel")
    link = directory / name
    if link.is_symlink() or link.exists():
        link.unlink()
    link.symlink_to(f"/etc/init.d/{name}")


def enable_boot_service(root: Path, name: str) -> None:
    enable_runlevel(root, "boot", name)


def conflicting_service(name: str) -> bool:
    """Services that would configure wlp1s0 beside NetworkManager.

    net.lo stays. It is the loopback service and does not take the radio.
    """
    if name in {"dhcpcd", "wpa_supplicant", "iwd", "wicd", "connmand"}:
        return True
    return name.startswith("net.") and name != "net.lo"


def disable_conflicting_net(root: Path) -> list[str]:
    removed: list[str] = []
    for level in ("sysinit", "boot", "default"):
        directory = root / "etc" / "runlevels" / level
        if not directory.is_dir():
            continue
        for link in list(directory.iterdir()):
            if not conflicting_service(link.name):
                continue
            link.unlink()
            removed.append(f"{level}/{link.name}")
    return removed


def polish_polkit(root: Path, directory: Path, rule: Path) -> None:
    """polkit ignores rules.d unless the directory is private to polkitd."""
    uid = 0
    gid = 0
    passwd = root / "etc" / "passwd"
    group = root / "etc" / "group"
    if passwd.is_file():
        for line in passwd.read_text(encoding="utf-8", errors="replace").splitlines():
            parts = line.split(":")
            if parts and parts[0] == "polkitd" and len(parts) > 2 and parts[2].isdigit():
                uid = int(parts[2])
    if group.is_file():
        for line in group.read_text(encoding="utf-8", errors="replace").splitlines():
            parts = line.split(":")
            if parts and parts[0] == "polkitd" and len(parts) > 2 and parts[2].isdigit():
                gid = int(parts[2])
    os.chown(directory, uid, gid)
    os.chmod(directory, 0o700)
    os.chown(rule, uid, gid)
    os.chmod(rule, 0o644)


def configure_network(root: Path) -> None:
    if not (root / "etc" / "init.d" / "NetworkManager").is_file():
        die("NetworkManager OpenRC service is missing")
    disable_conflicting_net(root)
    enable_runlevel(root, "default", "NetworkManager")
    if (root / "etc" / "init.d" / "polkit").is_file():
        enable_runlevel(root, "default", "polkit")
    conf_dir = root / "etc" / "NetworkManager"
    conf_dir.mkdir(parents=True, exist_ok=True)
    conf = conf_dir / "NetworkManager.conf"
    conf.write_bytes((REPO / "boot" / "NetworkManager.conf").read_bytes())
    conf.chmod(0o644)
    rules = root / "etc" / "polkit-1" / "rules.d"
    rules.mkdir(parents=True, exist_ok=True)
    rule = rules / "50-rp6-networkmanager.rules"
    rule.write_bytes((REPO / "boot" / "50-rp6-networkmanager.rules").read_bytes())
    polish_polkit(root, rules, rule)


def quiet_tty1(root: Path) -> None:
    path = root / "etc" / "inittab"
    if not path.is_file():
        die("root has no /etc/inittab")
    lines: list[str] = []
    changed = False
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "tty1" in line and "agetty" in line:
            lines.append("# rp6-os owns tty1 via rp6-session. " + line)
            changed = True
        else:
            lines.append(line)
    if not changed:
        die("inittab has no tty1 agetty line to hand to rp6-session")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


# Gentoo's sound-server USE installs a WirePlumber profile that marks
# BlueZ required. This image does not install BlueZ. Audio stays
# required and Bluetooth stays disabled so wireplumber can run.
WIREPLUMBER_PROFILE = """\
wireplumber.profiles = {
  main = {
    hardware.audio = required
    hardware.bluetooth = disabled
  }
}
"""


def install_wireplumber_profile(root: Path) -> None:
    directory = root / "etc" / "wireplumber" / "wireplumber.conf.d"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "50-rp6-audio.conf"
    path.write_text(WIREPLUMBER_PROFILE, encoding="utf-8")
    path.chmod(0o644)
    gentoo = directory / "gentoo-sound-server-enable-audio-bluetooth.conf"
    if gentoo.is_file():
        gentoo.write_text(WIREPLUMBER_PROFILE, encoding="utf-8")
        gentoo.chmod(0o644)


def install_files(root: Path) -> None:
    libexec = root / "usr" / "libexec"
    libexec.mkdir(parents=True, exist_ok=True)
    copies = {
        REPO / "boot" / "rp6-session.initd": root / "etc" / "init.d" / "rp6-session",
        REPO / "boot" / "rp6-session-user": libexec / "rp6-session-user",
        REPO / "boot" / "rp6-session-marker": libexec / "rp6-session-marker",
        REPO / "boot" / "rp6-diag.initd": root / "etc" / "init.d" / "rp6-diag",
        REPO / "boot" / "rp6-diag": libexec / "rp6-diag",
        REPO / "boot" / "rp6-firmware.initd": root / "etc" / "init.d" / "rp6-firmware",
        REPO / "boot" / "rp6-firmware": libexec / "rp6-firmware",
        REPO / "scripts" / "fetch_steam_client.py": libexec / "rp6-steam-bootstrap",
        REPO / "scripts" / "fetch_fex_rootfs.py": libexec / "rp6-fetch-fex-rootfs",
        REPO / "scripts" / "fetch_layers.py": libexec / "rp6-fetch-layers",
        REPO / "scripts" / "steam_shortcuts.py": libexec / "rp6-steam-shortcuts",
        REPO / "scripts" / "session_plan.py": libexec / "rp6-session-plan",
        REPO / "boot" / "rp6-turnip-proof": libexec / "rp6-turnip-proof",
        REPO / "boot" / "rp6-wifi-wizard": libexec / "rp6-wifi-wizard",
        REPO / "boot" / "rp6-expand": libexec / "rp6-expand",
        REPO / "boot" / "rp6-expand.initd": root / "etc" / "init.d" / "rp6-expand",
        REPO / "boot" / "fex-binfmt.initd": root / "etc" / "init.d" / "fex-binfmt",
        REPO / "boot" / "decky-loader.initd": root / "etc" / "init.d" / "decky-loader",
        REPO / "boot" / "rp6-decky": libexec / "rp6-decky",
        REPO / "boot" / "armada-control.initd": root / "etc" / "init.d" / "armada-control",
        REPO / "boot" / "rp6-armada-control": libexec / "rp6-armada-control",
        REPO / "boot" / "rp6-online-bootstrap": libexec / "rp6-online-bootstrap",
        REPO / "boot" / "retroarch.cfg": root / "etc" / "rp6-os" / "retroarch.cfg",
        REPO / "boot" / "rp6-stack.txt": root / "usr" / "share" / "doc" / "rp6-os" / "stack.txt",
    }
    for src, dest in copies.items():
        if not src.is_file():
            die(f"missing {src}")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(src.read_bytes())
        mode = 0o644 if dest.suffix in {".cfg", ".txt", ".json"} else 0o755
        dest.chmod(mode)
    link = root / "etc" / "runlevels" / "default" / "rp6-session"
    if link.is_symlink() or link.exists():
        link.unlink()
    link.symlink_to("/etc/init.d/rp6-session")
    boot_level = root / "etc" / "runlevels" / "boot"
    if not boot_level.is_dir():
        die("root has no OpenRC boot runlevel")
    diag_link = boot_level / "rp6-diag"
    if diag_link.is_symlink() or diag_link.exists():
        diag_link.unlink()
    diag_link.symlink_to("/etc/init.d/rp6-diag")
    fw_link = boot_level / "rp6-firmware"
    if fw_link.is_symlink() or fw_link.exists():
        fw_link.unlink()
    fw_link.symlink_to("/etc/init.d/rp6-firmware")
    enable_boot_service(root, "rp6-expand")
    for name in ("fex-binfmt", "decky-loader", "armada-control"):
        link = root / "etc" / "runlevels" / "default" / name
        if link.is_symlink() or link.exists():
            link.unlink()
        link.symlink_to(f"/etc/init.d/{name}")
    # dbus must be up before elogind. Both are boot services so the
    # default runlevel's `need dbus elogind` is already satisfied.
    enable_boot_service(root, "dbus")
    enable_boot_service(root, "elogind")
    configure_rc(root)
    modprobe = root / "etc" / "modprobe.d"
    modprobe.mkdir(parents=True, exist_ok=True)
    blacklist = modprobe / "rp6-remoteproc.conf"
    blacklist.write_bytes((REPO / "boot" / "rp6-remoteproc.conf").read_bytes())
    blacklist.chmod(0o644)
    quiet_tty1(root)
    install_wireplumber_profile(root)
    configure_network(root)


def ensure_gamer(root: Path) -> None:
    script = "\n".join(
        [
            "set -eu",
            "groupadd -f video",
            "groupadd -f audio",
            "groupadd -f input",
            "groupadd -f render",
            "groupadd -f plugdev",
            "groupadd -f netdev",
            "if ! id gamer >/dev/null 2>&1; then",
            "  useradd -m -U -G video,audio,input,render,plugdev,netdev -s /bin/bash gamer",
            "else",
            "  usermod -aG video,audio,input,render,plugdev,netdev gamer",
            "fi",
            "passwd -l gamer || true",
            "install -o gamer -g gamer -m 0644 /dev/null /home/gamer/.bash_profile",
            "",
        ]
    )
    proc = run(["chroot", str(root), "/bin/bash", "-lc", script])
    if proc.returncode != 0:
        die(f"useradd gamer failed\n{proc.stdout}\n{proc.stderr}")
    profile = root / "home" / "gamer" / ".bash_profile"
    profile.write_bytes((REPO / "boot" / "gamer.bash_profile").read_bytes())
    stat = (root / "etc" / "passwd").read_text(encoding="utf-8")
    uid = gid = None
    for line in stat.splitlines():
        parts = line.split(":")
        if parts and parts[0] == "gamer":
            uid, gid = int(parts[2]), int(parts[3])
    if uid is None or gid is None:
        die("gamer is missing from passwd after useradd")
    os.chown(profile, uid, gid)
    os.chmod(profile, 0o644)
    home = root / "home" / "gamer"
    os.chown(home, uid, gid)


def install_decky_tree(root: Path, uid: int, gid: int) -> None:
    source = REPO / "boot" / "decky"
    dest_root = root / "home" / "gamer" / "homebrew" / "plugins"
    for plugin in sorted(path for path in source.iterdir() if path.is_dir()):
        if plugin.name in {"armada-store", "armada-emulation"}:
            die(f"refusing to install {plugin.name}")
        for path in plugin.rglob("*"):
            if not path.is_file():
                continue
            rel = path.relative_to(source)
            dest = dest_root / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(path.read_bytes())
            os.chown(dest, uid, gid)
            os.chmod(dest, 0o644)
        os.chown(dest_root / plugin.name, uid, gid)
    settings = root / "home" / "gamer" / "homebrew" / "settings"
    settings.mkdir(parents=True, exist_ok=True)
    store = settings / "store.json"
    store.write_text('{"enabled": true}\n', encoding="utf-8")
    os.chown(settings, uid, gid)
    os.chown(store, uid, gid)
    os.chmod(store, 0o644)


def install_fex_config(root: Path, uid: int, gid: int) -> None:
    sys.path.insert(0, str(REPO / "scripts"))
    from fetch_fex_rootfs import config_text

    text = config_text("")
    etc = root / "etc" / "fex-emu" / "Config.json"
    etc.parent.mkdir(parents=True, exist_ok=True)
    etc.write_text(text, encoding="utf-8")
    etc.chmod(0o644)
    user = root / "home" / "gamer" / ".fex-emu" / "Config.json"
    user.parent.mkdir(parents=True, exist_ok=True)
    user.write_text(text, encoding="utf-8")
    os.chown(user.parent, uid, gid)
    os.chown(user, uid, gid)
    os.chmod(user, 0o644)


def install_shortcuts(root: Path, uid: int, gid: int) -> None:
    sys.path.insert(0, str(REPO / "scripts"))
    from steam_shortcuts import install_into, write_seed

    write_seed(root)
    home = root / "home" / "gamer"
    written = install_into(home)
    for path in written:
        os.chown(path, uid, gid)
        parent = path.parent
        while parent != home and parent.is_relative_to(home):
            os.chown(parent, uid, gid)
            parent = parent.parent


def link_fex_names(root: Path) -> None:
    """FEX 2610 installs the interpreter as FEX. Keep the older names too."""
    bindir = root / "usr" / "bin"
    fex = bindir / "FEX"
    if fex.is_file():
        for name in ("FEXInterpreter", "FEXLoader"):
            link = bindir / name
            if not link.exists():
                link.symlink_to("FEX")
    bash = bindir / "FEXBash"
    if not bash.exists():
        bash.write_bytes((REPO / "boot" / "FEXBash").read_bytes())
        bash.chmod(0o755)


def gamer_ids(root: Path) -> tuple[int, int]:
    stat = (root / "etc" / "passwd").read_text(encoding="utf-8")
    for line in stat.splitlines():
        parts = line.split(":")
        if parts and parts[0] == "gamer":
            return int(parts[2]), int(parts[3])
    die("gamer is missing from passwd after useradd")
    return 0, 0


def install(root: Path) -> None:
    install_files(root)
    ensure_gamer(root)
    uid, gid = gamer_ids(root)
    install_decky_tree(root, uid, gid)
    install_fex_config(root, uid, gid)
    install_shortcuts(root, uid, gid)
    link_fex_names(root)
    home = root / "home" / "gamer"
    os.chown(home, uid, gid)


def self_test() -> None:
    sample = '#rc_logger="NO"\n#rc_autostart_user="YES"\nrc_parallel="NO"\n'
    got = set_rc_assignment(sample, "rc_logger", "YES")
    got = set_rc_assignment(got, "rc_autostart_user", "NO")
    if 'rc_logger="YES"' not in got or 'rc_autostart_user="NO"' not in got:
        die(f"rc.conf assignments missing\n{got}")
    if "#rc_logger" in got or "#rc_autostart_user" in got:
        die(f"rc.conf left a commented override\n{got}")
    if 'rc_parallel="NO"' not in got:
        die(f"rc.conf dropped an unrelated line\n{got}")
    if "hardware.bluetooth = disabled" not in WIREPLUMBER_PROFILE:
        die("wireplumber profile still requires bluetooth")
    if "hardware.audio = required" not in WIREPLUMBER_PROFILE:
        die("wireplumber profile does not require audio")
    for name in (
        "rp6-expand.initd",
        "fex-binfmt.initd",
        "decky-loader.initd",
        "armada-control.initd",
    ):
        text = (REPO / "boot" / name).read_text(encoding="utf-8")
        if not text.startswith("#!/sbin/openrc-run"):
            die(f"{name} is not an OpenRC service")
        if "systemctl" in text or "systemd" in text:
            die(f"{name} names systemd")
    plugins = REPO / "boot" / "decky"
    names = {path.name for path in plugins.iterdir() if path.is_dir()}
    if "armada-store" in names or "armada-emulation" in names:
        die("decky tree contains a skipped plugin")
    if "armada-control" not in names or "lsfg-vk" not in names or "optiscaler" not in names:
        die("decky tree is missing a confirmed plugin")
    proof = REPO / "boot" / "rp6-turnip-proof"
    if not proof.is_file():
        die("boot/rp6-turnip-proof is missing")
    if not conflicting_service("dhcpcd") or not conflicting_service("net.wlp1s0"):
        die("a radio service was left beside NetworkManager")
    if conflicting_service("net.lo") or conflicting_service("NetworkManager"):
        die("loopback or NetworkManager was treated as a conflict")
    wizard = REPO / "boot" / "rp6-wifi-wizard"
    if not wizard.is_file() or "Skip / Continue Offline" not in wizard.read_text(encoding="utf-8"):
        die("wifi wizard is missing the offline skip")
    print("session-install self-test ok", flush=True)


def main() -> int:
    if "--self-test" in sys.argv[1:]:
        try:
            self_test()
        except Fail as exc:
            print(exc, file=sys.stderr)
            return 1
        return 0
    if len(sys.argv) != 2:
        print("usage: session_install.py ROOT", file=sys.stderr)
        return 1
    try:
        install(Path(sys.argv[1]).resolve())
    except Fail as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
