#!/usr/bin/env python3
"""Fetch Valve's native arm64 Steam client. Nothing is committed.

The manifest is Valve KeyValues at

    https://client-update.fastly.steamstatic.com/steam_client_linuxarm64

Each component's "file" is downloaded from that same host and checked
against the manifest's sha2 (SHA-256). The sibling block "kvsign2" is
Valve's signature over the manifest. This script does not pin Valve's
public key, so it does not check kvsign2. It does check every zip.

The bytes are the Steam client. Valve's Steam Subscriber Agreement
covers them. They are proprietary. This repository does not redistribute
them. A fixture mode writes a stand-in launcher and does not use the
network, which is what CI and QEMU use.

The third-party fetch script PLATFORM.md cites
(Hi5808/steamos-mainline fetch-steam-arm64.sh) names this manifest and
this host. Its awk keeps only names ending in _all or
_linuxarm64_linuxarm64. The manifest fetched on 2026-12-08 also has
single-suffix packages, including steam_linuxarm64, which is marked
IsBootstrapperPackage. Those are part of the client. This script
downloads every component that publishes file and sha2.
"""

from __future__ import annotations

import hashlib
import os
import stat
import sys
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

BASE = "https://client-update.fastly.steamstatic.com"
MANIFEST_NAME = "steam_client_linuxarm64"
LICENSE = (
    "Proprietary. Valve Steam client, fetched from "
    "client-update.fastly.steamstatic.com. Steam Subscriber Agreement. "
    "Not redistributed from this repository."
)

FIXTURE = """
"linuxarm64"
{
	"version"		"1"
	"steam_linuxarm64"
	{
		"file"		"steam_linuxarm64.zip.example"
		"size"		"1"
		"sha2"		"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
		"IsBootstrapperPackage"		"1"
	}
	"bins_misc_all"
	{
		"file"		"bins_misc_all.zip.example"
		"sha2"		"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
	}
}
"kvsign2"
{
	"linuxarm64"		"ignored"
}
"""


class Fail(Exception):
    pass


def die(message: str) -> None:
    raise Fail(message)


def tokenize(text: str):
    i = 0
    n = len(text)
    while i < n:
        char = text[i]
        if char.isspace():
            i += 1
            continue
        if char in "{}":
            yield ("brace", char)
            i += 1
            continue
        if char != '"':
            die(f"manifest junk at {i}: {text[i:i+20]!r}")
        j = i + 1
        buf: list[str] = []
        while j < n:
            if text[j] == "\\" and j + 1 < n:
                buf.append(text[j + 1])
                j += 2
                continue
            if text[j] == '"':
                break
            buf.append(text[j])
            j += 1
        else:
            die("unterminated string in manifest")
        yield ("str", "".join(buf))
        i = j + 1


def parse_manifest(text: str) -> tuple[str, dict[str, dict[str, str]]]:
    """Return (version, components) for the linuxarm64 section."""
    version = ""
    components: dict[str, dict[str, str]] = {}
    depth = 0
    pending: str | None = None
    section: str | None = None
    component: str | None = None
    fields: dict[str, str] = {}
    for kind, val in tokenize(text):
        if kind == "str":
            if pending is None:
                pending = val
                continue
            if depth == 1 and section == "linuxarm64" and pending == "version":
                version = val
            elif depth == 2 and component is not None:
                fields[pending] = val
            pending = None
            continue
        if val == "{":
            depth += 1
            if depth == 1:
                section = pending
            elif depth == 2 and section == "linuxarm64":
                component = pending
                fields = {}
            pending = None
            continue
        if depth == 2 and component and "file" in fields and "sha2" in fields:
            components[component] = {
                "file": fields["file"],
                "sha2": fields["sha2"].lower(),
                "size": fields.get("size", ""),
            }
        if depth == 2:
            component = None
        if depth == 1:
            section = None
        depth -= 1
        pending = None
    if not version:
        die("manifest has no linuxarm64 version")
    if "steam_linuxarm64" not in components:
        die("manifest has no steam_linuxarm64 bootstrap package")
    return version, components


def fetch_text(url: str) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": "rp6-os-steam-bootstrap"})
    with urllib.request.urlopen(request, timeout=120) as handle:
        return handle.read().decode("utf-8", errors="replace")


def sha256_file(path: Path) -> str:
    hasher = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def download(url: str, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    request = urllib.request.Request(url, headers={"User-Agent": "rp6-os-steam-bootstrap"})
    total = 0
    next_mark = 8 * 1024 * 1024
    with urllib.request.urlopen(request, timeout=300) as handle, dest.open("wb") as out:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            out.write(chunk)
            total += len(chunk)
            if total >= next_mark:
                print(f"RP6_PROGRESS step=steam bytes={total}", flush=True)
                next_mark += 8 * 1024 * 1024
    print(f"RP6_PROGRESS step=steam bytes={total} done=1", flush=True)


def extract(depot: Path, root: Path) -> int:
    elfs = 0
    for archive in sorted(depot.glob("*.zip.*")):
        with zipfile.ZipFile(archive) as zf:
            for info in zf.infolist():
                name = info.filename.replace("\\", "/")
                if name.endswith("/") or name.startswith("/") or ".." in name.split("/"):
                    continue
                target = root.joinpath(*name.split("/"))
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info) as src, target.open("wb") as out:
                    out.write(src.read())
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        try:
            magic = path.read_bytes()[:4]
        except OSError:
            continue
        if magic == b"\x7fELF":
            path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
            elfs += 1
    return elfs


def link_launcher(root: Path) -> Path:
    candidates = [path for path in root.rglob("steam") if path.is_file()]
    if not candidates:
        die(f"unpacked client at {root} has no steam launcher")
    # Prefer an aarch64 ELF named steam. Fall back to the shortest path.
    def rank(path: Path) -> tuple[int, int]:
        blob = path.read_bytes()[:20]
        elf = blob.startswith(b"\x7fELF") and len(blob) > 18 and blob[18] == 183
        return (0 if elf else 1, len(path.parts))

    chosen = sorted(candidates, key=rank)[0]
    bindir = root.parent.parent / "bin" if root.name == "Steam" else root / "bin"
    # ~/.local/share/Steam -> ~/.local/bin
    if root.parent.name == "share":
        bindir = root.parent.parent / "bin"
    bindir.mkdir(parents=True, exist_ok=True)
    link = bindir / "steam"
    if link.is_symlink() or link.exists():
        link.unlink()
    link.symlink_to(os.path.relpath(chosen, bindir))
    marker = root / ".rp6-steam-ready"
    marker.write_text(f"launcher={chosen}\n", encoding="utf-8")
    return link


def install_fixture(dest: Path) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    launcher = dest / "steam"
    launcher.write_text("#!/bin/sh\nprintf '%s\\n' steam-fixture\n", encoding="utf-8")
    launcher.chmod(0o755)
    (dest / ".rp6-steam-ready").write_text("fixture=1\n", encoding="utf-8")
    bindir = dest.parent.parent / "bin" if dest.parent.name == "share" else dest / "bin"
    bindir.mkdir(parents=True, exist_ok=True)
    link = bindir / "steam"
    if link.is_symlink() or link.exists():
        link.unlink()
    link.symlink_to(os.path.relpath(launcher, bindir))
    print(f"RP6_STEAM_FIXTURE={dest}", flush=True)
    print(f"RP6_STEAM_LICENSE={LICENSE}", flush=True)


def install_live(dest: Path) -> None:
    print(f"RP6_STEAM_LICENSE={LICENSE}", flush=True)
    print(f"RP6_STEAM_MANIFEST={BASE}/{MANIFEST_NAME}", flush=True)
    text = fetch_text(f"{BASE}/{MANIFEST_NAME}")
    version, components = parse_manifest(text)
    print(f"RP6_STEAM_VERSION={version}", flush=True)
    print(f"RP6_STEAM_COMPONENTS={len(components)}", flush=True)
    depot = dest.parent / "steam-depot"
    depot.mkdir(parents=True, exist_ok=True)
    for name in sorted(components):
        comp = components[name]
        archive = depot / comp["file"]
        url = f"{BASE}/{comp['file']}"
        if not archive.is_file() or sha256_file(archive) != comp["sha2"]:
            print(f"RP6_STEAM_GET {name}", flush=True)
            download(url, archive)
        digest = sha256_file(archive)
        if digest != comp["sha2"]:
            die(f"sha256 mismatch for {name}: {digest}")
    dest.mkdir(parents=True, exist_ok=True)
    elfs = extract(depot, dest)
    link = link_launcher(dest)
    print(f"RP6_STEAM_ELFS={elfs}", flush=True)
    print(f"RP6_STEAM_LAUNCHER={link}", flush=True)


def default_dest() -> Path:
    home = Path(os.environ.get("HOME", "/home/gamer"))
    return home / ".local/share/Steam"


def fixture_requested(argv: list[str]) -> bool:
    if "--fixture" in argv:
        return True
    if os.environ.get("RP6_STEAM_FIXTURE") == "1":
        return True
    return Path("/etc/rp6-os-steam-fixture").is_file()


def self_test() -> None:
    version, components = parse_manifest(FIXTURE)
    if version != "1" or "steam_linuxarm64" not in components:
        die("fixture parse failed")
    if "kvsign2" in components:
        die("signature block was treated as a package")
    if components["steam_linuxarm64"]["sha2"][0] != "a":
        die("sha2 was not kept")
    real = Path("/tmp/steam_client_linuxarm64.txt")
    if real.is_file():
        live_version, live = parse_manifest(real.read_text(encoding="utf-8", errors="replace"))
        if "steam_linuxarm64" not in live or not live_version:
            die("live manifest parse failed")
        if "bins_linuxarm64" not in live:
            die("live manifest dropped the single-suffix bins package")
    print("steam-fetch self-test ok", flush=True)


def main() -> int:
    try:
        self_test()
        argv = [arg for arg in sys.argv[1:] if arg != "--self-test"]
        if "--self-test" in sys.argv[1:] and not argv:
            return 0
        dest = default_dest()
        if "--dest" in argv:
            idx = argv.index("--dest")
            dest = Path(argv[idx + 1]).resolve()
        if fixture_requested(argv):
            install_fixture(dest)
            return 0
        install_live(dest)
    except (Fail, OSError, urllib.error.URLError) as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
