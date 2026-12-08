#!/usr/bin/env python3
"""Build the P1-4 kernel from the pinned mainline tree plus kernel/patches.

Outputs, under $WORK_DIR/out, are Image, qcs8550-retroidpocket-rp6.dtb,
a modules tarball, the resolved .config, and a manifest. The work
directory stays outside the git checkout.

qemu-system-aarch64 -M virt does not load this DTB. This script does
not run QEMU. The SD image boot leaves this DTB out when SMBIOS says
the machine is QEMU. Nothing here has been run on the Pocket 6.

CONFIG_EXTRA_FIRMWARE is empty. No firmware blob is downloaded or
packed. The binhost CFLAGS are not exported into the kernel build.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
PINS_PATH = REPO / "build" / "kernel.env"
FRAGMENT = REPO / "kernel" / "rp6.fragment"
PATCHES = (
    REPO / "kernel" / "patches" / "0001-arm64-dts-qcom-rp6-panel-and-rear-paddles.patch",
    REPO / "kernel" / "patches" / "0002-drm-panel-visionox-vtdr6130-rp6-rails.patch",
)
PIN_KEYS = (
    "KERNEL_TREE",
    "KERNEL_TAG",
    "KERNEL_COMMIT",
    "KERNEL_TARBALL_URL",
    "KERNEL_TARBALL_SHA256",
    "KERNEL_DTS_BLOB",
    "DTS_PATH",
    "DTB_PATH",
    "DTB_NAME",
    "LOCALVERSION",
)
# Values the merged .config must have. "off" means the symbol is absent
# or explicitly "is not set". DEBUG_INFO is selected by a DWARF choice;
# DEBUG_INFO_NONE leaves the symbol out of .config entirely.
CONTRACT = {
    "CONFIG_EFI": "y",
    "CONFIG_EFI_STUB": "y",
    "CONFIG_EFI_ARMSTUB_DTB_LOADER": "y",
    "CONFIG_EFI_ZBOOT": "off",
    "CONFIG_EFIVAR_FS": "y",
    "CONFIG_EFI_PARTITION": "y",
    "CONFIG_MSDOS_PARTITION": "y",
    "CONFIG_MMC": "y",
    "CONFIG_MMC_BLOCK": "y",
    "CONFIG_MMC_SDHCI": "y",
    "CONFIG_MMC_SDHCI_PLTFM": "y",
    "CONFIG_MMC_SDHCI_MSM": "y",
    "CONFIG_EXT4_FS": "y",
    "CONFIG_VFAT_FS": "y",
    "CONFIG_PCI": "y",
    "CONFIG_PCI_HOST_GENERIC": "y",
    "CONFIG_VIRTIO_BLK": "y",
    "CONFIG_VIRTIO_PCI": "y",
    "CONFIG_VIRTIO_MMIO": "y",
    "CONFIG_SERIAL_AMBA_PL011": "y",
    "CONFIG_SERIAL_AMBA_PL011_CONSOLE": "y",
    "CONFIG_NLS_CODEPAGE_437": "y",
    "CONFIG_NLS_ISO8859_1": "y",
    "CONFIG_DRM": "m",
    "CONFIG_DRM_MSM": "m",
    "CONFIG_DRM_PANEL_VISIONOX_VTDR6130": "m",
    "CONFIG_INPUT_EVDEV": "y",
    "CONFIG_KEYBOARD_GPIO": "y",
    "CONFIG_INPUT_TOUCHSCREEN": "y",
    "CONFIG_TOUCHSCREEN_EDT_FT5X06": "m",
    "CONFIG_CFG80211": "m",
    "CONFIG_MAC80211": "m",
    "CONFIG_ATH12K": "m",
    "CONFIG_BT": "m",
    "CONFIG_BT_HCIUART": "m",
    "CONFIG_BT_HCIUART_SERDEV": "y",
    "CONFIG_BT_HCIUART_QCA": "y",
    "CONFIG_DEVTMPFS": "y",
    "CONFIG_DEVTMPFS_MOUNT": "y",
    "CONFIG_CGROUPS": "y",
    "CONFIG_CGROUP_SCHED": "y",
    "CONFIG_MEMCG": "y",
    "CONFIG_BLK_CGROUP": "y",
    "CONFIG_CGROUP_PIDS": "y",
    "CONFIG_CGROUP_FREEZER": "y",
    "CONFIG_CGROUP_DEVICE": "y",
    "CONFIG_CPUSETS": "y",
    "CONFIG_CGROUP_CPUACCT": "y",
    "CONFIG_TMPFS": "y",
    "CONFIG_TMPFS_POSIX_ACL": "y",
    "CONFIG_INOTIFY_USER": "y",
    "CONFIG_UNIX": "y",
    "CONFIG_FHANDLE": "y",
    "CONFIG_FW_LOADER": "y",
    "CONFIG_EXTRA_FIRMWARE": '""',
    "CONFIG_LOCALVERSION": '"-rp6os"',
    "CONFIG_LOCALVERSION_AUTO": "off",
    "CONFIG_DEBUG_INFO": "off",
    "CONFIG_DEBUG_INFO_NONE": "y",
}
FORBIDDEN_SUFFIXES = {".mbn", ".mdt", ".fw", ".elf", ".img"}
MODULE_NAMES = (
    "panel-visionox-vtdr6130.ko",
    "msm.ko",
    "ath12k.ko",
    "hci_uart.ko",
    "edt-ft5x06.ko",
)
DTB_NEEDLES = (
    b"retroidpocket,rp6-panel",
    b"visionox,vtdr6130",
    b"Back Paddle Left",
    b"Back Paddle Right",
)
DTB_FORBIDDEN = (
    b"vtdr6130,rp6",
    b"gamepad,rsinput",
    b"heroic,htr3212",
)
ARM64_IMAGE_MAGIC = b"ARM\x64"
PATCH_ORIGINS = (
    (
        "kernel/patches/0001-arm64-dts-qcom-rp6-panel-and-rear-paddles.patch",
        "panel node and DSI0 wiring from RetroidPocket/linux retroidpocket/v7.3; "
        "rear-paddle GPIOs from ROCKNIX qcs8550-retroidpocket-rp6.dts; "
        "compatible strings from mainline v7.4-rc6",
    ),
    (
        "kernel/patches/0002-drm-panel-visionox-vtdr6130-rp6-rails.patch",
        "vdd18 and vdd28 supply names from Retroid's RP6 panel descriptor; "
        "binding properties added beside them",
    ),
)


class Fail(Exception):
    """A pin, patch, config, or output check failed."""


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
        if key in pins:
            die(f"{path}:{lineno}: duplicate {key}")
        pins[key] = value
    missing = [key for key in PIN_KEYS if key not in pins or not pins[key]]
    if missing:
        die(f"{path}: missing {', '.join(missing)}")
    extra = sorted(set(pins) - set(PIN_KEYS))
    if extra:
        die(f"{path}: unknown {', '.join(extra)}")
    if pins["KERNEL_TREE"] != "mainline":
        die(f"KERNEL_TREE is {pins['KERNEL_TREE']}")
    if not pins["KERNEL_TAG"].startswith("v"):
        die(f"KERNEL_TAG {pins['KERNEL_TAG']}")
    commit = pins["KERNEL_COMMIT"]
    if len(commit) != 40 or any(c not in "0123456789abcdef" for c in commit):
        die("KERNEL_COMMIT is not 40 hex")
    sha = pins["KERNEL_TARBALL_SHA256"]
    if len(sha) != 64 or any(c not in "0123456789abcdef" for c in sha):
        die("KERNEL_TARBALL_SHA256 is not 64 hex")
    blob = pins["KERNEL_DTS_BLOB"]
    if len(blob) != 40 or any(c not in "0123456789abcdef" for c in blob):
        die("KERNEL_DTS_BLOB is not 40 hex")
    if pins["DTB_NAME"] != "qcs8550-retroidpocket-rp6.dtb":
        die(f"DTB_NAME is {pins['DTB_NAME']}")
    if not pins["DTB_PATH"].endswith(pins["DTB_NAME"]):
        die("DTB_PATH does not end with DTB_NAME")
    if pins["LOCALVERSION"] != "-rp6os":
        die(f"LOCALVERSION is {pins['LOCALVERSION']}")
    return pins


def sha256_file(path: Path) -> str:
    hasher = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def git_blob_sha1(path: Path) -> str:
    data = path.read_bytes()
    return hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()


def download(url: str, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    partial = dest.with_name(dest.name + ".partial")
    print(f"download {url}", flush=True)
    proc = subprocess.run(
        [
            "curl",
            "-fL",
            "--retry",
            "5",
            "--retry-all-errors",
            "--retry-delay",
            "2",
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


def parse_kconfig(text: str) -> dict[str, str]:
    vals: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("CONFIG_") and "=" in line:
            key, value = line.split("=", 1)
            vals[key] = value
        elif line.startswith("# CONFIG_") and line.endswith(" is not set"):
            key = line[len("# ") : -len(" is not set")]
            vals[key] = "n"
    return vals


def config_ok(actual: str | None, want: str) -> bool:
    if want == "off":
        return actual in (None, "n")
    return actual == want


def check_config(text: str) -> None:
    vals = parse_kconfig(text)
    bad: list[str] = []
    for key, want in CONTRACT.items():
        actual = vals.get(key)
        if not config_ok(actual, want):
            bad.append(f"{key}: got {actual} want {want}")
    firmware = vals.get("CONFIG_EXTRA_FIRMWARE", "n")
    if firmware not in ('""', "n"):
        bad.append(f"CONFIG_EXTRA_FIRMWARE bundles files: {firmware}")
    if bad:
        die("kernel config contract failed:\n" + "\n".join(bad))


def toolchain() -> str:
    machine = os.uname().machine
    if machine in {"aarch64", "arm64"}:
        return ""
    if machine == "x86_64":
        cross = "aarch64-linux-gnu-"
        if shutil.which(cross + "gcc") is None:
            die(f"{cross}gcc is not installed")
        return cross
    die(f"unsupported build machine {machine}")


def run(cmd: list[str], cwd: Path, env: dict[str, str] | None = None) -> None:
    print("+ " + " ".join(cmd), flush=True)
    proc = subprocess.run(cmd, cwd=cwd, env=env, check=False)
    if proc.returncode != 0:
        die(f"command failed ({proc.returncode}): {cmd[0]}")


def make_env() -> dict[str, str]:
    env = os.environ.copy()
    # The binhost exports -march=armv8.2-a. The kernel build must not
    # inherit that. Kbuild has its own flags.
    for key in ("CFLAGS", "CXXFLAGS", "LDFLAGS", "KCFLAGS"):
        env.pop(key, None)
    return env


def kmake(src: Path, cross: str, args: list[str]) -> None:
    jobs = str(os.cpu_count() or 1)
    cmd = ["make", f"-j{jobs}", "ARCH=arm64", f"CROSS_COMPILE={cross}", *args]
    run(cmd, src, make_env())


def apply_patches(src: Path) -> None:
    for patch in PATCHES:
        proc = subprocess.run(
            ["patch", "-p1", "--forward", "--batch", "--input", str(patch)],
            cwd=src,
            check=False,
            capture_output=True,
            text=True,
        )
        print(proc.stdout, end="", flush=True)
        if proc.returncode != 0:
            die(f"patch failed: {patch.name}\n{proc.stderr}")
        if "fuzz" in proc.stdout.lower() or "offset" in proc.stdout.lower():
            die(f"patch did not apply cleanly: {patch.name}\n{proc.stdout}")


def check_dtb(path: Path) -> None:
    blob = path.read_bytes()
    if blob[:4] != b"\xd0\x0d\xfe\xed":
        die(f"{path.name} is not an FDT")
    for needle in DTB_NEEDLES:
        if needle not in blob:
            die(f"DTB is missing {needle.decode()}")
    for needle in DTB_FORBIDDEN:
        if needle in blob:
            die(f"DTB contains {needle.decode()}, which this patch does not instantiate")


def check_image(path: Path) -> None:
    blob = path.read_bytes()
    if len(blob) < 0x40 or blob[0x38:0x3C] != ARM64_IMAGE_MAGIC:
        die("Image does not have the arm64 Image magic at offset 0x38")
    if len(blob) < 8 * 1024 * 1024:
        die(f"Image is unexpectedly small ({len(blob)} bytes)")


def forbidden_name(name: str) -> bool:
    lower = name.lower()
    return any(lower.endswith(suffix) for suffix in FORBIDDEN_SUFFIXES)


def check_module_tree(modroot: Path) -> int:
    names: list[str] = []
    for path in modroot.rglob("*"):
        rel = path.relative_to(modroot).as_posix()
        names.append(rel)
        if path.is_symlink() and path.name in {"build", "source"}:
            die(f"modules tree still has a {path.name} symlink: {rel}")
        if path.is_file() and forbidden_name(path.name):
            die(f"modules tree contains a firmware-like file: {rel}")
    for module in MODULE_NAMES:
        if not any(name.endswith("/" + module) or name == module for name in names):
            die(f"modules tree is missing {module}")
    return len(names)


def pack_modules(modroot: Path, dest: Path) -> int:
    count = check_module_tree(modroot)
    partial = dest.with_name(dest.name + ".partial")
    partial.unlink(missing_ok=True)
    tar = subprocess.Popen(
        [
            "tar",
            "--sort=name",
            "--owner=0",
            "--group=0",
            "--numeric-owner",
            "--mtime=@0",
            "-C",
            str(modroot),
            "-cf",
            "-",
            "lib",
        ],
        stdout=subprocess.PIPE,
    )
    assert tar.stdout is not None
    zstd = subprocess.Popen(
        ["zstd", "-q", "-T1", "-3", "-f", "-o", str(partial)],
        stdin=tar.stdout,
    )
    tar.stdout.close()
    zcode = zstd.wait()
    tcode = tar.wait()
    if tcode != 0 or zcode != 0:
        partial.unlink(missing_ok=True)
        die(f"modules pack failed: tar {tcode}, zstd {zcode}")
    partial.replace(dest)
    return count


def build(work: Path) -> None:
    if work == REPO or REPO in work.parents or work in REPO.parents:
        die(f"WORK_DIR {work} must stay outside the git checkout {REPO}")
    for tool in ("curl", "tar", "patch", "make", "zstd", "bc", "bison", "flex"):
        if shutil.which(tool) is None:
            die(f"{tool} is not installed")
    pins = load_pins(PINS_PATH)
    cross = toolchain()
    cache = work / "cache"
    out = work / "out"
    cache.mkdir(parents=True, exist_ok=True)
    if out.exists():
        shutil.rmtree(out)
    out.mkdir()
    tarball = cache / "linux.tar.gz"
    if not tarball.exists() or sha256_file(tarball) != pins["KERNEL_TARBALL_SHA256"]:
        if tarball.exists():
            tarball.unlink()
        download(pins["KERNEL_TARBALL_URL"], tarball)
    digest = sha256_file(tarball)
    if digest != pins["KERNEL_TARBALL_SHA256"]:
        die(f"tarball sha256 {digest} != pin {pins['KERNEL_TARBALL_SHA256']}")
    src_root = work / "src"
    if src_root.exists():
        shutil.rmtree(src_root)
    src_root.mkdir()
    print("extract", flush=True)
    subprocess.run(["tar", "-C", str(src_root), "-xzf", str(tarball)], check=True)
    tops = [path for path in src_root.iterdir() if path.is_dir()]
    if len(tops) != 1:
        die(f"tarball has {len(tops)} top-level directories")
    src = tops[0]
    dts = src / pins["DTS_PATH"]
    blob = git_blob_sha1(dts)
    if blob != pins["KERNEL_DTS_BLOB"]:
        die(f"unpatched dts blob {blob} != pin {pins['KERNEL_DTS_BLOB']}")
    print(f"verified dts blob {blob} at {pins['KERNEL_COMMIT']}", flush=True)
    apply_patches(src)
    patched = dts.read_text(encoding="utf-8")
    if 'compatible = "retroidpocket,rp6-panel", "visionox,vtdr6130";' not in patched:
        die("patched dts does not set the mainline panel compatible")
    if 'compatible = "vtdr6130,rp6"' in patched:
        die("patched dts uses ROCKNIX's panel compatible")
    kmake(src, cross, ["defconfig"])
    run(
        [
            "scripts/kconfig/merge_config.sh",
            "-m",
            "-Q",
            ".config",
            str(FRAGMENT),
        ],
        src,
        make_env(),
    )
    kmake(src, cross, ["olddefconfig"])
    config_text = (src / ".config").read_text(encoding="utf-8")
    check_config(config_text)
    dtb_target = "qcom/" + pins["DTB_NAME"]
    started = time.monotonic()
    kmake(src, cross, ["Image", "modules", dtb_target])
    make_seconds = int(time.monotonic() - started)
    release = (src / "include" / "config" / "kernel.release").read_text(encoding="utf-8").strip()
    if not release.endswith(pins["LOCALVERSION"]):
        die(f"kernel release {release} does not end with {pins['LOCALVERSION']}")
    image = src / "arch" / "arm64" / "boot" / "Image"
    dtb = src / pins["DTB_PATH"]
    if not image.is_file() or not dtb.is_file():
        die("Image or DTB was not produced")
    check_image(image)
    check_dtb(dtb)
    mod_install = work / "modules"
    if mod_install.exists():
        shutil.rmtree(mod_install)
    mod_install.mkdir()
    kmake(src, cross, [f"INSTALL_MOD_PATH={mod_install}", "modules_install"])
    for link_name in ("build", "source"):
        for link in (mod_install / "lib" / "modules").glob(f"*/{link_name}"):
            if link.is_symlink() or link.exists():
                link.unlink()
    modules_tar = out / "rp6-modules.tar.zst"
    member_count = pack_modules(mod_install, modules_tar)
    shutil.copy2(image, out / "Image")
    shutil.copy2(dtb, out / pins["DTB_NAME"])
    shutil.copy2(src / ".config", out / "kernel.config")
    for path in out.iterdir():
        if path.is_file() and forbidden_name(path.name):
            die(f"output contains a firmware-like file: {path.name}")
    image_out = out / "Image"
    dtb_out = out / pins["DTB_NAME"]
    rows = [
        ("kernel_tree", pins["KERNEL_TREE"]),
        ("kernel_tag", pins["KERNEL_TAG"]),
        ("kernel_commit", pins["KERNEL_COMMIT"]),
        ("kernel_tarball_url", pins["KERNEL_TARBALL_URL"]),
        ("kernel_tarball_sha256", pins["KERNEL_TARBALL_SHA256"]),
        ("kernel_dts_blob", pins["KERNEL_DTS_BLOB"]),
        ("kernel_release", release),
        ("dtb_name", pins["DTB_NAME"]),
        ("dtb_bytes", str(dtb_out.stat().st_size)),
        ("dtb_sha256", sha256_file(dtb_out)),
        ("image_file", "Image"),
        ("image_bytes", str(image_out.stat().st_size)),
        ("image_sha256", sha256_file(image_out)),
        ("modules_file", modules_tar.name),
        ("modules_bytes", str(modules_tar.stat().st_size)),
        ("modules_sha256", sha256_file(modules_tar)),
        ("modules_members", str(member_count)),
        ("make_seconds", str(make_seconds)),
        ("panel_compatible", "retroidpocket,rp6-panel"),
        ("panel_fallback", "visionox,vtdr6130"),
        ("extra_firmware", "empty"),
        ("qemu_dtb", "not-loaded"),
        ("virt_drivers", "virtio-blk-pci-mmio-pl011-builtin"),
        ("device_test", "not-run"),
    ]
    for index, (name, origin) in enumerate(PATCH_ORIGINS, 1):
        rows.append((f"patch_{index}", name))
        rows.append((f"patch_{index}_origin", origin))
    manifest = "".join(f"{key}={value}\n" for key, value in rows)
    (out / "kernel-manifest.txt").write_text(manifest, encoding="utf-8")
    print(
        "QEMU virt does not load qcs8550-retroidpocket-rp6.dtb. "
        "This build does not run qemu-system-aarch64. "
        "The SD image boot leaves this DTB out when SMBIOS says QEMU.",
        flush=True,
    )
    print("RP6_KERNEL_BEGIN", flush=True)
    for key, value in rows:
        print(f"RP6_{key.upper()}={value}", flush=True)
    print("RP6_KERNEL_END", flush=True)
    print(manifest, end="", flush=True)


def self_test() -> None:
    pins = load_pins(PINS_PATH)
    assert pins["KERNEL_TAG"] == "v7.4-rc6"
    assert pins["KERNEL_COMMIT"] == "292ac9b693fa0ccb541abb54c60a8507507ce364"
    header = PATCHES[0].read_text(encoding="utf-8")
    if "Still open" not in header:
        die("DTS patch header does not list still-open nodes")
    if 'compatible = "gamepad,rsinput"' not in header:
        die("DTS patch header does not quote the gamepad compatible")
    if "retroidpocket,rp6-panel" not in header or "vtdr6130,rp6" not in header:
        die("DTS patch header does not record the panel compatible choice")
    if "qemu-system-aarch64" not in header:
        die("DTS patch header does not say QEMU does not load this DTB")
    driver = PATCHES[1].read_text(encoding="utf-8")
    if "vdd28" not in driver:
        die("panel patch does not mention vdd28")
    fragment = FRAGMENT.read_text(encoding="utf-8")
    if 'CONFIG_EXTRA_FIRMWARE=""' not in fragment:
        die("fragment does not keep EXTRA_FIRMWARE empty")
    if ".mbn" in fragment or ".fw" in fragment:
        die("fragment names a firmware blob")
    for pinned in (
        "CONFIG_VIRTIO_BLK=y",
        "CONFIG_VIRTIO_PCI=y",
        "CONFIG_VIRTIO_MMIO=y",
        "CONFIG_SERIAL_AMBA_PL011=y",
        "CONFIG_SERIAL_AMBA_PL011_CONSOLE=y",
        "CONFIG_PCI_HOST_GENERIC=y",
        "CONFIG_EXT4_FS=y",
    ):
        if pinned not in fragment:
            die(f"fragment does not pin {pinned}")
    sample = "# CONFIG_EFI_ZBOOT is not set\nCONFIG_EFI=y\n"
    parsed = parse_kconfig(sample)
    assert parsed["CONFIG_EFI_ZBOOT"] == "n"
    assert parsed["CONFIG_EFI"] == "y"
    assert config_ok(None, "off")
    assert config_ok("n", "off")
    assert not config_ok("y", "off")
    blob = hashlib.sha1(b"blob 0\0").hexdigest()
    assert len(blob) == 40
    print("self-test ok", flush=True)


def main() -> int:
    try:
        self_test()
        if "--self-test" in sys.argv[1:]:
            return 0
        work = Path(os.environ.get("WORK_DIR", "/tmp/rp6-os-kernel")).resolve()
        build(work)
    except Fail as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
