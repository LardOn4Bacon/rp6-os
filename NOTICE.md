# Notice and credits

This repository is research and build scaffolding for rp6-os. It is not affiliated with Retroid, Qualcomm, Valve, Armada, or ROCKNIX.

## No firmware blobs

Do not commit GPU, DSP, Wi-Fi, Bluetooth, speaker-tuning, or bootloader binaries. Redistributable blobs are downloaded at image-build time from linux-firmware. Device-specific blobs are copied from the owner's own stock partitions when a later phase is allowed to read them. The check is `scripts/check_repo.py`.

## Credits

rp6-os depends on work it did not do. Names, licenses, and links are collected in [PLATFORM.md](PLATFORM.md) under "Prior work". In short: mainline Linux and Mesa, ROCKNIX, Armada (GPL-2.0-or-later), OpenABL (GPL-3.0-or-later, Open Handheld Collective), Retroid's published 7.3 kernel branch, FEX-Emu, and Valve's Steam Play stack. Those projects keep their own licenses. Nothing here relicenses them.

The SD card follows OpenABL 1.2's Boot Loader Specification scan and Armada's ESP layout (`loader/entries`, `dtbs/qcom`). No OpenABL or Armada source file is copied into this repository. The Python that writes the entries is original.

A public document named Spades Port `PORTING.md` was not found while writing PLATFORM.md. If that write-up shows up, add it here before any of its device-tree or boot text is reused.

The UART gamepad driver in `kernel/patches/0003-input-rsinput-gamepad.patch` is Teguh Sobirin's `rsinput.c` from RetroidPocket/linux `retroidpocket/v7.3` at `2209a42da1a891d0d140293f5831c50e4aa9cc61`. SPDX GPL-2.0-only. Copyright (C) 2024 Teguh Sobirin. The binding file in that patch is SPDX GPL-2.0-only OR BSD-2-Clause. The RP6 node in `kernel/patches/0004-arm64-dts-qcom-rp6-uart-gamepad.patch` is from that tree's `qcs8550-retroidpocket-common.dtsi` and `qcs8550-retroidpocket-rp6.dts`, SPDX BSD-3-Clause, copyright Teguh Sobirin. ROCKNIX's force-feedback follow-ups are not included.

## Gamescope, FEX, and SwiftShader

`overlay/gui-wm/gamescope` is Gentoo's `gamescope-3.17.1.ebuild` (GPL-2, copyright Gentoo Authors) with `~arm64` added. The patches under `files/` are Gentoo's, written by James Le Cuirot, so the release tarball builds without git submodules. Upstream is ValveSoftware/gamescope, BSD-2.

`overlay/app-emulation/FEX` follows the Asahi overlay's FEX-2610 ebuild (GPL-2, Asahi overlay authors), including the vendored commit ids for rpmalloc, jemalloc, cpp-optparse, and unordered_dense. The ioctl emulator also needs `FEX-Emu/drm-headers` at `3e498369`, the submodule pin of tag FEX-2610. Those headers are MIT UAPI copies. Upstream FEX is MIT. Thunks are not built. The x86-64 rootfs is fetched from `https://rootfs.fex-emu.gg/RootFS_links.json` and is not committed.

The QEMU session test installs a second Mesa, built with lavapipe against Gentoo's llvm:22 binpkg. That binhost is not the device binhost, and its ICD is not the device default. The device Mesa stays `-llvm` with freedreno and Turnip. SwiftShader is not used: it does not advertise the dma-buf and robustness2 extensions gamescope requires.

The Steam client is not in this repository. `scripts/fetch_steam_client.py` downloads it from `https://client-update.fastly.steamstatic.com/steam_client_linuxarm64`. Those bytes are proprietary, under Valve's Steam Subscriber Agreement.

## RetroArch, Decky, and the layers

`overlay/games-emulation/retroarch` is an original ebuild for libretro/RetroArch (GPL-3). The configure switches follow the shape of the guru overlay's RetroArch ebuild (GPL-2). No core, BIOS, or game is installed. ES-DE is not packaged.

Decky Loader is fetched at first online boot from the SteamDeckHomebrew/decky-loader release. It is not committed. The OpenRC service is original. The Decky plugins under `boot/decky/` are original and talk to local helpers. Armada Store and Armada Emulation are not included. The armada-control helper is an original sysfs program. No Armada source file is copied.

lsfg-vk is fetched from the upstream PancakeTAS/lsfg-vk release when an online boot runs. The Lossless Scaling DLL is not downloaded. OptiScaler ARM64EC is fetched from the upstream optiscaler/OptiScaler release when an asset name contains ARM64EC. Those bytes are not committed. Their licenses stay the upstream projects' licenses.

## Kernel patches

`kernel/patches/` is GPL-2.0-only for the panel driver change and BSD-3-Clause for the board devicetree change, matching the files those patches edit. The Pocket 6 panel node takes its DSI port, reset gpio, and regulator phandles from Retroid's published `qcs8550-retroidpocket-rp6.dts` (SPDX BSD-3-Clause, copyright Teguh Sobirin). The two rear-paddle GPIOs and their keycodes are from ROCKNIX's `qcs8550-retroidpocket-rp6.dts` (SPDX BSD-3-Clause, copyright ROCKNIX). ROCKNIX's linux package file is SPDX GPL-2.0-or-later, and the package license line is GPL-2.0-only. The gamepad node quoted in the board patch header is from ROCKNIX's `qcs8550-ayn-common.dtsi` (SPDX BSD-3-Clause, copyright Teguh Sobirin). That AYN node is not instantiated. The node this tree builds is the Retroid one named in the credits above. None of those files are copied in whole. No firmware blob is added.
