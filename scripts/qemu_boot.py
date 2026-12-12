#!/usr/bin/env python3
"""Boot the phase 1 SD image in QEMU virt and require the OpenRC marker.

OpenABL 1.2 is not in this VM. The test reads the BLS entries on the
ESP, picks the one OpenABL would boot, and starts that kernel with
that command line. qemu is passed -kernel and -append. It is not
passed -dtb or -initrd: the entries have no initrd, and the Pocket 6
DTB stays on the ESP. QEMU's own virt devicetree is what the guest
sees. One extra token, console=ttyAMA0, is appended so the serial log
has a reader. It is not in the BLS options.

The image as built picks slot A, which still has tries left. The guest
renames that counted entry to rp6os-a.conf. A second boot uses a copy
whose slot A entry has been renamed to rp6os-a+0-3.conf, which OpenABL
treats as bad, so the pick is slot B. KVM is used when /dev/kvm is
usable. Otherwise the accelerator is TCG.

Nothing here has been run on the Pocket 6.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from sd_layout import (  # noqa: E402
    FBCON_ROTATE,
    QEMU_CONSOLE,
    REPO,
    LayoutError,
    load_layout,
    loader_default,
    parse_entry,
    pick_filename,
    slot_cmdline,
    qemu_append,
)

EXCERPT_NEEDLES = (
    "Linux version",
    "Kernel command line",
    "OpenRC",
    "rp6-ready",
    "RP6OS_READY",
    "RP6OS_SLOT",
    "RP6OS_BLESSED",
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
    kept = "WORK_DIR,RP6_QEMU_TIMEOUT,GITHUB_STEP_SUMMARY"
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


def qemu_command(image: Path, kernel: Path, append: str, accel: str) -> list[str]:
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
        "-kernel",
        str(kernel),
        "-append",
        append,
        "-drive",
        f"if=none,format=raw,id=disk,file={image},cache=writethrough",
        "-device",
        "virtio-blk-pci,drive=disk",
    ]


def assert_command(cmd: list[str], options: str) -> None:
    if cmd[0] != "qemu-system-aarch64":
        die("QEMU binary is not qemu-system-aarch64")
    if "-kernel" not in cmd or "-append" not in cmd:
        die("QEMU command does not boot the BLS kernel and command line")
    append = cmd[cmd.index("-append") + 1]
    if append != qemu_append(options):
        die(f"QEMU append is {append!r}")
    if QEMU_CONSOLE not in append.split() or options not in append:
        die("QEMU append dropped the BLS options or the serial console")
    text = " ".join(cmd)
    if "virt,acpi=off" not in text or "virtio-blk-pci" not in text:
        die("QEMU command lost virt or the disk")
    for banned in ("-initrd", "-dtb", "-pflash", "qcs8550", "BOOTAA64", "fastboot"):
        if banned in cmd or banned in text:
            die(f"QEMU command carries {banned}")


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


def chain_gap(text: str, slot: str, options: str, blessed: str) -> str | None:
    """What the serial excerpt still has to show, in boot order."""
    if "Linux version" not in text:
        return "the kernel"
    if options not in text:
        return "the BLS command line"
    if "OpenRC" not in text and "rp6-ready" not in text:
        return "OpenRC"
    if not saw_marker(text, slot, blessed):
        return "RP6OS_READY"
    return None


def saw_marker(text: str, slot: str, blessed: str) -> bool:
    folded = text.replace("\r", "")
    return (
        "RP6OS_READY" in folded
        and f"RP6OS_SLOT={slot}" in folded
        and f"RP6OS_BLESSED={blessed}" in folded
    )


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
    kernel: Path,
    options: str,
    blessed: str,
    accel: str,
    log_path: Path,
    timeout: int,
) -> float:
    cmd = qemu_command(image, kernel, qemu_append(options), accel)
    assert_command(cmd, options)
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
                if marker_at is None and saw_marker(text, slot, blessed):
                    marker_at = now
            elif chunk == b"":
                break
            # The marker is printed after rp6-diag has flushed. This
            # window is only the unmount and poweroff.
            if marker_at is not None and now - marker_at > 120:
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
    if marker_at is None and saw_marker(text, slot, blessed):
        marker_at = time.monotonic()
    if panic or saw_panic(text):
        die(f"slot {slot} panicked\n{tail(text)}\nlog={log_path}")
    if marker_at is None or not saw_marker(text, slot, blessed):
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


def read_entries(image: Path, scratch: Path) -> tuple[str | None, list[tuple[str, dict[str, str]]]]:
    esp = Esp(image, scratch)
    try:
        mount = esp.open(False)
        loader = find_ci(mount, ["loader", "loader.conf"]).read_text(encoding="utf-8")
        directory = find_ci(mount, ["loader", "entries"])
        entries = []
        for path in sorted(directory.iterdir()):
            if not path.is_file() or not path.name.casefold().endswith(".conf"):
                continue
            entries.append((path.name, parse_entry(path.name, path.read_text(encoding="utf-8"))))
        return loader_default(loader), entries
    finally:
        esp.close()


def linux_file(mount: Path, linux: str) -> Path:
    if not linux.startswith("/") or ".." in linux.split("/"):
        die(f"BLS linux path {linux}")
    return find_ci(mount, [part for part in linux.strip("/").split("/") if part])


def extract_kernel(image: Path, scratch: Path, filename: str, dest: Path) -> tuple[str, str]:
    """Copy the picked entry's kernel out and return its options and sha256."""
    esp = Esp(image, scratch)
    try:
        mount = esp.open(False)
        _pattern, entries = _entries_on(mount)
        chosen = dict(entries)[filename]
        source = linux_file(mount, chosen["linux"])
        shutil.copyfile(source, dest)
        return chosen["options"], sha256_file(source)
    finally:
        esp.close()


def _entries_on(mount: Path) -> tuple[str | None, list[tuple[str, dict[str, str]]]]:
    loader = find_ci(mount, ["loader", "loader.conf"]).read_text(encoding="utf-8")
    directory = find_ci(mount, ["loader", "entries"])
    entries = []
    for path in sorted(directory.iterdir()):
        if not path.is_file() or not path.name.casefold().endswith(".conf"):
            continue
        entries.append((path.name, parse_entry(path.name, path.read_text(encoding="utf-8"))))
    return loader_default(loader), entries


def exhaust_slot_a(image: Path, scratch: Path) -> None:
    """Rename the counted slot A entry to the bad name OpenABL would skip."""
    esp = Esp(image, scratch)
    try:
        mount = esp.open(True)
        directory = find_ci(mount, ["loader", "entries"])
        source = find_ci(directory, ["rp6os-a+3.conf"])
        dest = directory / "rp6os-a+0-3.conf"
        source.rename(dest)
        if not dest.is_file() or (directory / "rp6os-a+3.conf").exists():
            die("exhausting slot A did not stick")
    finally:
        esp.close()


def entry_names(image: Path, scratch: Path) -> set[str]:
    _pattern, entries = read_entries(image, scratch)
    return {name for name, _fields in entries}


DIAG_PROMPT = (
    "press every button once, move both sticks fully, "
    "pull both triggers, press both rear paddles"
)
DIAG_FILES = (
    "dmesg.txt",
    "cmdline.txt",
    "bls.txt",
    "cpuinfo.txt",
    "meminfo.txt",
    "uname.txt",
    "drm.txt",
    "firmware.txt",
    "lsmod.txt",
    "input-devices.txt",
    "battery.txt",
    "thermal.txt",
    "fan.txt",
    "rfkill.txt",
    "network.txt",
    "networkmanager.txt",
    "input.txt",
    "session-gamescope.txt",
    "openrc.txt",
    "rc-status.txt",
    "firmware-list.txt",
    "firmware-copy.txt",
    "remoteproc.txt",
    "rc-log.txt",
    "paths.txt",
    "power-supply.txt",
    "dmesg-late.txt",
    "session-vulkan.txt",
    "disk.txt",
    "tmp.txt",
    "audio.txt",
)
INJECTED_NAMES = (
    "KEY_VOLUMEUP press",
    "KEY_VOLUMEDOWN press",
    "KEY_POWER press",
    "BTN_Z press",
    "BTN_C press",
    "BTN_SOUTH press",
    "ABS_X -1024",
    "ABS_X 1024",
    "ABS_Z 1023",
    "ABS_RZ 1023",
)


def capture_event_count(text: str) -> int | None:
    """The diag line is `capture: ok events=N seconds=S`. The last one wins."""
    count: int | None = None
    for line in text.splitlines():
        if not line.startswith("capture: ok events="):
            continue
        number = line.split("events=", 1)[1].split()[0]
        if number.isdigit():
            count = int(number)
    return count


def assert_input_capture(text: str, slot: str) -> None:
    """QEMU virt is expected to inject a sample pad through uinput.

    events=0 means the capture saw nothing. That fails this boot, including
    when the kernel logged `uinput: unavailable`.
    """
    events = capture_event_count(text)
    if events == 0:
        die(f"slot {slot} input capture logged events=0\n{text[-2000:]}")
    if "uinput: injected" not in text:
        detail = "uinput: unavailable" if "uinput: unavailable" in text else "no uinput line"
        shown = "missing" if events is None else str(events)
        die(f"slot {slot} expected uinput injection ({detail}, events={shown})\n{text[-2000:]}")
    if events is None:
        die(f"slot {slot} input log has no capture event count\n{text[-2000:]}")
    absent = [needle for needle in INJECTED_NAMES if needle not in text]
    if absent:
        die(f"slot {slot} injected events missing {absent}\n{text[-2000:]}")


def note_diag(slot: str, text: str) -> None:
    path = os.environ.get("GITHUB_STEP_SUMMARY", "").strip()
    if not path:
        return
    body = text if len(text) <= 12000 else text[:12000] + "\n...truncated\n"
    try:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(f"### diag slot {slot}\n\n```\n{body}")
            if not body.endswith("\n"):
                handle.write("\n")
            handle.write("```\n")
    except OSError as exc:
        print(f"job summary skipped: {exc}", flush=True)


def check_diag_logs(image: Path, scratch: Path, slot: str, out_dir: Path) -> str:
    """The FAT folder the owner would zip. QEMU virt has no gamepad."""
    esp = Esp(image, scratch)
    try:
        mount = esp.open(False)
        loader = find_ci(mount, ["loader", "entries"])
        for path in loader.iterdir():
            if path.name.startswith("rp6os-logs"):
                die(f"slot {slot} wrote a log inside loader/entries")
            if path.is_file() and path.name.endswith(".conf"):
                body = path.read_text(encoding="utf-8", errors="replace")
                if "options " not in body or "rp6os.slot=" not in body:
                    die(f"slot {slot} BLS entry {path.name} lost its options")
        root = mount / "rp6os-logs"
        if not root.is_dir():
            die(f"slot {slot} FAT has no rp6os-logs")
        boots = [
            child
            for child in root.iterdir()
            if child.is_dir() and child.name.endswith(f"-{slot}") and child.name.split("-", 1)[0].isdigit()
        ]
        if len(boots) != 1:
            die(f"slot {slot} boot folders are {[path.name for path in boots]}")
        boot = boots[0]
        missing = [name for name in DIAG_FILES if not (boot / name).is_file() or (boot / name).stat().st_size == 0]
        if missing:
            die(f"slot {slot} log {boot.name} is missing {missing}")
        text = (boot / "input.txt").read_text(encoding="utf-8", errors="replace")
        # Keep the folder even when a later check fails, so the artifact
        # still has input.txt.
        dest = out_dir / f"diag-{slot}"
        if dest.exists():
            shutil.rmtree(dest)
        dest.mkdir(parents=True)
        for path in boot.iterdir():
            if path.is_file():
                shutil.copyfile(path, dest / path.name)
        lines = text.splitlines()
        if not lines or lines[0] != DIAG_PROMPT:
            die(f"slot {slot} input prompt is {lines[:1]!r}")
        # QEMU virt has no rsinput gamepad. It does have a gpio-keys node,
        # so the capture must succeed with or without that device.
        for needle in ("scan: no rsinput gamepad", "capture: ok"):
            if needle not in text:
                die(f"slot {slot} input log missing {needle}\n{text[-1500:]}")
        if "Traceback" in text or "capture: error" in text:
            die(f"slot {slot} input capture failed\n{text[-2000:]}")
        assert_input_capture(text, slot)
        note_diag(slot, text)
        bls = (boot / "bls.txt").read_text(encoding="utf-8", errors="replace")
        cmdline = (boot / "cmdline.txt").read_text(encoding="utf-8", errors="replace")
        if f"slot={slot}" not in bls or f"rp6os.slot={slot}" not in cmdline:
            die(f"slot {slot} early log lost the slot\n{bls}\n{cmdline}")
        if "console=tty1" not in cmdline or FBCON_ROTATE not in cmdline:
            die(f"slot {slot} command line lost the panel console\n{cmdline}")
        openrc_log = (boot / "openrc.txt").read_text(encoding="utf-8", errors="replace")
        if "service=" not in openrc_log:
            die(f"slot {slot} openrc log has no service line\n{openrc_log[:500]}")
        rc_status = (boot / "rc-status.txt").read_text(encoding="utf-8", errors="replace")
        if "rc-status" not in rc_status and "Dynamic Runlevel" not in rc_status and "timeout" not in rc_status:
            die(f"slot {slot} rc-status log is empty of status\n{rc_status[:500]}")
        battery = (boot / "battery.txt").read_text(encoding="utf-8", errors="replace")
        if not battery.startswith("boot ") or "flush " not in battery:
            die(f"slot {slot} battery log is incomplete\n{battery}")
        network = (boot / "network.txt").read_text(encoding="utf-8", errors="replace")
        if "wlan present:" not in network:
            die(f"slot {slot} network log has no wlan line")
        nm_log = (boot / "networkmanager.txt").read_text(encoding="utf-8", errors="replace")
        if "nmcli" not in nm_log:
            die(f"slot {slot} networkmanager log has no nmcli line")
        if "--show-secrets" in nm_log.lower():
            die(f"slot {slot} networkmanager log asks for secrets")
        for match in re.finditer(r"(?i)psk=(\S*)", nm_log):
            if match.group(1) not in {"", "***"}:
                die(f"slot {slot} networkmanager log contains a passphrase")
        late = (boot / "dmesg-late.txt").read_text(encoding="utf-8", errors="replace")
        if late.startswith("dmesg-late: pending"):
            die(f"slot {slot} has no post-session dmesg")
        remote = (boot / "remoteproc.txt").read_text(encoding="utf-8", errors="replace")
        if not remote.startswith("remoteproc"):
            die(f"slot {slot} remoteproc log is {remote[:200]!r}")
        vulkan = (boot / "session-vulkan.txt").read_text(encoding="utf-8", errors="replace")
        if vulkan.startswith("session-vulkan: pending"):
            die(f"slot {slot} never copied the vulkan proof log")
        disk = (boot / "disk.txt").read_text(encoding="utf-8", errors="replace")
        if "df -h" not in disk or "df -i" not in disk or "dumpe2fs" not in disk:
            die(f"slot {slot} disk log is missing df or dumpe2fs\n{disk[:500]}")
        tmp_log = (boot / "tmp.txt").read_text(encoding="utf-8", errors="replace")
        if "/tmp" not in tmp_log:
            die(f"slot {slot} tmp log does not list /tmp\n{tmp_log[:300]}")
        audio = (boot / "audio.txt").read_text(encoding="utf-8", errors="replace")
        if "asound" not in audio or "audio dmesg" not in audio:
            die(f"slot {slot} audio log drifted\n{audio[:300]}")
        for header in ("aplay -l", "lsmod audio", "pipewire", "wpctl"):
            if header not in audio:
                die(f"slot {slot} audio log missing {header}\n{audio[:400]}")
        total = 0
        for path in root.rglob("*"):
            if path.is_file():
                total += path.stat().st_size
        if total > 6 * 1024 * 1024:
            die(f"slot {slot} rp6os-logs is {total} bytes")
        print(f"RP6_DIAG_{slot.upper()}={boot.name} bytes={total}", flush=True)
        return text
    finally:
        esp.close()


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
    print("copy image for the exhausted-slot boot", flush=True)
    shutil.copyfile(raw, slot_b_image)
    pattern_a, entries_a = read_entries(raw, scratch)
    picked_a = pick_filename(entries_a, pattern_a)
    if picked_a != "rp6os-a+3.conf":
        die(f"fresh image picked {picked_a}")
    options_a = dict(entries_a)[picked_a]["options"]
    kernel_a = work / "kernel-a"
    copied_options, kernel_sha = extract_kernel(raw, scratch, picked_a, kernel_a)
    if copied_options != options_a or sha256_file(kernel_a) != kernel_sha:
        die("extracted slot A kernel does not match the BLS entry")
    exhaust_slot_a(slot_b_image, scratch)
    pattern_b, entries_b = read_entries(slot_b_image, scratch)
    picked_b = pick_filename(entries_b, pattern_b)
    if picked_b != "rp6os-b.conf":
        die(f"exhausted image picked {picked_b}")
    options_b = dict(entries_b)[picked_b]["options"]
    kernel_b = work / "kernel-b"
    copied_b, sha_b = extract_kernel(slot_b_image, scratch, picked_b, kernel_b)
    if copied_b != options_b or sha256_file(kernel_b) != sha_b:
        die("extracted slot B kernel does not match the BLS entry")
    if sha256_file(kernel_a) != sha256_file(kernel_b):
        die("the two slot kernels differ")
    accel = accel_name()
    print(f"RP6_QEMU_ACCEL={accel}", flush=True)
    print(f"RP6_BLS_PICK_A={picked_a}", flush=True)
    print(f"RP6_BLS_PICK_B={picked_b}", flush=True)
    print(f"RP6_BLS_OPTIONS_A={options_a}", flush=True)
    print(f"RP6_BLS_OPTIONS_B={options_b}", flush=True)
    version = qemu_version()
    limit = timeout_seconds()
    seconds_a = boot_until_marker(
        raw, "a", kernel_a, options_a, "rp6os-a.conf", accel, out / "serial-a.log", limit
    )
    names_a = entry_names(raw, scratch)
    if "rp6os-a.conf" not in names_a or "rp6os-a+3.conf" in names_a:
        die(f"slot A bless left {sorted(names_a)}")
    diag_a = check_diag_logs(raw, scratch, "a", out)
    seconds_b = boot_until_marker(
        slot_b_image, "b", kernel_b, options_b, "none", accel, out / "serial-b.log", limit
    )
    names_b = entry_names(slot_b_image, scratch)
    if "rp6os-a+0-3.conf" not in names_b or "rp6os-b.conf" not in names_b:
        die(f"slot B boot changed the entries to {sorted(names_b)}")
    diag_b = check_diag_logs(slot_b_image, scratch, "b", out)
    excerpt_a = excerpt_of((out / "serial-a.log").read_text(encoding="utf-8", errors="replace"))
    excerpt_b = excerpt_of((out / "serial-b.log").read_text(encoding="utf-8", errors="replace"))
    missing_a = chain_gap(excerpt_a, "a", options_a, "rp6os-a.conf")
    missing_b = chain_gap(excerpt_b, "b", options_b, "none")
    if missing_a:
        die(f"slot A serial excerpt is missing {missing_a}\n{excerpt_a}")
    if missing_b:
        die(f"slot B serial excerpt is missing {missing_b}\n{excerpt_b}")
    rows = [
        ("accel", accel),
        ("qemu", version),
        ("machine", "virt,acpi=off"),
        ("slot_a_seconds", f"{seconds_a:.1f}"),
        ("slot_b_seconds", f"{seconds_b:.1f}"),
        ("slot_a_entry", picked_a),
        ("slot_b_entry", picked_b),
        ("slot_a_options", options_a),
        ("slot_b_options", options_b),
        ("slot_a_blessed", "rp6os-a.conf"),
        ("qemu_console", QEMU_CONSOLE),
        ("initrd", "absent"),
        ("marker", "RP6OS_READY"),
        ("diag", "rp6os-logs"),
        ("device_test", "not-run"),
    ]
    summary = "".join(f"{key}={value}\n" for key, value in rows)
    summary += "RP6_QEMU_EXCERPT_A_BEGIN\n" + excerpt_a + "\nRP6_QEMU_EXCERPT_A_END\n"
    summary += "RP6_QEMU_EXCERPT_B_BEGIN\n" + excerpt_b + "\nRP6_QEMU_EXCERPT_B_END\n"
    summary += "RP6_DIAG_INPUT_A_BEGIN\n" + diag_a + "RP6_DIAG_INPUT_A_END\n"
    summary += "RP6_DIAG_INPUT_B_BEGIN\n" + diag_b + "RP6_DIAG_INPUT_B_END\n"
    (out / "qemu-boot.txt").write_text(summary, encoding="utf-8")
    print("RP6_QEMU_BEGIN", flush=True)
    print(summary, end="", flush=True)
    print("RP6_QEMU_END", flush=True)
    print("This boot is QEMU virt. Untested on device.", flush=True)


def self_test() -> None:
    image = Path("/tmp/rp6-os-sd.img")
    kernel = Path("/tmp/Image")
    options = slot_cmdline(load_layout(), "a")
    cmd = qemu_command(image, kernel, qemu_append(options), "tcg")
    assert_command(cmd, options)
    if "accel=tcg" not in cmd[2] or "max" not in cmd:
        die("TCG command drifted")
    kvm = qemu_command(image, kernel, qemu_append(options), "kvm")
    if "accel=kvm" not in kvm[2] or "host" not in kvm:
        die("KVM command drifted")
    try:
        assert_command(cmd + ["-dtb", "/tmp/board.dtb"], options)
    except Fail:
        pass
    else:
        die("assert_command accepted -dtb")
    sample = "\n".join(
        [
            "Linux version 7.4.0-rc6-rp6os (builder@ci)",
            f"Kernel command line: {options} {QEMU_CONSOLE}",
            "OpenRC 0.64.4 is starting up",
            " * Starting rp6-ready ...",
            "RP6OS_READY",
            "RP6OS_SLOT=a",
            "RP6OS_BLESSED=rp6os-a.conf",
        ]
    )
    got = excerpt_of(sample).splitlines()
    if got != sample.splitlines():
        die(f"excerpt dropped a boot line: {got}")
    if not saw_marker(sample, "a", "rp6os-a.conf") or saw_marker(sample, "b", "none"):
        die("marker check drifted")
    if chain_gap(sample, "a", options, "rp6os-a.conf") is not None:
        die("chain check drifted")
    if chain_gap(sample, "b", options, "none") != "RP6OS_READY":
        die("chain check missed a wrong slot")
    ready = (REPO / "boot" / "rp6-ready.initd").read_text(encoding="utf-8")
    if ready.find("poweroff") < ready.find("RP6OS_READY"):
        die("ready service powers off before the marker")
    if "linux,dummy-virt" not in ready:
        die("ready service would power off a non-virt machine")
    ready_body = ready.split("start()", 1)[1]
    if ready_body.find("wait_diag") < 0 or ready_body.find("wait_diag") > ready_body.find("RP6OS_READY"):
        die("ready service does not wait for the diag log before the marker")
    if "/run/rp6-diag/capture-done" not in ready:
        die("ready service does not look for the diag flush flag")

    def input_log(events: int, uinput_line: str, names: tuple[str, ...] = INJECTED_NAMES) -> str:
        lines = [uinput_line, *names, f"capture: ok events={events} seconds=60"]
        return "\n".join(lines) + "\n"

    def expect_input_fail(text: str, needle: str) -> None:
        try:
            assert_input_capture(text, "a")
        except Fail as exc:
            if needle not in str(exc):
                die(f"input failure was {exc}")
        else:
            die(f"input log was accepted ({needle})")

    expect_input_fail(
        "uinput: unavailable\ncapture: ok events=0 seconds=60\n",
        "events=0",
    )
    expect_input_fail(input_log(0, "uinput: injected"), "events=0")
    expect_input_fail(input_log(5, "uinput: unavailable"), "expected uinput injection")
    expect_input_fail(input_log(4, "scan: only"), "expected uinput injection")
    expect_input_fail(
        input_log(12, "uinput: injected", tuple(name for name in INJECTED_NAMES if name != "KEY_POWER press")),
        "KEY_POWER press",
    )
    expect_input_fail("uinput: injected\n" + "\n".join(INJECTED_NAMES) + "\n", "no capture event count")
    assert_input_capture(input_log(12, "uinput: injected"), "a")
    if capture_event_count("noise events=0\ncapture: ok events=3 seconds=1\n") != 3:
        die("capture event count did not use the diag line")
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
