#!/usr/bin/env python3
"""Boot the phase 1 SD image in QEMU virt and require the OpenRC marker.

The path is the one the card uses: AAVMF, \\EFI\\BOOT\\BOOTAA64.EFI,
GRUB, the grubenv slot, the kernel EFI stub, OpenRC, then RP6OS_READY
on the serial console. qemu is not passed -kernel, -dtb, or -append.
Under virt, GRUB leaves the firmware devicetree in place. The Pocket 6
DTB stays on the ESP and is not handed to this machine.

Slot A is the image as built (boot_slot=a). Slot B is a second boot of
a copy whose grubenv was set to boot_slot=b and boot_counter=0. The
counter rollback is P1-9; this only checks that slot B reaches the
marker. KVM is used when /dev/kvm is usable. Otherwise the accelerator
is TCG.

No firmware file is read from the git checkout. AAVMF comes from the
qemu-efi-aarch64 package on the runner. Nothing here has been run on
the Pocket 6.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from sd_layout import (  # noqa: E402
    REPO,
    LayoutError,
    advance_boot,
    parse_grubenv,
    render_grubenv,
)

CODE_CANDIDATES = (
    Path("/usr/share/AAVMF/AAVMF_CODE.fd"),
    Path("/usr/share/qemu-efi-aarch64/QEMU_EFI.fd"),
)
VARS_CANDIDATES = (
    Path("/usr/share/AAVMF/AAVMF_VARS.fd"),
    Path("/usr/share/qemu-efi-aarch64/QEMU_VARS.fd"),
)
EXCERPT_NEEDLES = (
    "GNU GRUB",
    "RP6_GRUB",
    "Linux version",
    "EFI stub",
    "OpenRC",
    "rp6-ready",
    "RP6OS_READY",
    "RP6OS_SLOT",
    "Kernel panic",
    "not syncing",
    "VFS:",
)
DEFAULT_TIMEOUT = 25 * 60


class Fail(Exception):
    """The image did not boot to the marker."""


def die(message: str) -> None:
    raise Fail(message)


def run(cmd: list[str], **kwargs) -> subprocess.CompletedProcess[str]:
    print("+ " + " ".join(cmd), flush=True)
    return subprocess.run(cmd, check=False, text=True, **kwargs)


def require(cmd: list[str], **kwargs) -> subprocess.CompletedProcess[str]:
    proc = run(cmd, **kwargs)
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        die(f"command failed ({proc.returncode}): {cmd[0]}\n{detail}")
    return proc


def work_dir() -> Path:
    path = Path(os.environ.get("WORK_DIR", "/tmp/rp6-os-qemu")).resolve()
    if path == REPO or REPO in path.parents or path in REPO.parents:
        die(f"WORK_DIR {path} must stay outside the git checkout")
    path.mkdir(parents=True, exist_ok=True)
    return path


def ensure_root() -> None:
    if os.geteuid() == 0:
        return
    kept = "WORK_DIR,RP6_QEMU_TIMEOUT"
    os.execvp("sudo", ["sudo", f"--preserve-env={kept}", sys.executable, *sys.argv])


def give_back(path: Path) -> None:
    uid = os.environ.get("SUDO_UID")
    gid = os.environ.get("SUDO_GID")
    if not uid or not gid or not path.exists():
        return
    for current, dirnames, filenames in os.walk(path):
        os.chown(current, int(uid), int(gid))
        for name in dirnames + filenames:
            os.chown(os.path.join(current, name), int(uid), int(gid))


def sha256_file(path: Path) -> str:
    hasher = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def timeout_seconds() -> int:
    raw = os.environ.get("RP6_QEMU_TIMEOUT", str(DEFAULT_TIMEOUT))
    if not raw.isdigit() or int(raw) < 30:
        die(f"RP6_QEMU_TIMEOUT is {raw}")
    return int(raw)


def kvm_available() -> bool:
    node = Path("/dev/kvm")
    return node.exists() and os.access(node, os.R_OK | os.W_OK)


def accel_name() -> str:
    return "kvm" if kvm_available() else "tcg"


def find_firmware() -> tuple[Path, Path]:
    code = next((path for path in CODE_CANDIDATES if path.is_file()), None)
    vars_file = next((path for path in VARS_CANDIDATES if path.is_file()), None)
    if code is None or vars_file is None:
        die(
            "AAVMF firmware is not installed. The runner package is "
            "qemu-efi-aarch64. This repository does not carry a firmware file."
        )
    if "secboot" in code.name or ".ms." in code.name:
        die(f"refusing secure-boot firmware {code}")
    return code, vars_file


def qemu_command(image: Path, code: Path, vars_file: Path, accel: str) -> list[str]:
    cpu = "host" if accel == "kvm" else "max"
    return [
        "qemu-system-aarch64",
        "-machine",
        f"virt,acpi=off,gic-version=3,accel={accel}",
        "-cpu",
        cpu,
        "-m",
        "2048",
        "-smp",
        "2",
        "-display",
        "none",
        "-monitor",
        "none",
        "-serial",
        "stdio",
        "-no-reboot",
        "-smbios",
        "type=1,manufacturer=QEMU",
        "-drive",
        f"if=pflash,format=raw,unit=0,readonly=on,file={code}",
        "-drive",
        f"if=pflash,format=raw,unit=1,file={vars_file}",
        "-drive",
        f"if=none,format=raw,id=disk,file={image},cache=writethrough",
        "-device",
        "virtio-blk-pci,drive=disk,bootindex=0",
    ]


def assert_command(cmd: list[str]) -> None:
    text = " ".join(cmd)
    if cmd[0] != "qemu-system-aarch64":
        die("QEMU binary is not qemu-system-aarch64")
    for needle in ("virt,acpi=off", "virtio-blk-pci", "type=1,manufacturer=QEMU"):
        if needle not in text:
            die(f"QEMU command is missing {needle}")
    for banned in ("-kernel", "-append", "-initrd", "-dtb", "qcs8550", "fastboot"):
        if banned in cmd:
            die(f"QEMU command carries {banned}")
    if any(part.startswith("-dtb") or part.startswith("-kernel") for part in cmd):
        die("QEMU command bypasses the firmware boot path")


def excerpt_of(text: str, limit: int = 80) -> str:
    chosen: list[str] = []
    for raw in text.replace("\r", "").splitlines():
        if any(needle in raw for needle in EXCERPT_NEEDLES):
            chosen.append(raw)
            if len(chosen) >= limit:
                break
    return "\n".join(chosen)


def tail(text: str, count: int = 40) -> str:
    lines = text.replace("\r", "").splitlines()
    return "\n".join(lines[-count:])


def chain_gap(text: str, slot: str) -> str | None:
    """What the serial excerpt still has to show, in boot order."""
    if "RP6_GRUB" not in text and "GNU GRUB" not in text:
        return "GRUB"
    if "Linux version" not in text:
        return "the kernel"
    if "OpenRC" not in text and "rp6-ready" not in text:
        return "OpenRC"
    if not saw_marker(text, slot):
        return "RP6OS_READY"
    return None


def saw_marker(text: str, slot: str) -> bool:
    folded = text.replace("\r", "")
    return "RP6OS_READY" in folded and f"RP6OS_SLOT={slot}" in folded


def saw_panic(text: str) -> bool:
    return "Kernel panic" in text or "Attempted to kill init" in text


def read_some(fd: int) -> bytes | None:
    try:
        return os.read(fd, 1 << 16)
    except BlockingIOError:
        return None


def stop_qemu(proc: subprocess.Popen[bytes]) -> None:
    if proc.poll() is not None:
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        proc.wait(timeout=15)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            return
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            return


def boot_until_marker(
    image: Path,
    slot: str,
    code: Path,
    vars_file: Path,
    accel: str,
    log_path: Path,
    timeout: int,
) -> float:
    cmd = qemu_command(image, code, vars_file, accel)
    assert_command(cmd)
    print(" ".join(cmd), flush=True)
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        stdin=subprocess.DEVNULL,
        start_new_session=True,
    )
    if proc.stdout is None:
        die("QEMU stdout was not piped")
    fd = proc.stdout.fileno()
    os.set_blocking(fd, False)
    data = bytearray()
    start = time.monotonic()
    marker_at: float | None = None
    panic = False
    next_beat = start + 30
    try:
        while True:
            now = time.monotonic()
            chunk = read_some(fd)
            if chunk:
                data.extend(chunk)
                text = data.decode("utf-8", "replace")
                if saw_panic(text):
                    panic = True
                    break
                if marker_at is None and saw_marker(text, slot):
                    marker_at = now
            elif chunk == b"":
                break
            if marker_at is not None and now - marker_at > 90:
                break
            if marker_at is None and now - start > timeout:
                break
            if chunk is None:
                time.sleep(0.2)
            if now >= next_beat:
                print(f"RP6_QEMU_WAIT slot={slot} seconds={now - start:.0f}", flush=True)
                next_beat = now + 30
    finally:
        stop_qemu(proc)
        os.set_blocking(fd, True)
        while True:
            chunk = os.read(fd, 1 << 16)
            if not chunk:
                break
            data.extend(chunk)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_bytes(bytes(data))
    text = data.decode("utf-8", "replace")
    if marker_at is None and saw_marker(text, slot):
        marker_at = time.monotonic()
    if panic or saw_panic(text):
        die(f"slot {slot} panicked\n{tail(text)}\nlog={log_path}")
    if marker_at is None or not saw_marker(text, slot):
        die(f"slot {slot} missed RP6OS_READY within {timeout}s\n{tail(text)}\nlog={log_path}")
    return marker_at - start


def partition_nodes_ready(paths: list[Path]) -> bool:
    for path in paths:
        try:
            fd = os.open(path, os.O_RDONLY)
        except OSError:
            return False
        os.close(fd)
    return True


def wait_partitions(device: str, count: int) -> list[str]:
    # losetup --partscan races udev. A node can show up in /dev and
    # disappear before the ESP is mounted.
    name = Path(device).name
    if shutil.which("udevadm"):
        subprocess.run(
            ["udevadm", "settle", f"--exit-if-exists={device}p1", "--timeout=10"],
            check=False,
        )
    for attempt in range(100):
        found = sorted(Path("/dev").glob(name + "p*"), key=lambda path: int(path.name.split("p")[-1]))
        chosen = found[:count]
        if len(chosen) == count and partition_nodes_ready(chosen):
            return [str(path) for path in chosen]
        if attempt in {20, 50, 80}:
            subprocess.run(["partx", "-u", device], check=False)
        time.sleep(0.1)
    die(f"{device} did not expose {count} openable partitions")


def find_ci(root: Path, parts: list[str]) -> Path:
    current = root
    for part in parts:
        match = None
        if not current.is_dir():
            die(f"{current} is not a directory while looking for {part}")
        for child in current.iterdir():
            if child.name.casefold() == part.casefold():
                match = child
                break
        if match is None:
            die(f"missing {part} under {current}")
        current = match
    return current


class Esp:
    def __init__(self, image: Path, scratch: Path) -> None:
        self.image = image
        self.scratch = scratch
        self.loop = ""
        self.mount: Path | None = None

    def open(self, write: bool) -> Path:
        args = ["losetup", "--find", "--show", "--partscan"]
        if not write:
            args.append("--read-only")
        args.append(str(self.image))
        self.loop = require(args, capture_output=True).stdout.strip()
        nodes = wait_partitions(self.loop, 4)
        mount = self.scratch / "esp"
        mount.mkdir(parents=True, exist_ok=True)
        flag = "rw,umask=0000" if write else "ro"
        require(["mount", "-t", "vfat", "-o", flag, nodes[0], str(mount)])
        self.mount = mount
        return mount

    def close(self) -> None:
        if self.mount is not None:
            subprocess.run(["umount", str(self.mount)], check=False)
            self.mount = None
        if self.loop:
            subprocess.run(["losetup", "-d", self.loop], check=False)
            self.loop = ""


def read_env(image: Path, scratch: Path) -> dict[str, str]:
    esp = Esp(image, scratch)
    try:
        mount = esp.open(False)
        return parse_grubenv(find_ci(mount, ["EFI", "BOOT", "grubenv"]).read_bytes())
    finally:
        esp.close()


def write_env(image: Path, scratch: Path, slot: str, counter: str) -> None:
    blob = render_grubenv({"boot_slot": slot, "boot_counter": counter})
    esp = Esp(image, scratch)
    try:
        mount = esp.open(True)
        path = find_ci(mount, ["EFI", "BOOT", "grubenv"])
        path.write_bytes(blob)
        if parse_grubenv(path.read_bytes()) != {"boot_slot": slot, "boot_counter": counter}:
            die(f"grubenv readback on {image.name} did not stick")
    finally:
        esp.close()


def expect_advanced(image: Path, scratch: Path, slot: str, counter: str) -> dict[str, str]:
    got = read_env(image, scratch)
    want_slot, want_counter = advance_boot(slot, counter)
    if got.get("boot_slot") != want_slot or got.get("boot_counter") != want_counter:
        die(
            f"grubenv after booting slot {slot} is {got}, "
            f"want boot_slot={want_slot} boot_counter={want_counter}"
        )
    return got


def check_sha(path: Path) -> None:
    sidecar = Path(str(path) + ".sha256")
    if not sidecar.is_file():
        return
    fields = sidecar.read_text(encoding="utf-8").split()
    if not fields:
        die(f"{sidecar} is empty")
    digest = sha256_file(path)
    if digest != fields[0]:
        die(f"image sha256 {digest} != {fields[0]}")
    print(f"sha256 {digest}", flush=True)


def materialize(src: Path, dest: Path) -> None:
    if src.suffix == ".zst" or src.name.endswith(".img.zst"):
        if shutil.which("zstd") is None:
            die("zstd is not installed")
        proc = run(["zstd", "-d", "-q", "-f", "-o", str(dest), str(src)])
        if proc.returncode != 0:
            die("zstd decompress failed")
        return
    shutil.copyfile(src, dest)


def qemu_version() -> str:
    proc = run(["qemu-system-aarch64", "--version"], capture_output=True)
    if proc.returncode != 0:
        die("qemu-system-aarch64 is not installed")
    line = (proc.stdout or proc.stderr or "").strip().splitlines()
    return line[0] if line else "unknown"


def boot_image(work: Path, src: Path) -> None:
    for tool in ("losetup", "mount", "partx"):
        if shutil.which(tool) is None:
            die(f"{tool} is not installed")
    check_sha(src)
    out = work / "out"
    if out.exists():
        shutil.rmtree(out)
    out.mkdir()
    scratch = work / "scratch"
    if scratch.exists():
        shutil.rmtree(scratch)
    scratch.mkdir()
    raw = work / "rp6-os-sd.img"
    slot_b_image = work / "rp6-os-sd-slot-b.img"
    materialize(src, raw)
    print(f"image_bytes={raw.stat().st_size}", flush=True)
    run(["df", "-h", str(work)])
    print("copy image for the slot B boot", flush=True)
    shutil.copyfile(raw, slot_b_image)
    write_env(slot_b_image, scratch, "b", "0")
    code, vars_template = find_firmware()
    accel = accel_name()
    print(f"RP6_QEMU_ACCEL={accel}", flush=True)
    print(f"RP6_QEMU_FIRMWARE={code}", flush=True)
    version = qemu_version()
    limit = timeout_seconds()
    vars_a = work / "aavmf-vars-a.fd"
    vars_b = work / "aavmf-vars-b.fd"
    shutil.copyfile(vars_template, vars_a)
    shutil.copyfile(vars_template, vars_b)
    seconds_a = boot_until_marker(raw, "a", code, vars_a, accel, out / "serial-a.log", limit)
    env_a = expect_advanced(raw, scratch, "a", "0")
    seconds_b = boot_until_marker(slot_b_image, "b", code, vars_b, accel, out / "serial-b.log", limit)
    env_b = expect_advanced(slot_b_image, scratch, "b", "0")
    excerpt_a = excerpt_of((out / "serial-a.log").read_text(encoding="utf-8", errors="replace"))
    excerpt_b = excerpt_of((out / "serial-b.log").read_text(encoding="utf-8", errors="replace"))
    missing_a = chain_gap(excerpt_a, "a")
    missing_b = chain_gap(excerpt_b, "b")
    if missing_a:
        die(f"slot A serial excerpt is missing {missing_a}\n{excerpt_a}")
    if missing_b:
        die(f"slot B serial excerpt is missing {missing_b}\n{excerpt_b}")
    rows = [
        ("accel", accel),
        ("qemu", version),
        ("firmware", str(code)),
        ("machine", "virt,acpi=off"),
        ("slot_a_seconds", f"{seconds_a:.1f}"),
        ("slot_b_seconds", f"{seconds_b:.1f}"),
        ("slot_a_grubenv", f"boot_slot={env_a['boot_slot']} boot_counter={env_a['boot_counter']}"),
        ("slot_b_grubenv", f"boot_slot={env_b['boot_slot']} boot_counter={env_b['boot_counter']}"),
        ("marker", "RP6OS_READY"),
        ("device_test", "not-run"),
    ]
    summary = "".join(f"{key}={value}\n" for key, value in rows)
    summary += "RP6_QEMU_EXCERPT_A_BEGIN\n" + excerpt_a + "\nRP6_QEMU_EXCERPT_A_END\n"
    summary += "RP6_QEMU_EXCERPT_B_BEGIN\n" + excerpt_b + "\nRP6_QEMU_EXCERPT_B_END\n"
    (out / "qemu-boot.txt").write_text(summary, encoding="utf-8")
    print("RP6_QEMU_BEGIN", flush=True)
    print(summary, end="", flush=True)
    print("RP6_QEMU_END", flush=True)
    print("This boot is QEMU virt. Untested on device.", flush=True)


def self_test() -> None:
    image = Path("/tmp/rp6-os-sd.img")
    code = Path("/usr/share/AAVMF/AAVMF_CODE.fd")
    vars_file = Path("/tmp/aavmf-vars.fd")
    cmd = qemu_command(image, code, vars_file, "tcg")
    assert_command(cmd)
    if "accel=tcg" not in cmd[2] or "max" not in cmd:
        die("TCG command drifted")
    kvm = qemu_command(image, code, vars_file, "kvm")
    if "accel=kvm" not in kvm[2] or "host" not in kvm:
        die("KVM command drifted")
    try:
        qemu_command(image, code, vars_file, "tcg")
        bad = cmd + ["-kernel", "/tmp/Image"]
        assert_command(bad)
    except Fail:
        pass
    else:
        die("assert_command accepted -kernel")
    blob = render_grubenv({"boot_slot": "b", "boot_counter": "0"})
    if parse_grubenv(blob) != {"boot_slot": "b", "boot_counter": "0"}:
        die("grubenv render did not round-trip")
    if advance_boot("b", "0") != ("b", "1"):
        die("slot B counter step drifted")
    sample = "\n".join(
        [
            "GNU GRUB version 2.12",
            "RP6_GRUB vendor=QEMU path=firmware slot=a",
            "Linux version 7.4.0-rc6-rp6os (builder@ci)",
            "OpenRC 0.64.4 is starting up",
            " * Starting rp6-ready ...",
            "RP6OS_READY",
            "RP6OS_SLOT=a",
        ]
    )
    got = excerpt_of(sample).splitlines()
    if got != sample.splitlines():
        die(f"excerpt dropped a boot line: {got}")
    if not saw_marker(sample, "a") or saw_marker(sample, "b"):
        die("marker check drifted")
    if chain_gap(sample, "a") is not None or chain_gap(sample, "b") != "RP6OS_READY":
        die("chain check drifted")
    ready = (REPO / "boot" / "rp6-ready.initd").read_text(encoding="utf-8")
    if ready.find("poweroff") < ready.find("RP6OS_READY"):
        die("ready service powers off before the marker")
    if "linux,dummy-virt" not in ready:
        die("ready service would power off a non-virt machine")
    print("self-test ok", flush=True)


def main() -> int:
    out: Path | None = None
    try:
        self_test()
        args = [arg for arg in sys.argv[1:] if arg != "--self-test"]
        if "--self-test" in sys.argv[1:] and not args:
            return 0
        if len(args) != 1:
            die("usage: qemu_boot.py IMAGE")
        ensure_root()
        work = work_dir()
        out = work / "out"
        boot_image(work, Path(args[0]).resolve())
    except (Fail, LayoutError) as exc:
        print(exc, file=sys.stderr)
        return 1
    finally:
        if out is not None:
            give_back(out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
