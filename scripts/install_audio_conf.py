#!/usr/bin/env python3
"""Install the SM8550 audioreach topology and the Pocket 6 UCM files.

The topology and UCM commits are SPDX BSD-3-Clause. This downloads
those tarballs, compiles the I2S graph with the root's alsatplg, and
copies only the Pocket 6 UCM files onto Gentoo's alsa-ucm-conf tree.
Nothing is committed. aw883xx_acf.bin is not in either tarball. That
calibration stays a read-only UFS copy.

The kernel loads qcom/sm8550/AYN-Odin2-tplg.bin. driver_name is sm8550
and the card name is the sound node's model, AYN-Odin2. UCM looks up
ucm2/conf.d/sm8550/AYN-Odin2.conf for that same card.
"""

from __future__ import annotations

import hashlib
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
ENV_PATH = REPO / "build" / "audio.env"
ENV_KEYS = (
    "TOPOLOGY_URL",
    "TOPOLOGY_SHA256",
    "TOPOLOGY_COMMIT",
    "TOPOLOGY_M4",
    "UCM_URL",
    "UCM_SHA256",
    "UCM_COMMIT",
    "KERNEL_TOPOLOGY",
)
PRIMARY_STREAM = 'stream_name "Primary MI2S Playback"'
HEADPHONE_STREAM = 'stream_name "RX_CODEC_DMA_RX_0 Playback"'
UCM_FILES = (
    "ucm2/RetroidPocket/SM8550/SM8550-RetroidPocket-I2S.conf",
    "ucm2/RetroidPocket/SM8550/HiFi.conf",
)


class Fail(Exception):
    pass


def die(message: str) -> None:
    raise Fail(message)


def load_env(path: Path) -> dict[str, str]:
    pins: dict[str, str] = {}
    for lineno, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            die(f"{path}:{lineno}: expected KEY=VALUE")
        key, value = line.split("=", 1)
        if not key.isupper() or key in pins or not value:
            die(f"{path}:{lineno}: bad pin {key}")
        pins[key] = value
    missing = [key for key in ENV_KEYS if key not in pins]
    if missing:
        die(f"{path}: missing {', '.join(missing)}")
    if pins["KERNEL_TOPOLOGY"] != "qcom/sm8550/AYN-Odin2-tplg.bin":
        die(f"kernel topology path drifted: {pins['KERNEL_TOPOLOGY']}")
    if not pins["TOPOLOGY_SHA256"] or len(pins["TOPOLOGY_SHA256"]) != 64:
        die("topology sha256 is not 64 hex digits")
    if not pins["UCM_SHA256"] or len(pins["UCM_SHA256"]) != 64:
        die("ucm sha256 is not 64 hex digits")
    return pins


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def download(url: str, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    partial = dest.with_name(dest.name + ".partial")
    print(f"download {url}", flush=True)
    proc = subprocess.run(
        ["curl", "-fL", "--retry", "5", "--retry-all-errors", "--retry-delay", "2", "-o", str(partial), url],
        check=False,
    )
    if proc.returncode != 0:
        partial.unlink(missing_ok=True)
        die(f"download failed: {url}")
    partial.replace(dest)


def fetch(url: str, digest: str, dest: Path) -> None:
    if not dest.is_file() or sha256_file(dest) != digest:
        download(url, dest)
    got = sha256_file(dest)
    if got != digest:
        die(f"sha256 {got} != {digest} for {dest.name}")


def extract_top(archive: Path, work: Path) -> Path:
    with tarfile.open(archive) as tar:
        tar.extractall(work, filter="data")
    tops = [path for path in work.iterdir() if path.is_dir()]
    if len(tops) != 1:
        die(f"{archive.name} has {len(tops)} top-level directories")
    return tops[0]


def run(cmd: list[str], **kwargs) -> subprocess.CompletedProcess[str]:
    print("+ " + " ".join(cmd), flush=True)
    return subprocess.run(cmd, check=False, text=True, **kwargs)


def compile_topology(root: Path, source: Path, m4_name: str) -> bytes:
    m4 = root / "usr" / "bin" / "m4"
    alsatplg = root / "usr" / "bin" / "alsatplg"
    if not m4.is_file():
        die("stage root has no /usr/bin/m4")
    if not alsatplg.is_file():
        die("alsa-utils did not install /usr/bin/alsatplg")
    work = root / "tmp" / "rp6-audio"
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True)
    # m4 include() paths are read inside the chroot.
    inside = Path("/tmp/rp6-audio/src")
    src = work / "src"
    shutil.copytree(source, src)
    conf = work / "graph.conf"
    proc = run(
        ["chroot", str(root), "m4", "-I", str(inside), str(inside / f"{m4_name}.m4")],
        capture_output=True,
    )
    if proc.returncode != 0:
        die(f"m4 failed\n{proc.stderr}")
    text = proc.stdout or ""
    if PRIMARY_STREAM not in text or HEADPHONE_STREAM not in text:
        die("topology conf lost the Primary MI2S or headphone stream name")
    conf.write_text(text, encoding="utf-8")
    blob = work / "graph.bin"
    proc = run(
        [
            "chroot",
            str(root),
            "alsatplg",
            "-c",
            "/tmp/rp6-audio/graph.conf",
            "-o",
            "/tmp/rp6-audio/graph.bin",
        ],
        capture_output=True,
    )
    if proc.returncode != 0 or not blob.is_file() or blob.stat().st_size < 1024:
        die(f"alsatplg failed\n{proc.stdout}\n{proc.stderr}")
    data = blob.read_bytes()
    shutil.rmtree(work)
    return data


def install_ucm(root: Path, source: Path) -> None:
    ucm = root / "usr" / "share" / "alsa" / "ucm2"
    if not ucm.is_dir():
        die("alsa-ucm-conf is not installed")
    for rel in UCM_FILES:
        src = source / rel
        if not src.is_file():
            die(f"ucm tarball is missing {rel}")
        dest = ucm / Path(rel).relative_to("ucm2")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(src.read_bytes())
        dest.chmod(0o644)
    link = ucm / "conf.d" / "sm8550" / "AYN-Odin2.conf"
    link.parent.mkdir(parents=True, exist_ok=True)
    if link.is_symlink() or link.exists():
        link.unlink()
    link.symlink_to("../../RetroidPocket/SM8550/SM8550-RetroidPocket-I2S.conf")
    hifi = (ucm / "RetroidPocket" / "SM8550" / "HiFi.conf").read_text(encoding="utf-8")
    if 'SectionDevice."Speaker"' not in hifi or "PRIMARY_MI2S_RX Audio Mixer MultiMedia1" not in hifi:
        die("UCM HiFi file does not enable the Primary MI2S speaker path")


def install_licenses(root: Path, topology: Path, ucm: Path) -> None:
    dest = root / "usr" / "share" / "rp6-os" / "audio-licenses"
    dest.mkdir(parents=True, exist_ok=True)
    copies = {
        topology / "LICENSE.BSD-3-Clause": dest / "topology-LICENSE.BSD-3-Clause",
        ucm / "LICENSE": dest / "ucm-LICENSE",
    }
    for src, target in copies.items():
        if not src.is_file():
            die(f"missing license {src.name}")
        target.write_bytes(src.read_bytes())
        target.chmod(0o644)


def install(root: Path, cache: Path) -> None:
    pins = load_env(ENV_PATH)
    cache.mkdir(parents=True, exist_ok=True)
    topology_tar = cache / "audioreach-topology.tar.gz"
    ucm_tar = cache / "alsa-ucm-conf.tar.gz"
    fetch(pins["TOPOLOGY_URL"], pins["TOPOLOGY_SHA256"], topology_tar)
    fetch(pins["UCM_URL"], pins["UCM_SHA256"], ucm_tar)
    scratch = Path(tempfile.mkdtemp(prefix="rp6-audio-src-"))
    try:
        topology = extract_top(topology_tar, scratch / "topology")
        ucm = extract_top(ucm_tar, scratch / "ucm")
        m4 = topology / f"{pins['TOPOLOGY_M4']}.m4"
        if not m4.is_file():
            die(f"topology tarball is missing {m4.name}")
        blob = compile_topology(root, topology, pins["TOPOLOGY_M4"])
        dest = root / "lib" / "firmware" / pins["KERNEL_TOPOLOGY"]
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(blob)
        dest.chmod(0o644)
        install_ucm(root, ucm)
        install_licenses(root, topology, ucm)
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    print(f"RP6_TOPOLOGY={pins['KERNEL_TOPOLOGY']} bytes={dest.stat().st_size}", flush=True)
    print("RP6_UCM=ucm2/conf.d/sm8550/AYN-Odin2.conf", flush=True)


def self_test() -> None:
    pins = load_env(ENV_PATH)
    if pins["TOPOLOGY_COMMIT"] not in pins["TOPOLOGY_URL"]:
        die("topology URL does not pin the commit")
    if pins["UCM_COMMIT"] not in pins["UCM_URL"]:
        die("ucm URL does not pin the commit")
    if pins["TOPOLOGY_M4"] != "SM8550-RetroidPocket-I2S":
        die("topology input drifted")
    if "AYN-Odin2-tplg.bin" not in pins["KERNEL_TOPOLOGY"]:
        die("kernel topology name drifted")
    print("self-test ok", flush=True)


def main() -> int:
    try:
        self_test()
        if "--self-test" in sys.argv[1:]:
            return 0
        if len(sys.argv) != 3:
            print("usage: install_audio_conf.py ROOT CACHE", file=sys.stderr)
            return 1
        install(Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve())
    except Fail as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
