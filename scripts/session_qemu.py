#!/usr/bin/env python3
"""Boot a root with gamescope in QEMU virt and require RP6OS_SESSION_LAUNCH.

This is not the SD card's OpenABL path. scripts/qemu_boot.py reads the
BLS entries on that image and boots the same kernel and command line,
looking for RP6OS_READY. Here the
kernel Image is passed to qemu-system-aarch64 -kernel because the proof
is the OpenRC session, not the bootloader. The accelerator is KVM when
/dev/kvm works and TCG otherwise. GitHub's arm64 runner has no kvm, so
CI is TCG.

The nested client is gamescope's headless backend (gamescope 3.17.1:
"--backend headless" is "no window, no DRM output"). SwiftShader is the
Vulkan ICD. Steam is not downloaded. Nothing here has been run on the
Pocket 6.
"""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from fetch_image_inputs import download, list_runs, select_run  # noqa: E402
from sd_layout import KERNEL_ARTIFACT, REPO  # noqa: E402
from session_install import install as install_session  # noqa: E402

DEFAULT_TIMEOUT = 20 * 60


class Fail(Exception):
    pass


def die(message: str) -> None:
    raise Fail(message)


def run(cmd: list[str], **kwargs) -> subprocess.CompletedProcess[str]:
    print("+ " + " ".join(cmd), flush=True)
    return subprocess.run(cmd, check=False, text=True, **kwargs)


def work_dir() -> Path:
    path = Path(os.environ.get("WORK_DIR", "/tmp/rp6-os-session")).resolve()
    if path == REPO or REPO in path.parents or path in REPO.parents:
        die(f"WORK_DIR {path} must stay outside the git checkout")
    path.mkdir(parents=True, exist_ok=True)
    return path


def ensure_root() -> None:
    if os.geteuid() == 0:
        return
    kept = "WORK_DIR,BINHOST_DIR,ROOTFS,KERNEL_DIR,GH_TOKEN,GITHUB_REPOSITORY,RP6_SESSION_TIMEOUT,QEMU_LAVAPIPE_DIR"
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


def kvm_available() -> bool:
    node = Path("/dev/kvm")
    return node.exists() and os.access(node, os.R_OK | os.W_OK)


def accel_name() -> str:
    return "kvm" if kvm_available() else "tcg"


def timeout_seconds() -> int:
    raw = os.environ.get("RP6_SESSION_TIMEOUT", str(DEFAULT_TIMEOUT))
    if not raw.isdigit() or int(raw) < 30:
        die(f"RP6_SESSION_TIMEOUT is {raw}")
    return int(raw)


def qemu_command(image: Path, kernel: Path, accel: str) -> list[str]:
    cpu = "host" if accel == "kvm" else "max"
    return [
        "qemu-system-aarch64",
        "-machine",
        f"virt,acpi=off,gic-version=3,accel={accel}",
        "-cpu",
        cpu,
        "-m",
        "3072",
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
        "root=/dev/vda rw rootwait console=ttyAMA0",
        "-drive",
        f"if=virtio,format=raw,file={image}",
    ]


def assert_command(cmd: list[str]) -> None:
    if cmd[0] != "qemu-system-aarch64":
        die("session QEMU binary drifted")
    text = " ".join(cmd)
    for needle in ("virt,acpi=off", "accel=tcg", "console=ttyAMA0", "root=/dev/vda"):
        if needle not in text and not (needle == "accel=tcg" and "accel=kvm" in text):
            die(f"session QEMU command is missing {needle}")
    for banned in ("qcs8550", "fastboot", "-dtb"):
        if banned in cmd or banned in text:
            die(f"session QEMU command carries {banned}")


def enable_boot_service(root: Path, name: str) -> None:
    script = root / "etc" / "init.d" / name
    if not script.is_file():
        die(f"no /etc/init.d/{name} after package install")
    link = root / "etc" / "runlevels" / "boot" / name
    if name == "rp6-ready":
        link = root / "etc" / "runlevels" / "default" / name
    if link.is_symlink() or link.exists():
        link.unlink()
    link.symlink_to(f"/etc/init.d/{name}")


def install_ready(root: Path) -> None:
    dest = root / "etc" / "init.d" / "rp6-ready"
    dest.write_bytes((REPO / "boot" / "rp6-ready.initd").read_bytes())
    dest.chmod(0o755)
    enable_boot_service(root, "rp6-ready")


def prepare_root(root: Path) -> None:
    # session_install links dbus and elogind into the boot runlevel and
    # fails if either init script is missing. This virt boot does not
    # enable them a second time.
    install_session(root)
    install_ready(root)
    (root / "etc" / "fstab").write_text(
        "/dev/vda / ext4 defaults 0 1\ntmpfs /tmp tmpfs defaults 0 0\n",
        encoding="utf-8",
    )


def du_bytes(path: Path) -> int:
    proc = run(["du", "-sb", str(path)], capture_output=True)
    if proc.returncode != 0:
        die(f"du failed\n{proc.stderr}")
    return int(proc.stdout.split()[0])


def pack_root(root: Path, image: Path, scratch: Path) -> None:
    used = du_bytes(root)
    # repos and distfiles are excluded below. 20% plus 256 MiB for the journal.
    size = int(used * 1.2) + 256 * 1024 * 1024
    size += (1024 * 1024) - (size % (1024 * 1024))
    if image.exists():
        image.unlink()
    run(["truncate", "-s", str(size), str(image)])
    proc = run(["mkfs.ext4", "-F", "-L", "rp6-session", str(image)], capture_output=True)
    if proc.returncode != 0:
        die(f"mkfs.ext4 failed\n{proc.stderr}")
    mount = scratch / "mnt"
    if mount.exists():
        subprocess.run(["umount", str(mount)], check=False)
        shutil.rmtree(mount, ignore_errors=True)
    mount.mkdir()
    proc = run(["mount", "-o", "loop", str(image), str(mount)])
    if proc.returncode != 0:
        die("mount of the session image failed")
    try:
        excludes = [
            "--exclude=/proc/**",
            "--exclude=/sys/**",
            "--exclude=/dev/**",
            "--exclude=/run/**",
            "--exclude=/tmp/**",
            "--exclude=/var/db/repos/**",
            "--exclude=/var/cache/distfiles/**",
            "--exclude=/var/cache/binpkgs/**",
            "--exclude=/var/tmp/**",
            "--exclude=/usr/bin/qemu-aarch64-static",
        ]
        proc = run(["rsync", "-aH", "--numeric-ids", *excludes, f"{root}/", f"{mount}/"], capture_output=True)
        if proc.returncode != 0:
            die(f"rsync into the session image failed\n{proc.stderr}")
    finally:
        subprocess.run(["umount", str(mount)], check=False)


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


def boot(image: Path, kernel: Path, accel: str, log_path: Path, timeout: int) -> str:
    cmd = qemu_command(image, kernel, accel)
    if accel == "tcg":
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
    next_beat = start + 30
    try:
        while True:
            now = time.monotonic()
            chunk = read_some(fd)
            if chunk:
                data.extend(chunk)
                text = data.decode("utf-8", "replace")
                if "Kernel panic" in text or "Attempted to kill init" in text:
                    break
                if marker_at is None and "RP6OS_SESSION_UP" in text:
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
                print(f"RP6_SESSION_WAIT seconds={now - start:.0f}", flush=True)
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
    return data.decode("utf-8", "replace")


def require_session(text: str, log_path: Path) -> None:
    """QEMU proves launch, not a finished composite.

    Lavapipe advertises the extensions gamescope asks for and is selected
    as the physical device. Exporting that image then fails with
    VK_ERROR_OUT_OF_DEVICE_MEMORY, and gamescope aborts before the nested
    client. The marker is printed before gamescope's backend init. The
    gamescope log has to show the headless backend. Full compositing is
    untested until the device runs Turnip.
    """
    tail = "\n".join(text.replace("\r", "").splitlines()[-80:])
    if "RP6OS_SESSION_LAUNCH" not in text:
        die(f"session missed RP6OS_SESSION_LAUNCH\n{tail}\nlog={log_path}")
    if "steam -gamepadui" not in text:
        die(f"session did not record steam -gamepadui\n{tail}\nlog={log_path}")
    if "Creating headless backend" not in text and "headless backend" not in text:
        die(f"gamescope log has no headless backend\n{tail}\nlog={log_path}")
    if "RP6OS_SESSION_START" not in text:
        die("session launch appeared without RP6OS_SESSION_START")
    if "RP6OS_SESSION_FAIL" in text:
        die("session reported RP6OS_SESSION_FAIL")


def fetch_kernel(work: Path) -> Path:
    raw = os.environ.get("KERNEL_DIR", "")
    if raw:
        image = Path(raw).resolve() / "Image"
        if not image.is_file():
            die(f"KERNEL_DIR has no Image at {image}")
        return image
    run_info = select_run(list_runs("kernel.yml"))
    dest = work / "in" / "kernel"
    download(int(run_info["databaseId"]), KERNEL_ARTIFACT, dest)
    image = dest / "Image"
    if not image.is_file():
        die("kernel artifact has no Image")
    return image


def emerge_binpkgs(work: Path) -> Path:
    lavapipe = os.environ.get("QEMU_LAVAPIPE_DIR", "").strip()
    if not lavapipe:
        die("QEMU_LAVAPIPE_DIR is not set")
    env = os.environ.copy()
    env["WORK_DIR"] = str(work)
    env["QEMU_LAVAPIPE_DIR"] = lavapipe
    proc = subprocess.run([sys.executable, str(REPO / "scripts" / "binhost.py"), "install"], env=env)
    if proc.returncode != 0:
        die("binhost install failed before the session boot")
    root = work / "root"
    if not (root / "usr" / "bin" / "gamescope").is_file():
        die("emerge -G did not install /usr/bin/gamescope")
    if not (root / "usr" / "bin" / "FEX").is_file() and not (root / "usr" / "bin" / "FEXInterpreter").is_file():
        # The FEX package installs FEX and FEXInterpreter. Accept either name.
        found = list((root / "usr" / "bin").glob("FEX*"))
        if not found:
            die("emerge -G did not install FEX")
    icds = list((root / "usr" / "share" / "vulkan" / "icd.d").glob("lvp_icd*.json"))
    if not icds:
        die("emerge -G did not install the lavapipe ICD")
    return root


def prove(work: Path) -> None:
    for tool in ("truncate", "mkfs.ext4", "rsync", "qemu-system-aarch64"):
        if shutil.which(tool) is None:
            die(f"{tool} is not installed")
    root = emerge_binpkgs(work)
    prepare_root(root)
    kernel = fetch_kernel(work)
    scratch = work / "scratch"
    scratch.mkdir(parents=True, exist_ok=True)
    image = work / "session-root.img"
    pack_root(root, image, scratch)
    accel = accel_name()
    print(f"RP6_SESSION_ACCEL={accel}", flush=True)
    out = work / "out"
    out.mkdir(parents=True, exist_ok=True)
    log_path = out / "serial.log"
    text = boot(image, kernel, accel, log_path, timeout_seconds())
    require_session(text, log_path)
    summary = "\n".join(
        [
            f"accel={accel}",
            "machine=virt,acpi=off",
            "backend=headless",
            "marker=RP6OS_SESSION_LAUNCH",
            "composite=untested-until-turnip",
            "steam_download=skipped",
            "device_test=not-run",
            "This boot is QEMU virt. Untested on device.",
            "",
        ]
    )
    (out / "session-qemu.txt").write_text(summary, encoding="utf-8")
    print("RP6_SESSION_QEMU_BEGIN", flush=True)
    print(summary, end="", flush=True)
    interesting = [
        line
        for line in text.replace("\r", "").splitlines()
        if any(needle in line for needle in ("RP6OS_", "gamescope", "OpenRC", "elogind", "headless"))
    ]
    print("\n".join(interesting[-40:]), flush=True)
    print("RP6_SESSION_QEMU_END", flush=True)


def self_test() -> None:
    cmd = qemu_command(Path("/tmp/session.img"), Path("/tmp/Image"), "tcg")
    assert_command(cmd)
    user = (REPO / "boot" / "rp6-session-user").read_text(encoding="utf-8")
    if "-e -- steam -gamepadui" not in user:
        die("device command drifted")
    if "--backend headless" not in user:
        die("headless backend drifted")
    if "--force-orientation right" not in user or "-w 1920 -h 1080" not in user:
        die("panel orientation flags drifted")
    if "rp6-turnip-proof" not in user:
        die("offline session does not launch the turnip proof")
    if "-steamos3 -steampal -steamdeck" not in user or "-cef-enable-remote-debugging" not in user:
        die("device steam command dropped Deck flags or CEF debugging")
    if "rp6-online-bootstrap" not in user or "/usr/bin/retroarch" not in user:
        die("session has no online bootstrap or RetroArch fallback")
    head = user.index("--backend headless")
    if user.index("rp6-online-bootstrap") < user.index("exit $?", head):
        die("online bootstrap runs on the QEMU path")
    if "rp6-wifi-wizard" not in user or "RP6OS_WIFI_SKIP" not in user:
        die("session does not skip or run the Wi-Fi wizard")
    if "RP6OS_PIPEWIRE_START" not in user:
        die("session does not start pipewire")
    init = (REPO / "boot" / "rp6-session.initd").read_text(encoding="utf-8")
    if "need dbus elogind" not in init:
        die("session service does not need dbus and elogind")
    if "RP6OS_SESSION_DEFERRED" not in init or "agetty --autologin gamer" not in init:
        die("session service drifted")
    if "RP6OS_SESSION_QEMU_SU" not in init:
        die("qemu virt still waits on tty1")
    if "fastboot" in init.casefold() or "fastboot" in user.casefold():
        die("session names fastboot")
    print("session-qemu self-test ok", flush=True)


def main() -> int:
    out: Path | None = None
    try:
        self_test()
        if "--self-test" in sys.argv[1:]:
            return 0
        ensure_root()
        work = work_dir()
        out = work / "out"
        prove(work)
    except Fail as exc:
        print(exc, file=sys.stderr)
        return 1
    finally:
        if out is not None:
            give_back(out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
