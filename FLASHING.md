# Writing the rp6-os card

The Pocket 6 already runs OpenABL 1.2. These steps only write a microSD card on a PC and then use the menu that is already there. They do not flash the bootloader, and they do not write the handheld's internal storage. **Untested on device.**

Leave OpenABL at 1.2. A newer OpenABL does not start Zaviya's boot images, and this project has not checked a version newer than 1.2 on this card. Do not run `flash_abl.sh`, do not copy an `openabl` folder onto internal storage, and do not use fastboot.

## On Windows 10

The image file is `rp6-os-sd.img.zst`, a zstd-compressed disk image. Download it from the [sd-image workflow on main](https://github.com/LardOn4Bacon/rp6-os/actions/workflows/sd-image.yml?query=branch%3Amain). Open the newest successful run. The artifact is named `sd-image-mbr`. Inside it, the image is `rp6-os-sd.img.zst` and the checksum file next to it is `rp6-os-sd.img.zst.sha256`. GitHub requires you to be signed in to download Actions artifacts.

Decompress `rp6-os-sd.img.zst` with the Windows build of zstd (`zstd -d rp6-os-sd.img.zst`). That writes `rp6-os-sd.img`. The file you write to the card is that `.img`, the whole disk, not a file copied into a folder on the card.

Either of these writers works:

1. [balenaEtcher](https://etcher.balena.io/). Flash from file, choose `rp6-os-sd.img`, choose the microSD card, and flash.
2. [Raspberry Pi Imager](https://www.raspberrypi.com/software/). Choose "Use custom", then `rp6-os-sd.img`, then the card, and write.

Pick the card, not the PC's own disk. If Windows offers to format the card afterwards, decline. The image is an MBR disk, the same kind of table Armada writes. The first partition is the FAT one, marked bootable. The other three are the two Linux slots and a data partition. Write the whole image. Do not create or resize the partitions yourself. On first boot the system grows that data partition to the rest of this card and binds it over `/home`. That growth only touches this card.

## On the Pocket 6

Put the card in the slot. Hold Volume Down while pressing power. The screen opens **OpenABL v1.2**.

- Device model: **Retroid Pocket 6**
- If the menu shows Boot source, set it to **SD card**
- Boot mode: **Linux**
- Start

Volume Up and Volume Down move the highlight. Power selects. Do not confirm an item that says flash, fastboot, EDL, or uninstall.

The menu remembers Device model and Boot mode. That is the bootloader already on the device saving its own menu. It is not a bootloader update.

## First test

Untested on device. The card writes a plain-text log on the FAT volume while it is on, so you can read it on Windows. There is no terminal on the handheld.

After `Run /sbin/init`, the panel should keep printing OpenRC lines. Those lines were missing on the first card because the command line had no `console=` and the text was going to the UART. A line about ext4 recovery on `mmcblk0p2` is the journal from a hard power-off. It is harmless. You do not need to repair the card for that line.

The image copies signed firmware (ADSP, and the speaker calibration if it is there) from the handheld's own internal storage. That copy is read-only. You do not run a command, and you do not write internal storage. If the copy does not find the files, the log says so.

1. Write the card, boot it with the steps above, and during the first minute press every button once, move both sticks fully, pull both triggers, and press both rear paddles. Volume and power are fine to press too. The button log starts as the system comes up, not after a Steam window.
2. Note what the screen shows: OpenABL, then text, a Steam window, or a message that gamescope did not start.
3. Hold power to turn it off, put the card in the PC, zip the `rp6os-logs` folder, and send it.

Windows shows the FAT volume as RP6-ESP. The folder for that boot is `rp6os-logs\<boot-number>-<slot>`. The highest boot number is the latest one. `input.txt` is the button test. `openrc.txt` is the service list. The log does not change the boot menu files.

## Back to Armada

Power off, take this card out, and put the Armada card back in. Power on. OpenABL boots the card that is in the slot. Android on the handheld is unchanged.

## Android

Hold Volume Up at power-on. That starts Android while Boot mode is Linux. The other way is the Volume Down menu: Boot mode **Android**, then Start.

## If Linux does not finish starting

The card tries slot A three times. If those starts never reach the system, the next power-on uses slot B. If slot B does not start either, power off and rewrite the card on the PC. Do not flash the handheld.
