#!/usr/bin/env python3
"""Build and consume the P1-3 arm64 GPKG binhost.

`build` unpacks the pinned OpenRC stage root, emerges the pinned atoms
natively, and writes a binhost directory (GPKG files plus a Packages
index). `install` starts from that same stage root, with the compiler
binaries replaced, and installs the atoms with emerge -G.

The builder is meant to run on aarch64. qemu-user is only for a local
smoke test of the script (RP6_ALLOW_QEMU=1). CI uses a native arm64
runner. Binpkg signing is skipped; build/binhost.env says so.

Nothing here talks to a device.
"""

from __future__ import annotations

import os
import platform
import re
import shutil
import subprocess
import sys
import threading
import time
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
ENV_PATH = REPO / "build" / "binhost.env"
STAGE_SCRIPT = REPO / "scripts" / "build_stage_root.py"
ROOTFS_NAME = "rp6-os-arm64-openrc-rootfs.tar.zst"
ENV_KEYS = (
    "COMMON_FLAGS",
    "GLOBAL_USE",
    "VIDEO_CARDS",
    "MESA_USE",
    "SMALL_ATOM",
    "MESA_ATOM",
    "BINPKG_FORMAT",
    "BINPKG_SIGNING",
)
COMPILER_NAMES = {
    "gcc",
    "g++",
    "cc",
    "c++",
    "cc1",
    "cc1plus",
    "clang",
    "clang++",
    "aarch64-unknown-linux-gnu-gcc",
    "aarch64-unknown-linux-gnu-g++",
    "aarch64-unknown-linux-gnu-cc",
    "aarch64-unknown-linux-gnu-c++",
}


class Fail(Exception):
    """A pin, emerge, or compiler check failed."""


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
    if pins["BINPKG_FORMAT"] != "gpkg":
        die("BINPKG_FORMAT must be gpkg")
    if pins["BINPKG_SIGNING"] != "skipped":
        die("BINPKG_SIGNING must stay skipped until a key is pinned")
    if "armv9" in pins["COMMON_FLAGS"] or "-mcpu" in pins["COMMON_FLAGS"] or "-mtune" in pins["COMMON_FLAGS"]:
        die(f"COMMON_FLAGS is not the conservative baseline: {pins['COMMON_FLAGS']}")
    if pins["COMMON_FLAGS"] != "-O2 -pipe -march=armv8.2-a":
        die(f"COMMON_FLAGS changed: {pins['COMMON_FLAGS']}")
    return pins


def atoms(pins: dict[str, str]) -> list[str]:
    override = os.environ.get("RP6_BINHOST_ATOMS", "").strip()
    if override:
        return override.split()
    return [pins["SMALL_ATOM"], pins["MESA_ATOM"]]


def ensure_root() -> None:
    if os.geteuid() == 0:
        return
    kept = "WORK_DIR,BINHOST_DIR,RP6_ALLOW_QEMU,RP6_BINHOST_ATOMS,ROOTFS"
    os.execvp(
        "sudo",
        ["sudo", f"--preserve-env={kept}", sys.executable, *sys.argv],
    )


def work_dir() -> Path:
    raw = os.environ.get("WORK_DIR", "/tmp/rp6-os-binhost")
    path = Path(raw).resolve()
    if path == REPO or REPO in path.parents or path in REPO.parents:
        die(f"WORK_DIR {path} must stay outside the git checkout")
    path.mkdir(parents=True, exist_ok=True)
    return path


def run(cmd: list[str], **kwargs) -> subprocess.CompletedProcess[str]:
    print("+ " + " ".join(cmd), flush=True)
    return subprocess.run(cmd, check=False, text=True, **kwargs)


def require(cmd: list[str], **kwargs) -> subprocess.CompletedProcess[str]:
    proc = run(cmd, **kwargs)
    if proc.returncode != 0:
        die(f"command failed ({proc.returncode}): {' '.join(cmd)}")
    return proc


class Mounts:
    def __init__(self) -> None:
        self.paths: list[Path] = []

    def add(self, source: str, target: Path, options: list[str]) -> None:
        target.mkdir(parents=True, exist_ok=True)
        require(["mount", *options, source, str(target)])
        self.paths.append(target)

    def bind_file(self, source: Path, target: Path) -> None:
        if not target.is_file() and not target.is_symlink():
            die(f"refusing to hide a non-file: {target}")
        require(["mount", "--bind", str(source), str(target)])
        self.paths.append(target)

    def close(self) -> None:
        for path in reversed(self.paths):
            proc = subprocess.run(["umount", str(path)], check=False, text=True, capture_output=True)
            if proc.returncode != 0:
                subprocess.run(["umount", "-l", str(path)], check=False)


def prepare_root(root: Path, qemu: bool) -> Mounts:
    mounts = Mounts()
    mounts.add("proc", root / "proc", ["-t", "proc"])
    mounts.add("sysfs", root / "sys", ["-t", "sysfs"])
    mounts.add("/dev", root / "dev", ["--rbind"])
    if (root / "dev/pts").exists():
        mounts.add("devpts", root / "dev/pts", ["-t", "devpts"])
    resolv = root / "etc/resolv.conf"
    if resolv.is_symlink():
        resolv.unlink()
    resolv.write_text(Path("/etc/resolv.conf").read_text(encoding="utf-8"), encoding="utf-8")
    if qemu:
        src = shutil.which("qemu-aarch64-static")
        if src is None:
            die("RP6_ALLOW_QEMU=1 but qemu-aarch64-static is not installed")
        dest = root / "usr/bin/qemu-aarch64-static"
        shutil.copy2(src, dest)
        dest.chmod(0o755)
        print("RP6_BUILD_ARCH=qemu-user", flush=True)
    else:
        print("RP6_BUILD_ARCH=aarch64", flush=True)
    return mounts


def write_make_conf(root: Path, pins: dict[str, str], *, buildpkg: bool) -> None:
    features = "-sandbox -usersandbox -userpriv -binpkg-signing"
    if buildpkg:
        features = "buildpkg " + features
    else:
        # The binhost is unsigned. Ignore signatures so emerge -G does not
        # reject the packages. Signing stays skipped.
        features = (
            "getbinpkg binpkg-ignore-signature -binpkg-request-signature -buildpkg "
            + features
        )
    block = "\n".join(
        [
            "",
            "# rp6-os binhost. Last assignment wins over the stage defaults.",
            f'COMMON_FLAGS="{pins["COMMON_FLAGS"]}"',
            'CFLAGS="${COMMON_FLAGS}"',
            'CXXFLAGS="${COMMON_FLAGS}"',
            'FCFLAGS="${COMMON_FLAGS}"',
            'FFLAGS="${COMMON_FLAGS}"',
            f'USE="${{USE}} {pins["GLOBAL_USE"]}"',
            f'VIDEO_CARDS="{pins["VIDEO_CARDS"]}"',
            f'BINPKG_FORMAT="{pins["BINPKG_FORMAT"]}"',
            'PKGDIR="/var/cache/binpkgs"',
            f'FEATURES="${{FEATURES}} {features}"',
            'MAKEOPTS="-j4"',
            "",
        ]
    )
    path = root / "etc/portage/make.conf"
    path.write_text(path.read_text(encoding="utf-8") + block, encoding="utf-8")
    use = root / "etc/portage/package.use"
    use.mkdir(parents=True, exist_ok=True)
    (use / "rp6-os").write_text(
        f"media-libs/mesa {pins['MESA_USE']} video_cards_{pins['VIDEO_CARDS']}\n",
        encoding="utf-8",
    )


def chroot(root: Path, script: str, **kwargs) -> subprocess.CompletedProcess[str]:
    return run(["chroot", str(root), "/bin/bash", "-lc", script], **kwargs)


def stream_chroot(root: Path, script: str, log: Path) -> int:
    print("+ chroot " + script, flush=True)
    proc = subprocess.Popen(
        ["chroot", str(root), "/bin/bash", "-lc", script],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    assert proc.stdout is not None
    with log.open("a", encoding="utf-8") as handle:
        for line in proc.stdout:
            sys.stdout.write(line)
            sys.stdout.flush()
            handle.write(line)
    return proc.wait()


def emerge_one(root: Path, atom: str, log: Path) -> float:
    print(f"RP6_EMERGE_START atom={atom}", flush=True)
    start = time.monotonic()
    stop = threading.Event()

    def beat() -> None:
        while not stop.wait(60):
            print(
                f"RP6_EMERGE_STILL atom={atom} seconds={time.monotonic() - start:.0f}",
                flush=True,
            )

    thread = threading.Thread(target=beat, daemon=True)
    thread.start()
    code = stream_chroot(
        root,
        "NOCOLOR=1 emerge --buildpkg --oneshot --verbose --ask=n --autounmask=n " + atom,
        log,
    )
    stop.set()
    thread.join(timeout=2)
    elapsed = time.monotonic() - start
    print(f"RP6_EMERGE_DONE atom={atom} seconds={elapsed:.1f} exit={code}", flush=True)
    if code != 0:
        die(f"emerge failed for {atom}")
    return elapsed


def build_stage(work: Path) -> Path:
    stage_work = work / "stage"
    env = os.environ.copy()
    env["WORK_DIR"] = str(stage_work)
    print("RP6_STAGE_BUILD_BEGIN", flush=True)
    proc = run([sys.executable, str(STAGE_SCRIPT)], env=env)
    if proc.returncode != 0:
        die("stage root build failed")
    rootfs = stage_work / "out" / ROOTFS_NAME
    if not rootfs.is_file():
        die(f"missing {rootfs}")
    print("RP6_STAGE_BUILD_END", flush=True)
    return rootfs


def require_openrc(root: Path) -> None:
    pin = root / "etc/rp6-os-stage-pin"
    text = pin.read_text(encoding="utf-8") if pin.is_file() else ""
    if "init=openrc\n" not in text:
        die("unpacked root is not the OpenRC stage")


def unpack(rootfs: Path, root: Path) -> None:
    if root.exists():
        shutil.rmtree(root)
    root.mkdir(parents=True)
    print(f"unpack {rootfs}", flush=True)
    zstd = subprocess.Popen(["zstd", "-dc", "-q", str(rootfs)], stdout=subprocess.PIPE)
    assert zstd.stdout is not None
    tar = subprocess.run(
        ["tar", "-C", str(root), "-x", "--numeric-owner"],
        stdin=zstd.stdout,
        check=False,
    )
    zstd.stdout.close()
    zcode = zstd.wait()
    if tar.returncode != 0 or zcode != 0:
        die(f"unpack failed tar={tar.returncode} zstd={zcode}")


def host_arch_is_arm64() -> bool:
    return platform.machine() in {"aarch64", "arm64"}


def build() -> None:
    pins = load_env(ENV_PATH)
    work = work_dir()
    out = work / "out"
    if out.exists():
        shutil.rmtree(out)
    out.mkdir()
    log = out / "build-log.txt"
    rootfs = build_stage(work)
    root = work / "root"
    unpack(rootfs, root)
    require_openrc(root)
    qemu = False
    if not host_arch_is_arm64():
        if os.environ.get("RP6_ALLOW_QEMU") != "1":
            die("binhost build requires a native aarch64 host (or RP6_ALLOW_QEMU=1 for a smoke test)")
        qemu = True
    mounts = prepare_root(root, qemu)
    try:
        write_make_conf(root, pins, buildpkg=True)
        info = chroot(
            root,
            "portageq envvar CFLAGS; portageq envvar USE; portageq envvar VIDEO_CARDS; portageq envvar BINPKG_FORMAT",
            capture_output=True,
        )
        if info.returncode != 0:
            die(f"portageq failed\n{info.stderr}")
        print(info.stdout, end="", flush=True)
        if pins["COMMON_FLAGS"] not in info.stdout:
            die("chroot CFLAGS do not match the pin")
        times: list[tuple[str, float]] = []
        for atom in atoms(pins):
            times.append((atom, emerge_one(root, atom, log)))
        regen = chroot(root, "emaint --fix binhost", capture_output=True)
        if regen.returncode != 0:
            die(f"emaint --fix binhost failed\n{regen.stderr}")
        pkgdir = root / "var/cache/binpkgs"
        index = (pkgdir / "Packages").read_text(encoding="utf-8")
        built = cpvs(index)
        if not built:
            die("Packages index is empty")
        for atom in atoms(pins):
            if cpv_of(atom) not in built:
                die(f"Packages index has no {cpv_of(atom)}; have {built}")
        dest = out / "binhost"
        shutil.copytree(
            pkgdir,
            dest,
            ignore=shutil.ignore_patterns("*.lock", "tmp"),
        )
        rows = [
            ("binpkg_format", pins["BINPKG_FORMAT"]),
            ("binpkg_signing", pins["BINPKG_SIGNING"]),
            ("cflags", pins["COMMON_FLAGS"]),
            ("global_use", pins["GLOBAL_USE"]),
            ("video_cards", pins["VIDEO_CARDS"]),
            ("mesa_use", pins["MESA_USE"]),
            ("build_arch", "qemu-user" if qemu else "aarch64"),
            ("device_test", "not-run"),
        ]
        for atom, elapsed in times:
            rows.append((f"seconds_{cpv_of(atom)}", f"{elapsed:.1f}"))
        for cpv in built:
            use = use_for(index, cpv)
            rows.append((f"cpv_{cpv}", use))
        text = "".join(f"{key}={value}\n" for key, value in rows)
        (out / "manifest.txt").write_text(text, encoding="utf-8")
        print("RP6_BINHOST_BUILD_BEGIN", flush=True)
        print(text, end="", flush=True)
        print("RP6_BINHOST_BUILD_END", flush=True)
    finally:
        mounts.close()


def cpv_of(atom: str) -> str:
    return atom[1:] if atom.startswith("=") else atom


def cpvs(index: str) -> list[str]:
    return [line.split(":", 1)[1].strip() for line in index.splitlines() if line.startswith("CPV:")]


def use_for(index: str, cpv: str) -> str:
    blocks = index.split("\n\n")
    for block in blocks:
        if f"CPV: {cpv}" not in block.splitlines():
            continue
        for line in block.splitlines():
            if line.startswith("USE: "):
                return line.split(":", 1)[1].strip()
        return ""
    return ""


def compiler_targets(root: Path) -> list[Path]:
    found: list[Path] = []
    for base in (root / "usr/bin", root / "usr/libexec", root / "usr" / "aarch64-unknown-linux-gnu"):
        if not base.exists():
            continue
        for path in base.rglob("*"):
            if path.name in COMPILER_NAMES and (path.is_file() or path.is_symlink()):
                found.append(path)
    if not found:
        die("stage root has no compiler binaries to mask")
    return found


def resolve_inside(root: Path, path: Path) -> Path:
    """Follow symlinks without leaving the unpacked root.

    Stage symlinks point at absolute paths such as /usr/bin/gcc. Those are
    valid inside the chroot and dangling when the host resolves them.
    """
    seen: set[Path] = set()
    current = path
    while current.is_symlink():
        if current in seen:
            die(f"compiler symlink loop at {current}")
        seen.add(current)
        target = Path(os.readlink(current))
        if target.is_absolute():
            current = root / target.relative_to("/")
        else:
            current = current.parent / target
    if not current.is_file():
        die(f"compiler path {path} resolves to {current}, which is not a file")
    try:
        current.relative_to(root)
    except ValueError:
        die(f"compiler path escaped the root: {current}")
    return current


def install() -> None:
    pins = load_env(ENV_PATH)
    work = work_dir()
    binhost = Path(os.environ.get("BINHOST_DIR", "")).resolve()
    if not (binhost / "Packages").is_file():
        die(f"BINHOST_DIR {binhost} has no Packages index")
    rootfs_raw = os.environ.get("ROOTFS", "")
    if not rootfs_raw:
        die("ROOTFS must point at the OpenRC stage-root archive")
    rootfs = Path(rootfs_raw).resolve()
    if not rootfs.is_file():
        die(f"missing rootfs {rootfs}")
    root = work / "root"
    unpack(rootfs, root)
    require_openrc(root)
    qemu = False
    if not host_arch_is_arm64():
        if os.environ.get("RP6_ALLOW_QEMU") != "1":
            die("binhost install requires a native aarch64 host (or RP6_ALLOW_QEMU=1)")
        qemu = True
    mounts = prepare_root(root, qemu)
    try:
        write_make_conf(root, pins, buildpkg=False)
        # The stage ships a signed Gentoo binhost. Drop it so emerge -G can
        # only fetch the unsigned packages this job just built.
        binrepos = root / "etc/portage/binrepos.conf"
        if binrepos.is_file():
            binrepos.unlink()
        binrepos.mkdir(parents=True, exist_ok=True)
        for stale in binrepos.glob("*.conf"):
            stale.unlink()
        (binrepos / "rp6-os.conf").write_text(
            "\n".join(
                [
                    "[rp6-os]",
                    "priority = 9999",
                    "sync-uri = http://127.0.0.1:8765",
                    "verify-signature = false",
                    "",
                ]
            ),
            encoding="utf-8",
        )
        wrapper = root / "usr/libexec/rp6-no-compiler"
        wrapper.parent.mkdir(parents=True, exist_ok=True)
        wrapper.write_text(
            "#!/bin/sh\nprintf '%s\\n' \"$0 $*\" >> /tmp/rp6-compiler-invocations\nexit 99\n",
            encoding="utf-8",
        )
        wrapper.chmod(0o755)
        masked: list[Path] = []
        for path in compiler_targets(root):
            real = resolve_inside(root, path)
            if real in masked:
                continue
            mounts.bind_file(wrapper, real)
            masked.append(real)
        print(f"RP6_COMPILERS_MASKED={len(masked)}", flush=True)
        handler = partial(SimpleHTTPRequestHandler, directory=str(binhost))
        try:
            server = ThreadingHTTPServer(("127.0.0.1", 8765), handler)
        except OSError as exc:
            die(f"binhost http server failed: {exc}")
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        log = work / "install-log.txt"
        atom_list = " ".join(atoms(pins))
        code = stream_chroot(
            root,
            "NOCOLOR=1 emerge --getbinpkgonly --oneshot --verbose --ask=n --autounmask=n "
            "--with-bdeps=n " + atom_list,
            log,
        )
        text = log.read_text(encoding="utf-8", errors="replace")
        plain = re.sub(r"\x1b\[[0-9;]*m", "", text)
        invoked = root / "tmp/rp6-compiler-invocations"
        invocations = invoked.read_text(encoding="utf-8") if invoked.exists() else ""
        print("RP6_BINHOST_INSTALL_BEGIN", flush=True)
        print(f"RP6_EMERGE_G_EXIT={code}", flush=True)
        print(f"RP6_COMPILER_INVOCATIONS={len(invocations.splitlines())}", flush=True)
        print("RP6_BINHOST_URI=http://127.0.0.1:8765", flush=True)
        print(f"RP6_BINPKG_SIGNING={pins['BINPKG_SIGNING']}", flush=True)
        print("RP6_BINHOST_INSTALL_END", flush=True)
        if code != 0:
            die("emerge -G failed")
        if invocations.strip():
            die("a compiler was invoked:\n" + invocations)
        if ">>> Compiling" in plain or ">>> Unpacking source" in plain:
            die("emerge log shows a source build")
        for atom in atoms(pins):
            cpv = cpv_of(atom)
            found = any("Emerging binary" in line and cpv in line for line in plain.splitlines())
            if not found:
                die(f"emerge log does not show a binary install of {cpv}")
    finally:
        mounts.close()


def self_test() -> None:
    pins = load_env(ENV_PATH)
    assert pins["COMMON_FLAGS"] == "-O2 -pipe -march=armv8.2-a"
    assert "elogind" in pins["GLOBAL_USE"].split()
    assert "-systemd" in pins["GLOBAL_USE"].split()
    assert pins["VIDEO_CARDS"] == "freedreno"
    assert "vulkan" in pins["MESA_USE"].split()
    assert "-llvm" in pins["MESA_USE"].split()
    assert pins["SMALL_ATOM"] == "=sys-apps/pciutils-3.15.0"
    assert pins["MESA_ATOM"] == "=media-libs/mesa-26.2.7"
    assert pins["BINPKG_SIGNING"] == "skipped"
    sample = "CPV: app-editors/nano-9.3\nUSE: ncurses nls\n\nCPV: media-libs/mesa-26.2.7\nUSE: vulkan\n"
    assert use_for(sample, "app-editors/nano-9.3") == "ncurses nls"
    assert use_for(sample, "missing") == ""
    assert "gcc" in COMPILER_NAMES
    assert "gcc-config" not in COMPILER_NAMES
    print("self-test ok", flush=True)


def main() -> int:
    try:
        if "--self-test" in sys.argv[1:]:
            self_test()
            return 0
        if len(sys.argv) != 2 or sys.argv[1] not in {"build", "install"}:
            die("usage: binhost.py build|install|--self-test")
        self_test()
        ensure_root()
        if sys.argv[1] == "build":
            build()
        else:
            install()
    except Fail as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
