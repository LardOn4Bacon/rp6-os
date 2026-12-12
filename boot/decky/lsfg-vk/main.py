"""Toggle the lsfg-vk layer manifest.

The layer archive is fetched by rp6-fetch-layers into
~/.local/share/lsfg-vk. Enabling copies the upstream Vulkan layer JSON
into the user ICD directory and gates it with ENABLE_RP6_LSFG=1.
Disabling removes that copy. The layer stays off until this method
runs. The Lossless Scaling DLL is not part of the fetch.
"""

from __future__ import annotations

import json
from pathlib import Path

LAYER_DIR = Path.home() / ".local/share/lsfg-vk"
IMPLICIT = Path.home() / ".local/share/vulkan/implicit_layer.d"
MARKER = IMPLICIT / "rp6-lsfg-vk.json"
FLAG = Path.home() / ".config/lsfg-vk/enabled"


def _manifests() -> list[Path]:
    if not LAYER_DIR.is_dir():
        return []
    found: list[Path] = []
    for path in LAYER_DIR.rglob("*.json"):
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if '"layer"' in text:
            found.append(path)
    return found


def stage_manifest(source: Path) -> str:
    payload = json.loads(source.read_text(encoding="utf-8"))
    layer = payload.get("layer")
    if not isinstance(layer, dict):
        return "manifest has no layer object"
    library = str(layer.get("library_path", ""))
    if library and not library.startswith("/"):
        candidate = source.parent / library
        if candidate.is_file():
            layer["library_path"] = str(candidate)
    layer["enable_environment"] = {"ENABLE_RP6_LSFG": "1"}
    IMPLICIT.mkdir(parents=True, exist_ok=True)
    MARKER.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    FLAG.parent.mkdir(parents=True, exist_ok=True)
    FLAG.write_text("enabled\n", encoding="utf-8")
    return f"enabled manifest={source.name}"


class Plugin:
    async def status(self) -> str:
        present = "yes" if LAYER_DIR.is_dir() else "no"
        enabled = "yes" if MARKER.is_file() and FLAG.is_file() else "no"
        return f"staged={present} enabled={enabled}"

    async def enable(self) -> str:
        manifests = _manifests()
        if not manifests:
            return "lsfg-vk layer manifest is not staged"
        return stage_manifest(manifests[0])

    async def disable(self) -> str:
        if MARKER.is_file():
            MARKER.unlink()
        if FLAG.is_file():
            FLAG.unlink()
        return "disabled"

    async def _main(self) -> None:
        return None

    async def _unload(self) -> None:
        return None


def self_test() -> None:
    import tempfile

    scratch = Path(tempfile.mkdtemp(prefix="rp6-lsfg-"))
    try:
        source = scratch / "layer.json"
        library = scratch / "liblsfg.so"
        library.write_bytes(b"so")
        source.write_text(
            json.dumps(
                {
                    "file_format_version": "1.0.0",
                    "layer": {"name": "VK_LAYER_LSFG", "library_path": "liblsfg.so"},
                }
            ),
            encoding="utf-8",
        )
        global IMPLICIT, MARKER, FLAG
        IMPLICIT = scratch / "implicit"
        MARKER = IMPLICIT / "rp6-lsfg-vk.json"
        FLAG = scratch / "enabled"
        text = stage_manifest(source)
        if not text.startswith("enabled"):
            raise SystemExit(text)
        written = json.loads(MARKER.read_text(encoding="utf-8"))
        if written["layer"]["library_path"] != str(library):
            raise SystemExit("library path was not made absolute")
        if written["layer"]["enable_environment"] != {"ENABLE_RP6_LSFG": "1"}:
            raise SystemExit("layer was not gated")
        if not FLAG.is_file():
            raise SystemExit("enable flag was not written")
    finally:
        import shutil

        shutil.rmtree(scratch, ignore_errors=True)
    print("lsfg-plugin self-test ok", flush=True)


if __name__ == "__main__":
    self_test()
