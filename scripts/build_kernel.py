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
    REPO / "kernel" / "patches" / "0003-input-rsinput-gamepad.patch",
    REPO / "kernel" / "patches" / "0004-arm64-dts-qcom-rp6-uart-gamepad.patch",
    REPO / "kernel" / "patches" / "0005-ASoC-aw88166-match-awinic-compatible.patch",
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
    "CONFIG_BINFMT_MISC": "y",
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
    "CONFIG_FRAMEBUFFER_CONSOLE": "y",
    "CONFIG_FRAMEBUFFER_CONSOLE_ROTATION": "y",
    "CONFIG_THERMAL": "y",
    "CONFIG_THERMAL_OF": "y",
    "CONFIG_THERMAL_HWMON": "y",
    "CONFIG_HWMON": "y",
    "CONFIG_QCOM_TSENS": "y",
    "CONFIG_QCOM_SPMI_TEMP_ALARM": "m",
    "CONFIG_PWM": "y",
    "CONFIG_LEDS_QCOM_LPG": "m",
    "CONFIG_SENSORS_PWM_FAN": "m",
    "CONFIG_EROFS_FS": "y",
    "CONFIG_EROFS_FS_ZIP": "y",
    "CONFIG_SQUASHFS": "y",
    "CONFIG_SQUASHFS_ZLIB": "y",
    "CONFIG_SQUASHFS_LZ4": "y",
    "CONFIG_SQUASHFS_XZ": "y",
    "CONFIG_REMOTEPROC": "y",
    "CONFIG_QCOM_SMEM": "y",
    "CONFIG_QCOM_AOSS_QMP": "y",
    "CONFIG_QCOM_SYSMON": "m",
    "CONFIG_QCOM_APR": "m",
    "CONFIG_RPMSG_QCOM_GLINK_SMEM": "m",
    "CONFIG_RPMSG_QCOM_SMD": "y",
    "CONFIG_QCOM_PMIC_GLINK": "m",
    "CONFIG_BATTERY_QCOM_BATTMGR": "m",
    "CONFIG_QCOM_Q6V5_PAS": "m",
    "CONFIG_SND": "m",
    "CONFIG_SND_SOC": "m",
    "CONFIG_SND_SOC_QCOM": "m",
    "CONFIG_SND_SOC_SC8280XP": "m",
    "CONFIG_SND_SOC_QDSP6": "m",
    "CONFIG_SND_SOC_WCD938X_SDW": "m",
    "CONFIG_SND_SOC_AW88166": "m",
    "CONFIG_SND_SOC_AW88395": "off",
    "CONFIG_SND_SOC_LPASS_RX_MACRO": "m",
    "CONFIG_SND_SOC_LPASS_TX_MACRO": "m",
    "CONFIG_SND_SOC_LPASS_VA_MACRO": "m",
    "CONFIG_SND_SOC_LPASS_WSA_MACRO": "m",
    "CONFIG_SOUNDWIRE": "m",
    "CONFIG_SOUNDWIRE_QCOM": "m",
    "CONFIG_BTRFS_FS": "m",
    "CONFIG_INPUT_EVDEV": "y",
    "CONFIG_INPUT_UINPUT": "y",
    "CONFIG_INPUT_JOYSTICK": "y",
    "CONFIG_JOYSTICK_RSINPUT": "y",
    "CONFIG_SERIAL_DEV_BUS": "y",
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
    "qcom_q6v5_pas.ko",
    "qcom_battmgr.ko",
    "snd-soc-aw88166.ko",
)
DTB_NEEDLES = (
    b"retroidpocket,rp6-panel",
    b"visionox,vtdr6130",
    b"Back Paddle Left",
    b"Back Paddle Right",
    b"retroidpocket,rsinput",
    b"RetroidPocket Gamepad",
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
    (
        "kernel/patches/0003-input-rsinput-gamepad.patch",
        "rsinput.c, Kconfig text, and ayntec,rsinput.yaml from "
        "RetroidPocket/linux 2209a42da1a891d0d140293f5831c50e4aa9cc61; "
        "GPL-2.0-only, copyright Teguh Sobirin",
    ),
    (
        "kernel/patches/0004-arm64-dts-qcom-rp6-uart-gamepad.patch",
        "uart15 gamepad node from Retroid qcs8550-retroidpocket-common.dtsi "
        "plus axis-range 1024 from the RP6 dts, same commit",
    ),
    (
        "kernel/patches/0005-ASoC-aw88166-match-awinic-compatible.patch",
        "of_device_id for awinic,aw88166 so udev loads snd-soc-aw88166; "
        "the I2C id table in v7.4-rc6 is unchanged",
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


GAMEPAD_PATH = "/soc@0/geniqup@8c0000/serial@89c000/gamepad"
UART15_PATH = "/soc@0/geniqup@8c0000/serial@89c000"
# BTN_Z is 0x135 and BTN_C is 0x132 in linux-event-codes.h. The paddle
# nodes already use those macros. fdtget prints the numbers.
PADDLE_CODES = {
    "/gpio-keys/key-paddle-left": ("Back Paddle Left", 0x135),
    "/gpio-keys/key-paddle-right": ("Back Paddle Right", 0x132),
}


def fdtget(dtb: Path, node: str, prop: str, kind: str) -> str:
    proc = subprocess.run(
        ["fdtget", "-t", kind, str(dtb), node, prop],
        check=False,
        text=True,
        capture_output=True,
    )
    if proc.returncode != 0:
        die(f"fdtget {node} {prop} failed\n{proc.stderr.strip()}")
    return proc.stdout.strip()


def check_dtb(path: Path) -> dict[str, str]:
    blob = path.read_bytes()
    if blob[:4] != b"\xd0\x0d\xfe\xed":
        die(f"{path.name} is not an FDT")
    for needle in DTB_NEEDLES:
        if needle not in blob:
            die(f"DTB is missing {needle.decode()}")
    for needle in DTB_FORBIDDEN:
        if needle in blob:
            die(f"DTB contains {needle.decode()}, which this patch does not instantiate")
    if shutil.which("dtc") is None or shutil.which("fdtget") is None:
        die("dtc and fdtget are required to check the gamepad node")
    dts = subprocess.run(
        ["dtc", "-I", "dtb", "-O", "dts", "-o", "-", str(path)],
        check=False,
        text=True,
        capture_output=True,
    )
    if dts.returncode != 0:
        die(f"dtc failed\n{dts.stderr.strip()}")
    if 'compatible = "retroidpocket,rsinput";' not in dts.stdout:
        die("dtc output has no retroidpocket,rsinput node")
    if "gamepad,rsinput" in dts.stdout:
        die("dtc output contains the AYN compatible gamepad,rsinput")
    facts = {
        "uart15_status": fdtget(path, UART15_PATH, "status", "s"),
        "compatible": fdtget(path, GAMEPAD_PATH, "compatible", "s"),
        "gamepad_name": fdtget(path, GAMEPAD_PATH, "gamepad-name", "s"),
        "gamepad_bus": fdtget(path, GAMEPAD_PATH, "gamepad-bus", "i"),
        "gamepad_vid": fdtget(path, GAMEPAD_PATH, "gamepad-vid", "i"),
        "gamepad_pid": fdtget(path, GAMEPAD_PATH, "gamepad-pid", "i"),
        "gamepad_rev": fdtget(path, GAMEPAD_PATH, "gamepad-rev", "i"),
        "axis_range": fdtget(path, GAMEPAD_PATH, "axis-range", "i"),
        "enable_gpios": fdtget(path, GAMEPAD_PATH, "enable-gpios", "i"),
        "pinctrl_names": fdtget(path, GAMEPAD_PATH, "pinctrl-names", "s"),
        "vdd_supply": fdtget(path, GAMEPAD_PATH, "vdd-supply", "x"),
    }
    expect = {
        "uart15_status": "okay",
        "compatible": "retroidpocket,rsinput",
        "gamepad_name": "RetroidPocket Gamepad",
        "gamepad_bus": "3",
        "gamepad_vid": str(0x2020),
        "gamepad_pid": str(0x3001),
        "gamepad_rev": "1",
        "axis_range": "1024",
        "pinctrl_names": "default",
    }
    bad = [f"{key}: got {facts[key]!r} want {want!r}" for key, want in expect.items() if facts[key] != want]
    cells = facts["enable_gpios"].split()
    # phandle, gpio 12, GPIO_ACTIVE_HIGH (0). The phandle number is assigned by dtc.
    if len(cells) != 3 or cells[1] != "12" or cells[2] != "0":
        bad.append(f"enable-gpios: got {facts['enable_gpios']!r}")
    if not facts["vdd_supply"] or facts["vdd_supply"] == "0":
        bad.append("vdd-supply phandle is empty")
    for node, (label, code) in PADDLE_CODES.items():
        got_label = fdtget(path, node, "label", "s")
        got_code = fdtget(path, node, "linux,code", "i")
        facts[node] = f"{got_label}={got_code}"
        if got_label != label or got_code != str(code):
            bad.append(f"{node}: got {got_label}={got_code} want {label}={code}")
    if bad:
        die("DTB gamepad node mismatch:\n" + "\n".join(bad))
    print("dtc/fdtget gamepad node:", flush=True)
    for key, value in facts.items():
        print(f"  {key}={value}", flush=True)
    return facts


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
    for tool in ("curl", "tar", "patch", "make", "zstd", "bc", "bison", "flex", "dtc", "fdtget"):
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
    gamepad = check_dtb(dtb)
    system_map = src / "System.map"
    if not system_map.is_file() or "rsinput_probe" not in system_map.read_text(encoding="utf-8"):
        die("System.map has no rsinput_probe; the driver is not linked into Image")
    image_blob = image.read_bytes()
    if b"retroidpocket,rsinput" not in image_blob:
        die("Image is missing the retroidpocket,rsinput match string")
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
        ("gamepad_compatible", gamepad["compatible"]),
        ("gamepad_name", gamepad["gamepad_name"]),
        ("gamepad_bus", gamepad["gamepad_bus"]),
        ("gamepad_vid", gamepad["gamepad_vid"]),
        ("gamepad_pid", gamepad["gamepad_pid"]),
        ("gamepad_rev", gamepad["gamepad_rev"]),
        ("gamepad_axis_range", gamepad["axis_range"]),
        ("gamepad_driver", "builtin"),
        ("gamepad_device_test", "not-run"),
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
    if 'compatible = "gamepad,rsinput"' not in header and "gamepad,rsinput" not in header:
        die("DTS patch header does not record the legacy gamepad compatible")
    if "This patch does not create the node" not in header:
        die("DTS patch header still claims this patch creates the gamepad node")
    driver = PATCHES[2].read_text(encoding="utf-8")
    if "SPDX-License-Identifier: GPL-2.0-only" not in driver.split("---", 1)[0]:
        die("rsinput patch is not marked GPL-2.0-only")
    if "Copyright (C) 2024 Teguh Sobirin" not in driver:
        die("rsinput patch dropped the upstream copyright")
    if 'compatible = "retroidpocket,rsinput"' not in driver:
        die("rsinput driver patch does not match retroidpocket,rsinput")
    driver_diff = driver.split("--- a/", 1)[1]
    if "qcom_spmi_haptics" in driver_diff:
        die("rsinput patch pulls in the out-of-tree haptics hook")
    board = PATCHES[3].read_text(encoding="utf-8")
    for needle in (
        'compatible = "retroidpocket,rsinput";',
        'gamepad-name = "RetroidPocket Gamepad";',
        "gamepad-bus = <0x0003>;",
        "gamepad-vid = <0x2020>;",
        "gamepad-pid = <0x3001>;",
        "gamepad-rev = <0x0001>;",
        "vdd-supply = <&vreg_bob2>;",
        "enable-gpios = <&tlmm 12 GPIO_ACTIVE_HIGH>;",
        "pinctrl-0 = <&mcu_en_active>;",
        'pinctrl-names = "default";',
        "axis-range = <1024>;",
        'status = "okay";',
    ):
        if needle not in board:
            die(f"gamepad DTS patch is missing {needle}")
    diff = board.split("--- a/", 1)[1]
    if "boot-gpios" in diff or "invert-x" in diff:
        die("gamepad DTS patch adds a property the source node does not have")
    if "retroidpocket,rp6-panel" not in header or "vtdr6130,rp6" not in header:
        die("DTS patch header does not record the panel compatible choice")
    if "qemu-system-aarch64" not in header:
        die("DTS patch header does not say QEMU does not load this DTB")
    driver = PATCHES[1].read_text(encoding="utf-8")
    if "vdd28" not in driver:
        die("panel patch does not mention vdd28")
    fragment = FRAGMENT.read_text(encoding="utf-8")
    if "CONFIG_JOYSTICK_RSINPUT=y" not in fragment:
        die("fragment does not build the gamepad driver in")
    if "CONFIG_INPUT_UINPUT=y" not in fragment:
        die("fragment does not build uinput in")
    if "CONFIG_FRAMEBUFFER_CONSOLE_ROTATION=y" not in fragment:
        die("fragment does not enable fbcon rotation")
    if "CONFIG_QCOM_TSENS=y" not in fragment or "CONFIG_SENSORS_PWM_FAN=m" not in fragment:
        die("fragment does not pin the thermal and fan drivers")
    if "CONFIG_QCOM_LMH=y" in fragment or "CONFIG_QCOM_LMH=m" in fragment:
        die("fragment enables LMH, which sm8550.dtsi does not describe")
    if "CONFIG_EROFS_FS=y" not in fragment:
        die("fragment does not build erofs in")
    if "CONFIG_BTRFS_FS=m" not in fragment:
        die("fragment does not build btrfs as a module")
    if "CONFIG_SND_SOC_AW88166=m" not in fragment:
        die("fragment does not build the AW88166 speaker amp")
    if "CONFIG_SND_SOC_AW88395=m" in fragment or "CONFIG_SND_SOC_AW88395=y" in fragment:
        die("fragment builds the AW88395 driver; the DT compatible is awinic,aw88166")
    if "CONFIG_SND_SOC_SC8280XP=m" not in fragment or "CONFIG_SOUNDWIRE_QCOM=m" not in fragment:
        die("fragment does not pin the SM8550 sound card and SoundWire")
    amp = PATCHES[4].read_text(encoding="utf-8")
    if 'compatible = "awinic,aw88166"' not in amp or "of_match_table" not in amp:
        die("aw88166 patch does not match awinic,aw88166")
    if "snd-soc-aw88166.ko" not in MODULE_NAMES:
        die("kernel build does not assert snd-soc-aw88166.ko")
    for pinned in (
        "CONFIG_QCOM_Q6V5_PAS=m",
        "CONFIG_QCOM_APR=m",
        "CONFIG_RPMSG_QCOM_GLINK_SMEM=m",
        "CONFIG_QCOM_PMIC_GLINK=m",
        "CONFIG_BATTERY_QCOM_BATTMGR=m",
        "CONFIG_QCOM_SYSMON=m",
    ):
        if pinned not in fragment:
            die(f"fragment does not pin {pinned}")
    if "qcom_q6v5_pas.ko" not in MODULE_NAMES or "qcom_battmgr.ko" not in MODULE_NAMES:
        die("kernel build does not assert qcom_q6v5_pas.ko and qcom_battmgr.ko")
    kernel_workflow = (REPO / ".github" / "workflows" / "kernel.yml").read_text(encoding="utf-8")
    if 'branches: [main, "cursor/**"]' not in kernel_workflow:
        die("kernel workflow does not run on cursor branches")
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
        "CONFIG_BINFMT_MISC=y",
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
