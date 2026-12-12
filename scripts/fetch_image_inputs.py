#!/usr/bin/env python3
"""Download the stage-root, kernel, and binhost artifacts the SD image uses.

The image is built from the kernel and stage-root runs for this same
commit, plus the device binhost that supplies gamescope. Those workflows
start with this one, and their artifacts are not visible until they
finish, so this polls `gh` until the required runs exist. A missing or
failed same-commit kernel or stage-root run is a hard error. This does
not take an older successful run from main in that case. An unchanged
binhost reuses the newest successful run, including when a pull request
has started a redundant rebuild of the same packages.

The wait is 90 minutes. Kernel builds here finish in about 25 minutes;
the sd-image job's own timeout leaves room to assemble the image after
that. Listing and downloading retry a few times so a blip in the
Actions API does not fail the job.

Reuse is explicit and only for inputs this commit does not change.
Kernel inputs are `kernel/`, `scripts/build_kernel.py`,
`.github/workflows/kernel.yml`, and `build/kernel.env`. Stage-root
inputs are `scripts/build_stage_root.py`,
`.github/workflows/stage-root.yml`, `build/pins.env`, and
`keys/gentoo-release.asc`. Binhost inputs are `build/binhost.env`,
`build/pins.env`, `overlay/`, `scripts/binhost.py`,
`.github/workflows/binhost.yml`, and `keys/gentoo-release.asc`.
When the diff touches none of those and no
run for this commit shows up, the newest successful run on main (or the
newest success, if main has none) is reused. The log, the job summary,
and inputs.env all name that mode and the run id and SHA. An unknown
diff is treated as a change, so the same-commit run is required.

`select_run` is that reuse helper. `scripts/session_qemu.py` uses it
too. The SD image uses it for an unchanged binhost, and only after the
same-commit kernel and stage-root runs have been resolved.

Writes $WORK_DIR/inputs.env with the artifact paths, the input run ids
and SHAs, and the selection mode. Appends the same record to
$GITHUB_STEP_SUMMARY when Actions sets it.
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

# Kernel builds on main take about 25 minutes. 90 minutes covers a slow
# runner without consuming the whole sd-image job.
WAIT_SECONDS = 90 * 60
# A same-commit run is created with this workflow. Wait this long before
# deciding that an unchanged input was not built for this commit.
REUSE_GRACE_SECONDS = 3 * 60
POLL_SECONDS = 30
RUN_FIELDS = "databaseId,headBranch,conclusion,headSha,status,event"

# Files each producer reads. A commit that changes none of them may
# reuse the last green artifact. The lists are the documentation of
# that exception.
KERNEL_INPUTS = (
    "kernel/",
    "scripts/build_kernel.py",
    ".github/workflows/kernel.yml",
    "build/kernel.env",
)
STAGE_INPUTS = (
    "scripts/build_stage_root.py",
    ".github/workflows/stage-root.yml",
    "build/pins.env",
    "keys/gentoo-release.asc",
)
# Package bytes. scripts/install_device_packages.py only consumes the
# artifact, so a change there does not force a binhost rebuild.
BINHOST_INPUTS = (
    "build/binhost.env",
    "build/pins.env",
    "overlay/",
    "scripts/binhost.py",
    ".github/workflows/binhost.yml",
    "keys/gentoo-release.asc",
)
BINHOST_ARTIFACT = "binhost-arm64-openrc"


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


def wait_seconds() -> float:
    raw = os.environ.get("RP6_INPUT_WAIT_SECONDS", "").strip()
    if not raw:
        return float(WAIT_SECONDS)
    if not raw.isdigit() or int(raw) < 30:
        die(f"RP6_INPUT_WAIT_SECONDS is {raw}")
    return float(int(raw))


def grace_seconds() -> float:
    raw = os.environ.get("RP6_INPUT_REUSE_GRACE_SECONDS", "").strip()
    if not raw:
        return float(REUSE_GRACE_SECONDS)
    if not raw.isdigit() or int(raw) < 0:
        die(f"RP6_INPUT_REUSE_GRACE_SECONDS is {raw}")
    return float(int(raw))


def poll_seconds() -> float:
    raw = os.environ.get("RP6_INPUT_POLL_SECONDS", "").strip()
    if not raw:
        return float(POLL_SECONDS)
    if not raw.isdigit() or int(raw) < 5:
        die(f"RP6_INPUT_POLL_SECONDS is {raw}")
    return float(int(raw))


def current_branch() -> str:
    """Branch this workflow is building.

    pull_request sets GITHUB_HEAD_REF to the source branch and
    GITHUB_REF_NAME to a merge ref. push sets GITHUB_REF_NAME.
    """
    head = os.environ.get("GITHUB_HEAD_REF", "").strip()
    if head:
        return head
    ref = os.environ.get("GITHUB_REF_NAME", "").strip()
    if ref and not ref.endswith("/merge"):
        return ref
    return "main"


def choose_reuse_run(runs: list[dict], branch: str) -> dict:
    """Newest success on `branch`, then newest success on main.

    A cursor branch that already built its packages can reuse that
    artifact when a later commit does not change the inputs. main is
    the fallback when the branch has no successful run.
    """
    if branch and branch != "main":
        preferred = [
            run
            for run in runs
            if run.get("conclusion") == "success" and run.get("headBranch") == branch
        ]
        if preferred:
            return preferred[0]
    return select_run(runs, "main")


def select_run(runs: list[dict], branch: str = "main") -> dict:
    """Newest successful run, preferring `branch`.

    The SD image does not use this as its default. Same-commit runs win.
    This is the explicit reuse of an unchanged input, and the helper
    session_qemu uses to find a kernel.
    """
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
            try:
                return json.loads(proc.stdout)
            except json.JSONDecodeError as exc:
                die(f"gh returned non-json\n{exc}")
        last = proc.stderr.strip()
        print(f"gh attempt {attempt} failed: {last}", flush=True)
        time.sleep(5 * attempt)
    die(f"gh failed\n{last}")


def list_runs(workflow: str, commit: str = "", limit: str = "20") -> list[dict]:
    args = [
        "run",
        "list",
        "--repo",
        repo_name(),
        "--workflow",
        workflow,
        "--limit",
        limit,
        "--json",
        RUN_FIELDS,
    ]
    if commit:
        args.extend(["--commit", commit])
    payload = gh_json(args)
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


def run_done(run: dict) -> bool:
    status = str(run.get("status") or "")
    if status:
        return status == "completed"
    return bool(run.get("conclusion"))


def files_touch(files: list[str] | None, prefixes: tuple[str, ...]) -> bool:
    """True when `files` hits `prefixes`, or the diff is unknown.

    Unknown means the same-commit run is required. Reuse is only for a
    diff this function can see and that misses every prefix.
    """
    if files is None:
        return True
    for name in files:
        for prefix in prefixes:
            if prefix.endswith("/"):
                if name.startswith(prefix):
                    return True
            elif name == prefix:
                return True
    return False


def event_payload() -> dict:
    path = os.environ.get("GITHUB_EVENT_PATH", "").strip()
    if not path:
        return {}
    file = Path(path)
    if not file.is_file():
        return {}
    try:
        payload = json.loads(file.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {}
    return payload if isinstance(payload, dict) else {}


def target_sha() -> str:
    override = os.environ.get("RP6_INPUT_SHA", "").strip()
    if override:
        return override
    run_id = os.environ.get("GITHUB_RUN_ID", "").strip()
    if run_id:
        payload = gh_json(["run", "view", run_id, "--repo", repo_name(), "--json", "headSha"])
        if isinstance(payload, dict) and payload.get("headSha"):
            return str(payload["headSha"])
    event = event_payload()
    pull = event.get("pull_request")
    if isinstance(pull, dict):
        head = (pull.get("head") or {}).get("sha")
        if head:
            return str(head)
    sha = os.environ.get("GITHUB_SHA", "").strip()
    if not sha:
        die("no target commit (RP6_INPUT_SHA, GITHUB_RUN_ID, or GITHUB_SHA)")
    return sha


def changed_files(sha: str) -> list[str] | None:
    """Files this commit changes, or None when that list is not trustworthy."""
    repo = repo_name()
    event = event_payload()
    pull = event.get("pull_request")
    base = ""
    if isinstance(pull, dict):
        base = str((pull.get("base") or {}).get("sha") or "")
    try:
        if base:
            payload = gh_json(
                [
                    "api",
                    f"repos/{repo}/compare/{base}...{sha}",
                    "--jq",
                    "{files: [.files[].filename], truncated: .truncated}",
                ]
            )
            if not isinstance(payload, dict) or payload.get("truncated"):
                return None
            files = payload.get("files")
        else:
            files = gh_json(
                [
                    "api",
                    f"repos/{repo}/commits/{sha}",
                    "--jq",
                    "[.files[].filename]",
                ]
            )
    except Fail as exc:
        print(f"diff lookup failed, requiring same-sha inputs: {exc}", flush=True)
        return None
    if not isinstance(files, list) or any(not isinstance(item, str) for item in files):
        return None
    # The compare API caps the file list. A full page is not a complete diff.
    if len(files) >= 300:
        return None
    return files


def _same(runs: list[dict], sha: str) -> list[dict]:
    return [run for run in runs if run.get("headSha") == sha]


def _run_ref(run: dict) -> str:
    rid = run.get("databaseId")
    conclusion = run.get("conclusion") or run.get("status") or "unknown"
    url = run_url(repo_name(), run) if rid else ""
    return f"{rid} ({conclusion}) {url}".strip()


def decide(
    workflow: str,
    runs: list[dict],
    sha: str,
    changed: bool,
    elapsed: float,
    timeout: float = WAIT_SECONDS,
    grace: float = REUSE_GRACE_SECONDS,
    strict: bool = True,
) -> tuple[str, dict | None, str]:
    """Choose a run, or ask the caller to poll again.

    Returns `("use", run, "same-sha")`, `("wait", None, reason)`, or
    `("reuse", None, "reuse-unchanged")`. A failed same-commit run and a
    timeout raise Fail when `strict` is set. Neither path returns an
    older commit in that case. `strict` is off for an unchanged binhost:
    a pull request still starts binhost.yml, and waiting out that rebuild
    would burn the image job's budget on packages this commit did not change.
    A same-sha success is still preferred when it has already finished.
    """
    same = _same(runs, sha)
    success = [run for run in same if run.get("conclusion") == "success" and run_done(run)]
    if success:
        return "use", success[0], "same-sha"
    if not strict and not changed and elapsed >= grace:
        return "reuse", None, "reuse-unchanged"
    pending = [run for run in same if not run_done(run)]
    failed = [
        run
        for run in same
        if run_done(run) and run.get("conclusion") not in ("success", "skipped")
    ]
    if not pending and not failed and same and all(run.get("conclusion") == "skipped" for run in same):
        if changed:
            refs = "; ".join(_run_ref(run) for run in same)
            raise Fail(
                f"{workflow} for {sha} was skipped: {refs}. Refusing to use an older commit."
            )
        return "reuse", None, "reuse-unchanged"
    if failed and not pending:
        refs = "; ".join(_run_ref(run) for run in failed)
        raise Fail(
            f"{workflow} run for {sha} concluded without success: {refs}. "
            "Refusing to use an older commit."
        )
    waiting = pending or changed or elapsed < grace
    if waiting:
        if elapsed >= timeout:
            detail = ", ".join(_run_ref(run) for run in same) or "no run for this sha"
            raise Fail(
                f"timed out after {int(timeout)}s waiting for a successful {workflow} "
                f"run for {sha} ({detail}). Refusing to use an older commit."
            )
        if pending:
            return "wait", None, "pending"
        if changed:
            return "wait", None, "changed"
        return "wait", None, "grace"
    return "reuse", None, "reuse-unchanged"


def reuse_unchanged(workflow: str, sha: str) -> dict:
    try:
        run = choose_reuse_run(list_runs(workflow, limit="40"), current_branch())
    except Fail as exc:
        raise Fail(
            f"{workflow}: this commit does not touch those inputs, no run for {sha} "
            f"appeared, and there is no successful run to reuse. {exc}"
        ) from exc
    reused = str(run.get("headSha", ""))
    if reused == sha:
        print(f"{workflow}: same-sha run {run['databaseId']} sha {sha}", flush=True)
        return run
    print(
        f"{workflow}: reuse-unchanged run {run['databaseId']} sha {reused} "
        f"for commit {sha}. This commit does not touch that workflow's inputs, "
        "and no same-sha run appeared. Recorded as reuse-unchanged.",
        flush=True,
    )
    return run


def poll_once(
    workflow: str, sha: str, changed: bool, elapsed: float, strict: bool = True
) -> tuple[dict | None, str]:
    timeout = wait_seconds()
    try:
        runs = list_runs(workflow, commit=sha)
    except Fail as exc:
        print(f"{workflow}: listing runs failed: {exc}", flush=True)
        if elapsed >= timeout:
            die(
                f"timed out after {int(timeout)}s waiting for a successful {workflow} "
                f"run for {sha}. Last error: {exc}. Refusing to use an older commit."
            )
        return None, "list-failed"
    action, chosen, reason = decide(
        workflow,
        runs,
        sha,
        changed,
        elapsed,
        timeout=timeout,
        grace=grace_seconds(),
        strict=strict,
    )
    if action == "wait":
        if runs:
            detail = ", ".join(
                f"{run.get('databaseId')}={run.get('status') or '?'}/{run.get('conclusion') or '-'}"
                for run in runs
            )
        else:
            detail = reason
        print(f"waiting for {workflow} {sha}: {detail} elapsed={int(elapsed)}s", flush=True)
        return None, reason
    if action == "reuse":
        if changed:
            die(f"{workflow} inputs changed and no same-sha run was available")
        chosen = reuse_unchanged(workflow, sha)
        why = "same-sha" if str(chosen.get("headSha", "")) == sha else "reuse-unchanged"
        if why != "same-sha" and str(chosen.get("headSha", "")) == "":
            die(f"{workflow} reuse run {chosen.get('databaseId')} has no sha")
        return chosen, why
    if chosen is None:
        die(f"{workflow} chose a run without a record")
    got = str(chosen.get("headSha", ""))
    if got != sha:
        die(f"{workflow} selected run {chosen.get('databaseId')} sha {got}, wanted {sha}")
    print(f"{workflow}: same-sha run {chosen['databaseId']} sha {got}", flush=True)
    return chosen, "same-sha"


def wait_for_inputs(
    sha: str, stage_changed: bool, kernel_changed: bool, binhost_changed: bool
) -> tuple[dict, str, dict, str, dict, str]:
    """Poll stage-root, kernel, and binhost together."""
    started = time.monotonic()
    # strict is off only for an unchanged binhost. Kernel and stage keep
    # waiting for a same-sha run that this commit's workflow started.
    jobs = {
        "stage-root.yml": (stage_changed, True),
        "kernel.yml": (kernel_changed, True),
        "binhost.yml": (binhost_changed, binhost_changed),
    }
    chosen: dict[str, dict] = {}
    why: dict[str, str] = {}
    while len(chosen) < len(jobs):
        elapsed = time.monotonic() - started
        for workflow, (changed, strict) in jobs.items():
            if workflow in chosen:
                continue
            run, reason = poll_once(workflow, sha, changed, elapsed, strict=strict)
            if run is None:
                continue
            if changed and reason != "same-sha":
                die(f"{workflow} inputs changed but selection was {reason}")
            chosen[workflow] = run
            why[workflow] = reason
        if len(chosen) == len(jobs):
            return (
                chosen["stage-root.yml"],
                why["stage-root.yml"],
                chosen["kernel.yml"],
                why["kernel.yml"],
                chosen["binhost.yml"],
                why["binhost.yml"],
            )
        time.sleep(poll_seconds())
    die("stopped waiting without the image inputs")


def provenance_lines(
    sha: str,
    stage: dict,
    stage_why: str,
    kernel: dict,
    kernel_why: str,
    binhost: dict,
    binhost_why: str,
) -> list[tuple[str, str]]:
    repo = repo_name()
    return [
        ("input_sha", sha),
        ("stage_run_id", str(stage["databaseId"])),
        ("stage_sha", str(stage.get("headSha", ""))),
        ("stage_select", stage_why),
        ("stage_run", run_url(repo, stage)),
        ("kernel_run_id", str(kernel["databaseId"])),
        ("kernel_sha", str(kernel.get("headSha", ""))),
        ("kernel_select", kernel_why),
        ("kernel_run", run_url(repo, kernel)),
        ("binhost_run_id", str(binhost["databaseId"])),
        ("binhost_sha", str(binhost.get("headSha", ""))),
        ("binhost_select", binhost_why),
        ("binhost_run", run_url(repo, binhost)),
    ]


def format_summary(lines: list[tuple[str, str]]) -> str:
    by_key = dict(lines)
    rows = []
    notes = []
    for label, prefix in (("stage-root", "stage"), ("kernel", "kernel"), ("binhost", "binhost")):
        select = by_key[f"{prefix}_select"]
        run_id = by_key[f"{prefix}_run_id"]
        url = by_key[f"{prefix}_run"]
        got = by_key[f"{prefix}_sha"]
        rows.append(f"| {label} | {select} | [{run_id}]({url}) | `{got}` |")
        if select == "reuse-unchanged":
            notes.append(
                f"{label}: explicit reuse of run {run_id} sha {got} "
                "because this commit does not change those inputs."
            )
        elif got != by_key["input_sha"]:
            notes.append(f"{label}: sha {got} does not match {by_key['input_sha']}")
    note = ("\n".join(notes) + "\n\n") if notes else ""
    plain = "".join(f"{key}={value}\n" for key, value in lines)
    return (
        "### SD image inputs\n\n"
        "| input | selection | run | sha |\n"
        "| --- | --- | --- | --- |\n"
        + "\n".join(rows)
        + "\n\n"
        + note
        + "```\n"
        + plain
        + "```\n"
    )


def inputs_env_text(
    provenance: list[tuple[str, str]], rootfs: str, kernel_dir: str, binhost_dir: str
) -> str:
    """Uppercase keys. build_sd_image.load_inputs matches INPUT_SHA, not input_sha."""
    rows = [(key.upper(), value) for key, value in provenance]
    rows.extend([("ROOTFS", rootfs), ("KERNEL_DIR", kernel_dir), ("BINHOST_DIR", binhost_dir)])
    return "".join(f"{key}={value}\n" for key, value in rows)


def write_job_summary(text: str) -> None:
    path = os.environ.get("GITHUB_STEP_SUMMARY", "").strip()
    if not path:
        return
    try:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(text)
    except OSError as exc:
        die(f"could not write the job summary: {exc}")


def fetch(work: Path) -> None:
    sha = target_sha()
    print(f"input_sha={sha}", flush=True)
    files = changed_files(sha)
    stage_changed = files_touch(files, STAGE_INPUTS)
    kernel_changed = files_touch(files, KERNEL_INPUTS)
    binhost_changed = files_touch(files, BINHOST_INPUTS)
    print(
        f"stage_inputs_changed={str(stage_changed).lower()} "
        f"kernel_inputs_changed={str(kernel_changed).lower()} "
        f"binhost_inputs_changed={str(binhost_changed).lower()}",
        flush=True,
    )
    stage_run, stage_why, kernel_run, kernel_why, binhost_run, binhost_why = wait_for_inputs(
        sha, stage_changed, kernel_changed, binhost_changed
    )
    stage_dir = work / "in" / STAGE_ARTIFACT
    kernel_dir = work / "in" / KERNEL_ARTIFACT
    binhost_dir = work / "in" / BINHOST_ARTIFACT
    download(int(stage_run["databaseId"]), STAGE_ARTIFACT, stage_dir)
    download(int(kernel_run["databaseId"]), KERNEL_ARTIFACT, kernel_dir)
    download(int(binhost_run["databaseId"]), BINHOST_ARTIFACT, binhost_dir)
    rootfs = stage_dir / ROOTFS_NAME
    if not rootfs.is_file():
        die(f"stage artifact has no {ROOTFS_NAME}")
    for name in ("Image", DTB_FILE, MODULES_TAR):
        if not (kernel_dir / name).is_file():
            die(f"kernel artifact has no {name}")
    if not (binhost_dir / "Packages").is_file():
        die("binhost artifact has no Packages index")
    lines = provenance_lines(
        sha, stage_run, stage_why, kernel_run, kernel_why, binhost_run, binhost_why
    )
    text = inputs_env_text(lines, str(rootfs), str(kernel_dir), str(binhost_dir))
    (work / "inputs.env").write_text(text, encoding="utf-8")
    summary = format_summary(lines)
    write_job_summary(summary)
    print(summary, end="", flush=True)
    print(text, end="", flush=True)


def _run(rid: int, sha: str, conclusion: str, status: str = "completed", branch: str = "main") -> dict:
    return {
        "databaseId": rid,
        "headSha": sha,
        "headBranch": branch,
        "conclusion": conclusion,
        "status": status,
    }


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
    branch_then_main = [
        {"conclusion": "success", "headBranch": "cursor/example", "databaseId": 9},
        {"conclusion": "success", "headBranch": "main", "databaseId": 4},
    ]
    if choose_reuse_run(branch_then_main, "cursor/example")["databaseId"] != 9:
        die("reuse did not keep the branch package set")
    if choose_reuse_run(branch_then_main, "main")["databaseId"] != 4:
        die("reuse on main did not stay on main")
    if choose_reuse_run(branch_then_main, "cursor/missing")["databaseId"] != 4:
        die("reuse without a branch run did not fall back to main")
    try:
        select_run([{"conclusion": "failure", "headBranch": "main", "databaseId": 1}])
    except Fail:
        pass
    else:
        die("select_run accepted a failed run")

    if WAIT_SECONDS < 45 * 60:
        die("wait for same-sha runs is under 45 minutes")
    if WAIT_SECONDS > 150 * 60:
        die("input wait leaves no time to assemble the image")
    if REUSE_GRACE_SECONDS < 60:
        die("reuse grace is under a minute")
    if POLL_SECONDS < 5:
        die("poll interval is too fast")
    workflow = (REPO / ".github" / "workflows" / "sd-image.yml").read_text(encoding="utf-8")
    first_timeout = workflow.split("timeout-minutes:", 1)[1].splitlines()[0].strip()
    if first_timeout != "180":
        die(f"sd-image job timeout is {first_timeout}")
    stage_workflow = (REPO / ".github" / "workflows" / "stage-root.yml").read_text(encoding="utf-8")
    if 'branches: [main, "cursor/**"]' not in stage_workflow:
        die("stage-root does not run on cursor branches")

    old = _run(4, "old", "success")
    fresh = _run(25, "new", "success")
    racing = [old, _run(25, "new", "", status="in_progress")]
    action, chosen, reason = decide("kernel.yml", racing, "new", True, 0, timeout=100, grace=10)
    if action != "wait" or chosen is not None or reason != "pending":
        die(f"in-progress same-sha run was not a wait: {action} {chosen} {reason}")
    action, chosen, reason = decide("kernel.yml", [old, fresh], "new", True, 0, timeout=100, grace=10)
    if action != "use" or chosen is None or chosen["databaseId"] != 25 or reason != "same-sha":
        die(f"same-sha success lost to an older main run: {action} {chosen} {reason}")
    try:
        decide("kernel.yml", [old, _run(8, "new", "failure")], "new", False, 0, timeout=100, grace=10)
    except Fail as exc:
        if "8" not in str(exc) or "Refusing to use an older commit" not in str(exc):
            die(f"failed same-sha run was unclear: {exc}")
    else:
        die("failed same-sha run fell back to an older commit")
    try:
        decide("kernel.yml", [old], "new", True, 100, timeout=100, grace=10)
    except Fail as exc:
        if "timed out" not in str(exc) or "Refusing to use an older commit" not in str(exc):
            die(f"timeout did not refuse an older commit: {exc}")
    else:
        die("timeout accepted an older commit")
    action, chosen, reason = decide("kernel.yml", [old], "new", False, 0, timeout=100, grace=10)
    if action != "wait" or reason != "grace":
        die(f"unchanged inputs reused before the grace period: {action} {reason}")
    action, chosen, reason = decide("kernel.yml", [old], "new", False, 10, timeout=100, grace=10)
    if action != "reuse" or reason != "reuse-unchanged":
        die(f"unchanged inputs did not reuse explicitly: {action} {reason}")
    action, chosen, reason = decide(
        "kernel.yml",
        [old, _run(25, "new", "", status="queued")],
        "new",
        False,
        50,
        timeout=100,
        grace=10,
    )
    if action != "wait" or reason != "pending":
        die(f"queued same-sha run was reused: {action} {reason}")
    action, chosen, reason = decide(
        "kernel.yml", [old, _run(11, "new", "skipped")], "new", False, 0, timeout=100, grace=10
    )
    if action != "reuse" or reason != "reuse-unchanged":
        die(f"skipped unchanged workflow did not reuse: {action} {reason}")
    try:
        decide("kernel.yml", [_run(11, "new", "skipped")], "new", True, 0, timeout=100, grace=10)
    except Fail as exc:
        if "skipped" not in str(exc) or "Refusing to use an older commit" not in str(exc):
            die(f"skipped changed workflow was unclear: {exc}")
    else:
        die("skipped changed workflow reused an older commit")
    if not files_touch(None, KERNEL_INPUTS):
        die("unknown diff was treated as unchanged")
    if not files_touch(["kernel/rp6.fragment"], KERNEL_INPUTS):
        die("kernel fragment was treated as unchanged")
    if files_touch(["README.md", "scripts/qemu_boot.py"], KERNEL_INPUTS):
        die("docs and qemu-boot were treated as kernel inputs")
    if files_touch(["scripts/build_stage_root.py"], KERNEL_INPUTS):
        die("stage-root script was treated as a kernel input")
    if not files_touch(["keys/gentoo-release.asc"], STAGE_INPUTS):
        die("stage signing key was treated as unchanged")
    if files_touch(["overlay/profiles/repo_name"], STAGE_INPUTS):
        die("overlay was treated as a stage-root input")
    if not files_touch(["overlay/gui-wm/gamescope/gamescope-3.17.1.ebuild"], BINHOST_INPUTS):
        die("gamescope ebuild was treated as outside the binhost")
    if files_touch(["scripts/install_device_packages.py", "boot/rp6-firmware"], BINHOST_INPUTS):
        die("image install files were treated as binhost inputs")
    if not files_touch(["build/binhost.env"], BINHOST_INPUTS):
        die("binhost env was treated as unchanged")

    binhost_run = _run(27, "oldbin", "success")
    lines = provenance_lines(
        "new", fresh, "same-sha", _run(26, "new", "success"), "same-sha", binhost_run, "reuse-unchanged"
    )
    summary = format_summary(lines)
    if "25" not in summary or "26" not in summary or "same-sha" not in summary or "input_sha=new" not in summary:
        die(f"summary dropped a run id or sha\n{summary}")
    reused = format_summary(
        provenance_lines("new", old, "reuse-unchanged", fresh, "same-sha", binhost_run, "reuse-unchanged")
    )
    if "reuse-unchanged" not in reused or "explicit reuse" not in reused or "sha old" not in reused:
        die(f"reuse summary was not explicit\n{reused}")
    env_text = inputs_env_text(lines, "/tmp/r", "/tmp/k", "/tmp/b")
    found: dict[str, str] = {}
    for raw in env_text.splitlines():
        key, value = raw.split("=", 1)
        found[key] = value
    from build_sd_image import PROVENANCE, check_provenance  # noqa: E402

    missing = [key for key in PROVENANCE if key not in found]
    if missing:
        die(f"inputs.env keys do not match the image manifest reader: {missing}")
    check_provenance(found)
    if (
        found["ROOTFS"] != "/tmp/r"
        or found["KERNEL_DIR"] != "/tmp/k"
        or found["BINHOST_DIR"] != "/tmp/b"
        or found["INPUT_SHA"] != "new"
    ):
        die(f"inputs.env dropped a path or the target sha\n{env_text}")
    action, chosen, reason = decide(
        "binhost.yml",
        [old, _run(25, "new", "", status="queued")],
        "new",
        False,
        50,
        timeout=100,
        grace=10,
        strict=False,
    )
    if action != "reuse" or reason != "reuse-unchanged":
        die(f"unchanged binhost waited on an in-progress rebuild: {action} {reason}")
    action, chosen, reason = decide(
        "binhost.yml",
        [old, fresh],
        "new",
        False,
        50,
        timeout=100,
        grace=10,
        strict=False,
    )
    if action != "use" or chosen is None or chosen["databaseId"] != 25:
        die(f"finished same-sha binhost was not preferred: {action} {chosen}")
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
