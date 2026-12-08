# rp6-os

A lean Gentoo aarch64 system for the device owner's Retroid Pocket 6 (1080p, two rear buttons). The device does not compile. Images are cross-built in CI and published to a binhost. The first bootable image is an SD card. Internal storage stays untouched until phase 3, and only after an explicit approval.

Steam and PC games are the product. The machine boots into a Gamescope session running Steam. RetroArch is a Steam shortcut. ES-DE is not part of this system.

Hardware, boot chain, firmware rules, the Gentoo fit, and the ticket plan are in [PLATFORM.md](PLATFORM.md). Prior work and the no-blob rule are in [NOTICE.md](NOTICE.md). `scripts/build_stage_root.py` builds the pinned aarch64 OpenRC root from `build/pins.env`. `scripts/binhost.py` builds GPKG packages for that root and installs them with `emerge -G`. `scripts/build_kernel.py` builds `Image`, modules, and `qcs8550-retroidpocket-rp6.dtb` from the pinned mainline tree in `build/kernel.env`. QEMU virt does not load that DTB.

Nothing in this repository has been run on the Pocket 6.
