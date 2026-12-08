#!/usr/bin/env python3
"""Assemble the phase 1 GPT SD image.

Inputs are the OpenRC stage-root artifact and the kernel artifact
(Image, qcs8550-retroidpocket-rp6.dtb, rp6-modules.tar.zst). GRUB
arm64-efi comes from the Gentoo binhost package sys-boot/grub, installed
into the stage, and is built from that stage's tree if the package has
no arm64-efi modules. The EFI binary is produced with that grub-mkimage.
grub-install is not used: it probes host disks and can call efibootmgr.

Layout, from build/sd-image.env:

- RP6-ESP, FAT, \\EFI\\BOOT\\BOOTAA64.EFI, grub.cfg, grubenv, and a
  per-slot Image and DTB. One shared kernel file cannot roll back a bad
  kernel. The updater writes the inactive slot's files and leaves the
  other slot's Image and DTB alone. Modules live in the slot's root
  because the kernel loads them after the root is mounted. Both copies
  are this artifact's kernel. P1-9 is what makes them diverge.
- rp6-root-a and rp6-root-b, ext4, the same OpenRC root and the same
  modules. Slot B is not empty: the boot counter's other slot has to be
  a root that can reach userspace. The files that differ are /etc/fstab
  (its own root PARTUUID) and /etc/rp6-os-slot. An empty filesystem would
  be a valid partition and a useless rollback target.
- rp6-data, a 256 MiB ext4 placeholder for the Steam library partition
  in PLATFORM.md. Sizing it for a library would dominate the artifact.
  Growing it is a later write on this card.

The boot entry passes the board DTB with GRUB's devicetree command,
except when SMBIOS type 1 manufacturer is QEMU. See boot/grub.cfg.in.
The stock Pocket 6 UEFI menu is unverified. This script does not launch
QEMU. scripts/qemu_boot.py boots the image. Nothing here has been run
on the Pocket 6.

Outputs stay in $WORK_DIR (default /tmp/rp6-os-sd-image), outside the
git checkout.
"""

from __future__ import annotations

import hashlib
import os
import platform
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from sd_layout import (  # noqa: E402
    AARCH64_MACHINE,
    ARTIFACT_NAME,
    DTB_FILE,
    LAYOUT_PATH,
    MODULES_TAR,
    OPTIONAL_GRUB_MODULES,
    PANEL_COMPATIBLE,
    PE_MACHINE_ARM64,
    RAW_NAME,
    REPO,
    REQUIRED_GRUB_MODULES,
    LayoutError,
    advance_boot,
    assert_partition_table,
    dtb_ok,
    elf_machine,
    image_ok,
    load_layout,
    mib_to_sectors,
    parse_grubenv,
    pe_machine,
    read_partition_table,
    render_grub,
)


class Fail(Exception):
    """The image inputs or the assembly step failed."""


def die(message: str) -> None:
    raise Fail(message)


def run(cmd: list[str], **kwargs) -> subprocess.CompletedProcess[str]:
    print("+ " + " ".join(cmd), flush=True)
    return subprocess.run(cmd, check=False, text=True, **kwargs)


def require(cmd: list[str], **kwargs) -> subprocess.CompletedProcess[str]:
    proc = run(cmd, **kwargs)
    if proc.returncode != 0:
        detail = ""
        if proc.stderr:
            detail = "\n" + proc.stderr.strip()
        if proc.stdout:
            detail += "\n" + proc.stdout.strip()
        die(f"command failed ({proc.returncode}): {cmd[0]}{detail}")
    return proc


def work_dir() -> Path:
    path = Path(os.environ.get("WORK_DIR", "/tmp/rp6-os-sd-image")).resolve()
    if path == REPO or REPO in path.parents or path in REPO.parents:
        die(f"WORK_DIR {path} must stay outside the git checkout")
    path.mkdir(parents=True, exist_ok=True)
    return path


def ensure_root() -> None:
    if os.geteuid() == 0:
        return
    kept = "WORK_DIR,ROOTFS,KERNEL_DIR,RP6_ALLOW_QEMU,RP6_ALLOW_HOST_GRUB,GITHUB_ACTIONS"
    os.execvp("sudo", ["sudo", f"--preserve-env={kept}", sys.executable, *sys.argv])


def host_arm64() -> bool:
    return platform.machine() in {"aarch64", "arm64"}


def allow_host_grub() -> bool:
    if os.environ.get("RP6_ALLOW_HOST_GRUB") != "1":
        return False
    if os.environ.get("GITHUB_ACTIONS") == "true":
        die("RP6_ALLOW_HOST_GRUB is refused on GitHub Actions")
    return True


def sha256_file(path: Path) -> str:
    hasher = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def load_inputs(work: Path) -> dict[str, str]:
    found: dict[str, str] = {}
    pin = work / "inputs.env"
    if pin.is_file():
        for raw in pin.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            found[key] = value
    for key in ("ROOTFS", "KERNEL_DIR"):
        if os.environ.get(key):
            found[key] = os.environ[key]
    if "ROOTFS" not in found or "KERNEL_DIR" not in found:
        die("ROOTFS and KERNEL_DIR are required (fetch_image_inputs.py writes them)")
    return found


def unpack_tar_zst(archive: Path, dest: Path) -> None:
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    print(f"unpack {archive}", flush=True)
    zstd = subprocess.Popen(["zstd", "-dc", "-q", str(archive)], stdout=subprocess.PIPE)
    assert zstd.stdout is not None
    tar = subprocess.run(
        ["tar", "-C", str(dest), "-x", "--numeric-owner"],
        stdin=zstd.stdout,
        check=False,
    )
    zstd.stdout.close()
    zcode = zstd.wait()
    if tar.returncode != 0 or zcode != 0:
        die(f"unpack failed tar={tar.returncode} zstd={zcode}")


def install_modules(root: Path, archive: Path, scratch: Path) -> str:
    unpack = scratch / "modules"
    unpack_tar_zst(archive, unpack)
    modules = unpack / "lib" / "modules"
    if not modules.is_dir():
        die("modules tarball has no lib/modules")
    releases = [path for path in modules.iterdir() if path.is_dir()]
    if len(releases) != 1:
        die(f"modules tarball has {len(releases)} releases")
    release = releases[0].name
    if not release.endswith("-rp6os"):
        die(f"module release {release} does not end with -rp6os")
    if (releases[0] / "build").exists() or (releases[0] / "source").exists():
        die("modules tarball still has a build or source symlink")
    target = root / "usr" / "lib" / "modules" / release
    if target.exists():
        die(f"root already has {target.relative_to(root)}")
    shutil.copytree(releases[0], target, symlinks=True)
    visible = root / "lib" / "modules" / release
    if not visible.is_dir():
        die("merged-usr did not expose lib/modules; the stage layout changed")
    if not (target / "modules.dep").is_file():
        die("modules.dep was not in the tarball")
    shutil.rmtree(unpack)
    return release


def check_kernel_files(kernel: Path) -> tuple[Path, Path, Path]:
    image = kernel / "Image"
    dtb = kernel / DTB_FILE
    modules = kernel / MODULES_TAR
    for path in (image, dtb, modules):
        if not path.is_file():
            die(f"kernel dir is missing {path.name}")
    image_blob = image.read_bytes()
    dtb_blob = dtb.read_bytes()
    if not image_ok(image_blob):
        die("Image failed the arm64 Image check")
    if not dtb_ok(dtb_blob):
        die("DTB failed the FDT and panel-compatible check")
    if b"vtdr6130,rp6" in dtb_blob:
        die("DTB contains ROCKNIX's panel compatible")
    return image, dtb, modules


class Mounts:
    def __init__(self) -> None:
        self.paths: list[Path] = []

    def add(self, source: str, target: Path, options: list[str]) -> None:
        target.mkdir(parents=True, exist_ok=True)
        require(["mount", *options, source, str(target)])
        self.paths.append(target)

    def close(self) -> None:
        for path in reversed(self.paths):
            proc = subprocess.run(["umount", str(path)], check=False, text=True, capture_output=True)
            if proc.returncode != 0:
                subprocess.run(["umount", "-l", str(path)], check=False)
        self.paths.clear()


def save_resolv(root: Path) -> tuple[str, bytes | str] | None:
    resolv = root / "etc" / "resolv.conf"
    if resolv.is_symlink():
        return ("symlink", os.readlink(resolv))
    if resolv.is_file():
        return ("file", resolv.read_bytes())
    return None


def restore_resolv(root: Path, saved: tuple[str, bytes | str] | None) -> None:
    resolv = root / "etc" / "resolv.conf"
    if resolv.is_symlink() or resolv.exists():
        resolv.unlink()
    if saved is None:
        return
    kind, payload = saved
    if kind == "symlink":
        resolv.symlink_to(str(payload))
    else:
        resolv.write_bytes(payload)  # type: ignore[arg-type]


def open_chroot(root: Path, qemu: bool) -> Mounts:
    mounts = Mounts()
    mounts.add("proc", root / "proc", ["-t", "proc"])
    mounts.add("sysfs", root / "sys", ["-t", "sysfs"])
    mounts.add("/dev", root / "dev", ["--rbind"])
    if (root / "dev" / "pts").exists():
        mounts.add("devpts", root / "dev" / "pts", ["-t", "devpts"])
    resolv = root / "etc" / "resolv.conf"
    if resolv.is_symlink() or resolv.exists():
        resolv.unlink()
    resolv.write_text(Path("/etc/resolv.conf").read_text(encoding="utf-8"), encoding="utf-8")
    if qemu:
        src = shutil.which("qemu-aarch64-static")
        if src is None or not Path("/proc/sys/fs/binfmt_misc/qemu-aarch64").exists():
            die("RP6_ALLOW_QEMU=1 needs qemu-aarch64-static and a registered binfmt")
        dest = root / "usr" / "bin" / "qemu-aarch64-static"
        shutil.copy2(src, dest)
        dest.chmod(0o755)
        print("RP6_BUILD_ARCH=qemu-user", flush=True)
    else:
        print("RP6_BUILD_ARCH=aarch64", flush=True)
    return mounts


def ensure_binhost(root: Path, uri: str) -> None:
    portage = root / "etc" / "portage"
    portage.mkdir(parents=True, exist_ok=True)
    conf = portage / "binrepos.conf"
    block = f"[gentoo]\npriority = 9999\nsync-uri = {uri}\n"
    if conf.is_dir():
        texts = [path.read_text(encoding="utf-8", errors="replace") for path in conf.glob("*") if path.is_file()]
        if not any("binpackages" in text for text in texts):
            (conf / "rp6-os.conf").write_text(block, encoding="utf-8")
        return
    if conf.is_file():
        text = conf.read_text(encoding="utf-8", errors="replace")
        if "binpackages" not in text:
            conf.write_text(text.rstrip() + "\n" + block, encoding="utf-8")
        return
    conf.mkdir()
    (conf / "rp6-os.conf").write_text(block, encoding="utf-8")


def write_make_conf(root: Path) -> None:
    jobs = str(os.cpu_count() or 1)
    block = "\n".join(
        [
            "",
            "# rp6-os SD image. GRUB is the only package this file adds.",
            'GRUB_PLATFORMS="efi-64"',
            'FEATURES="${FEATURES} getbinpkg -sandbox -usersandbox -userpriv"',
            f'MAKEOPTS="-j{jobs}"',
            "",
        ]
    )
    path = root / "etc" / "portage" / "make.conf"
    if path.is_symlink():
        text = path.read_text(encoding="utf-8")
        path.unlink()
    else:
        text = path.read_text(encoding="utf-8") if path.is_file() else ""
    if "GRUB_PLATFORMS" not in text:
        text += block
    path.write_text(text, encoding="utf-8")


def stream_chroot(root: Path, script: str) -> int:
    print("+ chroot " + script, flush=True)
    proc = subprocess.Popen(
        ["chroot", str(root), "/bin/bash", "-lc", script],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    assert proc.stdout is not None
    for line in proc.stdout:
        sys.stdout.write(line)
        sys.stdout.flush()
    return proc.wait()


def emerge_grub(root: Path) -> str:
    command = (
        "NOCOLOR=1 emerge --getbinpkg --oneshot --verbose --ask=n "
        "--autounmask=n sys-boot/grub"
    )
    code = stream_with_heartbeat(root, command, "sys-boot/grub")
    if code != 0:
        die("emerge --getbinpkg sys-boot/grub failed")
    if grub_modules_present(root):
        return "gentoo-binpkg"
    print("binpkg has no arm64-efi modules; building sys-boot/grub in the stage", flush=True)
    source = (
        "NOCOLOR=1 emerge --getbinpkg=n --usepkg=n --oneshot --verbose --ask=n "
        "--autounmask=n sys-boot/grub"
    )
    code = stream_with_heartbeat(root, source, "sys-boot/grub-source")
    if code != 0 or not grub_modules_present(root):
        die("stage build of sys-boot/grub did not install arm64-efi modules")
    return "stage-source"


def stream_with_heartbeat(root: Path, script: str, label: str) -> int:
    start = time.monotonic()
    stop = threading.Event()

    def beat() -> None:
        while not stop.wait(60):
            print(f"RP6_EMERGE_STILL atom={label} seconds={time.monotonic() - start:.0f}", flush=True)

    thread = threading.Thread(target=beat, daemon=True)
    thread.start()
    code = stream_chroot(root, script)
    stop.set()
    thread.join(timeout=2)
    print(f"RP6_EMERGE_DONE atom={label} seconds={time.monotonic() - start:.1f} exit={code}", flush=True)
    return code


def grub_module_dir(root: Path) -> Path:
    return root / "usr" / "lib" / "grub" / "arm64-efi"


def grub_modules_present(root: Path) -> bool:
    directory = grub_module_dir(root)
    return all((directory / f"{name}.mod").is_file() for name in REQUIRED_GRUB_MODULES)


def omit_portage_tree(root: Path) -> int:
    """Drop the ebuild checkout from the card.

    The snapshot is already recorded in etc/rp6-os-stage-pin and in the
    stage-root artifact. Copying it into both slots fills the CI disk:
    it is about 160k files. The Pocket 6 does not run a compiler.
    """
    repo = root / "var" / "db" / "repos" / "gentoo"
    if not repo.exists() and not repo.is_symlink():
        return 0
    used = du_bytes(repo) if repo.is_dir() and not repo.is_symlink() else 0
    if repo.is_symlink() or repo.is_file():
        repo.unlink()
    elif repo.exists():
        shutil.rmtree(repo)
    repo.mkdir(parents=True)
    note = repo / "OMITTED"
    note.write_text(
        "The Gentoo ebuild tree is not on this card. "
        "The snapshot id is in /etc/rp6-os-stage-pin.\n",
        encoding="utf-8",
    )
    return used


def cleanup_build_debris(root: Path) -> None:
    for rel in (
        "var/tmp/portage",
        "var/cache/distfiles",
        "var/cache/binpkgs",
        "var/cache/binhost",
        "usr/bin/qemu-aarch64-static",
        "tmp",
    ):
        path = root / rel
        if path.is_symlink():
            path.unlink()
            continue
        if rel == "tmp":
            path.mkdir(exist_ok=True)
            for child in path.iterdir():
                if child.is_dir() and not child.is_symlink():
                    shutil.rmtree(child)
                else:
                    child.unlink()
            continue
        if path.is_dir():
            shutil.rmtree(path)
        elif path.exists():
            path.unlink()
    (root / "tmp").mkdir(exist_ok=True)


def resolve_inside(root: Path, rel: str) -> Path | None:
    current = root / rel
    seen: set[Path] = set()
    while current.is_symlink():
        if current in seen:
            return None
        seen.add(current)
        target = Path(os.readlink(current))
        current = (root / target.relative_to("/")) if target.is_absolute() else current.parent / target
    if not current.is_file():
        return None
    try:
        current.resolve().relative_to(root.resolve())
    except ValueError:
        return None
    return current


def require_tool(root: Path, name: str) -> Path:
    for rel in (f"usr/bin/{name}", f"usr/sbin/{name}", f"bin/{name}", f"sbin/{name}"):
        found = resolve_inside(root, rel)
        if found is None:
            continue
        blob = found.read_bytes()
        if elf_machine(blob) != AARCH64_MACHINE:
            die(f"{rel} is not an aarch64 ELF")
        if len(blob) < 4096:
            die(f"{rel} is too small to be {name}")
        return found
    die(f"root has no {name}")
    return Path()


def du_bytes(path: Path) -> int:
    proc = require(["du", "-sb", str(path)], capture_output=True)
    return int(proc.stdout.split()[0])


def select_modules(directory: Path) -> list[str]:
    missing = [name for name in REQUIRED_GRUB_MODULES if not (directory / f"{name}.mod").is_file()]
    if missing:
        have = sorted(path.name for path in directory.glob("*.mod"))
        die(f"GRUB modules missing {missing}; directory has {have[:40]}")
    chosen = list(REQUIRED_GRUB_MODULES)
    for name in OPTIONAL_GRUB_MODULES:
        if (directory / f"{name}.mod").is_file():
            chosen.append(name)
    return chosen


class GrubInvoker:
    def __init__(self, root: Path, host: bool) -> None:
        self.root = root
        self.host = host
        if host:
            self.moddir = Path("/usr/lib/grub/arm64-efi")
            mkimage = shutil.which("grub-mkimage")
            editenv = shutil.which("grub-editenv")
            if mkimage is None or editenv is None:
                die("host grub-mkimage and grub-editenv are required for RP6_ALLOW_HOST_GRUB")
            self.mkimage = mkimage
            self.editenv = editenv
        else:
            self.moddir = grub_module_dir(root)
            self.mkimage = "grub-mkimage"
            self.editenv = "grub-editenv"
        if not self.moddir.is_dir():
            die(f"GRUB module dir missing: {self.moddir}")

    def _run(self, args: list[str]) -> subprocess.CompletedProcess[str]:
        if self.host:
            return require(args, capture_output=True)
        script = " ".join(args)
        proc = require(["chroot", str(self.root), "/bin/bash", "-lc", script], capture_output=True)
        return proc

    def version(self) -> str:
        proc = self._run([self.mkimage, "--version"])
        text = (proc.stdout or proc.stderr or "").strip()
        return text.splitlines()[0] if text else "unknown"

    def build_efi(self) -> bytes:
        modules = select_modules(self.moddir)
        if self.host:
            out = self.root / "tmp" / "BOOTAA64.EFI"
            out.parent.mkdir(parents=True, exist_ok=True)
            out_arg = str(out)
            mod_arg = str(self.moddir)
        else:
            out = self.root / "tmp" / "BOOTAA64.EFI"
            out_arg = "/tmp/BOOTAA64.EFI"
            mod_arg = "/usr/lib/grub/arm64-efi"
        self._run(
            [
                self.mkimage,
                "-O",
                "arm64-efi",
                "-o",
                out_arg,
                "-p",
                "/EFI/BOOT",
                "-d",
                mod_arg,
                *modules,
            ]
        )
        if not out.is_file():
            die("grub-mkimage did not write BOOTAA64.EFI")
        blob = out.read_bytes()
        if elf_machine(blob) is not None:
            die("BOOTAA64.EFI is an ELF, which is the ABL shape, not GRUB's PE image")
        if pe_machine(blob) != PE_MACHINE_ARM64:
            die("BOOTAA64.EFI is not a PE image for machine 0xAA64")
        if b"GRUB" not in blob:
            die("BOOTAA64.EFI does not contain a GRUB marker")
        if len(blob) < 64 * 1024:
            die("BOOTAA64.EFI is unexpectedly small")
        return blob

    def build_env(self) -> bytes:
        if self.host:
            path = self.root / "tmp" / "grubenv"
            path_arg = str(path)
        else:
            path = self.root / "tmp" / "grubenv"
            path_arg = "/tmp/grubenv"
        self._run([self.editenv, path_arg, "create"])
        self._run([self.editenv, path_arg, "set", "boot_slot=a", "boot_counter=0"])
        blob = path.read_bytes()
        values = parse_grubenv(blob)
        if values.get("boot_slot") != "a" or values.get("boot_counter") != "0":
            die(f"grub-editenv wrote {values}")
        return blob


def _rsync_tail(text: str) -> str:
    lines = (text or "").splitlines()
    return "\n".join(lines[-20:])


def rsync_root(src: Path, dest: Path) -> str:
    excludes = [
        "--exclude=/proc/**",
        "--exclude=/sys/**",
        "--exclude=/run/**",
        "--exclude=/tmp/**",
        "--exclude=/var/tmp/**",
        "--exclude=/var/cache/distfiles/**",
        "--exclude=/var/cache/binpkgs/**",
        "--exclude=/var/cache/binhost/**",
        "--exclude=/usr/bin/qemu-aarch64-static",
    ]
    base = ["rsync", "-aH", "--numeric-ids", *excludes, f"{src}/", f"{dest}/"]
    proc = run(base[:2] + ["-A", "-X", *base[2:]], capture_output=True)
    if proc.returncode == 0:
        return "preserved"
    err = proc.stderr or ""
    if "No space left" in err:
        die(f"rsync filled the disk\n{_rsync_tail(err)}")
    print("rsync could not copy xattrs; copying without them", flush=True)
    print(_rsync_tail(err), flush=True)
    proc = run(base, capture_output=True)
    if proc.returncode != 0:
        die(f"rsync failed ({proc.returncode})\n{_rsync_tail(proc.stderr or '')}")
    return "no-xattrs"


def install_ready_service(root: Path) -> None:
    """OpenRC default-runlevel service that prints RP6OS_READY.

    Both slots are copied from this tree, so the service lands in A and
    B. It reads /etc/rp6-os-slot at boot. That file is written per slot
    after the copy.
    """
    blob = (REPO / "boot" / "rp6-ready.initd").read_bytes()
    text = blob.decode("utf-8")
    if "RP6OS_READY" not in text or "linux,dummy-virt" not in text:
        die("boot/rp6-ready.initd is missing the marker or the virt check")
    if text.find("poweroff") < text.find("RP6OS_READY"):
        die("ready marker is printed after poweroff")
    init_dir = root / "etc" / "init.d"
    runlevel = root / "etc" / "runlevels" / "default"
    if not init_dir.is_dir() or not runlevel.is_dir():
        die("stage has no OpenRC default runlevel")
    dest = init_dir / "rp6-ready"
    dest.write_bytes(blob)
    dest.chmod(0o755)
    link = runlevel / "rp6-ready"
    if link.is_symlink() or link.exists():
        link.unlink()
    link.symlink_to("/etc/init.d/rp6-ready")


def fstab_text(root_partuuid: str, layout: dict[str, str]) -> str:
    rows = [
        f"PARTUUID={root_partuuid}  /  ext4  defaults  0  1",
        f"PARTUUID={layout['ESP_PARTUUID']}  /boot/efi  vfat  defaults,umask=0077,nofail  0  2",
        f"PARTUUID={layout['DATA_PARTUUID']}  /var/lib/rp6/data  ext4  defaults,nofail  0  2",
        "",
    ]
    return "\n".join(rows)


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
    # disappear before mkfs opens it.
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


def free_bytes(path: Path) -> int:
    stats = os.statvfs(path)
    return stats.f_bavail * stats.f_frsize


def assemble(work: Path, layout: dict[str, str], inputs: dict[str, str]) -> None:
    for tool in ("sfdisk", "mkfs.ext4", "mkfs.vfat", "rsync", "zstd", "du", "losetup", "tar"):
        if shutil.which(tool) is None:
            die(f"{tool} is not installed")
    rootfs = Path(inputs["ROOTFS"]).resolve()
    kernel_dir = Path(inputs["KERNEL_DIR"]).resolve()
    if not rootfs.is_file():
        die(f"ROOTFS {rootfs} is not a file")
    image_path, dtb_path, modules_path = check_kernel_files(kernel_dir)
    out = work / "out"
    scratch = work / "scratch"
    root = work / "root"
    if out.exists():
        shutil.rmtree(out)
    if scratch.exists():
        shutil.rmtree(scratch)
    out.mkdir(parents=True)
    scratch.mkdir()
    unpack_tar_zst(rootfs, root)
    pin = root / "etc" / "rp6-os-stage-pin"
    if not pin.is_file() or "init=openrc\n" not in pin.read_text(encoding="utf-8"):
        die("unpacked root is not the OpenRC stage")
    if (root / "usr/lib/systemd/systemd").exists():
        die("unpacked root contains systemd as pid 1")
    release = install_modules(root, modules_path, scratch)
    (root / "boot" / "efi").mkdir(parents=True, exist_ok=True)
    (root / "var" / "lib" / "rp6" / "data").mkdir(parents=True, exist_ok=True)

    host_grub = allow_host_grub()
    qemu = False
    grub_origin = "host-grub-refused-on-ci" if host_grub else ""
    xattrs = ""
    if host_grub:
        print("RP6_ALLOW_HOST_GRUB=1", flush=True)
        grub_origin = "host-mkimage"
    else:
        if not host_arm64():
            if os.environ.get("RP6_ALLOW_QEMU") != "1":
                die("SD image GRUB install needs a native aarch64 host (or RP6_ALLOW_QEMU=1)")
            qemu = True
        saved = save_resolv(root)
        mounts = open_chroot(root, qemu)
        try:
            ensure_binhost(root, layout["BINHOST_URI"])
            write_make_conf(root)
            grub_origin = emerge_grub(root)
        finally:
            mounts.close()
            restore_resolv(root, saved)
    cleanup_build_debris(root)
    portage_omitted = omit_portage_tree(root)
    print(f"omitted portage tree bytes={portage_omitted}", flush=True)
    require_tool(root, "grub-editenv")
    require_tool(root, "grub-mkimage")
    packages = sorted(path.name for path in (root / "var" / "db" / "pkg" / "sys-boot").glob("grub-*"))
    if not host_grub and not packages:
        die("vdb has no sys-boot/grub after emerge")

    used = du_bytes(root)
    # 15% plus 128 MiB. The previous 30% plus 384 MiB, with the ebuild
    # tree still in the root, made the image larger than the runner disk.
    root_bytes = int(used * 1.15) + 128 * 1024 * 1024
    root_bytes += (1024 * 1024) - (root_bytes % (1024 * 1024))
    root_mib = root_bytes // (1024 * 1024)
    root_sectors = mib_to_sectors(root_mib)
    esp_sectors = mib_to_sectors(int(layout["ESP_MIB"]))
    data_sectors = mib_to_sectors(int(layout["DATA_MIB"]))
    specs = [
        (esp_sectors, layout["ESP_TYPE"], layout["ESP_PARTUUID"], layout["ESP_NAME"]),
        (root_sectors, layout["ROOT_TYPE"], layout["ROOT_A_PARTUUID"], layout["ROOT_A_NAME"]),
        (root_sectors, layout["ROOT_TYPE"], layout["ROOT_B_PARTUUID"], layout["ROOT_B_NAME"]),
        (data_sectors, layout["DATA_TYPE"], layout["DATA_PARTUUID"], layout["DATA_NAME"]),
    ]
    cursor = 2048
    lines = [
        "label: gpt",
        f"label-id: {layout['DISK_UUID']}",
        "unit: sectors",
        "sector-size: 512",
        "",
    ]
    for size, type_guid, partuuid, name in specs:
        lines.append(
            f"start={cursor}, size={size}, type={type_guid}, uuid={partuuid}, name={name}"
        )
        cursor += size
    disk_sectors = cursor + 4096
    image = out / RAW_NAME
    require(["truncate", "-s", str(disk_sectors * 512), str(image)])
    script = "\n".join(lines) + "\n"
    proc = run(
        ["sfdisk", "--wipe", "always", "--force", str(image)],
        input=script,
        capture_output=True,
    )
    if proc.returncode != 0:
        die(f"sfdisk failed\n{proc.stdout}\n{proc.stderr}")
    print(proc.stdout, end="", flush=True)

    loop = require(["losetup", "--find", "--show", "--partscan", str(image)], capture_output=True).stdout.strip()
    mounts: list[Path] = []
    try:
        parts = wait_partitions(loop, 4)
        require(
            [
                "mkfs.vfat",
                "-F",
                "32",
                "-n",
                layout["ESP_LABEL"],
                "-i",
                layout["ESP_VOL_ID"],
                parts[0],
            ]
        )
        for device, label, fs_uuid in (
            (parts[1], layout["ROOT_A_LABEL"], layout["ROOT_A_FS_UUID"]),
            (parts[2], layout["ROOT_B_LABEL"], layout["ROOT_B_FS_UUID"]),
            (parts[3], layout["DATA_LABEL"], layout["DATA_FS_UUID"]),
        ):
            require(
                [
                    "mkfs.ext4",
                    "-F",
                    "-L",
                    label,
                    "-U",
                    fs_uuid,
                    "-m",
                    "0",
                    "-b",
                    "4096",
                    device,
                ]
            )
        esp = scratch / "esp"
        slot_a = scratch / "root-a"
        slot_b = scratch / "root-b"
        data = scratch / "data"
        for path in (esp, slot_a, slot_b, data):
            path.mkdir(parents=True)
        require(["mount", "-t", "vfat", "-o", "rw,umask=0000", parts[0], str(esp)])
        mounts.append(esp)
        require(["mount", "-t", "ext4", parts[1], str(slot_a)])
        mounts.append(slot_a)
        require(["mount", "-t", "ext4", parts[2], str(slot_b)])
        mounts.append(slot_b)
        require(["mount", "-t", "ext4", parts[3], str(data)])
        mounts.append(data)
        print("disk before copy", flush=True)
        run(["df", "-h", str(work)])
        install_ready_service(root)
        from session_install import install as install_session

        install_session(root)
        print("copy root slot A", flush=True)
        xattrs = rsync_root(root, slot_a)
        print("copy root slot B", flush=True)
        rsync_root(root, slot_b)
        for dest, partuuid, slot in (
            (slot_a, layout["ROOT_A_PARTUUID"], "a"),
            (slot_b, layout["ROOT_B_PARTUUID"], "b"),
        ):
            fstab = dest / "etc" / "fstab"
            fstab.write_text(fstab_text(partuuid, layout), encoding="utf-8")
            fstab.chmod(0o644)
            marker = dest / "etc" / "rp6-os-slot"
            marker.write_text(slot + "\n", encoding="utf-8")
            marker.chmod(0o644)
        for dest in (slot_a, slot_b):
            if free_bytes(dest) < 64 * 1024 * 1024:
                die(f"{dest.name} has under 64 MiB free after the copy")
        invoker = GrubInvoker(root, host_grub)
        grub_version = invoker.version()
        efi_blob = invoker.build_efi()
        env_blob = invoker.build_env()
        boot = esp / "EFI" / "BOOT"
        boot.mkdir(parents=True)
        (boot / "BOOTAA64.EFI").write_bytes(efi_blob)
        (boot / "grub.cfg").write_text(render_grub(layout), encoding="utf-8")
        (boot / "grubenv").write_bytes(env_blob)
        for slot in ("slot-a", "slot-b"):
            slot_dir = esp / slot
            slot_dir.mkdir()
            shutil.copyfile(image_path, slot_dir / "Image")
            shutil.copyfile(dtb_path, slot_dir / layout["DTB_NAME"])
        module_source = Path("/usr/lib/grub/arm64-efi") if host_grub else grub_module_dir(root)
        shutil.copytree(module_source, boot / "arm64-efi", symlinks=False)
        read_back = (boot / "grubenv").read_bytes()
        if read_back != env_blob:
            die("ESP grubenv readback differs from grub-editenv output")
        if (boot / "grub.cfg").read_text(encoding="utf-8") != render_grub(layout):
            die("ESP grub.cfg readback differs from the rendered template")
        if (boot / "BOOTAA64.EFI").read_bytes() != efi_blob:
            die("ESP BOOTAA64.EFI readback differs")
        if PANEL_COMPATIBLE not in (esp / "slot-a" / layout["DTB_NAME"]).read_bytes():
            die("ESP DTB readback lost the panel compatible")
        if free_bytes(esp) < 8 * 1024 * 1024:
            die("ESP has under 8 MiB free")
        names = {path.name for path in data.iterdir()}
        if names - {"lost+found"}:
            die(f"data partition is not an empty filesystem: {sorted(names)}")
        subprocess.run(["sync"], check=False)
    finally:
        failed_mount = ""
        for mount in reversed(mounts):
            subprocess.run(["sync"], check=False)
            proc = subprocess.run(["umount", str(mount)], check=False)
            if proc.returncode != 0:
                subprocess.run(["umount", "-l", str(mount)], check=False)
                failed_mount = str(mount)
        if loop:
            detached = subprocess.run(["losetup", "-d", loop], check=False)
            if detached.returncode != 0:
                time.sleep(0.5)
                detached = subprocess.run(["losetup", "-d", loop], check=False)
                if detached.returncode != 0:
                    failed_mount = failed_mount or loop
        if failed_mount:
            die(f"umount or detach failed: {failed_mount}")

    try:
        assert_partition_table(read_partition_table(image), layout)
    except LayoutError as exc:
        raw = run(["sfdisk", "--json", str(image)], capture_output=True)
        die(f"{exc}\n{raw.stdout}")
    listing = require(["sfdisk", "-l", str(image)], capture_output=True)
    dump = require(["sfdisk", "--dump", str(image)], capture_output=True)
    (out / "partition-table.txt").write_text(listing.stdout + "\n" + dump.stdout, encoding="utf-8")
    print(listing.stdout, end="", flush=True)

    if root.exists():
        shutil.rmtree(root)
    if scratch.exists():
        shutil.rmtree(scratch)

    with image.open("rb") as handle:
        os.fsync(handle.fileno())
    raw_bytes = image.stat().st_size
    raw_sha = sha256_file(image)
    zst = out / ARTIFACT_NAME
    require(["zstd", "-q", "-T0", "-6", "-f", "-o", str(zst), str(image)])
    zst_bytes = zst.stat().st_size
    zst_sha = sha256_file(zst)
    (out / f"{ARTIFACT_NAME}.sha256").write_text(f"{zst_sha}  {ARTIFACT_NAME}\n", encoding="utf-8")
    grub_pkg = packages[0] if packages else "not-in-vdb"
    rows = [
        ("artifact", ARTIFACT_NAME),
        ("artifact_bytes", str(zst_bytes)),
        ("artifact_sha256", zst_sha),
        ("image_file", RAW_NAME),
        ("image_bytes", str(raw_bytes)),
        ("image_sha256", raw_sha),
        ("disk_uuid", layout["DISK_UUID"]),
        ("esp_mib", layout["ESP_MIB"]),
        ("root_mib", str(root_mib)),
        ("data_mib", layout["DATA_MIB"]),
        ("root_used_bytes", str(used)),
        ("portage_tree", "omitted"),
        ("portage_tree_bytes", str(portage_omitted)),
        ("kernel_release", release),
        ("image_sha256_input", sha256_file(image_path)),
        ("dtb_sha256_input", sha256_file(dtb_path)),
        ("modules_sha256_input", sha256_file(modules_path)),
        ("rootfs_sha256_input", sha256_file(rootfs)),
        ("grub_origin", grub_origin),
        ("grub_package", grub_pkg),
        ("grub_version", grub_version),
        ("grub_signature", "stage-binrepos-conf"),
        ("xattrs", xattrs or "n/a"),
        ("kernel_placement", "per-slot-on-esp"),
        ("slot_b", "same-rootfs-and-modules"),
        ("data_partition", "placeholder-256MiB"),
        ("dtb_method", "board-devicetree-unless-smbios-qemu"),
        ("kernel_cmdline_dtb", "absent"),
        ("qemu_console", "ttyAMA0"),
        ("ready_service", "rp6-ready"),
        ("stock_uefi_menu", "unverified"),
        ("qemu", "qemu-boot-job"),
        ("device_test", "not-run"),
        ("stage_run", inputs.get("STAGE_RUN", "")),
        ("kernel_run", inputs.get("KERNEL_RUN", "")),
    ]
    text = "".join(f"{key}={value}\n" for key, value in rows)
    (out / "sd-image-manifest.txt").write_text(text, encoding="utf-8")
    print("RP6_SD_IMAGE_BEGIN", flush=True)
    print(text, end="", flush=True)
    print("RP6_SD_IMAGE_END", flush=True)
    print(
        "QEMU boot is scripts/qemu_boot.py in the qemu-boot job. "
        "This build does not boot the image. Untested on device.",
        flush=True,
    )
    # The script re-execs through sudo. Later workflow steps run as the
    # runner user and cannot delete files in a root-owned directory.
    uid = os.environ.get("SUDO_UID")
    gid = os.environ.get("SUDO_GID")
    if uid and gid:
        for current, dirnames, filenames in os.walk(out):
            os.chown(current, int(uid), int(gid))
            for name in dirnames + filenames:
                os.chown(os.path.join(current, name), int(uid), int(gid))


def self_test() -> None:
    layout = load_layout(LAYOUT_PATH)
    cfg = render_grub(layout)
    state = ("a", "0")
    booted: list[tuple[str, str]] = []
    for _ in range(4):
        state = advance_boot(*state)
        booted.append(state)
    if booted != [("a", "1"), ("a", "2"), ("a", "3"), ("b", "0")]:
        die(f"counter transitions {booted}")
    if advance_boot("b", "3") != ("a", "0"):
        die("slot b did not roll back to a")
    if advance_boot("nope", "9") != ("a", "1"):
        die("garbage counter was accepted as a rollback")
    for snippet in (
        'if [ "$boot_counter" = "3" ]; then',
        'elif [ "$boot_counter" = "0" ]; then',
        "set boot_counter=1",
        "set boot_counter=2",
        "set boot_counter=3",
        "devicetree $slot_dtb",
        "linux $slot_linux root=PARTUUID=$slot_uuid rootfstype=ext4 rootwait",
        "/slot-a/Image",
        "/slot-b/" + layout["DTB_NAME"],
        "smbios --type 1 --get-string 4 --set machine_vendor",
        'if [ "$machine_vendor" = "QEMU" ]; then',
        "set rp6_dtb=board",
        "console=ttyAMA0",
        'echo "RP6_GRUB vendor=$machine_vendor path=$rp6_dtb slot=$boot_slot"',
    ):
        if snippet not in cfg:
            die(f"rendered grub.cfg is missing {snippet}")
    branches = cfg.split('if [ "$rp6_dtb" = "firmware" ]; then', 1)[-1]
    virt_branch, device_branch = branches.split("else", 1)
    if "devicetree" in virt_branch or "console=ttyAMA0" not in virt_branch:
        die("virt branch does not keep the firmware DTB and the PL011 console")
    if "devicetree $slot_dtb" not in device_branch or "console=" in device_branch.split("devicetree", 1)[0]:
        die("device branch does not load the board DTB with an unset console")
    commands = "\n".join(line.strip() for line in cfg.splitlines() if line.strip() and not line.strip().startswith("#"))
    if re.search(r"(^|\s)dtb=", commands) or "fastboot" in commands.casefold():
        die("rendered grub.cfg commands carry dtb= or fastboot")
    env = bytearray(b"#" * 1024)
    sig = b"# GRUB Environment Block\n"
    warning = b"# WARNING: Do not edit this file by tools other than grub-editenv!!!\n"
    rest = sig + warning + b"boot_slot=a\nboot_counter=0\n"
    env[: len(rest)] = rest
    parsed = parse_grubenv(bytes(env))
    if parsed != {"boot_slot": "a", "boot_counter": "0"}:
        die(f"grubenv parse {parsed}")
    pe = bytearray(256)
    pe[:2] = b"MZ"
    pe[0x3C:0x40] = (0x80).to_bytes(4, "little")
    pe[0x80:0x84] = b"PE\0\0"
    pe[0x84:0x86] = PE_MACHINE_ARM64.to_bytes(2, "little")
    if pe_machine(bytes(pe)) != PE_MACHINE_ARM64:
        die("PE parser missed arm64")
    elf = bytearray(64)
    elf[:4] = b"\x7fELF"
    elf[4] = 2
    elf[5] = 1
    elf[18:20] = AARCH64_MACHINE.to_bytes(2, "little")
    if elf_machine(bytes(elf)) != AARCH64_MACHINE:
        die("ELF parser missed aarch64")
    if image_ok(b"ARM\x64" + b"\0" * 100):
        die("short Image was accepted")
    blob = bytearray(8 * 1024 * 1024)
    blob[0x38:0x3C] = b"ARM\x64"
    if not image_ok(bytes(blob)):
        die("Image magic was rejected")
    dtb = b"\xd0\x0d\xfe\xed" + b"\0" * 80 + PANEL_COMPATIBLE
    if not dtb_ok(dtb):
        die("DTB check rejected a synthetic FDT")
    ready = (REPO / "boot" / "rp6-ready.initd").read_text(encoding="utf-8")
    if "RP6OS_READY" not in ready or "linux,dummy-virt" not in ready:
        die("ready service drifted")
    if ready.find("poweroff") < ready.find("RP6OS_READY"):
        die("ready service powers off before the marker")
    if "fastboot" in ready.casefold():
        die("ready service names fastboot")
    workflow = (REPO / ".github" / "workflows" / "sd-image.yml").read_text(encoding="utf-8")
    if "fastboot" in workflow.casefold():
        die("sd-image workflow names fastboot")
    if "qemu-boot:" not in workflow or "scripts/qemu_boot.py" not in workflow:
        die("sd-image workflow does not boot the image")
    session = (REPO / "boot" / "rp6-session-user").read_text(encoding="utf-8")
    if "gamescope -e -- steam -gamepadui" not in session or "--backend headless" not in session:
        die("session command drifted")
    if "fastboot" in (REPO / "boot" / "rp6-session.initd").read_text(encoding="utf-8").casefold():
        die("session service names fastboot")
    print("self-test ok", flush=True)


def main() -> int:
    try:
        self_test()
        if "--self-test" in sys.argv[1:]:
            return 0
        ensure_root()
        layout = load_layout()
        work = work_dir()
        assemble(work, layout, load_inputs(work))
    except (Fail, LayoutError) as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
