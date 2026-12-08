"""Shared layout, GRUB text, and header checks for the phase 1 SD image."""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
LAYOUT_PATH = REPO / "build" / "sd-image.env"
GRUB_TEMPLATE = REPO / "boot" / "grub.cfg.in"
AARCH64_MACHINE = 183
PE_MACHINE_ARM64 = 0xAA64
ARM64_IMAGE_MAGIC = b"ARM\x64"
FDT_MAGIC = b"\xd0\x0d\xfe\xed"
GRUBENV_SIGNATURE = b"# GRUB Environment Block\n"
GRUBENV_SIZE = 1024
PANEL_COMPATIBLE = b"retroidpocket,rp6-panel"
ARTIFACT_NAME = "rp6-os-sd.img.zst"
RAW_NAME = "rp6-os-sd.img"
STAGE_ARTIFACT = "stage-root-arm64-openrc"
KERNEL_ARTIFACT = "kernel-qcs8550-rp6"
ROOTFS_NAME = "rp6-os-arm64-openrc-rootfs.tar.zst"
DTB_FILE = "qcs8550-retroidpocket-rp6.dtb"
MODULES_TAR = "rp6-modules.tar.zst"

LAYOUT_KEYS = (
    "DISK_UUID",
    "ESP_PARTUUID",
    "ROOT_A_PARTUUID",
    "ROOT_B_PARTUUID",
    "DATA_PARTUUID",
    "ROOT_A_FS_UUID",
    "ROOT_B_FS_UUID",
    "DATA_FS_UUID",
    "ESP_VOL_ID",
    "ESP_LABEL",
    "ROOT_A_LABEL",
    "ROOT_B_LABEL",
    "DATA_LABEL",
    "ESP_NAME",
    "ROOT_A_NAME",
    "ROOT_B_NAME",
    "DATA_NAME",
    "ESP_TYPE",
    "ROOT_TYPE",
    "DATA_TYPE",
    "ESP_MIB",
    "DATA_MIB",
    "DTB_NAME",
    "BINHOST_URI",
)

# GPT partition names this image must not carry. Matched exactly, after
# case folding. Directory names such as /boot/efi are not partition names.
FORBIDDEN_PARTNAMES = frozenset(
    {
        "abl",
        "abl_a",
        "abl_b",
        "aop",
        "aop_a",
        "aop_b",
        "boot",
        "boot_a",
        "boot_b",
        "devcfg",
        "dtbo",
        "dtbo_a",
        "dtbo_b",
        "frp",
        "hyp",
        "hyp_a",
        "hyp_b",
        "keystore",
        "metadata",
        "misc",
        "modem",
        "modemst1",
        "modemst2",
        "persist",
        "qupfw",
        "splash",
        "storsec",
        "super",
        "system",
        "system_a",
        "system_b",
        "tz",
        "tz_a",
        "tz_b",
        "uefi",
        "uefisecapp",
        "userdata",
        "vbmeta",
        "vbmeta_a",
        "vbmeta_b",
        "vbmeta_system",
        "vbmeta_system_a",
        "vbmeta_system_b",
        "vendor",
        "vendor_a",
        "vendor_b",
        "xbl",
        "xbl_a",
        "xbl_b",
        "xbl_config",
        "xbl_config_a",
        "xbl_config_b",
    }
)

BLOB_SUFFIXES = (".mbn", ".mdt", ".fw", ".elf")
# Bounded "fastboot" matches a command or a path. It does not match
# BNXT_FASTBOOT. Kernel modules are scanned with PAYLOAD_NEEDLES instead:
# drivers/net/wwan names a modem download protocol "fastboot", which is
# not a fastboot invocation.
CONTENT_NEEDLES = (b"fastboot", b"abl_a", b"abl_b")
PAYLOAD_NEEDLES = (b"abl_a", b"abl_b", b"fastboot flash")

REQUIRED_GRUB_MODULES = (
    "part_gpt",
    "fat",
    "ext2",
    "normal",
    "linux",
    "fdt",
    "loadenv",
    "test",
    "search",
    "search_fs_file",
    "search_fs_uuid",
    "search_label",
    "configfile",
    # smbios reads the type 1 manufacturer. echo prints which DTB path
    # was chosen. Both have to be present or the virt boot cannot tell
    # itself from the Pocket 6.
    "smbios",
    "echo",
)
OPTIONAL_GRUB_MODULES = (
    "gzio",
    "efi_gop",
    "all_video",
    "gfxterm",
    "font",
    "terminal",
    "cat",
    "reboot",
    "halt",
    "ls",
    "serial",
    "sleep",
    "minicmd",
    "gettext",
    "bufio",
    "datetime",
)


class LayoutError(Exception):
    """The layout file or a header check failed."""


def load_layout(path: Path = LAYOUT_PATH) -> dict[str, str]:
    pins: dict[str, str] = {}
    for lineno, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            raise LayoutError(f"{path}:{lineno}: expected KEY=VALUE")
        key, value = line.split("=", 1)
        if not re.fullmatch(r"[A-Z0-9_]+", key):
            raise LayoutError(f"{path}:{lineno}: bad key {key}")
        if key in pins:
            raise LayoutError(f"{path}:{lineno}: duplicate {key}")
        pins[key] = value
    missing = [key for key in LAYOUT_KEYS if key not in pins or not pins[key]]
    if missing:
        raise LayoutError(f"{path}: missing {', '.join(missing)}")
    extra = sorted(set(pins) - set(LAYOUT_KEYS))
    if extra:
        raise LayoutError(f"{path}: unknown {', '.join(extra)}")
    uuid_keys = [key for key in pins if key.endswith("UUID")]
    for key in uuid_keys:
        if not re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}", pins[key]):
            raise LayoutError(f"{path}: {key} is not a lowercase version-4 UUID")
    for key in ("ESP_TYPE", "ROOT_TYPE", "DATA_TYPE"):
        if not re.fullmatch(r"[0-9A-Fa-f]{8}(?:-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12}", pins[key]):
            raise LayoutError(f"{path}: {key} is not a GUID")
        pins[key] = pins[key].upper()
    if not re.fullmatch(r"[0-9A-F]{8}", pins["ESP_VOL_ID"]):
        raise LayoutError(f"{path}: ESP_VOL_ID is not eight hex digits")
    for key in ("ESP_MIB", "DATA_MIB"):
        if not pins[key].isdigit() or int(pins[key]) < 32:
            raise LayoutError(f"{path}: {key} is not a MiB size")
    if pins["DTB_NAME"] != DTB_FILE:
        raise LayoutError(f"{path}: DTB_NAME is {pins['DTB_NAME']}")
    for key in ("ESP_LABEL", "ROOT_A_LABEL", "ROOT_B_LABEL", "DATA_LABEL", "ESP_NAME", "ROOT_A_NAME", "ROOT_B_NAME", "DATA_NAME"):
        if not re.fullmatch(r"[A-Za-z0-9._-]{1,16}", pins[key]):
            raise LayoutError(f"{path}: {key} is not a short label")
    if pins["ESP_LABEL"].casefold() != pins["ESP_NAME"].casefold():
        raise LayoutError("ESP label and partition name differ")
    own = {pins[key].casefold() for key in ("ESP_NAME", "ROOT_A_NAME", "ROOT_B_NAME", "DATA_NAME")}
    if len(own) != 4:
        raise LayoutError("partition names are not unique")
    banned = own & FORBIDDEN_PARTNAMES
    if banned:
        raise LayoutError(f"layout uses a forbidden partition name: {sorted(banned)}")
    if not pins["BINHOST_URI"].startswith("https://"):
        raise LayoutError("BINHOST_URI is not https")
    return pins


def mib_to_sectors(mib: int) -> int:
    return mib * 1024 * 1024 // 512


def advance_boot(slot: str, counter: str) -> tuple[str, str]:
    """One GRUB pass over the environment block.

    A counter of 3 selects the other slot and clears the counter. Otherwise
    the same slot is booted and the counter steps 0, 1, 2, 3. Anything else
    is treated as a first counted boot of the current slot, or of slot A
    when the slot itself is not a or b. Three boots land on counter 3, and
    the next pass switches slots.
    """
    if slot not in {"a", "b"}:
        slot = "a"
    if counter == "3":
        return ("b" if slot == "a" else "a"), "0"
    steps = {"0": "1", "1": "2", "2": "3"}
    return slot, steps.get(counter, "1")


def grub_commands(text: str) -> str:
    lines = []
    for raw in text.splitlines():
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        lines.append(stripped)
    return "\n".join(lines)


def render_grub(layout: dict[str, str], template: Path = GRUB_TEMPLATE) -> str:
    text = template.read_text(encoding="utf-8")
    for key in ("ROOT_A_PARTUUID", "ROOT_B_PARTUUID", "DTB_NAME"):
        text = text.replace(f"@{key}@", layout[key])
    if "@" in text:
        raise LayoutError("grub.cfg template left an @ token")
    commands = grub_commands(text)
    if re.search(r"(^|\s)dtb=", commands):
        raise LayoutError("grub.cfg command passes dtb=")
    if "fastboot" in commands.casefold() or "abl_" in commands.casefold():
        raise LayoutError("grub.cfg names fastboot or an ABL slot")
    for needle in ("devicetree ", "load_env ", "save_env ", "linux ", layout["ROOT_A_PARTUUID"], layout["ROOT_B_PARTUUID"]):
        if needle not in commands and needle not in text:
            raise LayoutError(f"grub.cfg is missing {needle.strip()}")
    if "devicetree " not in commands or "linux " not in commands:
        raise LayoutError("grub.cfg commands are missing linux or devicetree")
    return text


def elf_machine(blob: bytes) -> int | None:
    if len(blob) < 20 or blob[:4] != b"\x7fELF":
        return None
    if blob[4] != 2 or blob[5] != 1:
        return None
    return int.from_bytes(blob[18:20], "little")


def pe_machine(blob: bytes) -> int | None:
    if len(blob) < 0x40 or blob[:2] != b"MZ":
        return None
    pe_off = int.from_bytes(blob[0x3C:0x40], "little")
    if pe_off < 0 or pe_off + 6 > len(blob):
        return None
    if blob[pe_off : pe_off + 4] != b"PE\0\0":
        return None
    return int.from_bytes(blob[pe_off + 4 : pe_off + 6], "little")


def image_ok(blob: bytes) -> bool:
    return len(blob) >= 8 * 1024 * 1024 and blob[0x38:0x3C] == ARM64_IMAGE_MAGIC


def dtb_ok(blob: bytes) -> bool:
    return len(blob) > 64 and blob[:4] == FDT_MAGIC and PANEL_COMPATIBLE in blob


def render_grubenv(values: dict[str, str]) -> bytes:
    """A 1024-byte GRUB environment block load_env will accept.

    grub-editenv writes the same signature and warning. Key order is
    fixed so a rewritten block stays comparable. The rest of the block
    is '#' padding, which is what GRUB leaves unused.
    """
    allowed = {"boot_slot", "boot_counter"}
    if set(values) != allowed:
        raise LayoutError(f"grubenv keys {sorted(values)}")
    if values["boot_slot"] not in {"a", "b"}:
        raise LayoutError(f"boot_slot is {values['boot_slot']}")
    if values["boot_counter"] not in {"0", "1", "2", "3"}:
        raise LayoutError(f"boot_counter is {values['boot_counter']}")
    warning = b"# WARNING: Do not edit this file by tools other than grub-editenv!!!\n"
    body = (
        GRUBENV_SIGNATURE
        + warning
        + f"boot_slot={values['boot_slot']}\n".encode("ascii")
        + f"boot_counter={values['boot_counter']}\n".encode("ascii")
    )
    if len(body) > GRUBENV_SIZE:
        raise LayoutError("grubenv body exceeds 1024")
    return body + b"#" * (GRUBENV_SIZE - len(body))


def parse_grubenv(blob: bytes) -> dict[str, str]:
    if len(blob) != GRUBENV_SIZE:
        raise LayoutError(f"grubenv is {len(blob)} bytes, want {GRUBENV_SIZE}")
    if not blob.startswith(GRUBENV_SIGNATURE):
        raise LayoutError("grubenv signature mismatch")
    # grub-editenv writes a warning comment after the signature, then
    # key=value lines, then fills the rest of the 1024 bytes with '#'.
    body = blob[len(GRUBENV_SIGNATURE) :]
    values: dict[str, str] = {}
    for raw in body.split(b"\n"):
        if not raw:
            continue
        if raw.startswith(b"#"):
            if set(raw) <= {ord(b"#")}:
                break
            continue
        if b"=" not in raw:
            raise LayoutError("grubenv line has no equals")
        key, value = raw.split(b"=", 1)
        values[key.decode("ascii")] = value.decode("ascii")
    return values


def bad_filename(name: str) -> str | None:
    base = name.rsplit("/", 1)[-1].casefold()
    for suffix in BLOB_SUFFIXES:
        if base.endswith(suffix):
            return suffix
    if "fastboot" in base or base.startswith("abl") or "abl_" in base:
        return base
    return None


def _bounded(lowered: bytes, needle: bytes, index: int) -> bool:
    before = lowered[index - 1 : index] if index else b""
    after = lowered[index + len(needle) : index + len(needle) + 1]
    # BNXT_FASTBOOT is a Broadcom TEE opcode in the kernel Image, not fastboot.
    if before and (before.isalnum() or before == b"_"):
        return False
    if after and (after.isalnum() or after == b"_"):
        return False
    return True


def content_hit(blob: bytes, needles: tuple[bytes, ...] = CONTENT_NEEDLES) -> bytes | None:
    lowered = blob.lower()
    for needle in needles:
        start = 0
        while True:
            index = lowered.find(needle, start)
            if index < 0:
                break
            if _bounded(lowered, needle, index):
                return needle
            start = index + 1
    return None


def read_partition_table(image: Path) -> dict:
    proc = subprocess.run(
        ["sfdisk", "--json", str(image)],
        check=False,
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        detail = proc.stderr.strip() or proc.stdout.strip() or "sfdisk --json failed"
        raise LayoutError(detail)
    try:
        return json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise LayoutError(f"sfdisk json: {exc}") from exc


def assert_partition_table(table: dict, layout: dict[str, str]) -> list[dict]:
    pt = table.get("partitiontable") or {}
    if pt.get("label") != "gpt":
        raise LayoutError(f"partition table label is {pt.get('label')!r}")
    if str(pt.get("unit", "sectors")) != "sectors":
        raise LayoutError(f"partition table unit is {pt.get('unit')!r}")
    if str(pt.get("id", "")).lower() != layout["DISK_UUID"]:
        raise LayoutError(f"disk GUID is {pt.get('id')!r}")
    parts = list(pt.get("partitions") or [])
    if len(parts) != 4:
        raise LayoutError(f"GPT has {len(parts)} partitions")
    spec = (
        ("ESP", "ESP_NAME", "ESP_PARTUUID", "ESP_TYPE", "ESP_MIB"),
        ("root A", "ROOT_A_NAME", "ROOT_A_PARTUUID", "ROOT_TYPE", ""),
        ("root B", "ROOT_B_NAME", "ROOT_B_PARTUUID", "ROOT_TYPE", ""),
        ("data", "DATA_NAME", "DATA_PARTUUID", "DATA_TYPE", "DATA_MIB"),
    )
    for part, (kind, name_key, uuid_key, type_key, size_key) in zip(parts, spec, strict=True):
        name = str(part.get("name", ""))
        if name.casefold() in FORBIDDEN_PARTNAMES:
            raise LayoutError(f"{kind} partition name {name!r} is forbidden")
        if name.casefold() != layout[name_key].casefold():
            raise LayoutError(f"{kind} name is {name!r}")
        if str(part.get("uuid", "")).lower() != layout[uuid_key]:
            raise LayoutError(f"{kind} PARTUUID is {part.get('uuid')!r}")
        got_type = str(part.get("type", "")).upper().strip("{}")
        if got_type != layout[type_key]:
            raise LayoutError(f"{kind} type is {got_type!r}")
        start = int(part["start"])
        size = int(part["size"])
        if start % 2048 or size % 2048:
            raise LayoutError(f"{kind} is not 1 MiB aligned")
        if size_key and size != mib_to_sectors(int(layout[size_key])):
            raise LayoutError(f"{kind} sector count is {size}")
    if int(parts[1]["size"]) != int(parts[2]["size"]):
        raise LayoutError("root slots are different sizes")
    if int(parts[1]["size"]) < mib_to_sectors(256):
        raise LayoutError("a root slot is under 256 MiB")
    if int(parts[0]["start"]) != 2048:
        raise LayoutError("ESP does not start at sector 2048")
    for prev, nxt in zip(parts, parts[1:]):
        if int(prev["start"]) + int(prev["size"]) != int(nxt["start"]):
            raise LayoutError("partitions are not packed")
    return parts
