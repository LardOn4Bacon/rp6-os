"""Decky backend for the OpenRC armada-control helper.

The helper listens on /run/rp6/armada.sock. This plugin does not talk
to a unit file. Armada Store and Armada Emulation are not loaded.
"""

from __future__ import annotations

import socket

SOCK = "/run/rp6/armada.sock"


def ask(line: str) -> str:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as handle:
        handle.settimeout(3)
        handle.connect(SOCK)
        handle.sendall((line.strip() + "\n").encode("utf-8"))
        return handle.recv(1024).decode("utf-8", "replace").strip()


class Plugin:
    async def get_status(self) -> str:
        return ask("status")

    async def set_profile(self, name: str) -> str:
        if name not in {"powersave", "balanced", "performance"}:
            return "unknown-profile"
        return ask(f"profile {name}")

    async def set_rgb(self, level: int) -> str:
        return ask(f"rgb {int(level)}")

    async def suspend(self) -> str:
        return ask("sleep")

    async def _main(self) -> None:
        return None

    async def _unload(self) -> None:
        return None
