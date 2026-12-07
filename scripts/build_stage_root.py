#!/usr/bin/env python3
"""Build the P1-2 aarch64 OpenRC root from a pinned official stage3.

Gentoo's weekly autobuild publishes a signed plain OpenRC stage3. That
tarball is the root. Catalyst is what Release Engineering uses to produce
it; running catalyst here would start from this same seed and rebuild
world, so a second run would not land on the same bytes. This script
checks the published signature and DIGESTS, unpacks the pinned Portage
snapshot into var/db/repos/gentoo, and packs that tree.

The stage's PID 1 is sysvinit. /etc/inittab hands boot to OpenRC. There
is no usr/lib/systemd/systemd. systemd-utils (udev, tmpfiles) may be
present; that is not systemd as init.

Nothing here talks to a device. The aarch64 ELF is identified from its
header. qemu-user is not required.

Outputs land in $WORK_DIR (default /tmp/rp6-os-stage-root), never in the
git checkout. A second run with the same pins and a warm download cache
rebuilds the same archive.
"""

from __future__ import annotations

import hashlib
import io
import os
import posixpath
import re
import shutil
import subprocess
import sys
import tarfile
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
PINS_PATH = REPO / "build" / "pins.env"
KEYS_PATH = REPO / "keys" / "gentoo-release.asc"
ROOTFS_NAME = "rp6-os-arm64-openrc-rootfs.tar.zst"
MANIFEST_NAME = "rootfs-manifest.txt"
AARCH64_MACHINE = 183
EXPECTED_PROFILE = "default/linux/arm64/23.0"
OPENRC_PATH = "usr/bin/openrc"
PID1_PATH = "usr/bin/init"
SYSTEMD_PID1 = "usr/lib/systemd/systemd"
INITTAB_PATH = "etc/inittab"
PIN_KEYS = (
    "STAGE_URL",
    "STAGE_SHA256",
    "STAGE_SHA512",
    "STAGE_BLAKE2B",
    "STAGE_SIGNING_FPR",
    "SNAPSHOT_ID",
    "SNAPSHOT_URL",
    "SNAPSHOT_SHA256",
    "SNAPSHOT_SIGNING_FPR",
)


class Fail(Exception):
    """A pin, signature, or archive check failed."""


def die(message: str) -> None:
    raise Fail(message)


def load_pins(path: Path) -> dict[str, str]:
    pins: dict[str, str] = {}
    for lineno, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            die(f"{path}:{lineno}: expected KEY=VALUE")
        key, value = line.split("=", 1)
        if not re.fullmatch(r"[A-Z0-9_]+", key):
            die(f"{path}:{lineno}: bad key {key}")
        if key in pins:
            die(f"{path}:{lineno}: duplicate {key}")
        pins[key] = value
    missing = [key for key in PIN_KEYS if key not in pins or not pins[key]]
    if missing:
        die(f"{path}: missing {', '.join(missing)}")
    extra = sorted(set(pins) - set(PIN_KEYS))
    if extra:
        die(f"{path}: unknown {', '.join(extra)}")
    for key in ("STAGE_SHA256", "STAGE_SHA512", "STAGE_BLAKE2B", "SNAPSHOT_SHA256"):
        if not re.fullmatch(r"[0-9a-fA-F]+", pins[key]):
            die(f"{path}: {key} is not hex")
        pins[key] = pins[key].lower()
    for key in ("STAGE_SIGNING_FPR", "SNAPSHOT_SIGNING_FPR"):
        pins[key] = pins[key].replace(" ", "").upper()
        if not re.fullmatch(r"[0-9A-F]{40}", pins[key]):
            die(f"{path}: {key} is not a 40-hex fingerprint")
    if not re.fullmatch(r"\d{8}", pins["SNAPSHOT_ID"]):
        die(f"{path}: SNAPSHOT_ID must be YYYYMMDD")
    if not pins["SNAPSHOT_URL"].endswith(f"portage-{pins['SNAPSHOT_ID']}.tar.xz"):
        die(f"{path}: SNAPSHOT_URL does not match SNAPSHOT_ID")
    return pins


def file_digests(path: Path, algorithms: tuple[str, ...]) -> dict[str, str]:
    hashers: dict[str, hashlib._Hash] = {}
    for name in algorithms:
        if name == "blake2b":
            hashers[name] = hashlib.blake2b(digest_size=64)
        else:
            hashers[name] = hashlib.new(name)
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            for hasher in hashers.values():
                hasher.update(chunk)
    return {name: hasher.hexdigest() for name, hasher in hashers.items()}


def download(url: str, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    partial = dest.with_name(dest.name + ".partial")
    print(f"download {url}", flush=True)
    proc = subprocess.run(
        [
            "curl",
            "-fsSL",
            "--retry",
            "5",
            "--retry-all-errors",
            "--retry-delay",
            "2",
            "--connect-timeout",
            "30",
            "--max-time",
            "1800",
            "-o",
            str(partial),
            url,
        ],
        check=False,
    )
    if proc.returncode != 0:
        partial.unlink(missing_ok=True)
        die(f"download failed: {url}")
    partial.replace(dest)


def ensure_tarball(url: str, dest: Path, expected_sha256: str) -> dict[str, str]:
    algorithms = ("sha256", "sha512", "blake2b")
    if dest.exists():
        digests = file_digests(dest, algorithms)
        if digests["sha256"] == expected_sha256:
            print(f"cache hit {dest.name} sha256={digests['sha256']}", flush=True)
            return digests
        print(f"cache discard {dest.name}", flush=True)
        dest.unlink()
    download(url, dest)
    digests = file_digests(dest, algorithms)
    if digests["sha256"] != expected_sha256:
        dest.unlink()
        die(f"{dest.name} sha256 {digests['sha256']} != pin {expected_sha256}")
    return digests


def primary_fingerprints(colon_text: str) -> list[str]:
    primaries: list[str] = []
    awaiting = False
    for line in colon_text.splitlines():
        fields = line.split(":")
        kind = fields[0] if fields else ""
        if kind == "pub":
            awaiting = True
        elif kind == "fpr" and awaiting:
            if len(fields) < 10 or not fields[9]:
                die(f"short fpr record: {line}")
            primaries.append(fields[9].upper())
            awaiting = False
        else:
            awaiting = False
    return primaries


def parse_validsig(status: str, expected_primary: str) -> str:
    good = False
    primaries: list[str] = []
    subkeys: list[str] = []
    for line in status.splitlines():
        if line.startswith("[GNUPG:] GOODSIG "):
            good = True
        elif line.startswith("[GNUPG:] VALIDSIG "):
            fields = line.split()
            if len(fields) < 12:
                die(f"short VALIDSIG line: {line}")
            subkeys.append(fields[2].upper())
            primaries.append(fields[-1].upper())
    if not good or len(primaries) != 1:
        die(f"signature status is not a single good signature:\n{status}")
    if primaries[0] != expected_primary.upper():
        die(f"signature primary {primaries[0]} != pin {expected_primary}")
    return subkeys[0]


def gpg(homedir: Path, args: list[str], expected_primary: str) -> str:
    proc = subprocess.run(
        ["gpg", "--homedir", str(homedir), "--batch", "--status-fd", "1", *args],
        check=False,
        capture_output=True,
        text=True,
    )
    try:
        subkey = parse_validsig(proc.stdout, expected_primary)
    except Fail:
        detail = (proc.stderr or proc.stdout or "").strip()
        die(f"gpg {' '.join(args[:2])} failed\n{detail}")
    if proc.returncode != 0:
        die(f"gpg exited {proc.returncode}\n{proc.stderr.strip()}")
    return subkey


def import_keys(homedir: Path, pins: dict[str, str]) -> None:
    if homedir.exists():
        shutil.rmtree(homedir)
    homedir.mkdir(mode=0o700)
    homedir.chmod(0o700)
    proc = subprocess.run(
        ["gpg", "--homedir", str(homedir), "--batch", "--import", str(KEYS_PATH)],
        check=False,
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        die(f"gpg --import failed\n{proc.stderr.strip()}")
    expected = {pins["STAGE_SIGNING_FPR"], pins["SNAPSHOT_SIGNING_FPR"]}
    listed = subprocess.run(
        ["gpg", "--homedir", str(homedir), "--batch", "--list-keys", "--with-colons"],
        check=True,
        capture_output=True,
        text=True,
    )
    primaries = primary_fingerprints(listed.stdout)
    if set(primaries) != expected:
        die(f"keyring primaries {primaries} != pins {sorted(expected)}")
    trust = "".join(f"{fingerprint}:6:\n" for fingerprint in sorted(expected))
    subprocess.run(
        ["gpg", "--homedir", str(homedir), "--batch", "--import-ownertrust"],
        check=True,
        input=trust,
        text=True,
        capture_output=True,
    )


def signed_body(homedir: Path, signed: Path, expected_primary: str) -> tuple[str, str]:
    body_path = signed.with_name(signed.name + ".body")
    body_path.unlink(missing_ok=True)
    subkey = gpg(
        homedir,
        ["--output", str(body_path), "--decrypt", str(signed)],
        expected_primary,
    )
    body = body_path.read_text(encoding="utf-8")
    if "-----BEGIN PGP" in body:
        die(f"{signed.name} did not yield a cleartext body")
    return body, subkey


def published_hashes(body: str, filename: str) -> dict[str, str]:
    found: dict[str, str] = {}
    label: str | None = None
    for raw in body.splitlines():
        line = raw.strip()
        if line.startswith("# ") and line.endswith(" HASH"):
            label = line[2:-5].strip().lower()
            continue
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        if label is None or len(parts) != 2:
            die(f"bad digest line: {raw}")
        digest, name = parts
        if not re.fullmatch(r"[0-9a-fA-F]+", digest):
            die(f"bad digest: {raw}")
        if name == filename:
            found[label] = digest.lower()
    if not found:
        die(f"no digest for {filename}")
    return found


def normalize(name: str) -> str:
    if name.startswith("./"):
        name = name[2:]
    name = name.rstrip("/")
    parts = name.split("/")
    if not name or name.startswith("/") or ".." in parts:
        die(f"refusing archive member {name}")
    return name


def snapshot_dest(name: str) -> str:
    normal = normalize(name)
    if normal == "portage":
        return "var/db/repos/gentoo"
    prefix = "portage/"
    if not normal.startswith(prefix):
        die(f"unexpected snapshot member {name}")
    return "var/db/repos/gentoo/" + normal[len(prefix):]


def rewrite_link(linkname: str) -> str:
    if linkname == "portage":
        return "var/db/repos/gentoo"
    if linkname.startswith("portage/"):
        return "var/db/repos/gentoo/" + linkname[len("portage/"):]
    return linkname


def relocated(member: tarfile.TarInfo, name: str) -> tarfile.TarInfo:
    info = tarfile.TarInfo(name=name)
    info.size = member.size
    info.mtime = member.mtime
    info.mode = member.mode
    info.type = member.type
    info.linkname = rewrite_link(member.linkname or "")
    info.uid = member.uid
    info.gid = member.gid
    info.uname = member.uname or ""
    info.gname = member.gname or ""
    info.devmajor = member.devmajor
    info.devminor = member.devminor
    return info


def stage_source_mtime(url: str) -> int:
    match = re.search(r"(\d{8}T\d{6}Z)", url)
    if match is None:
        die(f"stage URL has no timestamp: {url}")
    stamp = datetime.strptime(match.group(1), "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
    return int(stamp.timestamp())


def os_release_fields(text: str) -> dict[str, str]:
    fields: dict[str, str] = {}
    for line in text.splitlines():
        if "=" not in line or line.startswith("#"):
            continue
        key, value = line.split("=", 1)
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        fields[key] = value
    return fields


def elf_machine(header: bytes) -> int | None:
    if len(header) < 20 or header[:4] != b"\x7fELF":
        return None
    if header[4] != 2 or header[5] != 1:
        return None
    return int.from_bytes(header[18:20], "little")


class AuditReader:
    """Pass archive bytes through while keeping a prefix and an optional hash."""

    def __init__(self, raw: io.BufferedIOBase, prefix_len: int, hash_all: bool):
        self.raw = raw
        self.prefix = bytearray()
        self.prefix_len = prefix_len
        self.hasher = hashlib.sha256() if hash_all else None

    def read(self, size: int = -1) -> bytes:
        data = self.raw.read(size)
        if data and len(self.prefix) < self.prefix_len:
            need = self.prefix_len - len(self.prefix)
            self.prefix += data[:need]
        if data and self.hasher is not None:
            self.hasher.update(data)
        return data


def add_member(dest: tarfile.TarFile, member: tarfile.TarInfo, info: tarfile.TarInfo, extracted: io.BufferedIOBase | None, reader: AuditReader | None) -> None:
    if member.issparse():
        die(f"sparse member is not supported: {member.name}")
    if member.isreg():
        handle: io.BufferedIOBase | AuditReader | None = reader if reader is not None else extracted
        if handle is None:
            die(f"no bytes for {member.name}")
        try:
            dest.addfile(info, handle)  # type: ignore[arg-type]
        finally:
            if reader is not None:
                reader.raw.close()
            elif extracted is not None:
                extracted.close()
        return
    dest.addfile(info)


def _is_pkg_contents(name: str, pkg_prefix: str) -> bool:
    marker = "var/db/pkg/" + pkg_prefix
    return name.startswith(marker) and name.endswith("/CONTENTS")


def _vdb_obj(contents: bytes, paths: tuple[str, ...]) -> bool:
    return any(f"obj {path} ".encode() in contents for path in paths)


def _pkg_name(contents_path: str) -> str:
    parts = contents_path.split("/")
    if len(parts) < 2 or parts[-1] != "CONTENTS":
        die(f"not a vdb CONTENTS path: {contents_path}")
    return parts[-2]


def copy_stage(dest: tarfile.TarFile, stage_path: Path) -> dict[str, object]:
    facts: dict[str, object] = {
        "profile_link": "",
        "os_release": "",
        "openrc_path": "",
        "openrc_prefix": b"",
        "openrc_sha256": "",
        "openrc_pkg": "",
        "pid1_path": "",
        "pid1_prefix": b"",
        "pid1_sha256": "",
        "pid1_pkg": "",
        "inittab": "",
        "stage_members": 0,
    }
    with tarfile.open(stage_path, mode="r:xz") as src:
        for member in src:
            facts["stage_members"] = int(facts["stage_members"]) + 1
            normal = normalize(member.name)
            if normal == "var/db/repos/gentoo" or normal.startswith("var/db/repos/gentoo/"):
                continue
            if normal == SYSTEMD_PID1:
                die("stage contains usr/lib/systemd/systemd; this pin is the OpenRC stage")
            reader: AuditReader | None = None
            extracted: io.BufferedIOBase | None = None
            if member.isreg() and normal == "usr/lib/os-release":
                extracted = src.extractfile(member)
                if extracted is None:
                    die("no bytes for usr/lib/os-release")
                reader = AuditReader(extracted, min(member.size, 100_000), False)
            elif member.isreg() and normal in {OPENRC_PATH, PID1_PATH}:
                extracted = src.extractfile(member)
                if extracted is None:
                    die(f"no bytes for {normal}")
                reader = AuditReader(extracted, 64, True)
            elif member.isreg() and normal == INITTAB_PATH:
                extracted = src.extractfile(member)
                if extracted is None:
                    die("no bytes for etc/inittab")
                reader = AuditReader(extracted, min(member.size, 20_000), False)
            elif member.isreg() and _is_pkg_contents(normal, "sys-apps/openrc-"):
                extracted = src.extractfile(member)
                if extracted is None:
                    die(f"no bytes for {normal}")
                reader = AuditReader(extracted, min(member.size, 200_000), False)
            elif member.isreg() and _is_pkg_contents(normal, "sys-apps/sysvinit-"):
                extracted = src.extractfile(member)
                if extracted is None:
                    die(f"no bytes for {normal}")
                reader = AuditReader(extracted, min(member.size, 200_000), False)
            elif member.isreg():
                extracted = src.extractfile(member)
            elif member.issym() and normal == "etc/portage/make.profile":
                facts["profile_link"] = member.linkname
            add_member(dest, member, member, extracted, reader)
            if reader is not None and normal == "usr/lib/os-release":
                facts["os_release"] = bytes(reader.prefix).decode("utf-8")
            elif reader is not None and normal == OPENRC_PATH:
                facts["openrc_path"] = normal
                facts["openrc_prefix"] = bytes(reader.prefix)
                assert reader.hasher is not None
                facts["openrc_sha256"] = reader.hasher.hexdigest()
            elif reader is not None and normal == PID1_PATH:
                facts["pid1_path"] = normal
                facts["pid1_prefix"] = bytes(reader.prefix)
                assert reader.hasher is not None
                facts["pid1_sha256"] = reader.hasher.hexdigest()
            elif reader is not None and normal == INITTAB_PATH:
                facts["inittab"] = bytes(reader.prefix).decode("utf-8", "replace")
            elif reader is not None and _is_pkg_contents(normal, "sys-apps/openrc-"):
                # Merged-usr stores the file at usr/bin/openrc. The vdb still
                # records the /sbin path the ebuild installed.
                if _vdb_obj(bytes(reader.prefix), ("/sbin/openrc", "/usr/bin/openrc", "/bin/openrc")):
                    facts["openrc_pkg"] = _pkg_name(normal)
            elif reader is not None and _is_pkg_contents(normal, "sys-apps/sysvinit-"):
                if _vdb_obj(bytes(reader.prefix), ("/sbin/init", "/usr/bin/init", "/bin/init")):
                    facts["pid1_pkg"] = _pkg_name(normal)
            if int(facts["stage_members"]) % 20000 == 0:
                print(f"stage members {facts['stage_members']}", flush=True)
    return facts


def copy_snapshot(dest: tarfile.TarFile, snapshot_path: Path, profile_path: str) -> dict[str, str]:
    facts = {"timestamp": "", "commit": "", "profile_seen": "", "members": "0"}
    count = 0
    with tarfile.open(snapshot_path, mode="r:xz") as src:
        for member in src:
            count += 1
            dest_name = snapshot_dest(member.name)
            if dest_name == profile_path or dest_name.startswith(profile_path + "/"):
                facts["profile_seen"] = dest_name
            normal = normalize(member.name)
            reader: AuditReader | None = None
            extracted: io.BufferedIOBase | None = None
            if member.isreg() and normal in {"portage/metadata/timestamp.chk", "portage/metadata/timestamp.commit"}:
                extracted = src.extractfile(member)
                if extracted is None:
                    die(f"no bytes for {normal}")
                reader = AuditReader(extracted, min(member.size, 1000), False)
            elif member.isreg():
                extracted = src.extractfile(member)
            add_member(dest, member, relocated(member, dest_name), extracted, reader)
            if reader is not None and normal.endswith("timestamp.chk"):
                facts["timestamp"] = bytes(reader.prefix).decode("utf-8").strip()
            elif reader is not None and normal.endswith("timestamp.commit"):
                facts["commit"] = bytes(reader.prefix).decode("utf-8").strip()
            if count % 40000 == 0:
                print(f"snapshot members {count}", flush=True)
    facts["members"] = str(count)
    return facts


def add_pin(dest: tarfile.TarFile, payload: bytes, mtime: int) -> None:
    info = tarfile.TarInfo(name="etc/rp6-os-stage-pin")
    info.size = len(payload)
    info.mtime = mtime
    info.mode = 0o644
    info.type = tarfile.REGTYPE
    info.uid = 0
    info.gid = 0
    info.uname = "root"
    info.gname = "root"
    dest.addfile(info, io.BytesIO(payload))


class HashWriter:
    def __init__(self, raw: io.BufferedIOBase):
        self.raw = raw
        self.hasher = hashlib.sha256()

    def write(self, data: bytes) -> int:
        self.hasher.update(data)
        return self.raw.write(data)

    def flush(self) -> None:
        self.raw.flush()

    def close(self) -> None:
        self.raw.close()


def assemble(stage_path: Path, snapshot_path: Path, rootfs_path: Path, pins: dict[str, str]) -> dict[str, str]:
    partial = rootfs_path.with_name(rootfs_path.name + ".partial")
    partial.unlink(missing_ok=True)
    compressor = subprocess.Popen(
        ["zstd", "-q", "-T1", "-3", "-f", "-o", str(partial)],
        stdin=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    assert compressor.stdin is not None
    writer = HashWriter(compressor.stdin)
    profile_path = ""
    try:
        with tarfile.open(fileobj=writer, mode="w|", format=tarfile.PAX_FORMAT, encoding="utf-8") as dest:
            stage_facts = copy_stage(dest, stage_path)
            link = str(stage_facts["profile_link"])
            if not link:
                die("stage3 has no etc/portage/make.profile symlink")
            profile_path = posixpath.normpath(posixpath.join("etc/portage", link))
            if not profile_path.startswith("var/db/repos/gentoo/profiles/"):
                die(f"profile symlink does not land in the gentoo repo: {link}")
            profile = profile_path.split("profiles/", 1)[1]
            if profile != EXPECTED_PROFILE:
                die(f"profile is {profile}, want {EXPECTED_PROFILE}")
            if "/systemd" in f"/{profile}/":
                die(f"profile is systemd: {profile}")
            release = os_release_fields(str(stage_facts["os_release"]))
            if release.get("ID") != "gentoo":
                die(f"os-release ID is {release.get('ID')!r}")
            if stage_facts["openrc_path"] != OPENRC_PATH:
                die("stage has no usr/bin/openrc")
            if stage_facts["pid1_path"] != PID1_PATH:
                die("stage has no usr/bin/init")
            openrc_machine = elf_machine(bytes(stage_facts["openrc_prefix"]))  # type: ignore[arg-type]
            if openrc_machine != AARCH64_MACHINE:
                die(f"usr/bin/openrc machine is {openrc_machine}, want {AARCH64_MACHINE}")
            pid1_machine = elf_machine(bytes(stage_facts["pid1_prefix"]))  # type: ignore[arg-type]
            if pid1_machine != AARCH64_MACHINE:
                die(f"usr/bin/init machine is {pid1_machine}, want {AARCH64_MACHINE}")
            inittab = str(stage_facts["inittab"])
            if "openrc" not in inittab:
                die("etc/inittab does not hand off to openrc")
            if not str(stage_facts["openrc_pkg"]).startswith("openrc-"):
                die("sys-apps/openrc CONTENTS does not own /usr/bin/openrc")
            if not str(stage_facts["pid1_pkg"]).startswith("sysvinit-"):
                die("sys-apps/sysvinit CONTENTS does not own /usr/bin/init")
            snap = copy_snapshot(dest, snapshot_path, profile_path)
            if not snap["profile_seen"]:
                die(f"snapshot has no {profile_path}")
            if not snap["timestamp"]:
                die("snapshot has no metadata/timestamp.chk")
            commit = snap["commit"].split()[0] if snap["commit"] else ""
            if not re.fullmatch(r"[0-9a-f]{40}", commit):
                die(f"snapshot commit is {snap['commit']!r}")
            pin_lines = [
                f"stage_url={pins['STAGE_URL']}",
                f"stage_sha256={pins['STAGE_SHA256']}",
                f"portage_snapshot_id={pins['SNAPSHOT_ID']}",
                f"portage_snapshot_url={pins['SNAPSHOT_URL']}",
                f"portage_snapshot_sha256={pins['SNAPSHOT_SHA256']}",
                f"portage_snapshot_commit={commit}",
                f"portage_snapshot_timestamp={snap['timestamp']}",
                f"profile={profile}",
                "init=openrc",
                f"openrc_package={stage_facts['openrc_pkg']}",
                f"pid1_package={stage_facts['pid1_pkg']}",
            ]
            payload = ("\n".join(pin_lines) + "\n").encode("utf-8")
            add_pin(dest, payload, stage_source_mtime(pins["STAGE_URL"]))
        writer.close()
    except Exception:
        if compressor.poll() is None:
            compressor.kill()
        compressor.wait()
        partial.unlink(missing_ok=True)
        raise
    stderr = compressor.stderr.read().decode("utf-8", "replace") if compressor.stderr else ""
    code = compressor.wait()
    if code != 0:
        partial.unlink(missing_ok=True)
        die(f"zstd exited {code}: {stderr.strip()}")
    partial.replace(rootfs_path)
    return {
        "profile": profile,
        "profile_link": link,
        "os_release_id": release["ID"],
        "os_release_version": release.get("VERSION_ID", ""),
        "openrc_path": str(stage_facts["openrc_path"]),
        "openrc_sha256": str(stage_facts["openrc_sha256"]),
        "openrc_package": str(stage_facts["openrc_pkg"]),
        "pid1_path": str(stage_facts["pid1_path"]),
        "pid1_sha256": str(stage_facts["pid1_sha256"]),
        "pid1_package": str(stage_facts["pid1_pkg"]),
        "snapshot_timestamp": snap["timestamp"],
        "snapshot_commit": commit,
        "snapshot_members": snap["members"],
        "stage_members": str(stage_facts["stage_members"]),
        "rootfs_tar_sha256": writer.hasher.hexdigest(),
    }


def scan_rootfs(path: Path, required: set[str], forbidden: set[str]) -> int:
    proc = subprocess.Popen(["zstd", "-dc", "-q", str(path)], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    assert proc.stdout is not None
    seen: set[str] = set()
    banned: list[str] = []
    count = 0
    try:
        with tarfile.open(fileobj=proc.stdout, mode="r|") as archive:
            for member in archive:
                count += 1
                normal = member.name[2:] if member.name.startswith("./") else member.name
                normal = normal.rstrip("/")
                if normal in required:
                    seen.add(normal)
                if normal in forbidden:
                    banned.append(normal)
    finally:
        proc.stdout.close()
        code = proc.wait()
    if code != 0:
        err = proc.stderr.read().decode("utf-8", "replace") if proc.stderr else ""
        die(f"rootfs scan failed: {err.strip()}")
    if banned:
        die(f"rootfs contains {sorted(banned)}")
    missing = required - seen
    if missing:
        die(f"rootfs is missing {sorted(missing)}")
    return count


def write_manifest(path: Path, rows: list[tuple[str, str]]) -> None:
    text = "".join(f"{key}={value}\n" for key, value in rows)
    path.write_text(text, encoding="utf-8")
    print(text, end="", flush=True)


def build(work: Path) -> None:
    if work == REPO or REPO in work.parents or work in REPO.parents:
        die(f"WORK_DIR {work} must stay outside the git checkout {REPO}")
    pins = load_pins(PINS_PATH)
    cache = work / "cache"
    out = work / "out"
    cache.mkdir(parents=True, exist_ok=True)
    out.mkdir(parents=True, exist_ok=True)
    homedir = work / "gnupg"
    import_keys(homedir, pins)

    stage_name = pins["STAGE_URL"].rsplit("/", 1)[-1]
    stage_path = cache / stage_name
    stage_digests = ensure_tarball(pins["STAGE_URL"], stage_path, pins["STAGE_SHA256"])
    for algo in ("sha256", "sha512", "blake2b"):
        pin_key = "STAGE_BLAKE2B" if algo == "blake2b" else f"STAGE_{algo.upper()}"
        if stage_digests[algo] != pins[pin_key]:
            die(f"stage {algo} {stage_digests[algo]} != pin")

    sha_url = pins["STAGE_URL"] + ".sha256"
    digests_url = pins["STAGE_URL"] + ".DIGESTS"
    asc_url = pins["STAGE_URL"] + ".asc"
    sha_path = cache / (stage_name + ".sha256")
    digests_path = cache / (stage_name + ".DIGESTS")
    asc_path = cache / (stage_name + ".asc")
    download(sha_url, sha_path)
    download(digests_url, digests_path)
    download(asc_url, asc_path)

    sha_body, sha_sub = signed_body(homedir, sha_path, pins["STAGE_SIGNING_FPR"])
    digests_body, digests_sub = signed_body(homedir, digests_path, pins["STAGE_SIGNING_FPR"])
    asc_sub = gpg(homedir, ["--verify", str(asc_path), str(stage_path)], pins["STAGE_SIGNING_FPR"])
    if len({sha_sub, digests_sub, asc_sub}) != 1:
        die(f"stage signatures used different subkeys: {sha_sub} {digests_sub} {asc_sub}")
    published_sha = published_hashes(sha_body, stage_name)
    published_digests = published_hashes(digests_body, stage_name)
    if published_sha.get("sha256") != pins["STAGE_SHA256"]:
        die("signed .sha256 does not match the pin")
    if published_digests.get("sha512") != pins["STAGE_SHA512"]:
        die("signed DIGESTS SHA512 does not match the pin")
    if published_digests.get("blake2b") != pins["STAGE_BLAKE2B"]:
        die("signed DIGESTS BLAKE2B does not match the pin")
    print(
        f"verified stage signature primary={pins['STAGE_SIGNING_FPR']} subkey={asc_sub}",
        flush=True,
    )

    snap_name = pins["SNAPSHOT_URL"].rsplit("/", 1)[-1]
    snap_path = cache / snap_name
    ensure_tarball(pins["SNAPSHOT_URL"], snap_path, pins["SNAPSHOT_SHA256"])
    sig_path = cache / (snap_name + ".gpgsig")
    download(pins["SNAPSHOT_URL"] + ".gpgsig", sig_path)
    snap_sub = gpg(
        homedir,
        ["--verify", str(sig_path), str(snap_path)],
        pins["SNAPSHOT_SIGNING_FPR"],
    )
    print(
        f"verified snapshot signature primary={pins['SNAPSHOT_SIGNING_FPR']} subkey={snap_sub}",
        flush=True,
    )

    rootfs_path = out / ROOTFS_NAME
    built = assemble(stage_path, snap_path, rootfs_path, pins)
    rootfs_bytes = rootfs_path.stat().st_size
    rootfs_sha256 = file_digests(rootfs_path, ("sha256",))["sha256"]
    member_count = scan_rootfs(
        rootfs_path,
        {
            "etc/rp6-os-stage-pin",
            "usr/lib/os-release",
            "usr/bin/openrc",
            "usr/bin/init",
            "etc/inittab",
            "etc/portage/make.profile",
            "var/db/repos/gentoo/metadata/timestamp.chk",
            "var/db/repos/gentoo/metadata/timestamp.commit",
        },
        {SYSTEMD_PID1},
    )
    rows = [
        ("stage_url", pins["STAGE_URL"]),
        ("stage_sha256", pins["STAGE_SHA256"]),
        ("stage_sha512", pins["STAGE_SHA512"]),
        ("stage_blake2b", pins["STAGE_BLAKE2B"]),
        ("stage_bytes", str(stage_path.stat().st_size)),
        ("stage_signature_primary", pins["STAGE_SIGNING_FPR"]),
        ("stage_signature_subkey", asc_sub),
        ("portage_snapshot_id", pins["SNAPSHOT_ID"]),
        ("portage_snapshot_url", pins["SNAPSHOT_URL"]),
        ("portage_snapshot_sha256", pins["SNAPSHOT_SHA256"]),
        ("portage_snapshot_bytes", str(snap_path.stat().st_size)),
        ("portage_snapshot_signature_primary", pins["SNAPSHOT_SIGNING_FPR"]),
        ("portage_snapshot_signature_subkey", snap_sub),
        ("portage_snapshot_timestamp", built["snapshot_timestamp"]),
        ("portage_snapshot_commit", built["snapshot_commit"]),
        ("profile", built["profile"]),
        ("profile_link", built["profile_link"]),
        ("os_release_id", built["os_release_id"]),
        ("os_release_version", built["os_release_version"]),
        ("init", "openrc"),
        ("openrc_path", built["openrc_path"]),
        ("openrc_elf", "aarch64"),
        ("openrc_sha256", built["openrc_sha256"]),
        ("openrc_package", built["openrc_package"]),
        ("pid1_path", built["pid1_path"]),
        ("pid1_elf", "aarch64"),
        ("pid1_sha256", built["pid1_sha256"]),
        ("pid1_package", built["pid1_package"]),
        ("rootfs_file", ROOTFS_NAME),
        ("rootfs_bytes", str(rootfs_bytes)),
        ("rootfs_sha256", rootfs_sha256),
        ("rootfs_tar_sha256", built["rootfs_tar_sha256"]),
        ("rootfs_members", str(member_count)),
        ("stage_members", built["stage_members"]),
        ("snapshot_members", built["snapshot_members"]),
        ("device_test", "not-run"),
    ]
    # The required CI lines use the same values as the manifest.
    log_map = {
        "RP6_STAGE_URL": "stage_url",
        "RP6_STAGE_SHA256": "stage_sha256",
        "RP6_PORTAGE_SNAPSHOT_ID": "portage_snapshot_id",
        "RP6_PORTAGE_SNAPSHOT_URL": "portage_snapshot_url",
        "RP6_PORTAGE_SNAPSHOT_SHA256": "portage_snapshot_sha256",
        "RP6_PORTAGE_SNAPSHOT_COMMIT": "portage_snapshot_commit",
        "RP6_PROFILE": "profile",
        "RP6_INIT": "init",
        "RP6_OPENRC_ELF": "openrc_elf",
        "RP6_OPENRC_PACKAGE": "openrc_package",
        "RP6_PID1_PATH": "pid1_path",
        "RP6_PID1_ELF": "pid1_elf",
        "RP6_PID1_PACKAGE": "pid1_package",
        "RP6_ROOTFS_ARTIFACT": "rootfs_file",
        "RP6_ROOTFS_BYTES": "rootfs_bytes",
        "RP6_ROOTFS_SHA256": "rootfs_sha256",
        "RP6_ROOTFS_TAR_SHA256": "rootfs_tar_sha256",
        "RP6_DEVICE_TEST": "device_test",
    }
    values = dict(rows)
    print("RP6_STAGE_ROOT_BEGIN", flush=True)
    for label, key in log_map.items():
        print(f"{label}={values[key]}", flush=True)
    print("RP6_STAGE_ROOT_END", flush=True)
    write_manifest(out / MANIFEST_NAME, rows)


def self_test() -> None:
    header = bytearray(64)
    header[:4] = b"\x7fELF"
    header[4] = 2
    header[5] = 1
    header[18:20] = AARCH64_MACHINE.to_bytes(2, "little")
    assert elf_machine(bytes(header)) == AARCH64_MACHINE
    assert elf_machine(b"\x7fELF") is None
    fields = os_release_fields("NAME='Gentoo'\nID='gentoo'\nVERSION_ID='2.18'\n")
    assert fields["ID"] == "gentoo"
    assert fields["VERSION_ID"] == "2.18"
    assert normalize("./usr/bin/openrc") == "usr/bin/openrc"
    assert _is_pkg_contents("var/db/pkg/sys-apps/openrc-0.64.4/CONTENTS", "sys-apps/openrc-")
    assert _pkg_name("var/db/pkg/sys-apps/openrc-0.64.4/CONTENTS") == "openrc-0.64.4"
    sample_vdb = b"obj /sbin/openrc abc 1\nobj /sbin/openrc-init def 2\nobj /sbin/init ghi 3\n"
    assert _vdb_obj(sample_vdb, ("/sbin/openrc",))
    assert _vdb_obj(sample_vdb, ("/sbin/init",))
    assert not _vdb_obj(b"obj /sbin/openrc-init def 2\n", ("/sbin/openrc",))
    assert not _is_pkg_contents("usr/bin/openrc", "sys-apps/openrc-")
    assert snapshot_dest("portage/metadata/timestamp.chk") == "var/db/repos/gentoo/metadata/timestamp.chk"
    assert snapshot_dest("portage") == "var/db/repos/gentoo"
    try:
        normalize("../etc/passwd")
    except Fail:
        pass
    else:
        raise AssertionError("traversal was accepted")
    body = (
        "# SHA512 HASH\n"
        "abc  stage.tar.xz\n"
        "# BLAKE2B HASH\n"
        "def  stage.tar.xz\n"
        "# SHA512 HASH\n"
        "fff  stage.tar.xz.CONTENTS.gz\n"
    )
    parsed = published_hashes(body, "stage.tar.xz")
    assert parsed == {"sha512": "abc", "blake2b": "def"}
    status = (
        "[GNUPG:] GOODSIG 2C44695DB9F6043D Gentoo\n"
        "[GNUPG:] VALIDSIG 534E4209AB49EEE1C19D96162C44695DB9F6043D "
        "2026-12-07 1796608874 0 4 0 1 8 01 13EBBDBEDE7A12775DFDB1BABB572E0E2D182910\n"
    )
    assert (
        parse_validsig(status, "13EBBDBEDE7A12775DFDB1BABB572E0E2D182910")
        == "534E4209AB49EEE1C19D96162C44695DB9F6043D"
    )
    try:
        parse_validsig(status, "DCD05B71EAB94199527F44ACDB6B8C1F96D8BF6D")
    except Fail:
        pass
    else:
        raise AssertionError("wrong primary was accepted")
    stamp = stage_source_mtime(
        "https://distfiles.gentoo.org/releases/arm64/autobuilds/"
        "20261206T234605Z/stage3-arm64-openrc-20261206T234605Z.tar.xz"
    )
    expect = int(datetime(2026, 12, 6, 23, 46, 5, tzinfo=timezone.utc).timestamp())
    assert stamp == expect
    pins = load_pins(PINS_PATH)
    sample = "pub:-:4096:1:BB572E0E2D182910::::::::::\nfpr:::::::::13EBBDBEDE7A12775DFDB1BABB572E0E2D182910:\n"
    assert primary_fingerprints(sample) == ["13EBBDBEDE7A12775DFDB1BABB572E0E2D182910"]
    assert pins["SNAPSHOT_ID"] == "20261206"
    assert pins["STAGE_SHA256"] == "c1bf40f63dede198d419c0995c3fb62c70857efaf165c250a0ed6fc16fe5fafa"
    assert EXPECTED_PROFILE == "default/linux/arm64/23.0"
    assert "/systemd" not in f"/{EXPECTED_PROFILE}/"
    print("self-test ok", flush=True)


def main() -> int:
    if "--self-test" in sys.argv[1:]:
        try:
            self_test()
        except Fail as exc:
            print(exc, file=sys.stderr)
            return 1
        return 0
    try:
        self_test()
        work = Path(os.environ.get("WORK_DIR", "/tmp/rp6-os-stage-root")).resolve()
        build(work)
    except Fail as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
