#!/usr/bin/env python3
"""Download the stage-root and kernel artifacts the SD image is built from.

actions/download-artifact only sees the current workflow. The stage root
and the kernel are built by their own workflows, so this asks `gh` for a
successful run and downloads the named artifact. A successful run on main
wins. Otherwise the newest successful run is used, which covers the gap
while main's kernel job is still going and the same tree's artifact
already exists from the pull request that landed it.

Writes $WORK_DIR/inputs.env with ROOTFS, KERNEL_DIR, STAGE_RUN, and
KERNEL_RUN. The image build reads that file.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from sd_layout import (  # noqa: E402
    DTB_FILE,
    KERNEL_ARTIFACT,
    MODULES_TAR,
    REPO,
    ROOTFS_NAME,
    STAGE_ARTIFACT,
)


class Fail(Exception):
    """A workflow run or an artifact download failed."""


def die(message: str) -> None:
    raise Fail(message)


def work_dir() -> Path:
    path = Path(os.environ.get("WORK_DIR", "/tmp/rp6-os-sd-image")).resolve()
    if path == REPO or REPO in path.parents or path in REPO.parents:
        die(f"WORK_DIR {path} must stay outside the git checkout")
    path.mkdir(parents=True, exist_ok=True)
    return path


def repo_name() -> str:
    return os.environ.get("GITHUB_REPOSITORY", "LardOn4Bacon/rp6-os")


def select_run(runs: list[dict], branch: str = "main") -> dict:
    success = [run for run in runs if run.get("conclusion") == "success"]
    if not success:
        raise Fail("no successful workflow run")
    preferred = [run for run in success if run.get("headBranch") == branch]
    return preferred[0] if preferred else success[0]


def gh_json(args: list[str]) -> object:
    if shutil.which("gh") is None:
        die("gh is not installed")
    last = ""
    for attempt in range(1, 4):
        print("+ gh " + " ".join(args), flush=True)
        proc = subprocess.run(["gh", *args], check=False, text=True, capture_output=True)
        if proc.returncode == 0:
            return json.loads(proc.stdout)
        last = proc.stderr.strip()
        print(f"gh attempt {attempt} failed: {last}", flush=True)
        time.sleep(5 * attempt)
    die(f"gh failed\n{last}")


def list_runs(workflow: str) -> list[dict]:
    payload = gh_json(
        [
            "run",
            "list",
            "--repo",
            repo_name(),
            "--workflow",
            workflow,
            "--limit",
            "20",
            "--json",
            "databaseId,headBranch,conclusion,headSha",
        ]
    )
    if not isinstance(payload, list):
        die(f"{workflow} run list was not a list")
    return payload


def download(run_id: int, name: str, dest: Path) -> None:
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    cmd = [
        "gh",
        "run",
        "download",
        str(run_id),
        "--repo",
        repo_name(),
        "--name",
        name,
        "--dir",
        str(dest),
    ]
    last = ""
    for attempt in range(1, 4):
        print("+ " + " ".join(cmd), flush=True)
        proc = subprocess.run(cmd, check=False, text=True, capture_output=True)
        if proc.returncode == 0:
            return
        last = proc.stderr.strip()
        print(f"download attempt {attempt} failed: {last}", flush=True)
        time.sleep(5 * attempt)
    die(f"could not download {name} from run {run_id}\n{last}")


def run_url(repo: str, run: dict) -> str:
    return f"https://github.com/{repo}/actions/runs/{run['databaseId']}"


def fetch(work: Path) -> None:
    repo = repo_name()
    stage_run = select_run(list_runs("stage-root.yml"))
    kernel_run = select_run(list_runs("kernel.yml"))
    stage_dir = work / "in" / STAGE_ARTIFACT
    kernel_dir = work / "in" / KERNEL_ARTIFACT
    download(int(stage_run["databaseId"]), STAGE_ARTIFACT, stage_dir)
    download(int(kernel_run["databaseId"]), KERNEL_ARTIFACT, kernel_dir)
    rootfs = stage_dir / ROOTFS_NAME
    if not rootfs.is_file():
        die(f"stage artifact has no {ROOTFS_NAME}")
    for name in ("Image", DTB_FILE, MODULES_TAR):
        if not (kernel_dir / name).is_file():
            die(f"kernel artifact has no {name}")
    stage_url = run_url(repo, stage_run)
    kernel_url = run_url(repo, kernel_run)
    text = "\n".join(
        [
            f"ROOTFS={rootfs}",
            f"KERNEL_DIR={kernel_dir}",
            f"STAGE_RUN={stage_url}",
            f"KERNEL_RUN={kernel_url}",
            f"STAGE_SHA={stage_run.get('headSha', '')}",
            f"KERNEL_SHA={kernel_run.get('headSha', '')}",
            "",
        ]
    )
    (work / "inputs.env").write_text(text, encoding="utf-8")
    print(text, end="", flush=True)


def self_test() -> None:
    feature_then_main = [
        {"conclusion": "success", "headBranch": "feature", "databaseId": 9},
        {"conclusion": "success", "headBranch": "main", "databaseId": 4},
    ]
    if select_run(feature_then_main)["databaseId"] != 4:
        die("select_run did not prefer main")
    failed_main = [
        {"conclusion": "failure", "headBranch": "main", "databaseId": 8},
        {"conclusion": "success", "headBranch": "main", "databaseId": 3},
        {"conclusion": "success", "headBranch": "other", "databaseId": 2},
    ]
    if select_run(failed_main)["databaseId"] != 3:
        die("select_run kept a failed main run")
    only_other = [{"conclusion": "success", "headBranch": "other", "databaseId": 7}]
    if select_run(only_other)["databaseId"] != 7:
        die("select_run dropped the only success")
    try:
        select_run([{"conclusion": "failure", "headBranch": "main", "databaseId": 1}])
    except Fail:
        pass
    else:
        die("select_run accepted a failed run")
    print("self-test ok", flush=True)


def main() -> int:
    try:
        self_test()
        if "--self-test" in sys.argv[1:]:
            return 0
        fetch(work_dir())
    except Fail as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
