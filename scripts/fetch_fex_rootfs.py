#!/usr/bin/env python3
"""Fetch an x86-64 rootfs for FEX. The image is not committed.

FEX 2610's FEXRootFSFetcher reads

    https://rootfs.fex-emu.gg/RootFS_links.json

and checks the file with XXH3-64, seed 0 (Source/Tools/FEXRootFSFetcher/XXFileHash.cpp).
On 2026-12-08 that index lists Fedora images, not the Ubuntu images the
older FEX wiki page describes. This script selects the newest Fedora
SquashFS entry. Fedora's packages keep their own free-software licenses.
FEX redistributes the image. This repository does not.

Box64 is not downloaded and not built. It stays a fallback, documented
in PLATFORM.md, for a title that fails under FEX.
"""

from __future__ import annotations

import ctypes
import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

INDEX_URL = "https://rootfs.fex-emu.gg/RootFS_links.json"
LICENSE = (
    "Fedora rootfs image redistributed by the FEX project from "
    "rootfs.fex-emu.gg. Package licenses are Fedora's. Not committed here."
)

FIXTURE = {
    "v1": {
        "Fedora 43 (SquashFS)": {
            "DistroMatch": "fedora",
            "DistroVersion": "43",
            "URL": "https://rootfs.fex-emu.gg/Fedora_43/example/Fedora_43.sqsh",
            "Hash": "bc29ed2df78cca25",
            "Type": "squashfs",
        },
        "Fedora 44 (EroFS)": {
            "DistroMatch": "fedora",
            "DistroVersion": "44",
            "URL": "https://rootfs.fex-emu.gg/Fedora_44/example/Fedora_44.ero",
            "Hash": "cee02b6ea44829d",
            "Type": "erofs",
        },
        "Fedora 44 (SquashFS)": {
            "DistroMatch": "fedora",
            "DistroVersion": "44",
            "URL": "https://rootfs.fex-emu.gg/Fedora_44/example/Fedora_44.sqsh",
            "Hash": "fda4aaeab0fa69ba",
            "Type": "squashfs",
        },
        "Ubuntu 24.04 (SquashFS)": {
            "DistroMatch": "ubuntu",
            "DistroVersion": "24.04",
            "URL": "https://example.invalid/ubuntu.sqsh",
            "Hash": "1",
            "Type": "squashfs",
        },
    }
}


class Fail(Exception):
    pass


def die(message: str) -> None:
    raise Fail(message)


def select_rootfs(payload: dict) -> tuple[str, dict]:
    found: list[tuple[int, str, dict]] = []
    entries = payload.get("v1")
    if not isinstance(entries, dict):
        die("RootFS index has no v1 object")
    for name, item in entries.items():
        if not isinstance(item, dict):
            continue
        if item.get("DistroMatch") != "fedora" or item.get("Type") != "squashfs":
            continue
        try:
            version = int(str(item.get("DistroVersion", "0")))
        except ValueError:
            continue
        if not str(item.get("URL", "")).startswith("https://"):
            continue
        found.append((version, name, item))
    if not found:
        die("RootFS index has no Fedora SquashFS image")
    found.sort(key=lambda row: row[0])
    version, name, item = found[-1]
    del version
    return name, item


def xxh3_64(path: Path) -> int | None:
    lib = None
    for soname in ("libxxhash.so.0", "libxxhash.so"):
        try:
            lib = ctypes.CDLL(soname)
            break
        except OSError:
            continue
    if lib is None:
        return None
    state_p = ctypes.c_void_p
    lib.XXH3_createState.restype = state_p
    lib.XXH3_64bits_reset_withSeed.argtypes = [state_p, ctypes.c_uint64]
    lib.XXH3_64bits_reset_withSeed.restype = ctypes.c_int
    lib.XXH3_64bits_update.argtypes = [state_p, ctypes.c_void_p, ctypes.c_size_t]
    lib.XXH3_64bits_update.restype = ctypes.c_int
    lib.XXH3_64bits_digest.argtypes = [state_p]
    lib.XXH3_64bits_digest.restype = ctypes.c_uint64
    lib.XXH3_freeState.argtypes = [state_p]
    state = lib.XXH3_createState()
    if not state or lib.XXH3_64bits_reset_withSeed(state, 0) != 0:
        die("xxhash state failed")
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(8 * 1024 * 1024)
            if not chunk:
                break
            buf = ctypes.create_string_buffer(chunk, len(chunk))
            if lib.XXH3_64bits_update(state, buf, len(chunk)) != 0:
                lib.XXH3_freeState(state)
                die("xxhash update failed")
    digest = int(lib.XXH3_64bits_digest(state))
    lib.XXH3_freeState(state)
    return digest


def default_dir() -> Path:
    home = Path(os.environ.get("HOME", "/home/gamer"))
    return home / ".fex-emu" / "RootFS"


# Host thunks map guest Vulkan and GL onto the aarch64 Mesa ICD.
# Adreno 740's Vulkan driver is Turnip. The FEX package is built with
# thunk libraries off; these keys are the configuration those libraries
# use when they are installed later.
THUNK_LIBS = {
    "libvulkan.so.1": "libvulkan.so.1",
    "libGL.so.1": "libGL.so.1",
    "libEGL.so.1": "libEGL.so.1",
    "libGLX.so.0": "libGLX.so.0",
    "libasound.so.2": "libasound.so.2",
    "libX11.so.6": "libX11.so.6",
    "libwayland-client.so.0": "libwayland-client.so.0",
}


def config_document(rootfs: str) -> dict:
    return {
        "Config": {
            "RootFS": rootfs,
            "TSOEnabled": "1",
            "ThunkHostLibs": "1",
            "ThunkGuestLibs": "1",
            "ThunkConfig": THUNK_LIBS,
        }
    }


def config_text(rootfs: str) -> str:
    return json.dumps(config_document(rootfs), indent=2) + "\n"


def install_live(dest_dir: Path) -> None:
    print(f"RP6_FEX_ROOTFS_LICENSE={LICENSE}", flush=True)
    print(f"RP6_FEX_ROOTFS_INDEX={INDEX_URL}", flush=True)
    request = urllib.request.Request(INDEX_URL, headers={"User-Agent": "rp6-os-fex-rootfs"})
    with urllib.request.urlopen(request, timeout=120) as handle:
        payload = json.load(handle)
    name, item = select_rootfs(payload)
    url = str(item["URL"])
    expected = str(item["Hash"])
    dest_dir.mkdir(parents=True, exist_ok=True)
    filename = url.rsplit("/", 1)[-1]
    dest = dest_dir / filename
    print(f"RP6_FEX_ROOTFS_NAME={name}", flush=True)
    print(f"RP6_FEX_ROOTFS_URL={url}", flush=True)
    if not dest.is_file():
        request = urllib.request.Request(url, headers={"User-Agent": "rp6-os-fex-rootfs"})
        total = 0
        next_mark = 8 * 1024 * 1024
        with urllib.request.urlopen(request, timeout=600) as handle, dest.open("wb") as out:
            while True:
                chunk = handle.read(1024 * 1024)
                if not chunk:
                    break
                out.write(chunk)
                total += len(chunk)
                if total >= next_mark:
                    print(f"RP6_PROGRESS step=fex bytes={total}", flush=True)
                    next_mark += 8 * 1024 * 1024
        print(f"RP6_PROGRESS step=fex bytes={total} done=1", flush=True)
    digest = xxh3_64(dest)
    if digest is None:
        print("RP6_FEX_ROOTFS_HASH=skipped-no-libxxhash", flush=True)
    else:
        got = f"{digest:x}"
        if got != expected.lower():
            dest.unlink(missing_ok=True)
            die(f"XXH3 mismatch for {filename}: {got} != {expected}")
        print(f"RP6_FEX_ROOTFS_HASH={got}", flush=True)
    config = dest_dir.parent / "Config.json"
    config.write_text(config_text(str(dest)), encoding="utf-8")
    print(f"RP6_FEX_ROOTFS_CONFIG={config}", flush=True)


def self_test() -> None:
    name, item = select_rootfs(FIXTURE)
    if name != "Fedora 44 (SquashFS)":
        die(f"selector picked {name}")
    if not item["URL"].endswith("Fedora_44.sqsh"):
        die("selector URL drifted")
    if "Ubuntu" in name:
        die("selector preferred Ubuntu")
    document = config_document("/home/gamer/.fex-emu/RootFS/Fedora.sqsh")
    config = document["Config"]
    if config["ThunkHostLibs"] != "1" or config["TSOEnabled"] != "1":
        die("fex config did not enable thunks")
    if config["ThunkConfig"].get("libvulkan.so.1") != "libvulkan.so.1":
        die("fex config did not name the host Vulkan library")
    if "RootFS" not in config:
        die("fex config dropped RootFS")
    print("fex-rootfs self-test ok", flush=True)


def main() -> int:
    try:
        self_test()
        argv = [arg for arg in sys.argv[1:] if arg != "--self-test"]
        if "--self-test" in sys.argv[1:] and not argv:
            return 0
        if "--fixture" in argv or os.environ.get("RP6_FEX_ROOTFS_FIXTURE") == "1":
            print(f"RP6_FEX_ROOTFS_LICENSE={LICENSE}", flush=True)
            print("RP6_FEX_ROOTFS_FIXTURE=1", flush=True)
            return 0
        dest = default_dir()
        if "--dest" in argv:
            dest = Path(argv[argv.index("--dest") + 1]).resolve()
        install_live(dest)
    except (Fail, OSError, urllib.error.URLError, json.JSONDecodeError) as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
