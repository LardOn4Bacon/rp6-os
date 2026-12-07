#!/usr/bin/env python3
"""Check this docs repo: relative Markdown links resolve, and no firmware blobs are committed."""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LINK = re.compile(r"\[[^\]]*\]\(([^)]+)\)")
BLOB_SUFFIXES = {
    ".mbn",
    ".mdt",
    ".fw",
    ".elf",
    ".img",
    ".img.gz",
    ".zst",
}
# Image and firmware blobs do not belong in git. Documentation and this script do.
ALLOWED_SUFFIX_PATHS: set[str] = set()


def markdown_files() -> list[Path]:
    files: list[Path] = []
    for path in ROOT.rglob("*"):
        if not path.is_file():
            continue
        if any(part.startswith(".") or part == "scripts" for part in path.relative_to(ROOT).parts[:1]):
            if path.suffix != ".md":
                continue
        if path.suffix.lower() == ".md" and ".git" not in path.parts:
            files.append(path)
    return files


def check_links(files: list[Path]) -> list[str]:
    errors: list[str] = []
    for path in files:
        text = path.read_text(encoding="utf-8")
        for match in LINK.finditer(text):
            target = match.group(1).strip()
            if target.startswith(("http://", "https://", "mailto:")):
                continue
            if target.startswith("#"):
                continue
            path_part, _, fragment = target.partition("#")
            if not path_part:
                continue
            resolved = (path.parent / path_part).resolve()
            if not resolved.is_file():
                errors.append(f"{path.relative_to(ROOT)}: missing relative link {target}")
            del fragment
    return errors


def check_blobs() -> list[str]:
    errors: list[str] = []
    for path in ROOT.rglob("*"):
        if not path.is_file() or ".git" in path.parts:
            continue
        rel = path.relative_to(ROOT).as_posix()
        if rel in ALLOWED_SUFFIX_PATHS:
            continue
        if path.suffix.lower() in BLOB_SUFFIXES or path.name.endswith(".img.gz"):
            errors.append(f"firmware or disk image must not be committed: {rel}")
        if rel.startswith("firmware/") or "/firmware/" in f"/{rel}":
            errors.append(f"firmware path must not be committed: {rel}")
    return errors


def main() -> int:
    files = markdown_files()
    errors = check_links(files) + check_blobs()
    if errors:
        print("\n".join(errors), file=sys.stderr)
        return 1
    print(f"checked {len(files)} markdown files; no broken relative links; no blobs")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
