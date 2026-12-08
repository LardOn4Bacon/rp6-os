# rp6-os

A lean Gentoo aarch64 system for the device owner's Retroid Pocket 6 (1080p, two rear buttons). The device does not compile. Images are cross-built in CI and published to a binhost. The first bootable image is an SD card. Internal storage stays untouched until phase 3, and only after an explicit approval.

Steam and PC games are the product. The machine boots into a Gamescope session running Steam Big Picture (`gamescope -e -- steam -gamepadui`) as user `gamer` on tty1. If the client has not been downloaded, that login runs the Valve bootstrap instead. RetroArch is a Steam shortcut. ES-DE is not part of this system. Box64 is not installed.

Hardware, boot chain, firmware rules, the Gentoo fit, and the ticket plan are in [PLATFORM.md](PLATFORM.md). Prior work and the no-blob rule are in [NOTICE.md](NOTICE.md). `scripts/build_stage_root.py` builds the pinned aarch64 OpenRC root from `build/pins.env`. `scripts/binhost.py` builds GPKG packages for that root and installs them with `emerge -G`. `scripts/build_kernel.py` builds `Image`, modules, and `qcs8550-retroidpocket-rp6.dtb` from the pinned mainline tree in `build/kernel.env`. QEMU virt does not load that DTB. `scripts/build_sd_image.py` packs that root and kernel into a GPT SD image, and `scripts/check_sd_image.py` mounts the image and checks the layout. `scripts/qemu_boot.py` boots that image with `qemu-system-aarch64 -M virt` and AAVMF, through `\EFI\BOOT\BOOTAA64.EFI`, and checks for `RP6OS_READY` on both slots. `scripts/session_qemu.py` installs the binhost into a root and boots `gamescope --backend headless` until `RP6OS_SESSION_UP`. Both boots are QEMU. Neither has been run on the Pocket 6.

Nothing in this repository has been run on the Pocket 6.
