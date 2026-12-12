#!/usr/bin/env python3
"""Mount a phase 1 SD image and check the layout.

The image may be the raw .img or the .img.zst artifact. The check is
read-only. It does not boot QEMU and it does not talk to a device.

What is checked:

- MBR (dos) label, disk signature, four packed partitions, type c on
  the bootable FAT partition and type da on the other three, and the
  pinned ESP and data sizes. Partitions have no names.
- blkid PARTUUID values are the disk signature plus the partition number.
- ESP has loader/loader.conf, the two Type #1 entries, a per-slot
  Image, and dtbs/qcom/qcs8550-retroidpocket-rp6.dtb. It has no
  EFI/BOOT/BOOTAA64.EFI. The entries name the slot kernel and the slot
  root PARTUUID, and they do not name an initrd or a devicetree.
- Both roots contain the OpenRC stage: aarch64 /usr/bin/init (sysvinit),
  aarch64 /usr/bin/openrc, inittab mentioning openrc, no systemd pid 1,
  a -rp6os modules tree, and the rp6-ready service in the default
  runlevel. Slot B matches slot A except fstab's root PARTUUID and
  /etc/rp6-os-slot.
- File names across the image have no firmware suffix and no ABL or
  fastboot name. The ESP, /etc, and /boot are scanned for the words
  fastboot, abl_a, and abl_b. OpenRC's fsck script, the root remount
  script, and udev's hwdb are scanned for abl_a and abl_b only: those
  files mention OpenRC's /fastboot fsck flag or USB product strings.
  Module trees are scanned for abl_a, abl_b, and "fastboot flash".
  The Gentoo repository snapshot under var/db/repos is name-scanned
  and not content-scanned. It is the P1-2 source tree.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from sd_layout import (  # noqa: E402
    AARCH64_MACHINE,
    CONTENT_NEEDLES,
    DTB_REL,
    LAYOUT_PATH,
    LICENSE_DIR,
    LOADER_CONF,
    MODEL_NAME,
    PAYLOAD_NEEDLES,
    PANEL_COMPATIBLE,
    REPO,
    REQUIRED_FIRMWARE,
    REQUIRED_LICENSES,
    LayoutError,
    assert_partition_table,
    bad_filename,
    content_hit,
    dtb_ok,
    elf_machine,
    image_ok,
    load_layout,
    mbr_partuuid,
    loader_default,
    parse_entry,
    pick_filename,
    read_partition_table,
    render_entry,
    stock_entries,
)


class Fail(Exception):
    """The image did not match the layout."""


def die(message: str) -> None:
    raise Fail(message)


def run(cmd: list[str], **kwargs) -> subprocess.CompletedProcess[str]:
    print("+ " + " ".join(cmd), flush=True)
    return subprocess.run(cmd, check=False, text=True, **kwargs)


def ensure_root() -> None:
    if os.geteuid() == 0:
        return
    kept = "WORK_DIR"
    os.execvp("sudo", ["sudo", f"--preserve-env={kept}", sys.executable, *sys.argv])


def sha256_file(path: Path) -> str:
    hasher = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def blkid_tag(device: str, tag: str) -> str:
    proc = run(["blkid", "-s", tag, "-o", "value", device], capture_output=True)
    if proc.returncode != 0:
        return ""
    return proc.stdout.strip()


def partition_nodes_ready(paths: list[Path]) -> bool:
    for path in paths:
        try:
            fd = os.open(path, os.O_RDONLY)
        except OSError:
            return False
        os.close(fd)
    return True


def wait_partitions(device: str, count: int) -> list[str]:
    # losetup --partscan races udev. A node can show up in /dev and
    # disappear before mount opens it.
    name = Path(device).name
    if shutil.which("udevadm"):
        subprocess.run(
            ["udevadm", "settle", f"--exit-if-exists={device}p1", "--timeout=10"],
            check=False,
        )
    for attempt in range(100):
        found = sorted(Path("/dev").glob(name + "p*"), key=lambda path: int(path.name.split("p")[-1]))
        chosen = found[:count]
        if len(chosen) == count and partition_nodes_ready(chosen):
            return [str(path) for path in chosen]
        if attempt in {20, 50, 80}:
            subprocess.run(["partx", "-u", device], check=False)
        time.sleep(0.1)
    die(f"{device} did not expose {count} openable partitions")


def find_optional(root: Path, parts: list[str]) -> Path | None:
    current = root
    for part in parts:
        if not current.is_dir():
            return None
        match = None
        for child in current.iterdir():
            if child.name.casefold() == part.casefold():
                match = child
                break
        if match is None:
            return None
        current = match
    return current


def find_ci(root: Path, parts: list[str]) -> Path:
    current = root
    for part in parts:
        if not current.is_dir():
            die(f"{current} is not a directory while looking for {part}")
        match = None
        for child in current.iterdir():
            if child.name.casefold() == part.casefold():
                match = child
                break
        if match is None:
            die(f"missing {part} under {current}")
        current = match
    return current


def resolve_inside(root: Path, rel: str) -> Path | None:
    current = root / rel
    seen: set[Path] = set()
    while current.is_symlink():
        if current in seen:
            return None
        seen.add(current)
        target = Path(os.readlink(current))
        current = (root / target.relative_to("/")) if target.is_absolute() else current.parent / target
    if not current.is_file():
        return None
    try:
        current.resolve().relative_to(root.resolve())
    except ValueError:
        return None
    return current


def require_elf(root: Path, rel: str) -> Path:
    found = resolve_inside(root, rel)
    if found is None:
        die(f"{rel} is missing")
    blob = found.read_bytes()
    if elf_machine(blob) != AARCH64_MACHINE:
        die(f"{rel} is not an aarch64 ELF")
    if len(blob) < 4096:
        die(f"{rel} is too small")
    return found


def root_partuuid(fstab: str) -> str:
    for raw in fstab.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        fields = line.split()
        if len(fields) >= 2 and fields[1] == "/":
            spec = fields[0]
            if not spec.startswith("PARTUUID="):
                die(f"root fstab spec is {spec}")
            return spec.split("=", 1)[1].lower()
    die("fstab has no / entry")
    return ""


def scan_file(path: Path, needles: tuple[bytes, ...]) -> bytes | None:
    overlap = b""
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                return content_hit(overlap, needles)
            hit = content_hit(overlap + chunk, needles)
            if hit:
                return hit
            overlap = chunk[-32:]


def scan_tree(root: Path, needle_for) -> tuple[int, list[str]]:
    errors: list[str] = []
    count = 0
    for dirpath, dirnames, filenames in os.walk(root):
        rel_dir = Path(dirpath).relative_to(root).as_posix()
        if rel_dir == ".":
            rel_dir = ""
        for name in list(dirnames) + list(filenames):
            rel = f"{rel_dir}/{name}" if rel_dir else name
            count += 1
            bad = bad_filename(rel)
            if bad:
                errors.append(f"name {rel} ({bad})")
        for name in filenames:
            rel = f"{rel_dir}/{name}" if rel_dir else name
            path = Path(dirpath) / name
            if path.is_symlink() or not path.is_file():
                continue
            needles = needle_for(rel)
            if not needles:
                continue
            try:
                hit = scan_file(path, needles)
            except OSError as exc:
                errors.append(f"read {rel}: {exc}")
                continue
            if hit is not None:
                errors.append(f"content {rel} contains {hit.decode('ascii')}")
    return count, errors


# OpenRC's fsck service skips checking when a file named /fastboot exists,
# and the root service deletes that file. hwdb.bin lists USB product
# strings such as "Android Fastboot device". Neither is a fastboot command.
FASTBOOT_WORD_EXEMPT = (
    "etc/init.d/fsck",
    "etc/init.d/root",
    "etc/udev/hwdb.bin",
)


def root_needles(rel: str) -> tuple[bytes, ...] | None:
    if rel == "usr/lib/modules" or rel.startswith("usr/lib/modules/"):
        return PAYLOAD_NEEDLES
    if rel in FASTBOOT_WORD_EXEMPT:
        return PAYLOAD_NEEDLES
    if rel == "etc" or rel.startswith("etc/") or rel == "boot" or rel.startswith("boot/"):
        return CONTENT_NEEDLES
    return None


def esp_needles(rel: str) -> tuple[bytes, ...]:
    del rel
    return CONTENT_NEEDLES


def check_gaming_stack(slot: Path, slot_name: str) -> None:
    """FEX, RetroArch, Decky, and the data-partition helper on one root."""
    require_elf(slot, "usr/bin/FEX")
    for name in ("FEXInterpreter", "FEXLoader"):
        link = slot / "usr" / "bin" / name
        if not link.is_symlink() or os.readlink(link) != "FEX":
            die(f"{slot_name} {name} does not point at FEX")
    binfmt = slot / "usr" / "lib" / "binfmt.d" / "FEX-x86_64.conf"
    if not binfmt.is_file() or b"/bin/FEX" not in binfmt.read_bytes():
        die(f"{slot_name} FEX binfmt registration does not name /usr/bin/FEX")
    bash = slot / "usr" / "bin" / "FEXBash"
    if not bash.exists() or not os.access(bash, os.X_OK):
        die(f"{slot_name} FEXBash is not executable")
    require_elf(slot, "usr/bin/retroarch")
    for name in ("es-de", "emulationstation", "box64"):
        if (slot / "usr" / "bin" / name).exists():
            die(f"{slot_name} installed {name}")
    pairs = (
        ("etc/init.d/rp6-expand", REPO / "boot" / "rp6-expand.initd", "boot"),
        ("etc/init.d/fex-binfmt", REPO / "boot" / "fex-binfmt.initd", "default"),
        ("etc/init.d/decky-loader", REPO / "boot" / "decky-loader.initd", "default"),
        ("etc/init.d/armada-control", REPO / "boot" / "armada-control.initd", "default"),
    )
    for rel, source, level in pairs:
        path = slot / rel
        if path.read_bytes() != source.read_bytes():
            die(f"{slot_name} {rel} does not match {source.name}")
        if not os.access(path, os.X_OK):
            die(f"{slot_name} {rel} is not executable")
        link = slot / "etc" / "runlevels" / level / path.name
        if not link.is_symlink() or os.readlink(link) != f"/etc/init.d/{path.name}":
            die(f"{slot_name} {path.name} is not in the {level} runlevel")
        if "systemctl" in path.read_text(encoding="utf-8") or "systemd" in path.read_text(encoding="utf-8"):
            die(f"{slot_name} {path.name} names systemd")
    for rel, source in (
        ("usr/libexec/rp6-expand", REPO / "boot" / "rp6-expand"),
        ("usr/libexec/rp6-decky", REPO / "boot" / "rp6-decky"),
        ("usr/libexec/rp6-armada-control", REPO / "boot" / "rp6-armada-control"),
        ("usr/libexec/rp6-online-bootstrap", REPO / "boot" / "rp6-online-bootstrap"),
        ("usr/libexec/rp6-fetch-layers", REPO / "scripts" / "fetch_layers.py"),
        ("usr/libexec/rp6-steam-shortcuts", REPO / "scripts" / "steam_shortcuts.py"),
        ("etc/rp6-os/retroarch.cfg", REPO / "boot" / "retroarch.cfg"),
        ("usr/share/doc/rp6-os/stack.txt", REPO / "boot" / "rp6-stack.txt"),
    ):
        path = slot / rel
        if path.read_bytes() != source.read_bytes():
            die(f"{slot_name} {rel} does not match the repo file")
    if "FEX-x86_64" not in (slot / "etc/init.d/fex-binfmt").read_text(encoding="utf-8"):
        die(f"{slot_name} binfmt service does not register FEX")
    config = (slot / "etc/fex-emu/Config.json").read_text(encoding="utf-8")
    if '"ThunkHostLibs": "1"' not in config or "libvulkan.so.1" not in config:
        die(f"{slot_name} FEX config does not enable Turnip thunks")
    user_config = slot / "home/gamer/.fex-emu/Config.json"
    if user_config.read_text(encoding="utf-8") != config:
        die(f"{slot_name} gamer FEX config does not match the system template")
    sys.path.insert(0, str(REPO / "scripts"))
    from steam_shortcuts import parse_vdf

    seed = slot / "usr/share/rp6-os/shortcuts.vdf"
    fields = parse_vdf(seed.read_bytes())
    if fields.get("AppName") != "RetroArch" or fields.get("Exe") != '"/usr/bin/retroarch"':
        die(f"{slot_name} RetroArch shortcut drifted")
    plugins = slot / "home/gamer/homebrew/plugins"
    for name in ("armada-control", "lsfg-vk", "optiscaler"):
        if not (plugins / name / "plugin.json").is_file():
            die(f"{slot_name} is missing the {name} Decky plugin")
    for name in ("armada-store", "armada-emulation"):
        if (plugins / name).exists():
            die(f"{slot_name} installed {name}")
    store = slot / "home/gamer/homebrew/settings/store.json"
    if '"enabled": true' not in store.read_text(encoding="utf-8"):
        die(f"{slot_name} Decky store is not enabled")
    session = (slot / "usr/libexec/rp6-session-user").read_text(encoding="utf-8")
    if "-steamos3 -steampal -steamdeck" not in session or "-cef-enable-remote-debugging" not in session:
        die(f"{slot_name} Steam command is missing Deck flags or CEF debugging")
    if "rp6-online-bootstrap" not in session or "/usr/bin/retroarch" not in session:
        die(f"{slot_name} session has no online bootstrap or RetroArch fallback")
    head = session.index("--backend headless")
    if session.index("rp6-online-bootstrap") < session.index("exit $?", head):
        die(f"{slot_name} online bootstrap runs on the QEMU path")


def check_root(slot: Path, layout: dict[str, str], root_uuid: str, slot_name: str) -> str:
    pin = (slot / "etc" / "rp6-os-stage-pin").read_text(encoding="utf-8")
    if "init=openrc\n" not in pin:
        die(f"{slot_name} stage pin is not OpenRC")
    inittab = (slot / "etc" / "inittab").read_text(encoding="utf-8", errors="replace")
    if "openrc" not in inittab:
        die(f"{slot_name} inittab does not hand off to openrc")
    systemd = slot / "usr" / "lib" / "systemd" / "systemd"
    if systemd.is_symlink() or systemd.exists():
        die(f"{slot_name} has usr/lib/systemd/systemd")
    require_elf(slot, "usr/bin/init")
    openrc = require_elf(slot, "usr/bin/openrc")
    for rel in ("usr/bin/grub-editenv", "usr/sbin/grub-editenv", "usr/bin/grub-mkimage", "usr/sbin/grub-mkimage"):
        if resolve_inside(slot, rel) is not None:
            die(f"{slot_name} still has {rel}")
    marker = (slot / "etc" / "rp6-os-slot").read_text(encoding="utf-8")
    if marker != slot_name + "\n":
        die(f"{slot_name} marker is {marker!r}")
    fstab = (slot / "etc" / "fstab").read_text(encoding="utf-8")
    if root_partuuid(fstab) != root_uuid:
        die(f"{slot_name} fstab root is not {root_uuid}")
    if mbr_partuuid(layout, 1) not in fstab or mbr_partuuid(layout, 4) not in fstab:
        die(f"{slot_name} fstab does not mount the ESP and the data partition")
    for needle in CONTENT_NEEDLES:
        if needle.decode("ascii") in fstab.casefold():
            die(f"{slot_name} fstab contains {needle.decode('ascii')}")
    ready = slot / "etc" / "init.d" / "rp6-ready"
    if not ready.is_file():
        die(f"{slot_name} has no rp6-ready service")
    if ready.read_bytes() != (REPO / "boot" / "rp6-ready.initd").read_bytes():
        die(f"{slot_name} rp6-ready does not match boot/rp6-ready.initd")
    if not os.access(ready, os.X_OK):
        die(f"{slot_name} rp6-ready is not executable")
    link = slot / "etc" / "runlevels" / "default" / "rp6-ready"
    if not link.is_symlink():
        die(f"{slot_name} rp6-ready is not in the default runlevel")
    if os.readlink(link) != "/etc/init.d/rp6-ready":
        die(f"{slot_name} rp6-ready symlink is {os.readlink(link)}")
    session = slot / "etc" / "init.d" / "rp6-session"
    if session.read_bytes() != (REPO / "boot" / "rp6-session.initd").read_bytes():
        die(f"{slot_name} rp6-session does not match boot/rp6-session.initd")
    session_link = slot / "etc" / "runlevels" / "default" / "rp6-session"
    if not session_link.is_symlink() or os.readlink(session_link) != "/etc/init.d/rp6-session":
        die(f"{slot_name} rp6-session is not in the default runlevel")
    user_script = (slot / "usr" / "libexec" / "rp6-session-user").read_text(encoding="utf-8")
    gamescope = require_elf(slot, "usr/bin/gamescope")
    if not os.access(gamescope, os.X_OK):
        die(f"{slot_name} /usr/bin/gamescope is not executable")
    icd_dir = slot / "usr" / "share" / "vulkan" / "icd.d"
    turnip = list(icd_dir.glob("*turnip*")) + list(icd_dir.glob("*freedreno*"))
    if not turnip:
        die(f"{slot_name} has no Turnip or freedreno Vulkan ICD")
    lavapipe = list(icd_dir.glob("lvp_icd*"))
    if lavapipe:
        die(f"{slot_name} contains the QEMU lavapipe ICD: {lavapipe}")
    elogind_bins = (
        slot / "usr" / "libexec" / "elogind",
        slot / "usr" / "lib" / "elogind" / "elogind",
    )
    if not any(path.is_file() for path in elogind_bins):
        die(f"{slot_name} is missing the elogind daemon")
    if not (slot / "etc" / "init.d" / "elogind").is_file():
        die(f"{slot_name} has no elogind OpenRC service")
    dbus_daemon = slot / "usr" / "bin" / "dbus-daemon"
    if not dbus_daemon.is_file() or not os.access(dbus_daemon, os.X_OK):
        die(f"{slot_name} is missing /usr/bin/dbus-daemon")
    if not (slot / "etc" / "init.d" / "dbus").is_file():
        die(f"{slot_name} has no dbus OpenRC service")
    passwd = (slot / "etc" / "passwd").read_bytes()
    if b"messagebus:" not in passwd:
        die(f"{slot_name} has no messagebus user")
    for service in ("dbus", "elogind"):
        link = slot / "etc" / "runlevels" / "boot" / service
        if not link.is_symlink() or os.readlink(link) != f"/etc/init.d/{service}":
            die(f"{slot_name} {service} is not in the boot runlevel")
    rc_conf = (slot / "etc" / "rc.conf").read_text(encoding="utf-8", errors="replace")
    if 'rc_autostart_user="NO"' not in rc_conf:
        die(f"{slot_name} does not set rc_autostart_user=NO")
    if 'rc_logger="YES"' not in rc_conf:
        die(f"{slot_name} does not set rc_logger=YES")
    if "-e -- steam -gamepadui" not in user_script:
        die(f"{slot_name} session is missing the Big Picture command")
    if "--backend headless" not in user_script:
        die(f"{slot_name} session is missing the QEMU headless backend")
    if "box64" in user_script.casefold():
        die(f"{slot_name} session names box64")
    bootstrap = slot / "usr" / "libexec" / "rp6-steam-bootstrap"
    if not bootstrap.is_file() or b"steam_client_linuxarm64" not in bootstrap.read_bytes():
        die(f"{slot_name} is missing the Steam bootstrap")
    if b"gamer:" not in (slot / "etc" / "passwd").read_bytes():
        die(f"{slot_name} has no gamer user")
    inittab = (slot / "etc" / "inittab").read_text(encoding="utf-8")
    for line in inittab.splitlines():
        stripped = line.strip()
        if stripped.startswith("#") or "agetty" not in line or "tty1" not in line:
            continue
        die(f"{slot_name} still respawns agetty on tty1")
    mapping = slot / "usr" / "share" / "rp6-os" / "gamecontrollerdb.txt"
    if not mapping.is_file():
        die(f"{slot_name} has no SDL gamepad map")
    if mapping.read_bytes() != (REPO / "boot" / "gamecontrollerdb.txt").read_bytes():
        die(f"{slot_name} gamepad map does not match boot/gamecontrollerdb.txt")
    environment = (slot / "etc" / "environment").read_text(encoding="utf-8")
    if "SDL_GAMECONTROLLERCONFIG_FILE=/usr/share/rp6-os/gamecontrollerdb.txt" not in environment:
        die(f"{slot_name} does not export the SDL gamepad map")
    profile = slot / "etc" / "profile.d" / "rp6-gamepad.sh"
    if not profile.is_file():
        die(f"{slot_name} has no profile.d gamepad script")
    session_user = (slot / "usr" / "libexec" / "rp6-session-user").read_text(encoding="utf-8")
    if "SDL_GAMECONTROLLERCONFIG_FILE=/usr/share/rp6-os/gamecontrollerdb.txt" not in session_user:
        die(f"{slot_name} session does not export the SDL gamepad map")
    if "-e -- steam -gamepadui" not in session_user:
        die(f"{slot_name} session does not start Big Picture")
    if "--force-orientation right" not in session_user or "-w 1920 -h 1080" not in session_user:
        die(f"{slot_name} session does not rotate the 1080x1920 panel")
    if "rp6-turnip-proof" not in session_user:
        die(f"{slot_name} session does not launch the offline Turnip proof")
    proof = slot / "usr" / "libexec" / "rp6-turnip-proof"
    if proof.read_bytes() != (REPO / "boot" / "rp6-turnip-proof").read_bytes():
        die(f"{slot_name} turnip proof does not match boot/rp6-turnip-proof")
    if not os.access(proof, os.X_OK):
        die(f"{slot_name} turnip proof is not executable")
    if "need dbus elogind" not in (slot / "etc" / "init.d" / "rp6-session").read_text(encoding="utf-8"):
        die(f"{slot_name} session does not need dbus and elogind")
    if "RP6OS_SESSION_FALLBACK" not in session_user:
        die(f"{slot_name} session has no fallback screen")
    if "RP6OS_PIPEWIRE_START" not in session_user or "wireplumber" not in session_user:
        die(f"{slot_name} session does not start pipewire and wireplumber")
    if "pipewire-pulse.conf" not in session_user:
        die(f"{slot_name} session does not start pipewire-pulse")
    for binary in ("aplay", "amixer", "pipewire", "wireplumber", "pactl"):
        path = slot / "usr" / "bin" / binary
        if not path.is_file() or not os.access(path, os.X_OK):
            die(f"{slot_name} is missing /usr/bin/{binary}")
    wp = slot / "etc" / "wireplumber" / "wireplumber.conf.d" / "50-rp6-audio.conf"
    if not wp.is_file() or "hardware.bluetooth = disabled" not in wp.read_text(encoding="utf-8"):
        die(f"{slot_name} wireplumber profile still requires bluetooth")
    topology = slot / "lib" / "firmware" / "qcom" / "sm8550" / "AYN-Odin2-tplg.bin"
    if not topology.is_file() or topology.stat().st_size < 1024:
        die(f"{slot_name} is missing the AYN-Odin2 audioreach topology")
    ucm = slot / "usr" / "share" / "alsa" / "ucm2" / "conf.d" / "sm8550" / "AYN-Odin2.conf"
    if not ucm.is_symlink() or os.readlink(ucm) != "../../RetroidPocket/SM8550/SM8550-RetroidPocket-I2S.conf":
        die(f"{slot_name} UCM card link is not the Pocket 6 file")
    hifi = slot / "usr" / "share" / "alsa" / "ucm2" / "RetroidPocket" / "SM8550" / "HiFi.conf"
    if not hifi.is_file() or 'SectionDevice."Speaker"' not in hifi.read_text(encoding="utf-8"):
        die(f"{slot_name} UCM file has no speaker device")
    if "rp6-wifi-wizard" not in session_user or "RP6OS_WIFI_SKIP" not in session_user:
        die(f"{slot_name} session does not run the Wi-Fi wizard")
    if "RP6OS_WIFI_WIZARD" not in session_user:
        die(f"{slot_name} session does not log the Wi-Fi wizard")
    wizard = slot / "usr" / "libexec" / "rp6-wifi-wizard"
    if wizard.read_bytes() != (REPO / "boot" / "rp6-wifi-wizard").read_bytes():
        die(f"{slot_name} wifi wizard does not match boot/rp6-wifi-wizard")
    if not os.access(wizard, os.X_OK):
        die(f"{slot_name} wifi wizard is not executable")
    if "Skip / Continue Offline" not in wizard.read_text(encoding="utf-8"):
        die(f"{slot_name} wifi wizard has no offline skip")
    nm_link = slot / "etc" / "runlevels" / "default" / "NetworkManager"
    if not nm_link.is_symlink() or os.readlink(nm_link) != "/etc/init.d/NetworkManager":
        die(f"{slot_name} NetworkManager is not in the default runlevel")
    for level in ("boot", "default"):
        directory = slot / "etc" / "runlevels" / level
        for name in ("dhcpcd", "wpa_supplicant", "iwd"):
            if (directory / name).exists():
                die(f"{slot_name} still starts {name} from {level}")
        if directory.is_dir():
            for path in directory.iterdir():
                if path.name.startswith("net.") and path.name != "net.lo":
                    die(f"{slot_name} still starts {path.name} beside NetworkManager")
    nmcli = slot / "usr" / "bin" / "nmcli"
    if not nmcli.is_file() or not os.access(nmcli, os.X_OK):
        die(f"{slot_name} is missing /usr/bin/nmcli")
    wpa_bins = [slot / "usr" / "sbin" / "wpa_supplicant", slot / "sbin" / "wpa_supplicant"]
    if not any(path.is_file() for path in wpa_bins):
        die(f"{slot_name} is missing wpa_supplicant")
    regdb = [slot / "lib" / "firmware" / "regulatory.db", slot / "usr" / "lib" / "firmware" / "regulatory.db"]
    if not any(path.is_file() for path in regdb):
        die(f"{slot_name} is missing regulatory.db")
    sdl = list((slot / "usr").glob("lib*/libSDL2-2.0.so*"))
    if not sdl:
        die(f"{slot_name} is missing libSDL2")
    rule = slot / "etc" / "polkit-1" / "rules.d" / "50-rp6-networkmanager.rules"
    if not rule.is_file() or rule.read_bytes() != (REPO / "boot" / "50-rp6-networkmanager.rules").read_bytes():
        die(f"{slot_name} polkit rule does not match boot/50-rp6-networkmanager.rules")
    nm_conf = slot / "etc" / "NetworkManager" / "NetworkManager.conf"
    if not nm_conf.is_file() or nm_conf.read_bytes() != (REPO / "boot" / "NetworkManager.conf").read_bytes():
        die(f"{slot_name} NetworkManager.conf does not match")
    group = (slot / "etc" / "group").read_text(encoding="utf-8", errors="replace")
    for name in ("plugdev", "netdev"):
        members = ""
        for line in group.splitlines():
            parts = line.split(":")
            if parts and parts[0] == name and len(parts) >= 4:
                members = parts[3]
        if "gamer" not in members.split(","):
            die(f"{slot_name} gamer is not in {name}")
    if "timeout 20 rc-service elogind" not in (slot / "etc" / "init.d" / "rp6-session").read_text(encoding="utf-8"):
        die(f"{slot_name} session does not time out elogind")
    diag = slot / "etc" / "init.d" / "rp6-diag"
    if diag.read_bytes() != (REPO / "boot" / "rp6-diag.initd").read_bytes():
        die(f"{slot_name} rp6-diag does not match boot/rp6-diag.initd")
    if not os.access(diag, os.X_OK):
        die(f"{slot_name} rp6-diag is not executable")
    diag_link = slot / "etc" / "runlevels" / "boot" / "rp6-diag"
    if not diag_link.is_symlink() or os.readlink(diag_link) != "/etc/init.d/rp6-diag":
        die(f"{slot_name} rp6-diag is not in the boot runlevel")
    helper = slot / "usr" / "libexec" / "rp6-diag"
    if helper.read_bytes() != (REPO / "boot" / "rp6-diag").read_bytes():
        die(f"{slot_name} rp6-diag helper does not match boot/rp6-diag")
    if not os.access(helper, os.X_OK):
        die(f"{slot_name} rp6-diag helper is not executable")
    if "fastboot" in helper.read_text(encoding="utf-8").casefold():
        die(f"{slot_name} diag helper names fastboot")
    fw_init = slot / "etc" / "init.d" / "rp6-firmware"
    if fw_init.read_bytes() != (REPO / "boot" / "rp6-firmware.initd").read_bytes():
        die(f"{slot_name} rp6-firmware does not match boot/rp6-firmware.initd")
    if not os.access(fw_init, os.X_OK):
        die(f"{slot_name} rp6-firmware is not executable")
    fw_link = slot / "etc" / "runlevels" / "boot" / "rp6-firmware"
    if not fw_link.is_symlink() or os.readlink(fw_link) != "/etc/init.d/rp6-firmware":
        die(f"{slot_name} rp6-firmware is not in the boot runlevel")
    fw_helper = slot / "usr" / "libexec" / "rp6-firmware"
    if fw_helper.read_bytes() != (REPO / "boot" / "rp6-firmware").read_bytes():
        die(f"{slot_name} firmware helper does not match boot/rp6-firmware")
    fw_text = fw_helper.read_text(encoding="utf-8")
    if "ro,noload" not in fw_text:
        die(f"{slot_name} firmware helper does not use ro,noload")
    if "ro,norecovery" not in fw_text or "armada_root" not in fw_text:
        die(f"{slot_name} firmware helper does not mount armada_root read-only")
    if "snd-soc-aw88166" not in fw_text:
        die(f"{slot_name} firmware helper does not modprobe the speaker amp")
    blacklist = slot / "etc" / "modprobe.d" / "rp6-remoteproc.conf"
    if not blacklist.is_file() or "blacklist qcom_q6v5_pas" not in blacklist.read_text(encoding="utf-8"):
        die(f"{slot_name} does not blacklist qcom_q6v5_pas")
    fw_root = slot / "lib" / "firmware"
    print(f"RP6_FIRMWARE_{slot_name.upper()}_BEGIN", flush=True)
    for rel in REQUIRED_FIRMWARE:
        path = fw_root / rel
        if not path.is_file():
            die(f"{slot_name} is missing /lib/firmware/{rel}")
        print(f"{rel} bytes={path.stat().st_size}", flush=True)
    print(f"RP6_FIRMWARE_{slot_name.upper()}_END", flush=True)
    for name in REQUIRED_LICENSES:
        if not (slot / LICENSE_DIR / name).is_file():
            die(f"{slot_name} is missing {LICENSE_DIR}/{name}")
    if "sync" not in fstab or "flush" not in fstab:
        die(f"{slot_name} fstab does not mount the ESP with sync,flush")
    if "tmpfs /tmp tmpfs mode=1777,nosuid,nodev,size=1g 0 0" not in fstab.splitlines():
        die(f"{slot_name} fstab does not mount /tmp on tmpfs")
    pythons = list((slot / "usr" / "bin").glob("python3*"))
    if not pythons:
        die(f"{slot_name} has no python3 for rp6-diag")
    rules_dir = slot / "etc" / "udev" / "rules.d"
    rules = list(rules_dir.glob("*rp6*")) if rules_dir.is_dir() else []
    if rules:
        die(f"{slot_name} has an rp6 udev rule: {[path.name for path in rules]}")
    modroot = slot / "usr" / "lib" / "modules"
    if not modroot.is_dir():
        die(f"{slot_name} has no usr/lib/modules")
    releases = [path for path in modroot.iterdir() if path.is_dir()]
    matched = [path for path in releases if path.name.endswith("-rp6os") and (path / "modules.dep").is_file()]
    if len(matched) != 1:
        die(f"{slot_name} module releases are {[path.name for path in releases]}")
    check_gaming_stack(slot, slot_name)
    return sha256_file(openrc)


def check_image(image: Path, layout: dict[str, str]) -> None:
    for tool in ("sfdisk", "losetup", "blkid", "mount"):
        if shutil.which(tool) is None:
            die(f"{tool} is not installed")
    try:
        parts = assert_partition_table(read_partition_table(image), layout)
    except LayoutError as exc:
        raw = run(["sfdisk", "--json", str(image)], capture_output=True)
        die(f"{exc}\n{raw.stdout}")
    listing = run(["sfdisk", "-l", str(image)], capture_output=True)
    print(listing.stdout, end="", flush=True)
    print(
        "partitions "
        + " ".join(f"{part.get('name')}={part.get('uuid')}" for part in parts),
        flush=True,
    )
    loop = run(
        ["losetup", "--find", "--show", "--partscan", "--read-only", str(image)],
        capture_output=True,
    )
    if loop.returncode != 0 or not loop.stdout.strip():
        die(f"losetup failed\n{loop.stderr}")
    device = loop.stdout.strip()
    mounts: list[Path] = []
    scratch = Path(tempfile.mkdtemp(prefix="rp6-sd-check-"))
    try:
        nodes = wait_partitions(device, 4)
        esp = scratch / "esp"
        slot_a = scratch / "root-a"
        slot_b = scratch / "root-b"
        data = scratch / "data"
        for path, node, fstype in (
            (esp, nodes[0], "vfat"),
            (slot_a, nodes[1], "ext4"),
            (slot_b, nodes[2], "ext4"),
            (data, nodes[3], "ext4"),
        ):
            path.mkdir()
            proc = run(["mount", "-o", "ro", "-t", fstype, node, str(path)])
            if proc.returncode != 0:
                die(f"mount {node} failed")
            mounts.append(path)
        vol = layout["ESP_VOL_ID"]
        fat_uuid = blkid_tag(nodes[0], "UUID").upper()
        if fat_uuid != f"{vol[:4]}-{vol[4:]}":
            die(f"ESP volume id is {fat_uuid}")
        if blkid_tag(nodes[0], "LABEL") != layout["ESP_LABEL"]:
            die(f"ESP label is {blkid_tag(nodes[0], 'LABEL')!r}")
        esp_part = blkid_tag(nodes[0], "PARTUUID").lower()
        if esp_part != mbr_partuuid(layout, 1):
            die(f"ESP PARTUUID is {esp_part}")
        for number, node, label, fs_uuid in (
            (2, nodes[1], layout["ROOT_A_LABEL"], layout["ROOT_A_FS_UUID"]),
            (3, nodes[2], layout["ROOT_B_LABEL"], layout["ROOT_B_FS_UUID"]),
            (4, nodes[3], layout["DATA_LABEL"], layout["DATA_FS_UUID"]),
        ):
            if blkid_tag(node, "LABEL") != label:
                die(f"{node} label is {blkid_tag(node, 'LABEL')!r}")
            if blkid_tag(node, "UUID").lower() != fs_uuid:
                die(f"{node} filesystem UUID is {blkid_tag(node, 'UUID')!r}")
            partuuid = blkid_tag(node, "PARTUUID").lower()
            if partuuid != mbr_partuuid(layout, number):
                die(f"{node} PARTUUID is {partuuid}")
        if find_optional(esp, ["EFI"]) is not None:
            die("ESP has an EFI directory")
        loader = find_ci(esp, ["loader", "loader.conf"]).read_text(encoding="utf-8")
        if loader != LOADER_CONF:
            die("loader.conf is not the shipped default")
        if loader_default(loader) != "rp6os-a*":
            die("loader.conf default is not rp6os-a*")
        entry_a, entry_b = stock_entries(layout)
        parsed = []
        for entry in (entry_a, entry_b):
            path = find_ci(esp, ["loader", "entries", entry["filename"]])
            body = path.read_text(encoding="utf-8")
            if body != render_entry(entry):
                die(f"{entry['filename']} does not match the rendered entry")
            fields = parse_entry(entry["filename"], body)
            if "devicetree" in body or "\ninitrd " in body:
                die(f"{entry['filename']} names a devicetree or initrd")
            parsed.append((entry["filename"], fields))
            print(f"RP6_BLS_{entry['filename']}_BEGIN", flush=True)
            print(body, end="" if body.endswith("\n") else "\n", flush=True)
            print(f"RP6_BLS_{entry['filename']}_END", flush=True)
        if pick_filename(parsed, loader_default(loader)) != entry_a["filename"]:
            die("the shipped entries do not pick slot A")
        for slot in ("slot-a", "slot-b"):
            image_file = find_ci(esp, [slot, "Image"])
            image_blob = image_file.read_bytes()
            if not image_ok(image_blob):
                die(f"{slot} Image failed the arm64 check")
            # OpenABL starts a PE EFI stub. An ELF is the ABL shape.
            if elf_machine(image_blob) is not None or image_blob[:2] != b"MZ":
                die(f"{slot} Image is not an EFI stub")
        if sha256_file(find_ci(esp, ["slot-a", "Image"])) != sha256_file(find_ci(esp, ["slot-b", "Image"])):
            die("slot kernel Images differ")
        dtb_file = find_ci(esp, list(DTB_REL))
        dtb_blob = dtb_file.read_bytes()
        if not dtb_ok(dtb_blob):
            die("menu DTB failed the FDT check")
        if PANEL_COMPATIBLE not in dtb_blob or MODEL_NAME.encode("ascii") not in dtb_blob:
            die("menu DTB lost the panel compatible or the model name")
        if b"vtdr6130,rp6" in dtb_blob:
            die("menu DTB contains ROCKNIX's panel compatible")
        openrc_a = check_root(slot_a, layout, mbr_partuuid(layout, 2), "a")
        openrc_b = check_root(slot_b, layout, mbr_partuuid(layout, 3), "b")
        if openrc_a != openrc_b:
            die("slot copies of usr/bin/openrc differ")
        gamescope_a = (slot_a / "usr" / "bin" / "gamescope").read_bytes()
        gamescope_b = (slot_b / "usr" / "bin" / "gamescope").read_bytes()
        if gamescope_a != gamescope_b:
            die("slot copies of usr/bin/gamescope differ")
        release_a = [path.name for path in (slot_a / "usr/lib/modules").iterdir() if path.name.endswith("-rp6os")]
        release_b = [path.name for path in (slot_b / "usr/lib/modules").iterdir() if path.name.endswith("-rp6os")]
        if release_a != release_b or len(release_a) != 1:
            die(f"module releases {release_a} and {release_b}")
        fstab_a = (slot_a / "etc" / "fstab").read_text(encoding="utf-8")
        fstab_b = (slot_b / "etc" / "fstab").read_text(encoding="utf-8")
        if fstab_a == fstab_b:
            die("slot fstab files are identical")
        if mbr_partuuid(layout, 3) in fstab_a or mbr_partuuid(layout, 2) in fstab_b:
            die("a slot fstab names the other slot's root")
        data_names = {path.name for path in data.iterdir()}
        if data_names - {"lost+found"}:
            die(f"data partition is not empty: {sorted(data_names)}")
        total = 0
        problems: list[str] = []
        for tree, choose in (
            (esp, esp_needles),
            (slot_a, root_needles),
            (slot_b, root_needles),
            (data, esp_needles),
        ):
            count, errors = scan_tree(tree, choose)
            total += count
            problems.extend(errors)
        print(
            "scanned_names="
            + str(total)
            + " text_needles="
            + ",".join(n.decode("ascii") for n in CONTENT_NEEDLES)
            + " module_needles="
            + ",".join(n.decode("ascii") for n in PAYLOAD_NEEDLES),
            flush=True,
        )
        if problems:
            preview = "\n".join(problems[:40])
            die(f"scan found {len(problems)} problems\n{preview}")
    finally:
        for mount in reversed(mounts):
            subprocess.run(["umount", str(mount)], check=False)
        subprocess.run(["losetup", "-d", device], check=False)
        shutil.rmtree(scratch, ignore_errors=True)
    print(r"ESP \loader\entries BLS", flush=True)
    print("RP6_SD_IMAGE_CHECK=pass", flush=True)
    print(
        "QEMU boot is scripts/qemu_boot.py. This check does not boot the image. Untested on device.",
        flush=True,
    )


def materialize(image: Path) -> tuple[Path, Path | None]:
    if not image.is_file():
        die(f"{image} is not a file")
    if image.name.endswith(".zst"):
        if shutil.which("zstd") is None:
            die("zstd is not installed")
        scratch = Path(tempfile.mkdtemp(prefix="rp6-sd-zst-"))
        raw = scratch / "rp6-os-sd.img"
        proc = run(["zstd", "-d", "-q", "-f", "-o", str(raw), str(image)])
        if proc.returncode != 0:
            shutil.rmtree(scratch, ignore_errors=True)
            die("zstd decompress failed")
        return raw, scratch
    return image, None


def self_test() -> None:
    layout = load_layout(LAYOUT_PATH)
    entry_a, _entry_b = stock_entries(layout)
    body = render_entry(entry_a)
    if parse_entry(entry_a["filename"], body)["options"] != entry_a["options"]:
        die("entry parse drifted")
    if "devicetree" in body or "initrd" in body:
        die("entry gained a devicetree or initrd")
    if bad_filename("lib/firmware/abl_a.mbn") is None:
        die("filename scan missed an ABL name")
    if bad_filename("usr/lib/firmware/qcom/a740_sqe.fw") is not None:
        die("filename scan rejected a740_sqe.fw")
    if bad_filename("usr/lib/firmware/qcom/sm8550/a740_zap.mbn") is not None:
        die("filename scan rejected a740_zap.mbn")
    if bad_filename("usr/lib/firmware/qcom/sm8550/retroidpocket/rp6/adsp.mbn") is None:
        die("filename scan allowed a device-signed adsp.mbn in the image")
    if bad_filename("usr/bin/openrc") is not None:
        die("filename scan flagged openrc")
    proc = run([sys.executable, str(REPO / "boot" / "rp6-firmware"), "--self-test"])
    if proc.returncode != 0:
        die("rp6-firmware self-test failed")
    if content_hit(b"prefix fastboot suffix") != b"fastboot":
        die("content scan missed fastboot")
    if content_hit(b"TA_CMD_BNXT_FASTBOOT invoke") is not None:
        die("content scan flagged BNXT_FASTBOOT")
    print("self-test ok", flush=True)


def main() -> int:
    try:
        self_test()
        args = [arg for arg in sys.argv[1:] if arg != "--self-test"]
        if "--self-test" in sys.argv[1:] and not args:
            return 0
        if len(args) != 1:
            die("usage: check_sd_image.py IMAGE")
        ensure_root()
        layout = load_layout()
        raw, scratch = materialize(Path(args[0]).resolve())
        try:
            check_image(raw, layout)
        finally:
            if scratch is not None:
                shutil.rmtree(scratch, ignore_errors=True)
    except (Fail, LayoutError) as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
