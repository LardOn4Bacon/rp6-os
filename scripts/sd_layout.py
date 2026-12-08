"""Shared layout, BLS entries, and header checks for the phase 1 SD image."""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
LAYOUT_PATH = REPO / "build" / "sd-image.env"
AARCH64_MACHINE = 183
PE_MACHINE_ARM64 = 0xAA64
ARM64_IMAGE_MAGIC = b"ARM\x64"
FDT_MAGIC = b"\xd0\x0d\xfe\xed"
PANEL_COMPATIBLE = b"retroidpocket,rp6-panel"
# Root model property of qcs8550-retroidpocket-rp6.dts. OpenABL's Device
# model menu shows this string.
MODEL_NAME = "Retroid Pocket 6"
# Added only on the QEMU command line so the serial log has a reader.
# It is not part of the BLS options the device boots.
QEMU_CONSOLE = "console=ttyAMA0"
DEFAULT_PATTERN = "rp6os-a*"
LOADER_CONF = "default rp6os-a*\n"
DTB_REL = ("dtbs", "qcom", "qcs8550-retroidpocket-rp6.dtb")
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


def slot_cmdline(layout: dict[str, str], slot: str) -> str:
    """Kernel command line OpenABL passes as the BLS options line.

    There is no initrd. The kernel mounts the slot's ext4 directly.
    Device model does not add words to this line.
    """
    if slot not in {"a", "b"}:
        raise LayoutError(f"slot is {slot}")
    key = "ROOT_A_PARTUUID" if slot == "a" else "ROOT_B_PARTUUID"
    return f"root=PARTUUID={layout[key]} rootfstype=ext4 rootwait rp6os.slot={slot}"


def stock_entries(layout: dict[str, str]) -> tuple[dict[str, str], dict[str, str]]:
    """The two Type #1 entries the image ships.

    Slot A starts with three tries left (`rp6os-a+3.conf`). Slot B has no
    counter, so it is the last-good entry OpenABL selects once A is bad.
    """
    entries = []
    for slot, filename in (("a", "rp6os-a+3.conf"), ("b", "rp6os-b.conf")):
        entries.append(
            {
                "filename": filename,
                "title": f"rp6-os slot {slot.upper()}",
                "sort-key": slot,
                "version": "1",
                "linux": f"/slot-{slot}/Image",
                "options": slot_cmdline(layout, slot),
                "architecture": "aa64",
            }
        )
    return entries[0], entries[1]


def render_entry(entry: dict[str, str]) -> str:
    keys = ("title", "sort-key", "version", "linux", "options", "architecture")
    if set(entry) != {*keys, "filename"}:
        raise LayoutError(f"BLS keys {sorted(entry)}")
    if entry["architecture"] != "aa64":
        raise LayoutError(f"architecture is {entry['architecture']}")
    if not entry["linux"].startswith("/") or " " in entry["linux"]:
        raise LayoutError(f"linux path {entry['linux']}")
    if not entry["options"] or "\n" in entry["options"]:
        raise LayoutError("options are empty or multiline")
    if QEMU_CONSOLE in entry["options"]:
        raise LayoutError("device options include the QEMU console")
    folded = entry["options"].casefold()
    if "fastboot" in folded or "abl_" in folded or "dtb=" in folded:
        raise LayoutError("options name fastboot, an ABL slot, or dtb=")
    lines = [f"{key} {entry[key]}" for key in keys]
    text = "\n".join(lines) + "\n"
    if "devicetree" in text or "\ninitrd " in text or text.startswith("initrd "):
        raise LayoutError("entry carries devicetree or initrd")
    return text


def render_loader_conf() -> str:
    if LOADER_CONF != f"default {DEFAULT_PATTERN}\n":
        raise LayoutError("loader.conf and the default pattern disagree")
    return LOADER_CONF


def parse_entry(filename: str, text: str) -> dict[str, str]:
    """Parse one Type #1 file. The last value wins for each known key."""
    values: dict[str, str] = {}
    known = {"title", "sort-key", "version", "linux", "options", "architecture"}
    for lineno, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if " " not in line and "\t" not in line:
            raise LayoutError(f"{filename}:{lineno}: no value")
        key, value = re.split(r"[ \t]+", line, maxsplit=1)
        if key not in known:
            raise LayoutError(f"{filename}:{lineno}: unsupported key {key}")
        values[key] = value
    missing = [key for key in known if key not in values]
    if missing:
        raise LayoutError(f"{filename}: missing {', '.join(missing)}")
    if values["architecture"].casefold() != "aa64":
        raise LayoutError(f"{filename}: architecture {values['architecture']}")
    values["filename"] = filename
    rendered = render_entry(values)
    if rendered != text:
        raise LayoutError(f"{filename} does not round-trip")
    return values


def loader_default(text: str) -> str | None:
    """The last `default` value, which is the only loader.conf key 1.2 reads."""
    found: str | None = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line == "default" or not line.startswith("default"):
            continue
        rest = line[len("default") :]
        if not rest[:1].isspace():
            continue
        value = rest.strip()
        if value:
            found = value
    return found


def split_counter(filename: str) -> tuple[str, bool, int, int]:
    """Split `name+LEFT.conf` or `name+LEFT-DONE.conf`.

    The id keeps the suffix. A name without a well-formed counter is not
    counted, and left and done are then zero.
    """
    lower = filename.casefold()
    if not lower.endswith(".conf"):
        return filename, False, 0, 0
    stem = filename[: -len(".conf")]
    suffix = filename[-len(".conf") :]
    plus = stem.rfind("+")
    if plus <= 0:
        return filename, False, 0, 0
    base = stem[:plus]
    counter = stem[plus + 1 :]
    if "-" in counter:
        left_text, done_text = counter.split("-", 1)
        if not left_text.isdigit() or not done_text.isdigit():
            return filename, False, 0, 0
        if len(left_text) > 10 or len(done_text) > 10:
            return filename, False, 0, 0
        return base + suffix, True, int(left_text), int(done_text)
    if not counter.isdigit() or len(counter) > 10:
        return filename, False, 0, 0
    return base + suffix, True, int(counter), 0


def counter_is_bad(counted: bool, left: int) -> bool:
    return counted and left == 0


def bump_counter(left: int, done: int) -> tuple[int, int]:
    """One try, matching BlsCounterBumped: left drops to zero and stays there."""
    if left < 0 or done < 0:
        raise LayoutError(f"counter {left}-{done}")
    nxt_left = left - 1 if left else 0
    nxt_done = done + 1 if done < 0x7FFFFFFF else 0x7FFFFFFF
    return nxt_left, nxt_done


def counted_name(entry_id: str, left: int, done: int) -> str:
    dot = entry_id.rfind(".")
    if dot < 0:
        dot = len(entry_id)
    return f"{entry_id[:dot]}+{left}-{done}{entry_id[dot:]}"


def glob_match(pattern: str, name: str) -> bool:
    """`*` and `?` only, over the whole name. Enough for `rp6os-a*`."""
    if any(ch in pattern for ch in "[]"):
        raise LayoutError(f"glob {pattern} uses a character class")

    def walk(pat: str, text: str) -> bool:
        if not pat:
            return not text
        if pat[0] == "*":
            return walk(pat[1:], text) or (bool(text) and walk(pat, text[1:]))
        if not text:
            return False
        if pat[0] == "?" or pat[0] == text[0]:
            return walk(pat[1:], text[1:])
        return False

    return walk(pattern, name)


def pick_filename(entries: list[tuple[str, dict[str, str]]], pattern: str | None) -> str:
    """Filename OpenABL boots first.

    Bad entries (a counter with nothing left) sort last. An entry with a
    sort-key sorts before one without, then by that key. The default glob
    matches the id, which is the filename with the counter removed, and it
    skips bad entries.
    """
    if not entries:
        raise LayoutError("no BLS entries")

    def sort_key(item: tuple[str, dict[str, str]]) -> tuple:
        filename, fields = item
        entry_id, counted, left, _done = split_counter(filename)
        bad = counter_is_bad(counted, left)
        sort = fields.get("sort-key", "")
        return (bad, not bool(sort), sort, entry_id)

    ordered = sorted(entries, key=sort_key)

    def good(filename: str) -> bool:
        _entry_id, counted, left, _done = split_counter(filename)
        return not counter_is_bad(counted, left)

    if pattern:
        for filename, _fields in ordered:
            entry_id, _counted, _left, _done = split_counter(filename)
            if good(filename) and glob_match(pattern, entry_id):
                return filename
    for filename, _fields in ordered:
        if good(filename):
            return filename
    return ordered[0][0]


def qemu_append(options: str) -> str:
    if QEMU_CONSOLE in options.split():
        raise LayoutError("options already name the QEMU console")
    return f"{options} {QEMU_CONSOLE}"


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
    return (
        len(blob) > 64
        and blob[:4] == FDT_MAGIC
        and PANEL_COMPATIBLE in blob
        and MODEL_NAME.encode("ascii") in blob
    )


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
