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


def enable_boot_service(root: Path, name: str) -> None:
    script = root / "etc" / "init.d" / name
    if not script.is_file():
        die(f"no /etc/init.d/{name}; refusing to boot without it")
    boot = root / "etc" / "runlevels" / "boot"
    if not boot.is_dir():
        die("root has no OpenRC boot runlevel")
    link = boot / name
    if link.is_symlink() or link.exists():
        link.unlink()
    link.symlink_to(f"/etc/init.d/{name}")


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
        REPO / "boot" / "rp6-turnip-proof": libexec / "rp6-turnip-proof",
    }
    for src, dest in copies.items():
        if not src.is_file():
            die(f"missing {src}")
        dest.write_bytes(src.read_bytes())
        dest.chmod(0o755)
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


def ensure_gamer(root: Path) -> None:
    script = "\n".join(
        [
            "set -eu",
            "groupadd -f video",
            "groupadd -f audio",
            "groupadd -f input",
            "groupadd -f render",
            "if ! id gamer >/dev/null 2>&1; then",
            "  useradd -m -U -G video,audio,input,render -s /bin/bash gamer",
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


def install(root: Path) -> None:
    install_files(root)
    ensure_gamer(root)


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
    proof = REPO / "boot" / "rp6-turnip-proof"
    if not proof.is_file():
        die("boot/rp6-turnip-proof is missing")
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
