#!/usr/bin/env python3
"""Install the Gamescope session files into a root. No packages are emerged.

build_sd_image.py calls this so the SD image carries the service even
before gamescope is installed. session_qemu.py calls it after emerge -G.
The service exits immediately when /usr/bin/gamescope is absent, which is
how the stage image still reaches RP6OS_READY.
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
    modprobe = root / "etc" / "modprobe.d"
    modprobe.mkdir(parents=True, exist_ok=True)
    blacklist = modprobe / "rp6-remoteproc.conf"
    blacklist.write_bytes((REPO / "boot" / "rp6-remoteproc.conf").read_bytes())
    blacklist.chmod(0o644)
    quiet_tty1(root)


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


def main() -> int:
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
