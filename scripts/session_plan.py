#!/usr/bin/env python3
"""Choose the Gamescope client. The shell in boot/rp6-session-user matches this.

QEMU virt never downloads. A ready Steam client wins over the network.
Online with no client runs the in-compositor bootstrap. Offline launches
RetroArch when that binary is installed, and the Turnip proof otherwise.
"""

from __future__ import annotations

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]


def choose_client(
    *,
    qemu: bool,
    lavapipe: bool,
    steam_ready: bool,
    online: bool,
    retroarch: bool,
) -> str:
    if qemu:
        return "qemu-steam" if lavapipe else "deferred"
    if steam_ready:
        return "steam"
    if online:
        return "bootstrap"
    if retroarch:
        return "retroarch"
    return "proof"


def assert_shell(text: str) -> None:
    """The device script must keep the QEMU exit before any download."""
    head = text.index("--backend headless")
    leave = text.index("exit $?", head)
    bootstrap = text.index("rp6-online-bootstrap")
    if bootstrap < leave:
        raise SystemExit("online bootstrap runs on the QEMU path")
    for needle in (
        "-e -- steam -gamepadui",
        "-steamos3 -steampal -steamdeck",
        "-cef-enable-remote-debugging",
        "/usr/bin/retroarch",
        "rp6-turnip-proof",
        "RP6OS_SESSION_OFFLINE",
        "RP6OS_SESSION_DEFERRED",
    ):
        if needle not in text:
            raise SystemExit(f"session script is missing {needle}")
    if "box64" in text.casefold():
        raise SystemExit("session script names box64")
    if "es-de" in text.casefold() or "emulationstation" in text.casefold():
        raise SystemExit("session script names ES-DE")


def self_test() -> None:
    cases = [
        (True, False, True, True, True, "deferred"),
        (True, True, False, True, True, "qemu-steam"),
        (False, False, True, False, True, "steam"),
        (False, False, True, True, False, "steam"),
        (False, False, False, True, True, "bootstrap"),
        (False, False, False, False, True, "retroarch"),
        (False, False, False, False, False, "proof"),
    ]
    for qemu, lavapipe, steam, online, retro, want in cases:
        got = choose_client(
            qemu=qemu,
            lavapipe=lavapipe,
            steam_ready=steam,
            online=online,
            retroarch=retro,
        )
        if got != want:
            raise SystemExit(f"choose_client {got} != {want}")
    script = REPO / "boot" / "rp6-session-user"
    assert_shell(script.read_text(encoding="utf-8"))
    print("session-plan self-test ok", flush=True)


def main() -> int:
    if "--self-test" in sys.argv[1:]:
        self_test()
        return 0
    qemu = "--qemu" in sys.argv[1:]
    lavapipe = "--lavapipe" in sys.argv[1:]
    steam = "--steam" in sys.argv[1:]
    online = "--online" in sys.argv[1:]
    retroarch = "--retroarch" in sys.argv[1:]
    print(
        choose_client(
            qemu=qemu,
            lavapipe=lavapipe,
            steam_ready=steam,
            online=online,
            retroarch=retroarch,
        ),
        flush=True,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
