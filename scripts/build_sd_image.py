#!/usr/bin/env python3
"""Assemble the phase 1 MBR SD image.

Inputs are the OpenRC stage-root artifact and the kernel artifact
(Image, qcs8550-retroidpocket-rp6.dtb, rp6-modules.tar.zst). OpenABL
1.2 boots Boot Loader Specification Type #1 entries from the ESP. This
script does not build GRUB and does not write EFI/BOOT/BOOTAA64.EFI.
QEMU does not run OpenABL. scripts/qemu_boot.py reads those entries and
boots the same kernel and command line with -kernel.

Layout, from build/sd-image.env:

- RP6-ESP, FAT. loader/loader.conf, loader/entries/rp6os-a+3.conf,
  loader/entries/rp6os-b.conf, a per-slot Image, and one DTB at
  dtbs/qcom/qcs8550-retroidpocket-rp6.dtb. The entries have no
  devicetree key: OpenABL's Device model menu picks that DTB by its
  model string. One shared kernel file cannot roll back a bad kernel.
  Modules live in the slot's root. Both copies are this artifact's
  kernel. P1-9 is what makes them diverge.
- rp6-root-a and rp6-root-b, ext4, the same OpenRC root and the same
  modules. Slot B is not empty: once slot A's tries are gone, the other
  slot has to be a root that can reach userspace. The files that differ
  are /etc/fstab (its own root PARTUUID) and /etc/rp6-os-slot.
  The PARTUUID is the MBR disk signature plus the partition number.
- rp6-data, a 256 MiB ext4 placeholder for the Steam library partition
  in PLATFORM.md. Sizing it for a library would dominate the artifact.
  Growing it is a later write on this card.

Nothing here has been run on the Pocket 6. Outputs stay in $WORK_DIR
(default /tmp/rp6-os-sd-image), outside the git checkout.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from sd_layout import (  # noqa: E402
    ARTIFACT_NAME,
    DTB_FILE,
    DTB_REL,
    LAYOUT_PATH,
    LOADER_CONF,
    MODEL_NAME,
    MODULES_TAR,
    PANEL_COMPATIBLE,
    RAW_NAME,
    REPO,
    LayoutError,
    assert_partition_table,
    bump_counter,
    counted_name,
    dtb_ok,
    image_ok,
    FBCON_ROTATE,
    load_layout,
    mbr_partuuid,
    mib_to_sectors,
    parse_entry,
    pick_filename,
    read_partition_table,
    render_entry,
    render_loader_conf,
    split_counter,
    stock_entries,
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
    kept = "WORK_DIR,ROOTFS,KERNEL_DIR"
    os.execvp("sudo", ["sudo", f"--preserve-env={kept}", sys.executable, *sys.argv])


def sha256_file(path: Path) -> str:
    hasher = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


PROVENANCE = (
    "INPUT_SHA",
    "STAGE_RUN",
    "STAGE_RUN_ID",
    "STAGE_SHA",
    "STAGE_SELECT",
    "KERNEL_RUN",
    "KERNEL_RUN_ID",
    "KERNEL_SHA",
    "KERNEL_SELECT",
    "BINHOST_RUN",
    "BINHOST_RUN_ID",
    "BINHOST_SHA",
    "BINHOST_SELECT",
)


def check_provenance(found: dict[str, str]) -> None:
    missing = [key for key in PROVENANCE if not found.get(key)]
    if missing:
        die(f"inputs.env is missing {', '.join(missing)}")
    target = found["INPUT_SHA"]
    for label, select_key, sha_key in (
        ("stage", "STAGE_SELECT", "STAGE_SHA"),
        ("kernel", "KERNEL_SELECT", "KERNEL_SHA"),
        ("binhost", "BINHOST_SELECT", "BINHOST_SHA"),
    ):
        select = found[select_key]
        if select not in ("same-sha", "reuse-unchanged"):
            die(f"{select_key} is {select}")
        got = found[sha_key]
        if select == "same-sha" and got != target:
            die(f"{label} was marked same-sha but {sha_key} is {got}, input is {target}")
        if select == "reuse-unchanged" and got == target:
            die(f"{label} was marked reuse-unchanged but {sha_key} is the target commit")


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
    if any(found.get(key) for key in ("STAGE_RUN", "INPUT_SHA", "KERNEL_RUN")):
        check_provenance(found)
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

def du_bytes(path: Path) -> int:
    proc = require(["du", "-sb", str(path)], capture_output=True)
    return int(proc.stdout.split()[0])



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


GAMEPAD_MAP_REL = "usr/share/rp6-os/gamecontrollerdb.txt"
GAMEPAD_MAP_ENV = "SDL_GAMECONTROLLERCONFIG_FILE=/usr/share/rp6-os/gamecontrollerdb.txt"


def install_gamepad_map(root: Path) -> None:
    """SDL2 mapping for the UART gamepad. SDL3 builds the same one itself.

    No udev rule. The driver's BTN_GAMEPAD bits are enough for udev's
    input_id to set ID_INPUT_JOYSTICK. The file is what SDL2 reads,
    through pam_env (/etc/environment) and a login shell (profile.d).
    """
    blob = (REPO / "boot" / "gamecontrollerdb.txt").read_bytes()
    text = blob.decode("utf-8")
    if "03000000202000000130000001000000,RetroidPocket Gamepad," not in text:
        die("boot/gamecontrollerdb.txt is missing the RetroidPocket GUID")
    if "platform:Linux," not in text:
        die("boot/gamecontrollerdb.txt is missing the Linux platform tag")
    if b"fastboot" in blob or b"abl_a" in blob or b"abl_b" in blob:
        die("gamecontrollerdb.txt trips the image content scan")
    dest = root / GAMEPAD_MAP_REL
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(blob)
    dest.chmod(0o644)
    env = root / "etc" / "environment"
    current = env.read_text(encoding="utf-8") if env.is_file() else ""
    if GAMEPAD_MAP_ENV not in current:
        if current and not current.endswith("\n"):
            current += "\n"
        env.write_text(current + GAMEPAD_MAP_ENV + "\n", encoding="utf-8")
    profile = root / "etc" / "profile.d"
    profile.mkdir(parents=True, exist_ok=True)
    script = profile / "rp6-gamepad.sh"
    script.write_text(
        "#!/bin/sh\n"
        "# SDL2 needs this file. SDL3's Linux backend maps the same evdev codes\n"
        "# without it. The UART gamepad has no udev rule of its own.\n"
        f"export {GAMEPAD_MAP_ENV}\n",
        encoding="utf-8",
    )
    script.chmod(0o644)


def install_ready_service(root: Path) -> None:
    """OpenRC default-runlevel service that prints RP6OS_READY.

    Both slots are copied from this tree, so the service lands in A and
    B. It reads /etc/rp6-os-slot at boot. That file is written per slot
    after the copy.
    """
    blob = (REPO / "boot" / "rp6-ready.initd").read_bytes()
    text = blob.decode("utf-8")
    if "RP6OS_READY" not in text or "linux,dummy-virt" not in text or "RP6OS_BLESSED" not in text:
        die("boot/rp6-ready.initd is missing the marker, the virt check, or the bless line")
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


# 256 MiB on top of the 15% slack, per root slot. The 1d3616ab image
# was 3.8 GiB (root_used_bytes 1422993159, root_mib 1689). Adding 128
# MiB to each of the two slots grows that image by 256 MiB, to about
# 4.1 GiB. The unpacked root and the zstd artifact sit beside it, and
# the ubuntu-24.04-arm runner still has several GiB free.
ROOT_HEADROOM = 256 * 1024 * 1024
# statvfs f_bavail, not f_bfree. f_bavail excludes the blocks ext4
# reserves for root. mkfs.ext4 -m 0 sets that reserve to zero, so this
# gate is the space a later firmware harvest can actually fill.
ROOT_FREE_GATE = 160 * 1024 * 1024
# Xwayland's lock and socket must not depend on free space in the
# root filesystem. size= is a cap, not a preallocation.
TMP_FSTAB = "tmpfs /tmp tmpfs mode=1777,nosuid,nodev,size=1g 0 0"


def fstab_text(root_partuuid: str, layout: dict[str, str]) -> str:
    rows = [
        f"PARTUUID={root_partuuid}  /  ext4  defaults  0  1",
        f"PARTUUID={mbr_partuuid(layout, 1)}  /boot/efi  vfat  defaults,sync,flush,umask=0077,nofail  0  2",
        f"PARTUUID={mbr_partuuid(layout, 4)}  /var/lib/rp6/data  ext4  defaults,nofail  0  2",
        TMP_FSTAB,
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

    xattrs = ""
    from install_firmware import install as install_firmware

    firmware_info = install_firmware(root)
    binhost_dir = inputs.get("BINHOST_DIR", "")
    if not binhost_dir:
        die("BINHOST_DIR is required (fetch_image_inputs.py writes it)")
    from install_device_packages import install as install_device_packages

    install_device_packages(root, Path(binhost_dir))
    from install_audio_conf import install as install_audio_conf

    install_audio_conf(root, work / "audio-cache")
    cleanup_build_debris(root)
    portage_omitted = omit_portage_tree(root)
    print(f"omitted portage tree bytes={portage_omitted}", flush=True)
    if (root / "usr" / "sbin" / "grub-mkimage").exists() or (root / "usr" / "bin" / "grub-mkimage").exists():
        die("stage root still contains grub-mkimage")

    used = du_bytes(root)
    # 15% plus ROOT_HEADROOM. The previous 30% plus 384 MiB, with the
    # ebuild tree still in the root, made the image larger than the
    # runner disk. See ROOT_HEADROOM for the 1d3616ab size check.
    root_bytes = int(used * 1.15) + ROOT_HEADROOM
    root_bytes += (1024 * 1024) - (root_bytes % (1024 * 1024))
    root_mib = root_bytes // (1024 * 1024)
    root_sectors = mib_to_sectors(root_mib)
    esp_sectors = mib_to_sectors(int(layout["ESP_MIB"]))
    data_sectors = mib_to_sectors(int(layout["DATA_MIB"]))
    specs = [
        (esp_sectors, layout["ESP_MBR_TYPE"], True),
        (root_sectors, layout["LINUX_MBR_TYPE"], False),
        (root_sectors, layout["LINUX_MBR_TYPE"], False),
        (data_sectors, layout["LINUX_MBR_TYPE"], False),
    ]
    cursor = 2048
    lines = [
        "label: dos",
        f"label-id: 0x{layout['DISK_ID'].lower()}",
        "unit: sectors",
        "sector-size: 512",
        "",
    ]
    for size, type_code, bootable in specs:
        line = f"start={cursor}, size={size}, type={type_code}"
        if bootable:
            line += ", bootable"
        lines.append(line)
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
        install_gamepad_map(root)
        print("copy root slot A", flush=True)
        xattrs = rsync_root(root, slot_a)
        print("copy root slot B", flush=True)
        rsync_root(root, slot_b)
        for dest, partuuid, slot in (
            (slot_a, mbr_partuuid(layout, 2), "a"),
            (slot_b, mbr_partuuid(layout, 3), "b"),
        ):
            fstab = dest / "etc" / "fstab"
            fstab.write_text(fstab_text(partuuid, layout), encoding="utf-8")
            fstab.chmod(0o644)
            marker = dest / "etc" / "rp6-os-slot"
            marker.write_text(slot + "\n", encoding="utf-8")
            marker.chmod(0o644)
        for dest in (slot_a, slot_b):
            # f_bavail excludes ext4 reserved blocks. -m 0 means that
            # reserve is empty, so this is writable free space.
            if free_bytes(dest) < ROOT_FREE_GATE:
                die(f"{dest.name} has under 160 MiB free after the copy")
        entry_a, entry_b = stock_entries(layout)
        entry_text = {
            entry_a["filename"]: render_entry(entry_a),
            entry_b["filename"]: render_entry(entry_b),
        }
        loader_text = render_loader_conf()
        (esp / "loader").mkdir()
        (esp / "loader" / "loader.conf").write_text(loader_text, encoding="utf-8")
        entries_dir = esp / "loader" / "entries"
        entries_dir.mkdir()
        for name, body in entry_text.items():
            (entries_dir / name).write_text(body, encoding="utf-8")
        for slot in ("slot-a", "slot-b"):
            slot_dir = esp / slot
            slot_dir.mkdir()
            shutil.copyfile(image_path, slot_dir / "Image")
        dtb_dest = esp.joinpath(*DTB_REL)
        dtb_dest.parent.mkdir(parents=True)
        shutil.copyfile(dtb_path, dtb_dest)
        if (esp / "loader" / "loader.conf").read_text(encoding="utf-8") != loader_text:
            die("ESP loader.conf readback differs")
        for name, body in entry_text.items():
            if (entries_dir / name).read_text(encoding="utf-8") != body:
                die(f"ESP {name} readback differs")
        if (esp / "EFI").exists():
            die("ESP has an EFI directory; OpenABL would also try BOOTAA64.EFI")
        dtb_back = dtb_dest.read_bytes()
        if PANEL_COMPATIBLE not in dtb_back or MODEL_NAME.encode("ascii") not in dtb_back:
            die("ESP DTB readback lost the panel compatible or the model name")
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
    rows = [
        ("artifact", ARTIFACT_NAME),
        ("artifact_bytes", str(zst_bytes)),
        ("artifact_sha256", zst_sha),
        ("image_file", RAW_NAME),
        ("image_bytes", str(raw_bytes)),
        ("image_sha256", raw_sha),
        ("partition_table", "dos"),
        ("disk_id", layout["DISK_ID"].lower()),
        ("esp_mbr_type", layout["ESP_MBR_TYPE"]),
        ("linux_mbr_type", layout["LINUX_MBR_TYPE"]),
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
        ("bootloader", "openabl-1.2-bls"),
        ("bls_default", "rp6os-a*"),
        ("bls_slot_a", entry_a["filename"]),
        ("bls_slot_b", entry_b["filename"]),
        ("bls_initrd", "absent"),
        ("bls_devicetree", "absent-device-model-selects"),
        ("dtb_esp", "/".join(DTB_REL)),
        ("dtb_model", MODEL_NAME),
        ("xattrs", xattrs or "n/a"),
        ("kernel_placement", "per-slot-on-esp"),
        ("slot_b", "same-rootfs-and-modules"),
        ("data_partition", "placeholder-256MiB"),
        ("qemu_console", "ttyAMA0-not-in-bls"),
        ("ready_service", "rp6-ready"),
        ("diag_service", "rp6-diag"),
        ("firmware_service", "rp6-firmware"),
        ("linux_firmware", firmware_info["linux_firmware"]),
        ("wireless_regdb", firmware_info["wireless_regdb"]),
        ("firmware_savedconfig", firmware_info["savedconfig"]),
        ("gamepad_map", GAMEPAD_MAP_REL),
        ("gamepad_udev_rule", "none"),
        ("qemu", "qemu-boot-job"),
        ("device_test", "not-run"),
        ("input_sha", inputs.get("INPUT_SHA", "")),
        ("stage_run", inputs.get("STAGE_RUN", "")),
        ("stage_run_id", inputs.get("STAGE_RUN_ID", "")),
        ("stage_sha", inputs.get("STAGE_SHA", "")),
        ("stage_select", inputs.get("STAGE_SELECT", "")),
        ("kernel_run", inputs.get("KERNEL_RUN", "")),
        ("kernel_run_id", inputs.get("KERNEL_RUN_ID", "")),
        ("kernel_sha", inputs.get("KERNEL_SHA", "")),
        ("kernel_select", inputs.get("KERNEL_SELECT", "")),
        ("binhost_run", inputs.get("BINHOST_RUN", "")),
        ("binhost_run_id", inputs.get("BINHOST_RUN_ID", "")),
        ("binhost_sha", inputs.get("BINHOST_SHA", "")),
        ("binhost_select", inputs.get("BINHOST_SELECT", "")),
        ("gamescope", "installed"),
    ]
    text = "".join(f"{key}={value}\n" for key, value in rows)
    (out / "sd-image-manifest.txt").write_text(text, encoding="utf-8")
    print("RP6_SD_IMAGE_BEGIN", flush=True)
    print(text, end="", flush=True)
    print("RP6_BLS_LOADER_CONF_BEGIN", flush=True)
    print(loader_text, end="", flush=True)
    print("RP6_BLS_LOADER_CONF_END", flush=True)
    print("RP6_BLS_A_BEGIN", flush=True)
    print(entry_text[entry_a["filename"]], end="", flush=True)
    print("RP6_BLS_A_END", flush=True)
    print("RP6_BLS_B_BEGIN", flush=True)
    print(entry_text[entry_b["filename"]], end="", flush=True)
    print("RP6_BLS_B_END", flush=True)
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
    entry_a, entry_b = stock_entries(layout)
    text_a = render_entry(entry_a)
    text_b = render_entry(entry_b)
    if parse_entry(entry_a["filename"], text_a)["linux"] != "/slot-a/Image":
        die("slot A entry did not round-trip")
    if "devicetree" in text_a or "initrd" in text_a:
        die("slot A entry carries a devicetree or initrd")
    if "console=ttyAMA0" in text_a or "console=ttyAMA0" in text_b:
        die("device entries contain the QEMU console")
    if not text_a.endswith("console=tty1\n") and "console=tty1\n" not in text_a:
        die("slot A does not end its consoles on tty1")
    if FBCON_ROTATE not in text_a or "console=ttyMSM0,115200 console=tty1" not in text_a:
        die("slot A is missing fbcon rotation or the panel console")
    if FBCON_ROTATE not in text_b or "console=tty1" not in text_b:
        die("slot B is missing the panel console")
    if "fbcon=rotate:1" in text_a or "fbcon=rotate:1" in text_b:
        die("entries still use fbcon=rotate:1, which is the opposite of the panel hint")
    if mbr_partuuid(layout, 2) not in text_a or mbr_partuuid(layout, 3) not in text_b:
        die("entries lost their root PARTUUID")
    esp_sectors = mib_to_sectors(int(layout["ESP_MIB"]))
    root_sectors = mib_to_sectors(256)
    data_sectors = mib_to_sectors(int(layout["DATA_MIB"]))
    cursor = 2048
    parts = []
    for index, size in enumerate((esp_sectors, root_sectors, root_sectors, data_sectors)):
        part = {"start": cursor, "size": size, "type": "c" if index == 0 else "da"}
        if index == 0:
            part["bootable"] = True
        parts.append(part)
        cursor += size
    assert_partition_table(
        {"partitiontable": {"label": "dos", "id": "0x6f0e2c4a", "unit": "sectors", "partitions": parts}},
        layout,
    )
    if render_loader_conf() != LOADER_CONF:
        die("loader.conf drifted")
    name = entry_a["filename"]
    entry_id, counted, left, done = split_counter(name)
    if entry_id != "rp6os-a.conf" or not counted or (left, done) != (3, 0):
        die(f"slot A counter parsed as {entry_id} {counted} {left} {done}")
    seen = []
    for _ in range(3):
        left, done = bump_counter(left, done)
        name = counted_name(entry_id, left, done)
        seen.append(name)
    if seen != ["rp6os-a+2-1.conf", "rp6os-a+1-2.conf", "rp6os-a+0-3.conf"]:
        die(f"counter renames {seen}")
    fields_a = dict(entry_a)
    fields_b = dict(entry_b)
    fresh = [(entry_a["filename"], fields_a), (entry_b["filename"], fields_b)]
    if pick_filename(fresh, "rp6os-a*") != "rp6os-a+3.conf":
        die("fresh image did not pick slot A")
    exhausted = [("rp6os-a+0-3.conf", fields_a), (entry_b["filename"], fields_b)]
    if pick_filename(exhausted, "rp6os-a*") != "rp6os-b.conf":
        die("exhausted slot A did not fall back to slot B")
    if split_counter("rp6os-b.conf")[1]:
        die("slot B was treated as counted")
    if image_ok(b"ARM\x64" + b"\0" * 100):
        die("short Image was accepted")
    blob = bytearray(8 * 1024 * 1024)
    blob[0x38:0x3C] = b"ARM\x64"
    if not image_ok(bytes(blob)):
        die("Image magic was rejected")
    dtb = b"\xd0\x0d\xfe\xed" + b"\0" * 80 + PANEL_COMPATIBLE + MODEL_NAME.encode("ascii")
    if not dtb_ok(dtb):
        die("DTB check rejected a synthetic FDT")
    ready = (REPO / "boot" / "rp6-ready.initd").read_text(encoding="utf-8")
    if "RP6OS_READY" not in ready or "linux,dummy-virt" not in ready or "RP6OS_BLESSED" not in ready:
        die("ready service drifted")
    if ready.find("poweroff") < ready.find("RP6OS_READY"):
        die("ready service powers off before the marker")
    if "fastboot" in ready.casefold():
        die("ready service names fastboot")
    mapping = (REPO / "boot" / "gamecontrollerdb.txt").read_text(encoding="utf-8")
    if "03000000202000000130000001000000,RetroidPocket Gamepad," not in mapping:
        die("gamecontroller map drifted")
    if "paddle" in mapping.split("platform:Linux,", 1)[0].split("\n")[-1]:
        die("gamecontroller map put the rear paddles on the UART device")
    workflow = (REPO / ".github" / "workflows" / "sd-image.yml").read_text(encoding="utf-8")
    if "fastboot" in workflow.casefold():
        die("sd-image workflow names fastboot")
    if "qemu-boot:" not in workflow or "scripts/qemu_boot.py" not in workflow:
        die("sd-image workflow does not boot the image")
    if 'branches: [main, "cursor/**"]' not in workflow:
        die("sd-image workflow does not run on cursor branches")
    if "sd-image-manifest.txt" not in workflow:
        die("sd-image workflow does not upload the manifest")
    sample = Path("/tmp/rp6-os-inputs-selftest")
    if sample.exists():
        shutil.rmtree(sample)
    sample.mkdir()
    (sample / "inputs.env").write_text(
        "ROOTFS=/tmp/r\nKERNEL_DIR=/tmp/k\nSTAGE_RUN=https://example.test/1\n",
        encoding="utf-8",
    )
    try:
        load_inputs(sample)
    except Fail:
        pass
    else:
        die("inputs.env without run ids was accepted")
    (sample / "inputs.env").write_text(
        "\n".join(
            [
                "ROOTFS=/tmp/r",
                "KERNEL_DIR=/tmp/k",
                "INPUT_SHA=abc",
                "STAGE_RUN=https://example.test/1",
                "STAGE_RUN_ID=1",
                "STAGE_SHA=older",
                "STAGE_SELECT=same-sha",
                "KERNEL_RUN=https://example.test/2",
                "KERNEL_RUN_ID=2",
                "KERNEL_SHA=abc",
                "KERNEL_SELECT=same-sha",
                "",
            ]
        ),
        encoding="utf-8",
    )
    try:
        load_inputs(sample)
    except Fail:
        pass
    else:
        die("same-sha stage input with a different sha was accepted")
    (sample / "inputs.env").write_text(
        "\n".join(
            [
                "ROOTFS=/tmp/r",
                "KERNEL_DIR=/tmp/k",
                "INPUT_SHA=abc",
                "STAGE_RUN=https://example.test/1",
                "STAGE_RUN_ID=1",
                "STAGE_SHA=abc",
                "STAGE_SELECT=same-sha",
                "KERNEL_RUN=https://example.test/2",
                "KERNEL_RUN_ID=2",
                "KERNEL_SHA=abc",
                "KERNEL_SELECT=same-sha",
                "BINHOST_RUN=https://example.test/3",
                "BINHOST_RUN_ID=3",
                "BINHOST_SHA=abc",
                "BINHOST_SELECT=same-sha",
                "",
            ]
        ),
        encoding="utf-8",
    )
    loaded = load_inputs(sample)
    if loaded["STAGE_RUN_ID"] != "1" or loaded["KERNEL_SHA"] != "abc" or loaded["INPUT_SHA"] != "abc":
        die("inputs.env provenance was dropped")
    shutil.rmtree(sample)
    session = (REPO / "boot" / "rp6-session-user").read_text(encoding="utf-8")
    if "-e -- steam -gamepadui" not in session or "--backend headless" not in session:
        die("session command drifted")
    if "--force-orientation right" not in session or "rp6-turnip-proof" not in session:
        die("offline gamescope proof drifted")
    if "need dbus elogind" not in (REPO / "boot" / "rp6-session.initd").read_text(encoding="utf-8"):
        die("session service does not need dbus and elogind")
    if "fastboot" in (REPO / "boot" / "rp6-session.initd").read_text(encoding="utf-8").casefold():
        die("session service names fastboot")
    diag_init = (REPO / "boot" / "rp6-diag.initd").read_text(encoding="utf-8")
    if "command_background=true" not in diag_init or "rp6-diag early" not in diag_init:
        die("diag service does not write the early log before it backgrounds")
    if "fastboot" in diag_init.casefold():
        die("diag service names fastboot")
    ready_body = ready.split("start()", 1)[1]
    if ready_body.find("wait_diag") < 0 or ready_body.find("wait_diag") > ready_body.find("RP6OS_READY"):
        die("ready service does not wait for the diag log before the marker")
    if "/run/rp6-diag/capture-done" not in ready:
        die("ready service does not look for the diag flush flag")
    fstab = fstab_text(mbr_partuuid(layout, 2), layout)
    if "sync,flush" not in fstab:
        die("fstab does not mount the ESP synchronously")
    if TMP_FSTAB not in fstab.splitlines():
        die("fstab does not put /tmp on tmpfs")
    if ROOT_HEADROOM != 256 * 1024 * 1024 or ROOT_FREE_GATE != 160 * 1024 * 1024:
        die("rootfs headroom or free-space gate drifted")
    if "f_bavail" not in free_bytes.__code__.co_names:
        die("free-space gate no longer uses f_bavail")
    proc = subprocess.run([sys.executable, str(REPO / "boot" / "rp6-diag"), "--self-test"], check=False)
    if proc.returncode != 0:
        die("rp6-diag self-test failed")
    proc = subprocess.run([sys.executable, str(REPO / "boot" / "rp6-firmware"), "--self-test"], check=False)
    if proc.returncode != 0:
        die("rp6-firmware self-test failed")
    proc = subprocess.run([sys.executable, str(REPO / "boot" / "rp6-turnip-proof"), "--self-test"], check=False)
    if proc.returncode != 0:
        die("turnip proof self-test failed")
    proc = subprocess.run([sys.executable, str(REPO / "scripts" / "session_install.py"), "--self-test"], check=False)
    if proc.returncode != 0:
        die("session_install self-test failed")
    proc = subprocess.run([sys.executable, str(REPO / "boot" / "rp6-wifi-wizard"), "--self-test"], check=False)
    if proc.returncode != 0:
        die("wifi wizard self-test failed")
    proc = subprocess.run([sys.executable, str(REPO / "scripts" / "install_firmware.py"), "--self-test"], check=False)
    if proc.returncode != 0:
        die("install_firmware self-test failed")
    proc = subprocess.run([sys.executable, str(REPO / "scripts" / "install_audio_conf.py"), "--self-test"], check=False)
    if proc.returncode != 0:
        die("install_audio_conf self-test failed")
    for script, label in (
        (REPO / "boot" / "rp6-expand", "expand"),
        (REPO / "boot" / "rp6-armada-control", "armada-control"),
        (REPO / "boot" / "rp6-online-bootstrap", "online-bootstrap"),
        (REPO / "boot" / "decky" / "lsfg-vk" / "main.py", "lsfg plugin"),
        (REPO / "scripts" / "steam_shortcuts.py", "steam shortcuts"),
        (REPO / "scripts" / "session_plan.py", "session plan"),
        (REPO / "scripts" / "fetch_layers.py", "layer fetch"),
        (REPO / "scripts" / "fetch_fex_rootfs.py", "fex rootfs"),
        (REPO / "scripts" / "fetch_steam_client.py", "steam client"),
        (REPO / "scripts" / "install_device_packages.py", "device packages"),
    ):
        proc = subprocess.run([sys.executable, str(script), "--self-test"], check=False)
        if proc.returncode != 0:
            die(f"{label} self-test failed")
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
