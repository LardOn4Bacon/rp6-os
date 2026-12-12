"""OptiScaler ARM64EC helper.

rp6-fetch-layers downloads the upstream ARM64EC asset into
~/.local/share/rp6/optiscaler when that asset exists. install_prefix
copies the staged tree into one Proton prefix under the gamer home.
A generic x64 build is not accepted by the fetcher.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

STAGE = Path.home() / ".local/share/rp6/optiscaler"
HELPER = "/usr/libexec/rp6-fetch-layers"


class Plugin:
    async def status(self) -> str:
        if not STAGE.is_dir():
            return "staged=no"
        files = [path.name for path in STAGE.iterdir() if path.is_file()]
        return "staged=yes files=" + ",".join(sorted(files)[:8])

    async def install_prefix(self, prefix: str) -> str:
        if not Path(HELPER).is_file():
            return "helper absent"
        proc = subprocess.run(
            [HELPER, "optiscaler-install", prefix],
            check=False,
            text=True,
            capture_output=True,
            timeout=60,
        )
        text = (proc.stdout or proc.stderr or "").strip()
        if proc.returncode != 0:
            return "fail " + text
        return text or "ok"

    async def _main(self) -> None:
        return None

    async def _unload(self) -> None:
        return None
