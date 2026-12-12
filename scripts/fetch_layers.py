#!/usr/bin/env python3
"""Fetch Decky Loader, lsfg-vk, and the OptiScaler ARM64EC release.

Nothing is committed. Each download is the upstream project's own
release artifact. A missing asset is logged and is not fatal: Steam
still starts, and the OpenRC services no-op until the files exist.

Lossless Scaling's paid DLL is not fetched. OptiScaler is staged under
the gamer home and is not copied into a Proton prefix unless asked.
Armada Store and Armada Emulation are not fetched.
"""

from __future__ import annotations

import json
import os
import stat
import sys
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

DECKY_API = "https://api.github.com/repos/SteamDeckHomebrew/decky-loader/releases/latest"
LSFG_API = "https://api.github.com/repos/PancakeTAS/lsfg-vk/releases/latest"
OPTI_API = "https://api.github.com/repos/optiscaler/OptiScaler/releases/latest"
USER_AGENT = "rp6-os-layer-fetch"


class Fail(Exception):
    pass


def die(message: str) -> None:
    raise Fail(message)


def choose_decky(assets: list[dict]) -> dict | None:
    ranked: list[tuple[int, dict]] = []
    for asset in assets:
        name = str(asset.get("name", ""))
        url = str(asset.get("browser_download_url", ""))
        if not url.startswith("https://"):
            continue
        folded = name.casefold()
        if folded == "pluginloader":
            ranked.append((0, asset))
        elif folded.startswith("pluginloader"):
            ranked.append((1, asset))
    if not ranked:
        return None
    ranked.sort(key=lambda item: item[0])
    return ranked[0][1]


def choose_lsfg(assets: list[dict]) -> dict | None:
    """Prefer a native aarch64 archive. An x86_64 build is the fallback.

    Windows DLLs, including a Lossless Scaling DLL, are not selected.
    """
    native: list[dict] = []
    translated: list[dict] = []
    for asset in assets:
        name = str(asset.get("name", ""))
        url = str(asset.get("browser_download_url", ""))
        folded = name.casefold()
        if not url.startswith("https://"):
            continue
        if folded.endswith(".dll") or "losslessscaling" in folded:
            continue
        if not folded.endswith((".tar.gz", ".tgz", ".tar.zst", ".zip", ".so")):
            continue
        if "aarch64" in folded or "arm64" in folded:
            native.append(asset)
        elif "x86_64" in folded or "amd64" in folded:
            translated.append(asset)
    if native:
        return native[0]
    if translated:
        return translated[0]
    return None


def choose_optiscaler(assets: list[dict]) -> dict | None:
    """The ARM64EC build only. A generic x64 zip is not a substitute."""
    found: list[dict] = []
    for asset in assets:
        name = str(asset.get("name", ""))
        url = str(asset.get("browser_download_url", ""))
        if not url.startswith("https://"):
            continue
        if "arm64ec" in name.casefold():
            found.append(asset)
    return found[0] if found else None


def home_dir() -> Path:
    return Path(os.environ.get("HOME", "/home/gamer"))


def fetch_json(url: str) -> dict:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(request, timeout=60) as handle:
        payload = json.load(handle)
    if not isinstance(payload, dict):
        die(f"{url} was not an object")
    return payload


def download(url: str, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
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
                print(f"RP6_PROGRESS step=layer bytes={total}", flush=True)
                next_mark += 8 * 1024 * 1024
    print(f"RP6_PROGRESS step=layer bytes={total} done=1", flush=True)


def install_plugin_loader(blob: Path, services: Path) -> Path:
    services.mkdir(parents=True, exist_ok=True)
    dest = services / "PluginLoader"
    if zipfile.is_zipfile(blob):
        with zipfile.ZipFile(blob) as archive:
            names = [info.filename.replace("\\", "/") for info in archive.infolist()]
            member = ""
            for name in names:
                base = name.rstrip("/").split("/")[-1]
                if base == "PluginLoader":
                    member = name
                    break
            if not member:
                die("PluginLoader archive has no PluginLoader member")
            target = services / "PluginLoader"
            with archive.open(member) as src, target.open("wb") as out:
                out.write(src.read())
            dest = target
    else:
        dest.write_bytes(blob.read_bytes())
    dest.chmod(dest.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return dest


def stage_archive(blob: Path, dest: Path) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    if zipfile.is_zipfile(blob):
        with zipfile.ZipFile(blob) as archive:
            for info in archive.infolist():
                name = info.filename.replace("\\", "/")
                if name.endswith("/") or name.startswith("/") or ".." in name.split("/"):
                    continue
                target = dest.joinpath(*name.split("/"))
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(info) as src, target.open("wb") as out:
                    out.write(src.read())
        return
    target = dest / blob.name
    target.write_bytes(blob.read_bytes())


def install_owned(path: Path) -> None:
    """Best-effort chown to gamer when this runs as root."""
    try:
        import pwd

        user = pwd.getpwnam("gamer")
    except (KeyError, ImportError):
        return
    for current in [path, *path.rglob("*")]:
        try:
            os.chown(current, user.pw_uid, user.pw_gid)
        except OSError:
            continue


def fetch_named(api: str, chooser, dest: Path, kind: str) -> int:
    print(f"RP6_LAYER kind={kind} api={api}", flush=True)
    try:
        payload = fetch_json(api)
        assets = payload.get("assets")
        if not isinstance(assets, list):
            die("release has no assets")
        chosen = chooser(assets)
        if chosen is None:
            print(f"RP6_LAYER kind={kind} result=absent", flush=True)
            return 0
        url = str(chosen["browser_download_url"])
        name = str(chosen.get("name", "asset"))
        print(f"RP6_LAYER kind={kind} asset={name}", flush=True)
        blob = dest.parent / f".{kind}-download"
        if kind == "decky":
            blob = dest.parent / ".decky-download"
            download(url, blob)
            installed = install_plugin_loader(blob, dest)
            install_owned(installed.parent)
            print(f"RP6_LAYER kind=decky path={installed}", flush=True)
            return 0
        download(url, blob)
        stage_archive(blob, dest)
        install_owned(dest)
        note = dest / "RP6-SOURCE.txt"
        note.write_text(
            f"kind={kind}\nasset={name}\nurl={url}\n"
            "Not committed in the rp6-os repository. Upstream license applies.\n",
            encoding="utf-8",
        )
        print(f"RP6_LAYER kind={kind} path={dest}", flush=True)
        return 0
    except (Fail, OSError, urllib.error.URLError, json.JSONDecodeError, zipfile.BadZipFile) as exc:
        print(f"RP6_LAYER kind={kind} result=fail detail={exc}", flush=True)
        return 0


def optiscaler_install(stage: Path, prefix: Path) -> str:
    """Copy a staged ARM64EC tree into a directory the caller names.

    The default session does not call this. A Decky method or a later
    boot can. The prefix must already exist and must sit under the
    gamer home, so a relative path cannot escape onto another disk.
    """
    home = home_dir().resolve()
    target = prefix.resolve()
    if home not in target.parents and target != home:
        die("OptiScaler prefix is outside the gamer home")
    if not stage.is_dir():
        die("OptiScaler stage is empty")
    target.mkdir(parents=True, exist_ok=True)
    copied = 0
    for path in stage.rglob("*"):
        if not path.is_file() or path.name == "RP6-SOURCE.txt":
            continue
        rel = path.relative_to(stage)
        if ".." in rel.parts:
            continue
        dest = target / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(path.read_bytes())
        copied += 1
    return f"copied={copied}"


def self_test() -> None:
    decky = choose_decky(
        [
            {"name": "notes.txt", "browser_download_url": "https://example.invalid/notes"},
            {"name": "PluginLoader", "browser_download_url": "https://example.invalid/PluginLoader"},
        ]
    )
    if decky is None or decky["name"] != "PluginLoader":
        raise SystemExit("decky asset selector drifted")
    if choose_decky([{"name": "PluginLoader", "browser_download_url": "http://example.invalid/x"}]) is not None:
        raise SystemExit("decky selector accepted http")
    lsfg = choose_lsfg(
        [
            {"name": "lsfg-vk-windows.zip", "browser_download_url": "https://example.invalid/win.zip"},
            {"name": "LosslessScaling.dll", "browser_download_url": "https://example.invalid/paid.dll"},
            {"name": "lsfg-vk-linux-x86_64.tar.gz", "browser_download_url": "https://example.invalid/x64.tar.gz"},
            {"name": "lsfg-vk-linux-aarch64.tar.gz", "browser_download_url": "https://example.invalid/arm.tar.gz"},
        ]
    )
    if lsfg is None or "aarch64" not in lsfg["name"]:
        raise SystemExit("lsfg selector did not prefer aarch64")
    translated = choose_lsfg(
        [
            {"name": "lsfg-vk-linux-x86_64.tar.gz", "browser_download_url": "https://example.invalid/x64.tar.gz"},
        ]
    )
    if translated is None or "x86_64" not in translated["name"]:
        raise SystemExit("lsfg selector dropped the x86_64 fallback")
    if choose_lsfg([{"name": "LosslessScaling.dll", "browser_download_url": "https://example.invalid/a.dll"}]) is not None:
        raise SystemExit("lsfg selector accepted a DLL")
    opti = choose_optiscaler(
        [
            {"name": "OptiScaler_x64.zip", "browser_download_url": "https://example.invalid/x64.zip"},
            {"name": "OptiScaler_ARM64EC.zip", "browser_download_url": "https://example.invalid/arm.zip"},
        ]
    )
    if opti is None or "ARM64EC" not in opti["name"]:
        raise SystemExit("optiscaler selector drifted")
    if choose_optiscaler([{"name": "OptiScaler_x64.zip", "browser_download_url": "https://example.invalid/x"}]) is not None:
        raise SystemExit("optiscaler selector accepted a generic zip")
    scratch = Path("/tmp/rp6-layers-self")
    if scratch.exists():
        import shutil

        shutil.rmtree(scratch)
    services = scratch / "services"
    blob = scratch / "loader.zip"
    blob.parent.mkdir(parents=True)
    with zipfile.ZipFile(blob, "w") as archive:
        archive.writestr("dist/PluginLoader", "#!/bin/sh\nprintf '%s\\n' loader\n")
    installed = install_plugin_loader(blob, services)
    if not os.access(installed, os.X_OK):
        raise SystemExit("PluginLoader was not marked executable")
    if b"loader" not in installed.read_bytes():
        raise SystemExit("PluginLoader bytes were dropped")
    stage = scratch / "stage"
    stage.mkdir()
    (stage / "OptiScaler.dll").write_bytes(b"dll")
    prefix = scratch / "home" / "gamer" / "prefix"
    saved = os.environ.get("HOME")
    os.environ["HOME"] = str(scratch / "home" / "gamer")
    try:
        try:
            optiscaler_install(stage, scratch / "elsewhere")
        except Fail:
            pass
        else:
            raise SystemExit("optiscaler install accepted a path outside the home")
        result = optiscaler_install(stage, prefix)
    finally:
        if saved is None:
            os.environ.pop("HOME", None)
        else:
            os.environ["HOME"] = saved
    if result != "copied=1" or not (prefix / "OptiScaler.dll").is_file():
        raise SystemExit(f"optiscaler install drifted: {result}")
    print("fetch-layers self-test ok", flush=True)


def main() -> int:
    if "--self-test" in sys.argv[1:]:
        self_test()
        return 0
    home = home_dir()
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    if command == "decky":
        return fetch_named(DECKY_API, choose_decky, home / "homebrew" / "services", "decky")
    if command == "lsfg":
        return fetch_named(LSFG_API, choose_lsfg, home / ".local/share/lsfg-vk", "lsfg")
    if command == "optiscaler":
        return fetch_named(OPTI_API, choose_optiscaler, home / ".local/share/rp6/optiscaler", "optiscaler")
    if command == "optiscaler-install" and len(sys.argv) == 3:
        try:
            print(optiscaler_install(home / ".local/share/rp6/optiscaler", Path(sys.argv[2])), flush=True)
        except Fail as exc:
            print(exc, file=sys.stderr)
            return 1
        return 0
    print("usage: rp6-fetch-layers decky|lsfg|optiscaler|optiscaler-install DIR|--self-test", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
