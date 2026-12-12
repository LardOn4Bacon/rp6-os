#!/usr/bin/env python3
"""Write a Steam shortcuts.vdf that launches RetroArch.

The file is the binary KeyValues layout Steam stores under
userdata/<id>/config/shortcuts.vdf. No game, BIOS, or core is named.
ES-DE is not a shortcut. The image carries a seed copy; --watch copies
it into a real userdata directory once Steam creates one.
"""

from __future__ import annotations

import os
import struct
import sys
import time
import zlib
from pathlib import Path

APP_NAME = "RetroArch"
EXE = '"/usr/bin/retroarch"'
START_DIR = '"/home/gamer"'
LAUNCH_OPTIONS = "--config /etc/rp6-os/retroarch.cfg"
SEED_REL = Path("usr/share/rp6-os/shortcuts.vdf")


def app_id(exe: str = EXE, name: str = APP_NAME) -> int:
    crc = zlib.crc32((exe + name).encode("utf-8")) & 0xFFFFFFFF
    return crc | 0x80000000


def _str(text: str) -> bytes:
    return text.encode("utf-8") + b"\x00"


def _field_str(name: str, value: str) -> bytes:
    return b"\x01" + _str(name) + _str(value)


def _field_int(name: str, value: int) -> bytes:
    return b"\x02" + _str(name) + struct.pack("<I", value & 0xFFFFFFFF)


def shortcuts_vdf(
    *,
    name: str = APP_NAME,
    exe: str = EXE,
    start_dir: str = START_DIR,
    options: str = LAUNCH_OPTIONS,
) -> bytes:
    body = b"".join(
        [
            _field_int("appid", app_id(exe, name)),
            _field_str("AppName", name),
            _field_str("Exe", exe),
            _field_str("StartDir", start_dir),
            _field_str("icon", ""),
            _field_str("ShortcutPath", ""),
            _field_str("LaunchOptions", options),
            _field_int("IsHidden", 0),
            _field_int("AllowDesktopConfig", 1),
            _field_int("AllowOverlay", 1),
            _field_int("OpenVR", 0),
            _field_int("Devkit", 0),
            _field_str("DevkitGameID", ""),
            _field_int("DevkitOverrideAppID", 0),
            _field_int("LastPlayTime", 0),
            _field_str("FlatpakAppID", ""),
            b"\x00" + _str("tags") + b"\x08",
        ]
    )
    entry = b"\x00" + _str("0") + body + b"\x08"
    return b"\x00" + _str("shortcuts") + entry + b"\x08"


def parse_vdf(blob: bytes) -> dict[str, str | int]:
    """Read the first shortcut's string and int fields. Enough for the self-test."""
    if not blob.startswith(b"\x00shortcuts\x00"):
        raise ValueError("missing shortcuts root")
    pos = len(b"\x00shortcuts\x00")
    if blob[pos : pos + 1] != b"\x00":
        raise ValueError("missing entry")
    pos += 1
    end = blob.index(b"\x00", pos)
    if blob[pos:end] != b"0":
        raise ValueError("entry index is not 0")
    pos = end + 1
    fields: dict[str, str | int] = {}
    while pos < len(blob):
        kind = blob[pos]
        pos += 1
        if kind == 0x08:
            break
        end = blob.index(b"\x00", pos)
        name = blob[pos:end].decode("utf-8")
        pos = end + 1
        if kind == 0x01:
            end = blob.index(b"\x00", pos)
            fields[name] = blob[pos:end].decode("utf-8")
            pos = end + 1
        elif kind == 0x02:
            fields[name] = struct.unpack_from("<I", blob, pos)[0]
            pos += 4
        elif kind == 0x00:
            # empty tags object, ended by 0x08
            if blob[pos] != 0x08:
                raise ValueError(f"nested object {name} is not empty")
            pos += 1
        else:
            raise ValueError(f"unknown field type {kind}")
    return fields


def write_seed(root: Path) -> Path:
    dest = root / SEED_REL
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(shortcuts_vdf())
    dest.chmod(0o644)
    return dest


def userdata_dirs(home: Path) -> list[Path]:
    base = home / ".local/share/Steam/userdata"
    found: list[Path] = []
    if not base.is_dir():
        return found
    for child in base.iterdir():
        if child.is_dir() and child.name.isdigit() and child.name != "0":
            found.append(child)
    return found


def install_into(home: Path, blob: bytes | None = None) -> list[Path]:
    payload = blob if blob is not None else shortcuts_vdf()
    written: list[Path] = []
    seed_home = home / ".local/share/Steam/userdata/0/config/shortcuts.vdf"
    seed_home.parent.mkdir(parents=True, exist_ok=True)
    if not seed_home.is_file():
        seed_home.write_bytes(payload)
        written.append(seed_home)
    for folder in userdata_dirs(home):
        dest = folder / "config" / "shortcuts.vdf"
        if dest.is_file() and b"RetroArch" in dest.read_bytes():
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(payload)
        written.append(dest)
    return written


def watch(home: Path, seconds: int = 600) -> None:
    blob = shortcuts_vdf()
    deadline = time.monotonic() + seconds
    while True:
        install_into(home, blob)
        if userdata_dirs(home):
            return
        if time.monotonic() >= deadline:
            return
        time.sleep(2)


def self_test() -> None:
    blob = shortcuts_vdf()
    fields = parse_vdf(blob)
    if fields["AppName"] != "RetroArch":
        raise SystemExit("AppName drifted")
    if fields["Exe"] != EXE or fields["LaunchOptions"] != LAUNCH_OPTIONS:
        raise SystemExit("shortcut target drifted")
    if fields["appid"] != app_id():
        raise SystemExit("appid did not round-trip")
    if not isinstance(fields["appid"], int) or fields["appid"] < 0x80000000:
        raise SystemExit("appid high bit is clear")
    folded = blob.lower()
    if b"es-de" in folded or b"emulationstation" in folded:
        raise SystemExit("shortcut names ES-DE")
    scratch = Path("/tmp/rp6-shortcuts-self")
    if scratch.exists():
        import shutil

        shutil.rmtree(scratch)
    home = scratch / "home"
    (home / ".local/share/Steam/userdata/123/config").mkdir(parents=True)
    written = install_into(home)
    names = {path.name for path in written}
    if names != {"shortcuts.vdf"}:
        raise SystemExit(f"install wrote {written}")
    real = home / ".local/share/Steam/userdata/123/config/shortcuts.vdf"
    if parse_vdf(real.read_bytes())["AppName"] != "RetroArch":
        raise SystemExit("userdata copy did not parse")
    again = install_into(home)
    if any(path == real for path in again):
        raise SystemExit("install rewrote an existing RetroArch shortcut")
    print("steam-shortcuts self-test ok", flush=True)


def main() -> int:
    if "--self-test" in sys.argv[1:]:
        self_test()
        return 0
    home = Path(os.environ.get("HOME", "/home/gamer"))
    if "--home" in sys.argv[1:]:
        home = Path(sys.argv[sys.argv.index("--home") + 1])
    if "--watch" in sys.argv[1:]:
        watch(home)
        return 0
    if "--seed" in sys.argv[1:]:
        root = Path(sys.argv[sys.argv.index("--seed") + 1])
        write_seed(root)
        return 0
    install_into(home)
    return 0


if __name__ == "__main__":
    sys.exit(main())
