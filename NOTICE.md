# Notice and credits

This repository is research and build scaffolding for rp6-os. It is not affiliated with Retroid, Qualcomm, Valve, Armada, or ROCKNIX.

## No firmware blobs

Do not commit GPU, DSP, Wi-Fi, Bluetooth, speaker-tuning, or bootloader binaries. Redistributable blobs are downloaded at image-build time from linux-firmware. Device-specific blobs are copied from the owner's own stock partitions when a later phase is allowed to read them. The check is `scripts/check_repo.py`.

## Credits

rp6-os depends on work it did not do. Names, licenses, and links are collected in [PLATFORM.md](PLATFORM.md) under "Prior work". In short: mainline Linux and Mesa, ROCKNIX, Armada, OpenABL, Retroid's published 7.3 kernel branch, FEX-Emu, and Valve's Steam Play stack. Those projects keep their own licenses. Nothing here relicenses them.

A public document named Spades Port `PORTING.md` was not found while writing PLATFORM.md. If that write-up shows up, add it here before any of its device-tree or boot text is reused.
