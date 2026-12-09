#!/usr/bin/env python3
"""Install redistributable firmware into an unpacked stage root.

Uses the stage's Portage tree. sys-kernel/linux-firmware is emerged
with USE=savedconfig and a list trimmed to the files the RP6 kernel
asks for. net-wireless/wireless-regdb installs regulatory.db. License
files are copied into /usr/share/rp6-os/firmware-licenses. No blob is
written into the git checkout.

The pinned snapshot is portage-20261206. linux-firmware-20261124 and
wireless-regdb-20260530 are the ebuilds in that snapshot.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from sd_layout import (  # noqa: E402
    LICENSE_DIR,
    OPTIONAL_FIRMWARE,
    REQUIRED_FIRMWARE,
    REQUIRED_LICENSES,
    REPO,
)

SAVEDCONFIG = REPO / "build" / "linux-firmware.savedconfig"
LINUX_FW = "sys-kernel/linux-firmware"
LINUX_FW_ATOM = "=sys-kernel/linux-firmware-20261124"
REGDB_ATOM = "=net-wireless/wireless-regdb-20260530"


class Fail(Exception):
    pass


def die(message: str) -> None:
    raise Fail(message)


def run(cmd: list[str], **kwargs) -> subprocess.CompletedProcess[str]:
    print("+ " + " ".join(cmd), flush=True)
    return subprocess.run(cmd, check=False, text=True, **kwargs)


def savedconfig_lines() -> list[str]:
    lines: list[str] = []
    for raw in SAVEDCONFIG.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("/") or ".." in line.split("/"):
            die(f"savedconfig path is not relative: {line}")
        lines.append(line)
    required = set(REQUIRED_FIRMWARE) - {"regulatory.db", "regulatory.db.p7s"}
    missing = sorted(required - set(lines))
    if missing:
        die(f"savedconfig is missing {missing}")
    extra = sorted(set(lines) - required - set(OPTIONAL_FIRMWARE))
    if extra:
        die(f"savedconfig has paths outside the RP6 list: {extra}")
    return lines


# linux-firmware 20261124 ships vpu30_p4_s7.mbn and does not yet have the
# vpu30_p4.mbn symlink that later WHENCE adds. The kernel asks for the
# short name. The installer adds that symlink after emerge.
KERNEL_LINKS = {
    "qcom/vpu/vpu30_p4.mbn": "vpu30_p4_s7.mbn",
}
NOT_IN_TARBALL = set(KERNEL_LINKS) | {"regulatory.db", "regulatory.db.p7s"}


def filter_members(wanted: list[str], members: set[str]) -> list[str]:
    """Keep wanted paths that the tarball actually contains.

    Required linux-firmware files must all be present, except names this
    tag does not ship and that we create afterwards. regulatory.db is
    not in this tarball. Optional NVM files are dropped when absent.
    """
    required = [path for path in wanted if path in REQUIRED_FIRMWARE and path not in NOT_IN_TARBALL]
    missing = [path for path in required if path not in members]
    if missing:
        die("linux-firmware tarball is missing " + ", ".join(missing))
    return [path for path in wanted if path in members]


def ensure_kernel_names(fw: Path) -> None:
    """Add the filenames the running kernel requests when the tag has the blob under another name."""
    for link_rel, target_name in KERNEL_LINKS.items():
        link = fw / link_rel
        target = link.parent / target_name
        if link.is_file():
            continue
        if not target.is_file():
            die(f"cannot add {link_rel}; {target_name} was not installed")
        if link.is_symlink() or link.exists():
            link.unlink()
        link.symlink_to(target_name)


def tar_members(listing: str) -> set[str]:
    found: set[str] = set()
    for raw in listing.splitlines():
        line = raw.strip()
        if not line or line.endswith("/"):
            continue
        _top, _sep, rest = line.partition("/")
        if rest:
            found.add(rest)
    return found


def _chroot(root: Path, script: str) -> subprocess.CompletedProcess[str]:
    return run(["chroot", str(root), "/bin/bash", "-lc", script])


def _mounts(root: Path) -> list[Path]:
    mounted: list[Path] = []

    def add(cmd: list[str], path: Path) -> None:
        path.mkdir(parents=True, exist_ok=True)
        proc = run(cmd)
        if proc.returncode != 0:
            die(f"mount failed: {' '.join(cmd)}")
        mounted.append(path)

    add(["mount", "-t", "proc", "proc", str(root / "proc")], root / "proc")
    add(["mount", "-t", "sysfs", "sysfs", str(root / "sys")], root / "sys")
    add(["mount", "--rbind", "/dev", str(root / "dev")], root / "dev")
    pts = root / "dev" / "pts"
    if pts.exists():
        proc = run(["mount", "-t", "devpts", "devpts", str(pts)])
        if proc.returncode == 0:
            mounted.append(pts)
    resolv = root / "etc" / "resolv.conf"
    if resolv.is_symlink() or resolv.exists():
        resolv.unlink()
    host = Path("/etc/resolv.conf")
    if host.is_file():
        resolv.write_text(host.read_text(encoding="utf-8"), encoding="utf-8")
    return mounted


def _umount(mounted: list[Path]) -> None:
    for path in reversed(mounted):
        proc = subprocess.run(["umount", str(path)], check=False)
        if proc.returncode != 0:
            subprocess.run(["umount", "-l", str(path)], check=False)


def _write_portage_config(root: Path, lines: list[str]) -> None:
    use = root / "etc" / "portage" / "package.use"
    keywords = root / "etc" / "portage" / "package.accept_keywords"
    licenses = root / "etc" / "portage" / "package.license"
    saved = root / "etc" / "portage" / "savedconfig" / "sys-kernel"
    for path in (use, keywords, licenses, saved):
        path.mkdir(parents=True, exist_ok=True)
    (use / "rp6-firmware").write_text(
        "sys-kernel/linux-firmware savedconfig -initramfs -dist-kernel "
        "-compress-xz -compress-zstd -deduplicate -bindist\n",
        encoding="utf-8",
    )
    (keywords / "rp6-firmware").write_text(
        "=sys-kernel/linux-firmware-20261124 ~arm64\n",
        encoding="utf-8",
    )
    (licenses / "rp6-firmware").write_text(
        "sys-kernel/linux-firmware linux-fw-redistributable\n",
        encoding="utf-8",
    )
    (saved / "linux-firmware").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _distfile(root: Path) -> Path:
    cache = root / "var" / "cache" / "distfiles"
    found = sorted(cache.glob("linux-firmware-20261124.tar.*"))
    if len(found) != 1:
        die(f"expected one linux-firmware distfile, found {found}")
    return found[0]


def _copy_licenses(root: Path) -> None:
    dest = root / LICENSE_DIR
    dest.mkdir(parents=True, exist_ok=True)
    fw_work = sorted((root / "var" / "tmp" / "portage" / "sys-kernel").glob("linux-firmware-20261124/work/linux-firmware-*"))
    if len(fw_work) != 1 or not fw_work[0].is_dir():
        die(f"linux-firmware workdir missing: {fw_work}")
    work = fw_work[0]
    # 20261124 moved the Qualcomm texts into LICENSES/. Older trees kept
    # them at the repository root. Copy whichever path exists.
    copies = {
        "WHENCE": ("WHENCE",),
        "LICENSE.qcom": ("LICENSE.qcom", "LICENSES/LICENSE.qcom"),
        "LICENSE.QualcommAtheros_ath10k": (
            "LICENSE.QualcommAtheros_ath10k",
            "LICENSES/LICENSE.QualcommAtheros_ath10k",
        ),
        "NOTICE.qcom": ("NOTICE.qcom", "LICENSES/NOTICE.qcom", "qcom/NOTICE.txt"),
        "NOTICE.qca": ("NOTICE.qca", "LICENSES/NOTICE.qca", "qca/NOTICE.txt"),
    }
    for dest_name, candidates in copies.items():
        src = next((work / rel for rel in candidates if (work / rel).is_file()), None)
        if src is not None:
            shutil.copyfile(src, dest / dest_name)
    reg = sorted((root / "var" / "tmp" / "portage" / "net-wireless").glob("wireless-regdb-*/work/*/LICENSE"))
    if len(reg) != 1:
        die(f"wireless-regdb LICENSE missing: {reg}")
    shutil.copyfile(reg[0], dest / "wireless-regdb-LICENSE")
    missing = [name for name in REQUIRED_LICENSES if not (dest / name).is_file()]
    if missing:
        have = sorted(path.name for path in dest.iterdir())
        die(f"license copy missing {missing}, have {have}")


def _firmware_root(root: Path) -> Path:
    path = root / "lib" / "firmware"
    if path.is_dir():
        return path
    die("emerge did not create /lib/firmware")
    return path


def install(root: Path) -> dict[str, str]:
    if not (root / "usr" / "bin" / "emerge").exists() and not (root / "usr" / "bin" / "emerge").is_symlink():
        # Gentoo merged-usr may be /bin/emerge via /usr/bin.
        if not (root / "bin" / "emerge").exists():
            die("stage root has no emerge")
    if not (root / "var" / "db" / "repos" / "gentoo" / "profiles").exists():
        die("stage root has no portage tree; firmware has to be installed before it is omitted")
    wanted = savedconfig_lines()
    mounted = _mounts(root)
    try:
        _write_portage_config(root, wanted)
        fetch = (
            "set -eu\n"
            "export FEATURES='-sandbox -usersandbox -pid-sandbox -network-sandbox -userpriv -news'\n"
            "export EMERGE_DEFAULT_OPTS='--ask=n --verbose'\n"
            f"emerge --fetchonly --oneshot {LINUX_FW_ATOM} {REGDB_ATOM}\n"
        )
        proc = _chroot(root, fetch)
        if proc.returncode != 0:
            die(f"emerge --fetchonly failed ({proc.returncode})")
        archive = _distfile(root)
        listing = run(["tar", "-tf", str(archive)], capture_output=True)
        if listing.returncode != 0:
            die(f"tar -tf failed\n{listing.stderr}")
        chosen = filter_members(wanted, tar_members(listing.stdout))
        _write_portage_config(root, chosen)
        build = (
            "set -eu\n"
            "export USE='savedconfig -initramfs -dist-kernel -compress-xz -compress-zstd -deduplicate -bindist redistributable'\n"
            "export FEATURES='-sandbox -usersandbox -pid-sandbox -network-sandbox -userpriv -news noclean'\n"
            "export EMERGE_DEFAULT_OPTS='--ask=n --verbose'\n"
            f"emerge --oneshot {LINUX_FW_ATOM} {REGDB_ATOM}\n"
        )
        proc = _chroot(root, build)
        if proc.returncode != 0:
            die(f"emerge firmware failed ({proc.returncode})")
        _copy_licenses(root)
    finally:
        _umount(mounted)
    for rel in ("proc", "sys", "dev"):
        still = subprocess.run(["mountpoint", "-q", str(root / rel)], check=False)
        if still.returncode == 0:
            die(f"{rel} is still mounted in the stage root")
    fw = _firmware_root(root)
    ensure_kernel_names(fw)
    missing = [rel for rel in REQUIRED_FIRMWARE if not (fw / rel).is_file()]
    if missing:
        die("installed firmware is missing " + ", ".join(missing))
    # savedconfig must have trimmed the package. A full linux-firmware
    # tree is hundreds of megabytes and would include files we refuse.
    iwl = fw / "iwlwifi"
    if iwl.exists():
        die("savedconfig did not trim linux-firmware (iwlwifi is present)")
    print("RP6_FIRMWARE_INSTALLED " + " ".join(REQUIRED_FIRMWARE), flush=True)
    return {
        "linux_firmware": "20261124",
        "wireless_regdb": "20260530",
        "savedconfig": "trimmed",
        "firmware_files": str(len(REQUIRED_FIRMWARE)),
    }


def self_test() -> None:
    lines = savedconfig_lines()
    members = tar_members(
        "\n".join(
            [
                "linux-firmware-20261124/qcom/a740_sqe.fw",
                "linux-firmware-20261124/qcom/gmu_gen70200.bin",
                "linux-firmware-20261124/qcom/sm8550/a740_zap.mbn",
                "linux-firmware-20261124/qcom/vpu/vpu30_p4.mbn",
                "linux-firmware-20261124/qcom/vpu/vpu30_p4_s7.mbn",
                "linux-firmware-20261124/ath12k/WCN7850/hw2.0/amss.bin",
                "linux-firmware-20261124/ath12k/WCN7850/hw2.0/m3.bin",
                "linux-firmware-20261124/ath12k/WCN7850/hw2.0/board-2.bin",
                "linux-firmware-20261124/ath12k/WCN7850/hw2.0/Notice.txt",
                "linux-firmware-20261124/qca/hmtbtfw20.tlv",
                "linux-firmware-20261124/qca/hmtnv20.bin",
                "linux-firmware-20261124/WHENCE",
            ]
        )
    )
    chosen = filter_members(lines, members)
    if "qca/hmtnv20.b201" in chosen:
        die("optional NVM survived a tarball that lacks it")
    if "qcom/a740_sqe.fw" not in chosen or "regulatory.db" in chosen:
        die(f"filter drifted: {chosen}")
    without_link = filter_members(lines, members - {"qcom/vpu/vpu30_p4.mbn"})
    if "qcom/vpu/vpu30_p4.mbn" in without_link or "qcom/vpu/vpu30_p4_s7.mbn" not in without_link:
        die(f"20261124 vpu names drifted: {without_link}")
    try:
        filter_members(lines, members - {"qcom/a740_sqe.fw"})
    except Fail as exc:
        if "a740_sqe.fw" not in str(exc):
            die(f"missing-file error was {exc}")
    else:
        die("filter accepted a tarball without a740_sqe.fw")
    if "adsp.mbn" in "\n".join(lines):
        die("savedconfig names a device-signed blob")
    print("self-test ok", flush=True)


def main() -> int:
    try:
        self_test()
        if "--self-test" in sys.argv[1:]:
            return 0
        if len(sys.argv) != 2:
            die("usage: install_firmware.py ROOT")
        install(Path(sys.argv[1]).resolve())
    except Fail as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
