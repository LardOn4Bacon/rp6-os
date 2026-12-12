# Retroid Pocket 6 platform notes

Research date: 2026-12-07. Snapshot of mainline used below: Linux `v7.4-rc6`. ROCKNIX files were read from the `next` branch on that date. The first draft of this file selected systemd. On 2026-12-07 the device owner chose OpenRC. [Init system](#init-system) and the phase 1 tickets record that choice. **Nothing here has been run on the device. Every item that would execute on the device owner's Pocket 6 is untested on device.**

This file is the hardware and packaging contract for rp6-os. A factual sentence ends with a source number. The URL for that number is in [Sources](#sources). Where two sources disagree, both are cited and the disagreement is marked **unverified** or **open question**. Marketing names are not treated as a core list for `-mcpu`.

Owner and target: the device owner's Retroid Pocket 6, the 1080p unit with two rear buttons. On 2026-12-08 he read the OpenABL 1.2 info screen on that unit [88]. Holding Volume Down at power-on opens "OpenABL v1.2". The screen showed SoC Dragonwing QCS8550; chip qcs_kailua v2.0, id 603, raw 0x252; platform HDK v1.0, subtype 0; PMICs 0x4a 2.1, 0x49 2.0, 0x45 2.0 three times, 0x46 2.0, 0x45 2.0, and 0x47 2.1; Android build `qti/qssi/qssi:13/tkq1.231222.001/rp606152229:user/release-keys`; UEFI firmware "Qualcomm Technologies Inc 24614.1554"; panel `vtdr6130_visionx_cog_cmd` with command line `msm_drm.dsi_display0=qcom,mdss_dsi_vtdr6130_visionx_cog_cmd:`; storage UFS, YMTC; RAM 12 GB with 11 GB usable. He typed the panel token as "visionx", so the Visionox reading is his, not a second photo of the letters. Chip id 603 matches the `qcom,msm-id` number in the downstream Pocket 6 files [17][83]. The raw value 0x252 is a different number. How OpenABL turns one into the other was not read. **Untested as a boot of this image.**

## Product scope

Decided 2026-12-07, and it overrides the earlier "ES-DE plus emulators, Steam beside them" sketch:

1. Steam and PC games come first. The stack is Steam, FEX-Emu for x86 translation, Wine/Proton, and DXVK/VKD3D on Mesa Turnip. Box64 is a fallback to keep in mind, not the default path. The goal is that most of his Steam library runs. That is a goal. Current driver evidence does not support promising it. See [PC games](#pc-games-steam-fex-proton-turnip).
2. Emulation is second and goes through RetroArch (the frontend and its cores). ES-DE is out.
3. The machine boots into a Gamescope session with Steam as the home screen. RetroArch is a Steam shortcut. The UI is controller-only.
4. First boot is a controller-driven wizard for Wi-Fi, Steam sign-in, and storage. No terminal.
5. Updates are one button in a menu, with automatic rollback if the new slot does not reach the session. Defaults stay in the image so he does not edit config files.
6. Phase 1 is an SD-card image. Internal storage, including `abl_a`, `abl_b`, `misc`, and Android userdata, is not written. Phase 3 is the first time an internal write is even eligible, and only after he explicitly approves a backup/restore procedure.

## SoC, CPU, GPU, RAM

### Names, and they do not all match

| What a source calls the chip | Source |
| --- | --- |
| "8 Gen 2" | Retroid's store page [1] |
| Dragonwing QCS8550 | LineageOS wiki [2] |
| `qcom,qcs8550` and `qcom,sm8550` in `compatible` | Mainline board devicetree, `v7.4-rc6` [8] |
| SM8550 | ROCKNIX device page and Armada's supported-device table [16][21] |
| QCM8550, firmware `QCM8550.LA.1.0-00035-STD.PROD-2`, Android fingerprint `qti/kalama/kalama:13/.../RP606161519` | One-device report, stock firmware, CDSP unlock notes [29] |

Qualcomm's QCS8550/QCM8550 brief says the modem is only on QCM8550 [3]. The mainline board file includes `qcs8550-ayntec-common.dtsi`, and that file deletes `remoteproc_mpss` and the modem memory reservations [9]. Linux is therefore being told this board has no modem subsystem. The Android firmware string in [29] still says QCM8550. **The orderable part (QCS8550 vs QCM8550 vs SM8550-AB) is unverified.** Kalama is the name in that fingerprint [29]. The Snapdragon 8 Gen 2 brief's part number line says SM8550-AB [4]. That brief is the phone part, not a photo of this board.

### CPU cores

Retroid's store page groups the cores as 1 GoldPlus at 3.2 GHz, 4 Gold at 2.8 GHz, 3 Silver at 2.0 GHz [1]. It does not name Cortex types. The Snapdragon 8 Gen 2 brief names the prime core as Arm Cortex-X3, then "4 Performance cores" and "3 Efficiency cores", and says the prime clock measures 3.1872 GHz [4]. The QCS8550/QCM8550 brief writes the middle cluster as "(2+2) Gold" at 2.8 GHz and also, elsewhere in the same brief, "1x Prime core, up to 3.36 GHz" [3]. **3.2 vs 3.36 vs 3.1872 is a conflict inside Qualcomm's own briefs. Unverified which fuse this handheld uses.**

Ars Technica and Android Authority, from the 2022 launch, describe the 8 Gen 2 middle cluster as 2x Cortex-A715 plus 2x Cortex-A710, and the efficiency cluster as 3x Cortex-A510 [5][6]. Android Authority's table uses 3.19 GHz for the X3 [6]. Those articles are not a die shot of this board.

The source to compile against is the mainline devicetree, because that is what the kernel's cpufreq and scheduler consume. In `sm8550.dtsi` at `v7.4-rc6` the CPUs are [7]:

| CPU | `compatible` | `capacity-dmips-mhz` | Highest `opp-hz` in that CPU's table |
| --- | --- | --- | --- |
| `cpu@0`, `cpu@100`, `cpu@200` | `arm,cortex-a510` | 326 | 2016000000 |
| `cpu@300`, `cpu@400` | `arm,cortex-a715` | 693 | 2803200000 (shared `cpu3` table) |
| `cpu@500`, `cpu@600` | `arm,cortex-a710` | 693 | same `cpu3` table, top 2803200000 |
| `cpu@700` | `arm,cortex-x3` | 1024 | 3187200000 |

The 3.1872 GHz prime figure in the 8 Gen 2 brief [4] matches that last OPP. The store page's 3.2 / 2.8 / 2.0 GHz figures [1] are the rounded form of the same table. Runtime fuses can still cap a core below the OPP. **Untested on device.**

Ars explains why the middle cluster is split: Cortex-X3 and Cortex-A715 are 64-bit only, and the A710 plus the refreshed A510 keep AArch32 so 32-bit apps still run [5]. ROCKNIX's SM8550 command line sets `allow_mismatched_32bit_el0` [18], which is the kernel knob for that mix. rp6-os userspace is aarch64. It does not need a 32-bit root. x86 games go through FEX, not through AArch32.

### CFLAGS

GCC's AArch64 `-mcpu` selects both the architecture extensions and the tuning [54]. A binary built `-mcpu=cortex-x3` has to run on the Cortex-A510s as well. ROCKNIX does set `TARGET_CPU="cortex-x3"` for aarch64, with an explicit flag mask `+fp16+crypto+i8mm+bf16+memtag+sm4+sha3+nosve+nosve2` [18]. That is their choice. Copying `-mcpu=cortex-x3` or the `memtag` bit ships an illegal instruction to a little core. ROCKNIX's mask also turns on `bf16` and `memtag`, which this unit's feature line does not list.

The first SD-image boot on this unit printed `/proc/cpuinfo` (slot a, kernel 7.4.0-rc6-rp6os). CPU part numbers were 3x `0xd46` (Cortex-A510), 2x `0xd47` (Cortex-A710), 2x `0xd4d` (Cortex-A715), and 1x `0xd4e` (Cortex-X3). That is the same mix as `sm8550.dtsi` [7]. The feature line was:

`fp asimd evtstrm aes pmull sha1 sha2 crc32 atomics fphp asimdhp cpuid asimdrdm jscvt fcma lrcpc dcpop sha3 sm3 sm4 asimddp sha512 asimdfhm dit uscat ilrcpc flagm sb paca pacg dcpodp flagm2 frint i8mm bti`

There is no `sve` and no `sve2`. Qualcomm disabled SVE on this part. There is also no `bf16` and no `mte`. **This is one boot's cpuinfo. A second reading has not been taken. Untested as a statement about a different unit.**

GCC defines `-march=armv9-a` as `armv8.5-a` plus `+sve` plus `+sve2` [54]. That march is illegal on this cpuinfo. `scripts/check_repo.py` rejects a CFLAGS assignment that contains `-march=armv9` or `+sve`. The binhost value is unchanged: `-O2 -pipe -march=armv8.2-a` [54]. It does not add crypto, SVE, MTE, or I8MM. `-mtune=cortex-a510` is not applied.

**Follow-up, not applied in this tree:** `-march=armv8.2-a+crc+crypto+fp16+dotprod+rcpc+i8mm+sha3+sm4`. Those extensions match bits on the feature line (`crc32`, `aes`/`pmull`/`sha1`/`sha2`, `fphp`/`asimdhp`, `asimddp`, `lrcpc`, `i8mm`, `sha3`/`sm3`/`sm4`) and do not turn on SVE [54]. `+bf16` and `+memtag` stay off because those bits were absent. Changing the binhost is a separate ticket so the published packages are not rebuilt on a guess.

### GPU

Store page: Adreno 740 at 680 MHz [1]. LineageOS wiki: Adreno 740 [2]. Mainline `sm8550.dtsi` node `gpu@3d00000` is `compatible = "qcom,adreno-43050a01", "qcom,adreno"` with a GMU `compatible = "qcom,adreno-gmu-740.1", "qcom,adreno-gmu"` [7]. The OPP table's top entry is 680 MHz, and the comment above it says speedbin support on A740 and newer is unfinished so only the lower frequencies are listed [7]. The shared board file sets `&gpu { status = "okay"; }` and `&gpu_zap_shader { firmware-name = "qcom/sm8550/a740_zap.mbn"; }` [9].

Mesa's Gentoo package has a `video_cards_freedreno` USE expand, and Mesa 26.2.7 is keyworded stable on arm64 [40]. Freedreno is the Gallium/GL driver and Turnip is the Vulkan driver in that same Mesa tree. ROCKNIX's SM8550 options set `GRAPHIC_DRIVERS="freedreno"` and `VULKAN_SUPPORT="yes"` [18]. ROCKNIX's device page lists Freedreno for GL and Turnip for Vulkan [16].

### RAM and storage

Store page: LPDDR5x, 8 GB or 12 GB; UFS 3.1 128 GB; TF card slot; the 12 GB option is 12+128 GB, and the page says it is not 12+256 GB [1]. LineageOS wiki: 8/12 GB LPDDR5 (it does not say LPDDR5x), 128 GB UFS 3.1, SD up to 2 TB [2]. This unit's OpenABL info screen says RAM 12 GB, 11 GB usable, and storage UFS, YMTC [88]. That selects the 12 GB option. Why the screen's usable figure is 11 GB rather than 12 is not explained by the screen. **LPDDR5 vs LPDDR5x is unverified.** YMTC is the name on that screen; the screen does not give a capacity. A 2025 Liliputing piece said storage of 128 GB or 256 GB [61]. The store page contradicts the 256 GB figure [1]. Prefer the store page for capacity until someone reads the label.

The QCS8550 brief lists LPDDR5/5x at 4200 MHz, four 16-bit channels, density up to 16 GB, and UFS 4.0 [3]. The 8 Gen 2 brief says the same memory ceiling and UFS 4.0 [4]. Those are SoC maxima. Retroid's page fits UFS 3.1 and at most 12 GB [1].

The shared devicetree enables `&ufs_mem_hc` and `&ufs_mem_phy`, and enables `&sdhc_2` with `no-sdio`, `no-mmc`, and card detect on `pm8550` gpio 12 [9]. That is the kernel's description of internal UFS plus a microSD slot. **Untested on device.**

## Board hardware

The mainline Pocket 6 file is 120 lines and includes `qcs8550-ayntec-common.dtsi` [8][9]. Aaron Kling's cover letter says Retroid and AYN share Moorechip electrical designs for this SoC generation, and that the mainline submission leaves out anything mainline cannot drive yet: panels, RGB LEDs, and the built-in UART gamepad [12]. So a node in the shared file is "what the AYN-common submission describes", not a schematic traced on this handheld. Where ROCKNIX's board file adds a node, that is called out.

### Display

Store page: 5.5 inch AMOLED, 1080p, 120 Hz [1]. LineageOS wiki: 5.5 in, 1920x1080, 400 PPI, AMOLED, max 120 Hz [2]. No second resolution for the Pocket 6 showed up. The Pocket Nova is a different device.

The panel driver in `v7.4-rc6` has a mode for `retroidpocket,rp6-panel`: 1080x1920, 120 Hz, 69 mm by 122 mm, 4 DSI lanes, RGB888, Display Stream Compression, non-continuous clock [11][14]. That descriptor's `mode_flags` are `MIPI_DSI_MODE_NO_EOT_PACKET | MIPI_DSI_CLOCK_NON_CONTINUOUS` (`panel-visionox-vtdr6130.c` lines 295–302). They do not include `MIPI_DSI_MODE_VIDEO`, which `include/drm/drm_mipi_dsi.h` line 118 labels "video mode". The msm DSI host takes the other branch when the flag is clear: `msm_dsi_host_test_pattern_en` calls `msm_dsi_host_cmd_test_pattern_setup` in that case (`dsi_host.c` lines 2690–2694) [91]. The `visionox,vtdr6130` descriptor in the same file sets `MIPI_DSI_MODE_VIDEO` and a 1080x2400 mode (lines 330–339). `of_device_get_match_data` follows the first matching compatible, and the table lists `retroidpocket,rp6-panel` first (lines 468–470). The owner's info screen names `vtdr6130_visionx_cog_cmd` and the Android command line `msm_drm.dsi_display0=qcom,mdss_dsi_vtdr6130_visionx_cog_cmd:` [88]. The `_cmd` ending and the "visionx" spelling are his reading of that token as Visionox VTDR6130 in DSI command mode. The DTB this repo builds keeps `compatible = "retroidpocket,rp6-panel", "visionox,vtdr6130"`, so the driver selects the Pocket 6 descriptor and not the video-mode fallback. OpenABL's Device model menu does not choose between those two descriptors. It lists the root `model` property of each `.dtb` it finds [86]. This image ships one DTB, whose model string is `Retroid Pocket 6` (`qcs8550-retroidpocket-rp6.dts` line 13) [8]. ROCKNIX's top-dpad file sets `model = "Retroid Pocket 6 TOP-DPAD"` [19]. That would be a second menu entry. It is not in this image. What else that file changes is still open question 9. The binding text mirrored from v7.4-rc3 allows `retroidpocket,rp6-panel` as a fallback to `visionox,vtdr6130`, and lists Neil Armstrong (Linaro) as binding maintainer [15]. The cover letter for the board DT said panels were not part of that series [12]. The board file at `v7.4-rc6` still has no panel node. It only disables `&mdss_dsi1` and adds backlight and panel-rail regulators [8]. The shared file enables `&mdss_dsi1` with an empty `panel@0` and enables `&mdss_dp0` [9]. The Pocket 6 file then turns `dsi1` off [8]. **Mainline v7.4-rc6 will not light the internal panel, because nothing instantiates it. Open question: the driver exists and the board node does not.**

ROCKNIX's board file, `next` on 2026-12-07, puts a panel on `&mdss_dsi0`, 4 data lanes, `rotation = <270>`, reset on TLMM gpio 133, compatible `"vtdr6130,rp6"` [17]. That string is not in the mainline driver's match table. The driver matches `retroidpocket,rp6-panel` for the 1080x1920 Pocket 6 sequence and `visionox,vtdr6130` for a different 1080x2400 sequence [11]. The binding requires the Pocket 6 string followed by the visionox fallback [85]. Retroid's published RP6 dts uses `retroidpocket,rp6-panel` on `&mdss_dsi0` (`dsi@ae94000`), with reset gpio 133 and `rotation = <270>` [7][83]. The shared file's empty `panel@0` is on `&mdss_dsi1`, and the Pocket 6 file disables that controller [8][9]. The kernel we build follows Retroid and ROCKNIX onto DSI0 and uses the mainline compatible pair. See [Kernel pin](#kernel-pin). **Untested on device.**

### Touch

Mainline board file: `focaltech,ft5426` at I2C address 0x38 on `i2c_hub_3`, interrupt gpio 15, reset gpio 14, size 1080x1920, `touchscreen-swapped-x-y` [8]. The pinctrl it references is `ts_p_rst_default` / `ts_p_int_default`, and in the shared file those states are TLMM gpio 24 and gpio 25, while gpio 14 and 15 are the `ts_s_*` states [9]. **The GPIO numbers and the pinctrl names disagree. Open question. Untested on device.** ROCKNIX's board file also has `focaltech,ft5426` [17].

### Audio

Shared file: sound card `compatible = "qcom,sm8550-sndcard", "qcom,sm8450-sndcard"`, `model = "AYN-Odin2"`, speaker amps `awinic,aw88166` at I2C 0x34 and 0x35 on `&i2c_hub_2`, headset codec `qcom,wcd9385-codec` [9]. The link `speaker-i2s-dai-link` is named `Primary MI2S Playback` and its codec DAIs are those two amps. The Pocket 6 file does not change that model string. It only sets both amps' `firmware-name` to `qcom/sm8550/retroidpocket/rp6/aw883xx_acf.bin` and points the ADSP at `qcom/sm8550/retroidpocket/rp6/adsp.mbn` plus `adsp_dtb.mbn` [8].

v7.4-rc6 `sound/soc/codecs/Kconfig` has `SND_SOC_AW88166` for compatible `awinic,aw88166`. That option selects `SND_SOC_AW88395_LIB`, which is the shared calibration library, not the AW88395 codec. `SND_SOC_AW88395` matches `awinic,aw88395` and is left off. There is no `SND_SOC_AW883XX` symbol in this tree. The I2C id table already matches the client name `aw88166`. The driver shipped without an `of_device_id`, so the OF modalias never loaded `snd-soc-aw88166`. Boot 5's empty `/proc/asound/cards` and `Primary MI2S Playback: codec dai not found` are that missing DAI. The fragment sets `CONFIG_SND_SOC_AW88166=m`, and a patch adds the OF match. `rp6-firmware` also modprobes the module after the ADSP. **The amp probe is untested on device.**

`q6apm` loads `qcom/<driver_name>/<card name>-tplg.bin` [107]. `driver_name` for `qcom,sm8550-sndcard` is `sm8550`. The card name is the DT `model`, `AYN-Odin2`. The file the kernel asks for is `qcom/sm8550/AYN-Odin2-tplg.bin`. linux-firmware's `qcom/sm8550/` directory, as listed 2026-12-07, contains `SM8550-HDK-tplg.bin`, `SM8550-QRD-tplg.bin`, and `a740_zap.mbn` [32]. It does not contain that name or the Awinic calibration. The published audioreach tree at `2c2f735ae853e450ea50142435a6585c32711509` is SPDX BSD-3-Clause [108]. Its `SM8550-RetroidPocket-I2S.m4` graph is Primary MI2S playback, RX_CODEC_DMA_RX_0 playback, TX_CODEC_DMA_TX_3 capture, and DisplayPort. The image build runs that file through `m4` and the root's `alsatplg` and installs the result as `qcom/sm8550/AYN-Odin2-tplg.bin`. The DisplayPort widget's `stream_name` comes out as `" Playback"`: the display-port subgraph passes `1. 0` where the argument list expects `1, 0`. Speaker and headphone stream names are present. DisplayPort audio is not claimed.

UCM looks up `ucm2/conf.d/<driver>/<long name>.conf`. For this card that is `ucm2/conf.d/sm8550/AYN-Odin2.conf`. The published UCM tree at `81c23071ff104ce3477e7ad1155be840d101d1b5` is SPDX BSD-3-Clause [109]. Gentoo `alsa-ucm-conf` supplies the shared codec helpers. The image adds the Pocket 6 HiFi file and a symlink at the card name above. `aw883xx_acf.bin` is not in either tree. `rp6-firmware` still copies it read-only when a UFS partition has it.

Boot 5's `qcom-apm ... CMD timeout for [1001021]` is `APM_CMD_GET_SPF_STATE` (`0x01001021`) from `apm_probe`, before the topology is loaded [107]. The audio protection domain was already up. That timeout is not a missing Kconfig symbol. Whether a later graph command succeeds once the topology file is present is **untested on device**.

`qcom-soundwire 6d30000.soundwire: dout-ports (0) mismatch with controller (1)` is the TX SoundWire controller (`swr2`, label `TX` in `sm8550.dtsi`). The DT sets `qcom,dout-ports = <0>` and four `din-ports`. The hardware register reports one dout port. The driver logs the mismatch and then keeps the DT value [110]. The port-property arrays are four entries long. This image does not change that node. The headset codec still bound on boot 5. Capture through that controller is **untested on device**.

Userspace is `alsa-utils` (`aplay`, `amixer`, `alsatplg`), `alsa-ucm-conf`, `pipewire` with `sound-server` and `pipewire-alsa`, and `wireplumber`. OpenRC user services stay off (`rc_autostart_user=NO`). `rp6-session-user` starts `pipewire`, `pipewire -c pipewire-pulse.conf`, and `wireplumber` in the `gamer` session before Gamescope, and waits for `$XDG_RUNTIME_DIR/pipewire-0`. WirePlumber's Bluetooth profile is disabled. There is no systemd user unit. **Playback, the PipeWire socket on the device, and Gamescope's `pw_context_connect` are untested on device.** QEMU virt has no sound card. The session script still starts the daemons when the binaries are installed. That boot does not prove the speakers.

### Wi-Fi and Bluetooth

Store page: Wi-Fi 7 and BT 5.3 [1]. LineageOS wiki: 802.11 a/b/g/n/ac/ax/be and Bluetooth 5.3 with A2DP and aptX HD [2]. The shared devicetree has a `qcom,wcn7850-pmu` node and a `wifi@0` under PCIe0 with `compatible = "pci17cb,1107"`, plus `qcom,wcn7850-bt` on `uart14` at 3.2 Mbaud [9]. linux-firmware WHENCE lists `ath12k/WCN7850/hw2.0/board-2.bin`, `amss.bin`, and `m3.bin` under the ath12k driver [32]. **Whether that generic `board-2.bin` contains this handheld's board id is an open question.** The Bluetooth NVM/rampatch filename is selected by the chip at runtime. **The exact file for this board was not pinned. Open question.**

### Fan

Shared file: `pwm-fan` on `&pm8550_pwm` channel 3, period 50000, 4 pulses per revolution, interrupt on TLMM gpio 13, `cooling-levels`, and thermal-zone `cooling-maps` that use that fan for CPU and GPU trips [9]. ROCKNIX's device page says the fan is managed by the kernel [16]. v7.4-rc6 arm64 defconfig already builds `CONFIG_QCOM_TSENS=y` for `qcom,sm8550-tsens` in `sm8550.dtsi`, `CONFIG_QCOM_SPMI_TEMP_ALARM=m` for `qcom,spmi-temp-alarm` in `pm8550.dtsi`, `CONFIG_LEDS_QCOM_LPG=m` for `qcom,pm8350c-pwm`, and `CONFIG_SENSORS_PWM_FAN=m` for the `pwm-fan` node. The fragment pins those, plus `CONFIG_THERMAL_HWMON` and `CONFIG_HWMON=y`. `CONFIG_QCOM_LMH` is not pinned: `drivers/thermal/qcom/lmh.c` matches `qcom,sc8180x-lmh`, `qcom,sdm845-lmh`, and `qcom,sm8150-lmh` only, and `sm8550.dtsi` has no lmh node. The `590d1d1` `thermal.txt` and `fan.txt` lines were `none` because `rp6-diag` walked `/sys/class` with `os.walk`, which does not follow the class symlinks. **The fan curve is untested on device.** A userspace curve on top of this is a phase 2 knob, not a missing driver assumption.

### Battery and charger

Store page: 6000 mAh [1]. LineageOS wiki: non-removable Li-Po 6000 mAh [2]. The shared file has `qcom,sm8550-pmic-glink` and a USB-C connector with dual power role and dual data role, and it includes the PM8550B PMIC [9]. No capacity or gauge-IC compatible was in the nodes read. **The discrete fuel-gauge part number is an open question.** Charge behavior, bypass charging, and suspend current are **untested on device.**

### Controls, rear buttons, haptics

Shared file: volume-up on `pm8550` gpio 6, volume-down on `pon_resin`, power key on `pon_pwrkey` [9]. The mainline cover letter says the built-in UART gamepad is not in the submission [12]. The `v7.4-rc6` board file has no gamepad node [8].

ROCKNIX's board file references `&gamepad` and sets `axis-range = <1024>`, and it adds gpio-keys "Back Paddle Left" (TLMM gpio 57, `BTN_Z`) and "Back Paddle Right" (TLMM gpio 58, `BTN_C`) [17]. The two rear buttons the project is aimed at are those two paddle GPIOs [17]. Retroid's published RP6 dts does not contain those paddle nodes. The gamepad node itself is in the dtsi the board includes. See [Built-in gamepad](#built-in-gamepad). **Untested on device.**

ROCKNIX also has a file `qcs8550-retroidpocket-rp6-top-dpad.dts` at commit `7dfbc53d` [19]. Its diff was not read. **Open question what the top-dpad file changes.** His unit's stick-versus-dpad layout is **unverified** until someone looks at the shell.

Joystick RGB in ROCKNIX's file uses `heroic,htr3212` controllers [17]. The mainline cover letter excluded RGB LEDs [12]. They are absent from the `v7.4-rc6` board file [8].

Haptics: no haptics node in the mainline board or shared file as read. A LineageOS vendor devicetree patch for this device sets `&pm8550b_haptics` with `qcom,vmax-mv = <1300>` and LRA waveform effects (click, double-click, tick, thud, pop, heavy click) [34]. Holodor's RP6 release notes claim LRA haptics [50]. **Mainline does not describe it. Untested on device.**

### Video output

No source read here describes an HDMI port. The shared file enables `&mdss_dp0` and wires the USB-C connector's SuperSpeed port to `&usb_dp_qmpphy_out` [9]. The QCS8550 brief lists DP 1.4 over USB-C [3]. The store page does not list video output [1]. A write-up of Retroid's kernel announcement includes USB-C DisplayPort in the working-feature list [30]. Holodor's release notes claim USB-C DisplayPort/HDMI video and audio [50]. **That the receptacle on this unit is actually wired for DP is unverified. Untested on device.**

### Sleep

ROCKNIX's device page points suspend at a "Fake Suspend" page [16]. Holodor's release notes claim reliable `s2idle` [50]. **Those conflict. Sleep/resume is an open question. Untested on device.**

## Kernel and devicetree

| Tree | What was checked | Gap that matters |
| --- | --- | --- |
| Mainline `v7.4-rc6` | Board DTS landed. The 7.4 soc-dt pull lists "arm64: dts: qcom: qcs8550: Add Retroid Pocket 6" [13]. Panel driver and binding are in the same series of releases [11][14][15]. | Board DTS has touch, backlight, ADSP firmware names, speaker calibration names. It has no panel node, no gamepad, no RGB, no back paddles [8][12]. |
| ROCKNIX `next` | Board DTS adds panel-on-dsi0, back paddles, `htr3212` LEDs, and a `&gamepad` reference [17]. Options select EFI boot, freedreno, Vulkan, and the `openabl` package [18]. Device page says "Mainline Linux" [16]. | Panel compatible string differs from mainline [11][17]. Kernel git revision is not pinned in the options file that was read. |
| RetroidPocket/linux `retroidpocket/v7.3` | Retroid published this branch. A report of the announcement says it is Linux 7.3 plus 71 commits, with device commits by Teguh Sobirin, plus audioreach and UCM repositories [30][31]. | Not a mainline tree. Not diffed line by line in this pass. |
| Armada | Fedora bootc image. Release notes through 2026 record Linux 7.2.x (one stated update is 7.2.6), Mesa 26.2.x, FEX 2608–2610, Gamescope builds tagged `ogc`, and a switch from ROCKNIX ABL to OpenABL [22][23]. | Their kernel tree was not cloned here. Treat versions as what the release notes say, not as a single image's `/proc/version`. |

`qcs8550.dtsi` says QCS8550 boots using EFI and that XBL/UEFI describes most reserved regions in the EFI memory map [10]. That matches the boot chain below. No U-Boot port for Retroid's SM8550 devices was found. KettleLinux's Nova note says AYN's U-Boot is for Odin 2 boards and Retroid's U-Boot tree they looked at only had SM8250 [60]. **Open question if a U-Boot tree has appeared since that note.** rp6-os should not plan on U-Boot.

The shared file's copyright header is Teguh Sobirin, 2025, BSD-3-Clause [9]. The Pocket 6 board file's copyright is ROCKNIX, 2026, BSD-3-Clause [8]. Kling's cover letter says ROCKNIX's history did not record the original DTS author [12].

### Kernel pin

The table above is the trees as read, before the patches in this repository.

P1-4 builds mainline `v7.4-rc6`, commit `292ac9b693fa0ccb541abb54c60a8507507ce364` [81]. kernel.org's v7.x directory on 2026-12-07 stops at `linux-7.3.8`, and that tag has no `qcs8550-retroidpocket-rp6.dts` [82]. The board file and the panel driver's Pocket 6 match landed in the 7.4 cycle [8][11][13]. ROCKNIX's linux package, unless a device overrides it, is Linux 7.1.2 from kernel.org, and the SM8550 options file does not pin a git revision [18][55]. That DTS includes `qcs8550-ayn-common.dtsi`, not mainline's `qcs8550-ayntec-common.dtsi` [17]. Retroid's `retroidpocket/v7.3` is 7.3 plus their commits. It already has the panel node, and it is not a mainline tree [31][83]. The smaller change is two patches on the pinned tarball: [the board patch](kernel/patches/0001-arm64-dts-qcom-rp6-panel-and-rear-paddles.patch) and [the panel-rail patch](kernel/patches/0002-drm-panel-visionox-vtdr6130-rp6-rails.patch). The pin, including the archive SHA256 and the unpatched dts blob, is in [build/kernel.env](build/kernel.env).

The panel `compatible` is `retroidpocket,rp6-panel`, `visionox,vtdr6130` [85]. The first string selects the Pocket 6 init sequence. The second is the binding's fallback and, on its own, selects the other panel [11]. ROCKNIX's `vtdr6130,rp6` is not used [17]. Supplies and reset gpio 133 follow Retroid's dts, which is SPDX BSD-3-Clause, copyright Teguh Sobirin [83]. The mainline driver only requested `vdd`, `vddio`, and `vci`. Retroid's Pocket 6 descriptor also requests `vdd18` and `vdd28`, the gpio rails already named `vdd_disp_1v8` and `vdd_disp_2v8` on the mainline board [8][83]. The second patch adds those two names for this compatible only. `rotation = <270>` and the rear paddles, TLMM gpio 57 as `BTN_Z` and gpio 58 as `BTN_C`, follow ROCKNIX's board file, SPDX BSD-3-Clause [17]. That value is degrees counter-clockwise [100]. The v7.4-rc6 panel driver reads it with `drm_of_get_panel_orientation` and returns it from `get_orientation` [11]. `drm_panel_bridge_set_orientation` is what copies that value onto the connector property gamescope reads [106]. The console text does not use that connector property. fbcon has its own rotation, and only when `CONFIG_FRAMEBUFFER_CONSOLE_ROTATION=y`. v7.4-rc6 `fbcon_set_rotation` forces `FB_ROTATE_UR` when that option is off, so a `fbcon=rotate:` command line is parsed and ignored [99]. The `590d1d1` card was built that way: held in portrait with ABXY at the top, the boot text ran horizontally across the short edge; held in landscape with ABXY on the right, the same text read top to bottom. That landscape hold is a 90 degree clockwise turn of the device from the native-upright pose, so the console has to be drawn 90 degrees counter-clockwise (`fbcon=rotate:3`, `FB_ROTATE_CCW`). `drm_of_get_panel_orientation` maps `rotation = <270>` to `LEFT_UP`, `drm_client_rotation` maps that to `DRM_MODE_ROTATE_90` and refuses hardware rotation for 90 and 270, and `drm_fbdev_helper` then sets `fbcon_rotate_hint` to `FB_ROTATE_CCW` [100]. fbcon applies the command line before the hint, so the command line is `rotate:3` to agree with it. `rotate:1` is the opposite turn. DSI1 stays disabled. `&remoteproc_cdsp` is disabled in this board file so phase 1 does not request the AYN CDSP names from the shared file [9].

The built-in gamepad is in this DTB. See [Built-in gamepad](#built-in-gamepad). The board patch header still lists the nodes that are open: the `heroic,htr3212` LEDs, the touch GPIO mismatch, haptics, `qcom,msm-id` / `board-id`, the top-dpad variant, and the ADSP and speaker-calibration blobs the mainline board file already names. ROCKNIX's included dtsi uses `gamepad,rsinput` and the name "AYN Odin2 Gamepad" [84]. This tree does not copy that node.

[kernel/rp6.fragment](kernel/rp6.fragment) is merged onto the arm64 defconfig. The SD boot path is the EFI stub (`Image`, not a ZBOOT image), `sdhci-msm`, ext4, and vfat. The same defconfig already builds in virtio-blk, virtio-pci, virtio-mmio, the generic ECAM PCI host, and PL011 with its console. The fragment pins those symbols so a later defconfig cannot drop them. QEMU virt needs them to mount the MBR disk and to print on the serial port. They do not bind on the Pocket 6: the board UART is GENI, already built with its console, and the board devicetree has no virtio node. PL011 does not register a console unless a PL011 device exists. DRM is `msm` plus `panel-visionox-vtdr6130`. Input is gpio-keys and `edt-ft5x06`, which matches `focaltech,ft5426`. Wi-Fi is `ath12k` (the Kconfig text names WCN7850). Bluetooth is the QCA HCI UART protocol for `qcom,wcn7850-bt`. OpenRC needs devtmpfs. elogind's wiki asks for cgroup support and inotify [67]. The fragment also enables the cpu, memory, io, and pids controllers. `CONFIG_EXTRA_FIRMWARE` is empty. The devicetree may name a firmware file. The file is not in git and not in the kernel image. QEMU virt does not load `qcs8550-retroidpocket-rp6.dtb`. The kernel CI job does not boot. The SD-image QEMU job boots with `-kernel` and does not pass `-dtb`, so the guest gets QEMU's virt devicetree. The Pocket 6 DTB stays on the ESP for OpenABL's device model. **Untested on device.**

The binhost CFLAGS, `-O2 -pipe -march=armv8.2-a`, are not passed into this kernel build. Kbuild sets its own flags. Userspace stays on that march. The device cpuinfo is recorded under [CFLAGS](#cflags). The binhost value is not changed in the same change.

### Built-in gamepad

The driver file is `drivers/input/joystick/rsinput.c` from RetroidPocket/linux `retroidpocket/v7.3` at `2209a42da1a891d0d140293f5831c50e4aa9cc61` [92]. SPDX `GPL-2.0-only`. Copyright (C) 2024 Teguh Sobirin. `MODULE_LICENSE` is `GPL`, which is the line that file ships. The binding is `Documentation/devicetree/bindings/input/ayntec,rsinput.yaml` in the same commit, SPDX `GPL-2.0-only OR BSD-2-Clause` [93]. The Kconfig help text is from that tree's joystick `Kconfig`. Three includes (`linux/bitmap.h`, `linux/string.h`, `linux/timekeeping.h`) were added so the file builds on v7.4-rc6. Nothing else in the C file was changed.

The driver matches `ayntec,rsinput`, `retroidpocket,rsinput`, and the legacy `gamepad,rsinput` [92]. The binding's description says the UART runs at 115200 baud [93]. The driver sets that baud in `serdev_device_set_baudrate`. The source device tree does not set `current-speed`, and this DTB does not add it.

The node this DTB instantiates is the one in Retroid's `qcs8550-retroidpocket-common.dtsi` at that commit, SPDX BSD-3-Clause, copyright Teguh Sobirin [94], plus the one property the RP6 board file adds [83]:

| Property | Value | Source |
| --- | --- | --- |
| `&uart15` `status` | `"okay"` | common dtsi [94] |
| `compatible` | `"retroidpocket,rsinput"` | common dtsi [94] |
| `gamepad-name` | `"RetroidPocket Gamepad"` | common dtsi [94] |
| `gamepad-bus` | `<0x0003>` | common dtsi [94] |
| `gamepad-vid` | `<0x2020>` | common dtsi [94] |
| `gamepad-pid` | `<0x3001>` | common dtsi [94] |
| `gamepad-rev` | `<0x0001>` | common dtsi [94] |
| `vdd-supply` | `<&vreg_bob2>` | common dtsi [94] |
| `enable-gpios` | `<&tlmm 12 GPIO_ACTIVE_HIGH>` | common dtsi [94] |
| `pinctrl-0` / `pinctrl-names` | `<&mcu_en_active>`, `"default"` | common dtsi [94] |
| `axis-range` | `<1024>` | RP6 dts `&gamepad` [83] |

`vreg_bob2` in that file is pm8550 `bob2`, 2720000 to 3960000 µV [94]. Mainline `qcs8550-ayntec-common.dtsi` has the same regulator, the same voltages, and the same `mcu_en_active` state (TLMM gpio 12, function `gpio`, bias pull-down) [9]. `uart15` is `serial@89c000` in both Retroid's `sm8550.dtsi` at that commit and mainline v7.4-rc6, with `qup_uart15_default` on gpio 74 and gpio 75, function `qup2_se7` [7][92]. The source board file does not override that pinctrl. This DTB does not either. No `boot-gpios`, `reset-gpios`, `invert-*`, or trigger deadzone is in either source node, so none is added. The top-dpad file sets `invert-x` and `invert-y` [19]. Which shell this unit is remains [open question 9](#open-questions).

ROCKNIX `next` at `aa954c189690584732aa16cc0bfd5ee2b07d6935` carries a later fork of the same driver as `0031_input--Add-driver-for-RSInput-Gamepad.patch`, and its RP6 dts also sets `axis-range = <1024>` [95][17]. That fork's force-feedback patch calls `qcom_spmi_haptics_global_upload`, which is not in v7.4-rc6. Haptics stay [open question 18](#open-questions). Those ROCKNIX patches are not applied. The AYN node (`gamepad,rsinput`, name "AYN Odin2 Gamepad") is not copied [84].

`CONFIG_JOYSTICK_RSINPUT=y`. The symbol `rsinput_probe` is in `System.map`, and the `Image` rodata contains `retroidpocket,rsinput`. It is not a module. QEMU virt does not load this DTB, so the driver is not exercised there. **Untested on device.**

The input device reports the Linux gamepad codes: `BTN_DPAD_*`, `BTN_NORTH` / `BTN_WEST` / `BTN_EAST` / `BTN_SOUTH`, `BTN_TL` / `BTN_TR`, `BTN_SELECT`, `BTN_START`, `BTN_THUMBL` / `BTN_THUMBR`, `BTN_MODE`, and `BTN_BACK`, plus `ABS_X` / `ABS_Y` / `ABS_RX` / `ABS_RY` and triggers on `ABS_Z` / `ABS_RZ` [92]. There is no `EV_FF`. udev's `input_id` tags a device with `BTN_GAMEPAD` as `ID_INPUT_JOYSTICK`. No udev rule is added. SDL 3.2.28's Linux backend builds a gamepad mapping from those codes, including `ABS_Z` / `ABS_RZ` as the triggers, so `SDL_GAMECONTROLLERCONFIG` is not required for that SDL [96]. SDL 2.30 does not build that mapping. The public GameControllerDB has no Linux entry for bus `0x0003`, vendor `0x2020`, product `0x3001` [97]. The image ships `boot/gamecontrollerdb.txt` at `/usr/share/rp6-os/gamecontrollerdb.txt`. `/etc/environment`, `/etc/profile.d/rp6-gamepad.sh`, and `rp6-session-user` set `SDL_GAMECONTROLLERCONFIG_FILE` to that path. tty1 execs the session script and does not source `/etc/profile`, so the export in the session script is the one gamescope inherits. The GUID in that file is `03000000202000000130000001000000` (CRC cleared, which is how SDL stores a mapping). The button order is SDL's evdev scan of the codes above. Rear paddles stay on the separate gpio-keys device (`BTN_Z`, `BTN_C`) and are not in that mapping [17].

A device test, when one is run, should press each face button, the d-pad, both shoulders, select, start, the mode button, both stick clicks, both sticks through their travel, both triggers, and both rear paddles, and confirm the paddles arrive on the gpio-keys device rather than on the UART gamepad. **Untested on device.**

## Boot chain

This unit already runs OpenABL v1.2. Holding Volume Down at power-on opens that menu [88]. The tag `v1.2` is commit `ae7dad0eec1cbd568f270e95b6ce401527e868c9`, and the file `VERSION` in that commit is the text `1.2` [86]. Armada 20261109 says it "Replaced ROCKNIX ABL with OpenABL, which boots Armada from standard BLS boot entries" and lists OpenABL 1.2 [90]. Zaviya's page says to leave OpenABL 1.2 or older in place, because a newer version does not start Zaviya's boot images [89]. This image is built for 1.2. A newer OpenABL is **unverified** here. Do not flash one.

The facts below are from that tag's source, with the file and line. The README at the same tag [25] agrees with the scan order. Where the README and the C disagree, the C is the one cited.

### Where 1.2 looks on the card

OpenABL does not look up a partition label or a partition type GUID. `BootEntriesDiscover` scans every handle that publishes `EFI_SIMPLE_FILE_SYSTEM_PROTOCOL` (`Boot/BootEntries.c` lines 336–365, `Boot/BootEntries.h` lines 9–12) [86]. Which handles exist is XBL's FAT driver. The raw reader in `Core/Fat32.h` lines 7–10 is a fallback for when that driver cannot read a file, and it only understands 8.3 names. Type #1 discovery uses `FilesList` / `FilesReadText` (`Boot/BootEntries.c` lines 123–138), not that raw reader.

A drive is the SD card when its medium is external and not USB (`Core/BootDecision.c` lines 119–120). External is `BlockIo` `RemovableMedia`, or a messaging device-path node of subtype 26 (`MSG_SD`) or a USB node (`Core/BootDecision.c` lines 60–87, `Efi/Files.c` `VolumesMedium`). The default boot source is Auto (`Core/Settings.c` line 23). Auto tries internal drives first, then other non-USB drives (`Core/BootDecision.c` lines 160–162). Boot source stays on the menu while the saved value is Auto (`Core/Settings.c` lines 69–79). Volume Up at power-on boots Android when the boot mode is Linux (`Core/BootDecision.c` lines 27–34 and 46–56). **Whether this unit's XBL publishes a Simple File System for the MBR FAT partition on the microSD slot is untested on device.**

Armada's SD image is MBR. `post_process/finalize-armada-image.sh` at `52fb0c37` writes the first partition as type `c` with the bootable flag (`c,*`, lines 110–111), and the other two as type `da` (lines 112–113). `c` is W95 FAT32 (LBA), type byte `0x0c`. `da` is Non-FS data. The same script sets the FAT volume label to `ARMADA` so Android shows that name (lines 87–88). The comment on lines 90–92 says a fixed-size GPT flashed onto a larger card strands the backup GPT and Android's vold rejects the card, and that MBR has no end-of-disk structure. That script expects three partitions (line 95). It does not choose their sizes; it keeps the starts and sizes bootc already wrote, and it refuses a first partition that starts before sector 34 (line 105). `disk_config/disk.toml` in that commit sets the root filesystem minimum to 10 GiB. That number is one ostree deployment's growth room, not a size OpenABL reads [87].

This card uses that same mark on the FAT partition: MBR type `c`, bootable, starting at sector 2048. Root A, root B, and the data partition are type `da`, the type Armada uses for a partition that is not the FAT volume. The fourth primary slot is the data partition. Armada's image has three partitions, so the fourth slot is ours. The FAT volume label stays `RP6-ESP`. Armada's label `ARMADA` is the name Android shows while copying an ABL folder, and this card is not that folder. The ESP is 256 MiB and the data partition is 256 MiB. The root slots are sized from the stage, not to Armada's 10 GiB minimum. The kernel command line is `root=PARTUUID=6f0e2c4a-02` for slot A and `6f0e2c4a-03` for slot B: the MBR disk signature `6F0E2C4A` plus the partition number. `CONFIG_MSDOS_PARTITION` is set in the kernel fragment, so that id is the one Linux parses. **Untested on device.**

On each filesystem the scan order is Type #1 entries, then UKIs, then `loader.conf`'s default moved to the front, then extlinux (`Boot/BootEntries.c` lines 302–320). The paths are:

| Method | Path | Source |
| --- | --- | --- |
| Type #1 | `\loader\entries\*.conf` | `Core/Bls.h` line 25 |
| UKI | `\EFI\Linux\*.efi` | `Core/Bls.h` line 27 |
| extlinux, first file that exists | `\extlinux\extlinux.conf`, then `\boot\extlinux\extlinux.conf` | `Core/Extlinux.c` lines 15–16 |
| Default EFI file | `\EFI\BOOT\BOOTAA64.EFI`, then `\EFI\BOOT\BOOTARM.EFI` | `Efi/DefaultFiles.c` lines 21–22 |

The boot plan tries `BootNext`, then `LoaderEntryOneShot`, then `LoaderEntryDefault`, then `BootOrder`, then each volume's entries and after them that volume's default EFI file (`Boot/BootManager.c` lines 462–503 and 126–159). A target whose file fails to load is skipped and the next target is tried. Once `StartImage` has been called, a return does not try the next target (`Boot/Booter.c` lines 716–738). This image does not install `\EFI\BOOT\BOOTAA64.EFI`. The plan therefore stops at the Type #1 entries unless some other file on the card matches a later method.

`loader.conf` is read only for a `default` glob (`Core/Bls.c` `BlsLoaderConfDefault`, lines 718–741). `timeout` and `editor`, which Armada writes, are not keys that function reads.

### Type #1 fields, kernel, and the device model

`BlsParseType1` (`Core/Bls.c` lines 424–474) accepts `title`, `version`, `machine-id`, `sort-key`, `linux`, `initrd` (repeatable, split on spaces), `efi`, `uki`, `options` (repeatable), `devicetree`, `devicetree-overlay`, and `architecture`. Any other key is ignored. `architecture` must be `aa64` or absent, and `linux` wins over `uki` over `efi` (lines 530–561). `devicetree-overlay` is logged and not applied (`Boot/Booter.c` lines 585–597).

The `linux` file must be a PE EFI image, or a gzip member that inflates to one (`Boot/LinuxBoot.c` `KernelImage`, lines 156–206). zstd and LZ4 are rejected there. A raw `Image` without `CONFIG_EFI_STUB` is rejected with "not an EFI image (a kernel needs CONFIG_EFI_STUB)". The initrds, if any, are concatenated and served on the `LINUX_EFI_INITRD_MEDIA` LoadFile2 handle (`Boot/LinuxBoot.h` lines 46–48). This image has no initrd line. The kernel mounts the ext4 root from `root=PARTUUID=`.

The entry's own `devicetree` file is used when it parses (`Boot/Booter.c` `OwnDevicetree`, lines 229–251). Otherwise the selected device model's DTB is installed (`ModelDevicetreeFor`, lines 344–372). Installation is the EBBR configuration table, not bytes appended to the kernel (`Efi/Handover.h` lines 7–12; `Boot/Booter.c` `Run`, lines 389–396). The model menu is the root `model` property of `.dtb` files in `\boot\grub`, `\dtbs`, `\dtbs\qcom`, `\dtb`, and `\dtb\qcom`, in that order, or else DTBs appended to `\KERNEL`, `\boot\Image`, `\kernel.img`, or `\boot.img` (`Efi/Models.c` lines 24–34). Match is `AsciiStrEq` on that `model` string (`Efi/Models.c` lines 91 and 220; `Core/DeviceTree.c` lines 141–143). The root `compatible` property is recorded as well (`Core/DeviceTree.c` lines 144–146) and is what an extlinux `FDTDIR` search compares (`Boot/Booter.c` lines 265–321). It is not the menu name.

The BLS command line is the entry's `options` text (`Boot/Booter.c` lines 607–613). The device-model code read for this pass does not append words to that text. Android boot images are a separate path (`Efi/BootImage.c`) and take their command line from the boot image. This card does not ship one. **No other command-line rewrite was found in the BLS start function. A callback outside that function was not exhaustively searched. Unverified beyond `StartEntry`.**

### What Armada puts on the card for the Pocket 6

There is no per-device BLS file in the Armada tree that was read. `system_files/usr/lib/armada/devices/retroid-pocket-6.conf` sets `ARMADA_DEVICE_NAME='Retroid Pocket 6'` and `ARMADA_SOC_CLASS=SM8550` [87]. That file is userspace. The boot entry is produced by `usr/libexec/armada/armada-efi-update`: it copies `/boot/loader/entries/*.conf` onto the ESP as `armada-<name>.conf`, rewrites `linux /boot/` and `initrd /boot/` to paths at the ESP root, copies the kernel and initrd onto the ESP, and copies `dtb/qcom/*.dtb` to `\dtbs\qcom` because, in the script's words, "OpenABL's device model menu searches `\dtbs\qcom`". It writes `default armada-*` into `loader.conf` when that file is absent. It deletes GRUB's `BOOTAA64` pieces. The script does not add a `devicetree` key [87]. `usr/lib/armada/supported-dtbs` lists `qcs8550-retroidpocket-rp6` and `qcs8550-retroidpocket-rp6-top-dpad` [87]. The menu name is the DTB `model` string, which on the mainline board file is `Retroid Pocket 6` [8].

This image follows that shape: `\loader\entries\rp6os-a+3.conf` and `\loader\entries\rp6os-b.conf`, `\loader\loader.conf` containing `default rp6os-a*`, per-slot `\slot-a\Image` and `\slot-b\Image`, and one `\dtbs\qcom\qcs8550-retroidpocket-rp6.dtb`. No `devicetree` key, no `initrd` key. The options line is `root=PARTUUID=<slot> rootfstype=ext4 rootwait rp6os.slot=<slot> fbcon=rotate:3 console=ttyMSM0,115200 console=tty1`. The last `console=` is `/dev/console` [98]. tty1 is last so OpenRC and agetty write to the panel VT. ttyMSM0 stays on the list so the UART still gets kernel messages. `fbcon=rotate:3` is 90 degrees counter-clockwise [99], the same software turn as the panel `rotation = <270>` hint (`FB_ROTATE_CCW`) [17][83][100]. Device model must be `Retroid Pocket 6` or OpenABL keeps the firmware DTB. The top-dpad DTB is not shipped. See [Display](#display).

The first card boot (image from the b1b685c / 2c4004d era) stopped painting the panel at `[0.7300853] Run /sbin/init as init process`. The options line on that image had no `console=`. The devicetree stdout-path is ttyMSM0, so `/dev/console` was the UART. Kernel printk still reached fbcon, which is why those lines were on the panel. OpenRC writes to `/dev/console`, so its lines never reached the panel. The early `rp6os-logs` files exist, so userspace had started. The ext4 line `recovery required on readonly filesystem` / `recovery complete` on `mmcblk0p2` is the journal replay from the hard power-off that ended the previous attempt. It is harmless. The `qcom-pcie` dummy-regulator line is the missing `vdda` / `vddpe-3v3` supply in the devicetree; it is not a stop. **Untested on device.**

### Older install notes, and what this project does not do

Armada's SD-card guide and ROCKNIX's Pocket 6 page still tell the reader to copy `openabl` onto internal storage and run `backup_abl.sh` and `flash_abl.sh` [16][20]. OpenABL's README shows `fastboot flash abl_a` and `fastboot flash abl_b` [25]. Those write `abl_a` and `abl_b`. This unit already has OpenABL 1.2 [88]. Phase 1 does not run those commands and does not ask him to. [FLASHING.md](FLASHING.md) is the card procedure.

Settings in the v1.2 SM8550 build are UEFI non-volatile variables, flushed by XBL's `QcomFlushVariables` (`Efi/Variables.h` lines 7–13). `build.sh` adds `devinfo-settings` only for `sdm845` (`build.sh` lines 39–44 and 108–110). The old note that the menu stores itself in the last 4 KiB of `misc` is not what this tag's variables header says. Changing Device model or Boot mode in the menu he already uses makes the bootloader save that variable. The SD image build does not write it. **Untested on device.**

A July 2026 Reddit post says one Pocket 6, on stock firmware, had a Volume Down UEFI item that chainloaded `\EFI\BOOT\BOOTAA64.EFI` [26]. A second post says the same for Pocknix [27]. This unit's Volume Down screen is OpenABL v1.2 [88]. The stock-menu claim is about a different firmware state. **Unverified for a unit that still has stock ABL.** KettleLinux found no U-Boot habit for Retroid's SM8550 [60]. OpenABL's README says a bad ABL can be restored through EDL with "the device's flat build" [25]. **Whether that flat build is public is an open question.**

## Rollback without touching internal storage

OpenABL 1.2 implements systemd's boot counting in the entry filename (`Core/Bls.h` lines 7–14 and 32–35; `Core/Bls.c` `BlsSplitCounter` and `BlsCounterBumped`, lines 68–75 and 116–167) [28][86]. `name+3.conf` means 3 tries left and 0 done. `name+2-1.conf` means 2 left and 1 done. A name with no `+` counter is not counted. Before starting a counted entry, the loader renames it to the bumped counter (`Boot/Booter.c` lines 541–583). If the rename fails it boots anyway and logs that. An entry with a counter and zero tries left is bad (`Core/BootEntry.c` lines 135–138) and sorts last (`Core/Bls.c` `BlsCompare`, lines 757–764). `BlsPickDefault` skips bad entries for the `default` glob, then skips them for the first remaining entry, and only then takes the first entry as a last resort (lines 816–843).

The card ships:

- `\loader\entries\rp6os-a+3.conf`, sort-key `a`, three tries.
- `\loader\entries\rp6os-b.conf`, sort-key `b`, no counter. This is the last-good entry.
- `\loader\loader.conf` with `default rp6os-a*`.

The first three power-ons that select A rename the file `+3` to `+2-1`, then `+1-2`, then `+0-3`, and each of those three still starts A, because the bump happens before the start. The next selection sees left 0, the glob does not take a bad id, and `rp6os-b.conf` is the one with tries left. A kernel that has already been started and then dies does not fall through to B in that same boot (`Boot/Booter.c` lines 721–731). B has no counter, so a B boot that also fails is tried again as B. Rewriting the card on a PC is the recovery. **Untested on device.**

When the booted slot reaches the OpenRC default runlevel, `rp6-ready` renames `rp6os-<slot>+*.conf` on the ESP to `rp6os-<slot>.conf`. That removes the counter. Later boots of a blessed A are not counted, and a later failure of that blessed A does not switch to B. Putting the counter on a newly written slot is the updater's job. P1-9 is that button. The QEMU job does not run OpenABL, so it does not perform the loader rename. It parses the entries, applies the same bad-entry rule, and boots that entry's kernel and options. The guest's rename of `rp6os-a+3.conf` to `rp6os-a.conf` does run. One QEMU-only token, `console=ttyAMA0`, is added after the BLS options so the serial log has a console. It is not in the entry.

The image is MBR: a bootable FAT partition, root slot A, root slot B, and a data partition. MBR has no partition names, so the table cannot carry `abl`, `misc`, `boot_a`, or `userdata`. A bad card is recovered by rewriting it on a PC.

## Firmware and licenses

No blob is committed. `scripts/check_repo.py` rejects firmware-like suffixes and a `firmware/` tree. linux-firmware's redistribution terms are not permission to check the files into this git repo.

The image build emerges `=sys-kernel/linux-firmware-20261124` from the pinned portage snapshot with USE=savedconfig, and `=net-wireless/wireless-regdb-20260530` [101][102]. The savedconfig list is [build/linux-firmware.savedconfig](build/linux-firmware.savedconfig). License files are copied to `/usr/share/rp6-os/firmware-licenses/` (`WHENCE`, `LICENSE.qcom`, `LICENSE.QualcommAtheros_ath10k`, and the wireless-regdb `LICENSE`). Tag 20261124 keeps the Qualcomm texts under `LICENSES/`. Signed device blobs are not in that list and are not emerged.

| Blob | Where it is named | Legal source | Commit? |
| --- | --- | --- | --- |
| `qcom/a740_sqe.fw`, `qcom/gmu_gen70200.bin` | v7.4-rc6 `a7xx_catalog.c` for chip `0x43050a01`: SQE `a740_sqe.fw`, GMU `gmu_gen70200.bin`. `adreno_request_fw` prefixes `qcom/` and uses `request_firmware_direct`, then logs "will try again later" [103]. The first boot's dmesg asked for `qcom/a740_sqe.fw` and got `-ENOENT`. There is no `a740_gmu.bin` in this table. WHENCE: sqe v1.81, GMU v4.01.09, "Redistributable. See LICENSE.qcom and NOTICE.qcom", SPDX `LicenseRef-LICENSE.qcom` [32] | Gentoo `sys-kernel/linux-firmware` at image build | No |
| `qcom/sm8550/a740_zap.mbn` | Shared DT `firmware-name` on `&gpu_zap_shader` [9]. The zap loader uses that property as the path and does not prefix `qcom/` again [103]. WHENCE lists it as v0.11 under the same Adreno redistributable license [32]. The driver's fallback name `a740_zap.mdt` is not used when the DT property is set | Same linux-firmware package. Not replaced by a file from the device | No |
| `ath12k/WCN7850/hw2.0/{board-2.bin,amss.bin,m3.bin}` plus `Notice.txt` | DT compatible `pci17cb,1107` and `qcom,wcn7850-pmu` [9]. The first boot asked for `amss.bin` and got `-ENOENT`. WHENCE: "Redistributable. See LICENSE.QualcommAtheros_ath10k" [32]. Whether `board-2.bin` contains this handheld's board id is still open | Same linux-firmware package | No |
| `qca/hmtbtfw20.tlv`, `qca/hmtnv20.bin`, and `qca/hmtnv20.b10f`, `b112`, `b201`, `b202` when the tarball has them | The first boot asked for `qca/hmtbtfw20.tlv` (`-ENOENT`). v7.4-rc6 `btqca.c` formats `qca/hmtbtfw%02x.tlv` from the ROM version for `QCA_WCN7850`, then an `hmtnv20` NVM, with a board-id suffix when the chip reports one [104]. WHENCE: rampatch `BTFW.HAMILTON.2.0.1-00349-WOS_PATCHZ-2`, "Redistributable. See LICENSE.qcom and NOTICE.qca" [32] | Same linux-firmware package | No |
| `regulatory.db`, `regulatory.db.p7s` | cfg80211. The first boot asked for `regulatory.db` and got `-ENOENT`. Not part of linux-firmware [32] | Gentoo `net-wireless/wireless-regdb`, ISC [102]. The package installs the upstream signed database; it does not rebuild `db.txt` | No |
| `qcom/vpu/vpu30_p4.mbn` (symlink to `vpu30_p4_s7.mbn`) | The first boot asked for `qcom/vpu/vpu30_p4.mbn` (`-ENOENT`). Current WHENCE lists `vpu30_p4_s7.mbn` with that link, version `VIDEO.VPU.3.1-0095`, "Redistributable. See LICENSE.qcom and NOTICE.qcom" [32]. Tag `20261124` has the `s7` blob and not the symlink. The image build adds the symlink to the name the kernel requested | Same linux-firmware package, plus that symlink | No |
| `adsp.mbn`, `adsp_dtb.mbn` | Pocket 6 DT `firmware-name` [8]. The first boot asked for `qcom/sm8550/retroidpocket/rp6/adsp.mbn` (`-ENOENT`). Not in the linux-firmware `qcom/sm8550/` listing [32]. Lineage's RP6 proprietary list names split `vendor/firmware/adsp.mdt` plus `adsp.bNN`, marked extract-only from a device build, not a redistributable archive [105] | `rp6-firmware` copies them from this unit's UFS, read-only. No commit | No |
| `aw883xx_acf.bin` | Pocket 6 DT [8] | Device-specific speaker calibration. Same read-only copy, including an `armada_root` btrfs mount (`ro,norecovery`) limited to firmware directories. Do not borrow another handheld's file [33] | No |
| `cdsp.mbn` | Shared DT points `&remoteproc_cdsp` at AYN paths [9]. This board disables that node. The copier still stores a `cdsp.mbn` it finds at `qcom/sm8550/retroidpocket/rp6/cdsp.mbn` and does not enable the node | Read-only copy if the partition has the file. The AYN path is not used | No |
| `qcom/sm8550/AYN-Odin2-tplg.bin` and the Pocket 6 UCM files | Kernel topology path is `qcom/<driver_name>/<card name>-tplg.bin` [107]. UCM lookup is `conf.d/sm8550/AYN-Odin2.conf` | Fetched at image build from the BSD-3-Clause topology commit `2c2f735ae853` and UCM commit `81c23071ff10` [108][109]. Compiled with the root's `alsatplg`. Not committed | No |
| OpenABL / Qualcomm ABL ELF | OpenABL v1.2 [86] | OpenABL's own code is GPL-3.0-or-later; its kernel patch is GPL-2.0-only; Qualcomm's ABL is a separate license described in their `LICENSES.md` [25]. The bootloader is already on the device [88]. This repo does not build or carry the ELF | No |
| Steam client, Proton, Steam runtime | Valve's arm64 client manifest [48] | Proprietary. Downloaded from Valve at first boot or image build. Not committed | No |

`rp6-firmware` runs in the boot runlevel before `rp6-diag`. It mounts only disks whose SCSI host is ufshcd. `/sys/block/sdX/device/driver` is the SCSI disk driver `sd`, which is what the `590d1d1` helper matched, so it logged `no ufshcd firmware partition` while dmesg showed ufshcd `sda` through `sdf`. The helper now walks up to the host `proc_name` (or an ancestor driver named `ufshcd*`) and logs every ufshcd `PARTNAME` plus a read-only `blkid` type. It mounts only partitions named modem, dsp, bluetooth, vendor, vendor_dlkm, persist, or armada_root (and the `_a` / `_b` forms of the firmware names). Those filesystems can be vfat, ext4, erofs, squashfs, or btrfs. The SD card is `mmcblk`, which is the root this image already booted, and it is not one of those mounts. ext4 is mounted `-o ro,noload` so the journal is not replayed. btrfs is `-o ro,norecovery` so the log is not replayed. vfat, erofs, and squashfs are `-o ro`. `armada_root` is walked only under firmware prefixes (`lib/firmware`, `usr/lib/firmware`, and the other prefixes the helper already records). A second boot that already has non-empty `adsp.mbn` and `adsp_dtb.mbn` does not mount UFS again. The helper does not call mkfs, sfdisk, or parted. `blacklist qcom_q6v5_pas` stops udev from probing the ADSP before the copy; the helper then modprobes and binds an ADSP platform device only if `adsp.mbn` landed. Adreno uses `request_firmware_direct` and retries when the device is opened [103], so the redistributable GPU files only have to be on the rootfs before gamescope. The corrected walker has not been run on the Pocket 6.

msm is a module. The display came up on the first boot without GPU firmware (`fb0` `msmdrmfb`). Missing `a740_sqe.fw` stops the GPU, not the panel. A gamescope that never finishes is capped at three tries and then held on a text screen. `rp6-diag` writes each log file as it is produced, including `openrc.txt` (service start and finish with uptime), `rc-status.txt`, `firmware-list.txt`, and `input.txt` starting before the session. Sysfs reads, including power_supply, are wrapped in `timeout` so a wedged battery attribute cannot hold the boot service. **Untested on device.**

## Prior work

| Project | What it contributes | License evidence | Link |
| --- | --- | --- | --- |
| Mainline Linux, including the Pocket 6 DTS and the VTDR6130 panel driver | SoC DT, partial board DT, panel driver | Kernel GPL-2.0. Board DTS header BSD-3-Clause [8]. Shared dtsi BSD-3-Clause, Teguh Sobirin [9] | [7][8][11] |
| linux-arm-msm patch series by Aaron Kling | Upstream submission for the board and, later, the panel | Signed-off on the public list [12][14] | [12][14] |
| ROCKNIX | The board DTS mainline credits, the fuller downstream DTS (panel, paddles, LEDs), SM8550 image, OpenABL install | `packages/linux/package.mk` SPDX GPL-2.0-or-later, LibreELEC copyright header [55]. Repo `LICENSE.md` [56] | [16][17] |
| Armada | Fedora bootc gaming image, Gamescope session, FEX, OpenABL migration, Pocket 6 on the support list | Original software GPL-2.0-or-later [24] | [20][22][23] |
| Open Handheld Collective, OpenABL | The EFI boot menu these distros flash into ABL | GPL-3.0-or-later for the project, with the exceptions in the README [25] | [25] |
| Retroid | `RetroidPocket/linux` branch `retroidpocket/v7.3`, the rsinput driver and its binding, plus topology and UCM repos announced with it | Driver SPDX GPL-2.0-only, copyright Teguh Sobirin [92]. Binding SPDX GPL-2.0-only OR BSD-2-Clause [93]. Gamepad dtsi SPDX BSD-3-Clause [94]. License of the topology and UCM repos not read [30][31] | [30][31][92] |
| Mesa freedreno / Turnip | GL and Vulkan on Adreno 740 | Gentoo lists Mesa as MIT and SGI-B-2.0 [40] | [40] |
| FEX-Emu | x86 and x86-64 userspace translator Valve is using on Steam Frame | MIT [45] | [45] |
| Valve Steam Play (Proton, Gamescope, the arm64 client) | The PC-game path | Gamescope upstream [57]. Proton is a composite. The client is proprietary [48] | [47][48][57] |
| Holodor, pocknix-os, pb-os | Other Pocket 6 userspace images. Useful as reports, not as a base | Their repos [50][58][59] | [50][58][59] |
| Nova-Deck qcom-firmwares | States the "extract per device, do not cross-wire blobs" rule, including for SM8550 Pocket 6 | They publish blobs. We do not [33] | [33] |
| puzzled-pancake rp6-npu-unlock | Stock firmware identity and the fact CDSP is vendor-disabled. Out of scope for games | README says the repo contains no proprietary firmware [29] | [29] |
| Linaro | Neil Armstrong is the maintainer named on the panel binding [15]. No Linaro Pocket 6 port was retrieved | Binding [15] | [15] |
| postmarketOS | No Pocket 6 device page was retrieved in this pass | | **Open question** |
| Spades Port `PORTING.md` | Not found. GitHub code search for that name plus this device returned nothing on 2026-12-07 | | **Open question** |
| KettleLinux | Notes there is no U-Boot for Retroid SM8550 in the trees they looked at, and that their Nova write-up was partly written before hardware arrived [60] | Their repo | [60] |

## PC games: Steam, FEX, Proton, Turnip

Valve's public SteamOS download remains the Steam Deck image. In September 2026 Ars Technica quoted Pierre-Loup Griffais: Steam Frame is paving the way for more general SteamOS on Arm, and that was exploration, not a general installer [47]. The same article describes FEX as the x86 translator on Frame (Valve funds the FEX maintainer, Ryan Houdek) and Proton as the Windows layer [47].

A native arm64 Steam client is fetchable from Valve's update channel. A third-party script documents the manifest names `steam_client_linuxarm64` and `steam_client_publicbeta_linuxarm64` on `client-update.fastly.steamstatic.com` [48]. Checked again on 2026-12-08: that URL returns a Valve KeyValues manifest (HTTP 200, `Last-Modified: Fri, 13 Nov 2026`, version `1794536281` at the time of the fetch). `client-update.steampowered.com` does not resolve. The manifest's `kvsign2` block is Valve's signature. This repo does not pin Valve's public key, so the bootstrap checks each zip's `sha2` (SHA-256) and does not check `kvsign2`. The script in [48] keeps only component names ending in `_all` or `_linuxarm64_linuxarm64`. That drops `steam_linuxarm64`, which the same manifest marks `IsBootstrapperPackage`, and the other single-suffix `*_linuxarm64` packages. `scripts/fetch_steam_client.py` downloads every component that publishes `file` and `sha2`. The bytes are proprietary, under Valve's Steam Subscriber Agreement, and are not committed. An unofficial installer (Steam-ARM) says that client runs x86 Linux titles through FEX and Windows titles through ARM64 Proton, and that client builds after 15 April 2026 `SIGILL` on CPUs without Armv8.1 LSE atomics [49]. The cores in `sm8550.dtsi` are Cortex-A510, A710, A715, and X3 [7], which are later than the Armv8.0 parts that installer names (A53, A57, A72, A73) [49]. **That this unit's client build actually starts is still untested on device.** Steam-ARM is not Valve and not a dependency we vendor.

Armada's release notes describe the same direction from the handheld side: FEX thunks to native GL and Vulkan, "Steam's integrated FEX flow", FEX 2608 through 2610, and Proton builds identified as CachyOS Proton 11 ARM64 [23]. FEX itself requires an x86-64 rootfs on an AArch64 host [46]. FEX 2610's `FEXRootFSFetcher` reads `https://rootfs.fex-emu.gg/RootFS_links.json` and checks the file with XXH3-64, seed 0. On 2026-12-08 that index lists Fedora images. The older wiki page's Ubuntu wording is stale. `scripts/fetch_fex_rootfs.py` selects the newest Fedora SquashFS entry. The image is Fedora's packages under their own licenses, redistributed by the FEX project. It is not committed. The overlay package is FEX 2610 without thunk libraries: the Asahi ebuild generates thunks against an x86 sysroot during `src_compile`, and that sysroot is the thing this script fetches at runtime instead. The device image does install the host binaries (`FEXInterpreter`, `FEX` or `FEXLoader`, `FEXBash`) and an OpenRC `binfmt_misc` service. `Config.json` turns on TSO and host Vulkan/GL thunks for Mesa Turnip. Those thunk libraries are still absent from the package, so the config is ready for them and Vulkan passthrough stays untested until they are built. The RootFS is fetched on the first online boot, inside Gamescope, into the SD data partition. Box64 is not built.

Gentoo packaging, checked 2026-12-07:

| Piece | What Gentoo ships | Consequence |
| --- | --- | --- |
| Steam client | `packages.gentoo.org` has no `games-util/steam-launcher` (HTTP 404). The Gentoo wiki installs `games-util/steam-launcher` from the steam-overlay and talks about `abi_x86_32` [39] | That is the x86 client instructions. It is the wrong client. Download Valve's arm64 manifest instead [48] |
| FEX | No `app-emulation/fex` on `packages.gentoo.org` (HTTP 404). A third-party overlay index lists `app-emulation/FEX` in the asahi overlay, arm64, MIT [44]. Upstream is MIT [45] | Overlay ebuild based on the Asahi FEX-2610 ebuild, thunks off. The x86-64 rootfs is fetched, not committed. Do not translate the Steam client with Box64 |
| Box64 | No `app-emulation/box64` on `packages.gentoo.org` (HTTP 404). Upstream is MIT [62] | Keep as a documented fallback if a single title fails under FEX. Not the phase 1 path |
| Gamescope | `gui-wm/gamescope` 3.17.1 is `~amd64`. arm64 is not keyworded. IUSE includes `pipewire` and `systemd`. `systemd` is off unless turned on. The ebuild says systemd detection is automagic [76]. License BSD-2 [41]. Upstream is Valve's Gamescope [57] | The overlay copies that ebuild and adds `~arm64`, with Gentoo's submodule patches. Build with `USE="-systemd pipewire"`. Tag 3.17.1 `src/main.cpp` documents `-e` / `--steam` as "enable Steam integration" and `--backend headless` as "no window, no DRM output". Headless still calls `vulkan_init`. Freedreno does not probe in QEMU virt, and this Mesa pin stays `-llvm`, so there is no lavapipe. The QEMU ICD is SwiftShader (Apache-2.0, vendored LLVM 10.0 from the release archive; Subzero has no aarch64 target and the LLVM git submodule is not fetched), installed only for that boot. Turnip stays the device ICD. Armada ships an `ogc` Gamescope [23]. Those patches are not imported |
| Mesa | `media-libs/mesa` 26.2.7 is stable on arm64. `video_cards_freedreno` is a USE expand [40] | This is the Turnip/Freedreno package. `llvm` stays off. `X` is on because Gentoo's xwayland ebuild requires `mesa[X]`, and gamescope's wlroots build enables X so X11 games have an XWayland |
| DXVK, VKD3D-Proton | Stable ebuilds are keyworded amd64 and x86, and arm64 is explicitly `-arm64` [42][43] | Those ebuilds produce Windows DLLs for a system Wine. The Steam path does not need them in the host root. ARM64 Proton that the client downloads carries DXVK and VKD3D-Proton |

**Recommendation:** native arm64 Steam client from Valve's manifest, FEX plus a fetched x86-64 rootfs for anything the client still runs as x86, ARM64 Proton for Windows games, Mesa Turnip as the Vulkan device Gamescope and Proton should see on the handheld. Box64 is not installed. System Wine from Gentoo is not the compatibility layer. **Untested on device.**

### What Turnip can be expected to run

This is other people's data on Adreno 740, not a run on this Pocket 6.

- FauxVkDB's reading of one Turnip 26.3.0-devel report on Adreno 740 (`5143-43050a01`) says the feature set covers DX9 through basic DX12 against DXVK 1.10.3 and vkd3d-proton, that DX12 feature level 12_0 is missing `sparseResidencyImage2D`, and that 12_1 is missing fragment-shader interlock [53]. The site presents this as an estimate.
- vkd3d-proton issue 2647 tracks high-end DX12 titles (Starfield and others) failing shader compilation on Turnip. Reporters include Adreno 740 [51].
- A Turnip issue on Adreno 740 reports Final Fantasy VII Rebirth failing because a shader needs 16-bit shader ops the driver is not exposing [52].
- Holodor's RP6 release notes say DX12 feature level 12_1 titles they tried do run, and that DX12 Shader Model 6.6 / Unreal Engine 5-only titles do not start on Turnip a740 [50]. That disagrees with the FauxVkDB 12_1 gap [53]. **Unverified which is true on this GPU revision. Untested on device.**

So "most of the library just works" is the acceptance bar for phase 2, not a description of Turnip in late 2026. Plan on DX9–DX11 as the likely set, and on a written compatibility list for DX12. Do not promise UE5 titles.

## Session, wizard, updates

Gamescope is the session [41][57]. Steam's Big Picture UI inside that session is the home screen. Under OpenRC that session is started by greetd, with elogind holding the seat. See [Init system](#init-system). RetroArch is launched from a Steam shortcut after the Steam path exists. There is no EmulationStation and no ES-DE.

The first-boot wizard is a program we have to write. Nothing retrieved in Gentoo or Armada is a controller-only Wi-Fi and storage wizard we can drop in unchanged. Armada's guide sends the user through Steam's own language, Wi-Fi, and sign-in screens [20]. That covers sign-in once the network exists. It does not cover "no terminal, and the image has never seen this Wi-Fi". The wizard is a Gamescope client, reads the controller, writes NetworkManager profiles, then hands off to Steam. Storage choice is "SD data partition" versus "keep games on the root slot", both on the card. It must not offer an internal-install option.

The one-button update runs the slot writer described in [Rollback](#rollback-without-touching-internal-storage). The button is a shortcut in the same session. He does not edit `loader.conf` or Portage config. Defaults (refresh, TDP-style power profile, fan on the kernel curve, Proton experimental or the pinned Proton) ship in the image.

Power profiles and a custom fan curve are phase 2. The kernel already has a fan curve in the shared DT [9]. Changing it before a device measurement is guesswork.

## Gentoo fit

Gentoo is a fit for the build system and a poor fit for a few binary and kernel pieces. The small change is an overlay plus CI, not a different distribution.

What already matches:

- aarch64 stage3 exists and Catalyst builds stages [37].
- crossdev is the documented way to build for another tuple [35]. The device never runs a compiler. CI does.
- Binary packages and `PORTAGE_BINHOST` are documented [36]. `emerge -G` on a throwaway root is the test that the device would not compile.
- OpenRC is the init in the pinned arm64 stage3, profile `default/linux/arm64/23.0` [64][65]. Gentoo's systemd profile still exists and is not the profile this root uses [38].
- Mesa with freedreno is keyworded arm64 [40].

What is a bad fit, and the smallest change:

| Problem | Evidence | Smallest change |
| --- | --- | --- |
| Stock `gentoo-kernel-bin` does not know this board | Board DT in v7.4-rc6 has no panel node [8]. Gamepad and paddles are downstream [17] | A `sys-kernel` ebuild that builds a pinned kernel in CI and installs `Image`, modules, and the DTB. Patches stay in the overlay. No out-of-tree patch is committed as a blob |
| Gamescope has no arm64 keyword | [41] | `KEYWORDS` in the overlay. Pull Armada's published Gamescope patches only if the stock build fails [23] |
| FEX is not in the main tree | [44][45] | Overlay ebuild from the asahi ebuild or upstream |
| The documented Gentoo Steam install is the x86 client | [39] | Do not use steam-overlay's launcher. A fetch script for `steam_client_linuxarm64` [48] |
| DXVK and VKD3D-Proton ebuilds are `-arm64` | [42][43] | Do not keyword them. Let ARM64 Proton supply the DLLs |
| Gentoo has no bootc/ostree equivalent wired up for this | Armada gets atomic updates from Fedora bootc [22] | Do not build an ostree stack in phase 1. Slot A/B on the SD card is the whole update mechanism |
| Device-specific firmware is not in linux-firmware | [8][32] | The topology and UCM are fetched from the BSD-3-Clause trees at image build. `aw883xx_acf.bin` is still a read-only copy from this unit. Speaker playback is untested on device |

## Init system

**Use OpenRC.** The device owner chose it on 2026-12-07. The root is the official plain stage `stage3-arm64-openrc-20261206T234605Z`, profile `default/linux/arm64/23.0` [65]. The same autobuild also publishes `stage3-arm64-desktop-openrc` (673304624 bytes, 642 MiB) against the plain stage (247810820 bytes, 236 MiB) [65]. The handbook recommends a desktop stage for a graphical desktop because that tarball already contains llvm, rust-bin, and desktop USE flags [64]. This image is Gamescope and Steam, not an X, GTK, or Qt desktop. The desktop profile turns those on, plus cups, elogind, bluetooth, vulkan, and a codec set [75]. Building Mesa and the later stack with that profile would compile the desktop flags into every package. elogind and the session flags are set on the packages that need them, in the binhost, not inherited from the desktop target.

On Gentoo, OpenRC is started by sysvinit [66]. This stage matches that: PID 1 is sysvinit's `/usr/bin/init` (the merged-usr path of `/sbin/init`), and `/etc/inittab` runs `/sbin/openrc` for sysinit, boot, and default. The package is OpenRC 0.64.4. `openrc-init` is installed and can replace sysvinit later; this pin does not. There is no `/usr/lib/systemd/systemd`. `sys-apps/systemd-utils` is in the stage for udev and tmpfiles. That package is not systemd as init.

### Seat, session, and the services around Steam

elogind is systemd's logind, packaged so a machine without systemd can still track seats and sessions [67]. The global USE line for packages that have the choice is `elogind -systemd` [67]. elogind goes in the boot runlevel, before any login, which is the configuration the wiki says is required for poweroff, reboot, and suspend to work from a session [67]. A PAM login is what activates the session. The login program, and greetd, have to be built with PAM or elogind never sees the seat [67]. Once the session exists, elogind provides `XDG_RUNTIME_DIR` and `XDG_SEAT` [67].

Gamescope's ebuild has no elogind USE flag. It has a systemd USE flag that is off unless requested, and the ebuild says the systemd dependency is automagic [76]. The OpenRC build uses `-systemd`. A Wayland compositor on OpenRC gets its seat from libseat's logind backend, which is elogind; that is the requirement Gentoo documents for Sway, and Gamescope is started the same way [73]. seatd is the other backend Sway documents [73]. This project uses elogind, because the same daemon also does suspend and the runtime directory. seatd does not.

PipeWire needs a D-Bus session bus. Off a desktop profile it also needs elogind on WirePlumber [68]. OpenRC 0.60 and later has user services, and they require `XDG_RUNTIME_DIR`, which elogind sets at login [66]. This stage's OpenRC is 0.64.4, so that support is present. This image sets `rc_autostart_user=NO`, so those user services are not what starts the audio daemons. `rp6-session-user` starts `pipewire`, `pipewire -c pipewire-pulse.conf`, and `wireplumber` after the runtime directory exists and before Gamescope. A missing session bus is started with `dbus-daemon --session` in that same script. System `media-sound/pulseaudio` does not also run [68]. Gentoo's sound-server profile would mark Bluetooth required; this image disables that profile flag because BlueZ is not installed.

Bluetooth is `net-wireless/bluez`, OpenRC service `bluetooth` in the default runlevel, with the global `bluetooth` USE flag [71]. The firmware rule is unchanged: no blob is committed.

NetworkManager is an OpenRC service, `rc-update add NetworkManager default`, and it must be the only network service. netifrc and dhcpcd do not stay in the default runlevel beside it [69]. Its ebuild has separate `elogind` and `systemd` USE flags. The build is `elogind -systemd` [69]. The first-boot wizard writes NetworkManager profiles, so NetworkManager is the service the image runs. iwd is the smaller OpenRC Wi-Fi daemon (`rc-update add iwd default`) [70]. Moving to iwd would mean the wizard writes iwd network files instead. That switch is not part of this decision.

### Starting Gamescope with no systemd user unit

Two documented ways start a session on this stage:

1. greetd. On OpenRC it is the `display-manager` service from `gui-libs/display-manager-init`, in the default runlevel, with `DISPLAYMANAGER="greetd"` [72]. Autologin is a `default_session` whose `user` is the games user and whose `command` is the session, wrapped in `dbus-run-session` [72][74]. There is no greeter UI. The machine is controller-only. The command is Gamescope running Steam's Big Picture UI.
2. agetty. sysvinit is PID 1, so an `/etc/inittab` line can run `agetty --autologin` on tty1 [79]. OpenRC also has its own agetty service when inittab is not managing that tty [80]. `--autologin` passes `-f username` to `/bin/login` [79]. The login still has to be built with PAM, or elogind does not track the session [67].

P1-6 uses the agetty path. The service is OpenRC `rp6-session`: it runs `agetty --autologin gamer` on tty1 [79], and gamer's login shell starts the session. greetd is not installed. This kiosk never draws a greeter, so a second display manager would only add a package. elogind still has to be in the boot runlevel, and pambase has to be built with `elogind`, or the login does not open a seat [67]. Neither path is a systemd user unit. The device command, from gamescope 3.17.1, is `gamescope -e -- steam -gamepadui -steamos3 -steampal -steamdeck -cef-enable-remote-debugging`. If `~/.local/share/Steam/.rp6-steam-ready` is missing and the Steam host answers, Gamescope runs the on-screen bootstrap that fetches the FEX RootFS and the client. If the host does not answer, Gamescope runs RetroArch, or `rp6-turnip-proof` when RetroArch is absent. On QEMU virt the session runs `gamescope --backend headless` and does not contact Valve. That boot is `-display none`, so the service starts the user script with `su` instead of `agetty` on tty1; tty1 has no reader and agetty returns before the marker. The same virt branch makes `/dev/console` writable for that user. The device path does not. The Vulkan device in that boot is lavapipe from a test-only Mesa build. The device Mesa pin stays `-llvm` with freedreno and Turnip, and lavapipe is not in the device binhost. Lavapipe is selected, then `vkAllocateMemory` returns `VK_ERROR_OUT_OF_DEVICE_MEMORY` and gamescope aborts before the nested client. This QEMU boot proves the launch and the device selection. Full compositing is untested until the device runs Turnip.

### Suspend

Suspend, reboot, and poweroff from the session go through elogind's loginctl [67]. The daemon has to already be running in the boot runlevel [67]. What this handheld actually does in suspend is still [open question 15](#open-questions): ROCKNIX documents a fake suspend, and Holodor's notes claim `s2idle` [16][50]. elogind is the userspace that would request it. **Untested on device.**

### Rollback

The A/B counter is OpenABL's filename boot counting [86][28]. `rp6-ready` removes the `+LEFT-DONE` suffix when the slot reaches the default runlevel. See [Rollback](#rollback-without-touching-internal-storage).

## Ticket plan

Phase 1 tickets are ordered. Each one is verifiable without the Pocket 6, except P1-11, which is the gated device check and is **untested on device** until he runs it. P1-11 is forbidden from writing internal storage. A ticket is done only when its check passes. Later tickets may assume earlier ones.

### Phase 1

**P1-1. CI skeleton.** GitHub Actions runs `scripts/check_repo.py`. Done when a pull request runs that job and a committed `.mbn` would fail it. This repository's docs-only workflow is that skeleton. No compiler yet.

**P1-2. OpenRC stage root.** A pinned official aarch64 plain OpenRC stage3 (`stage3-arm64-openrc`, profile `default/linux/arm64/23.0`, not the desktop stage) plus a recorded snapshot produces a root filesystem. Done when the log records the stage tarball URL and SHA256 from a Gentoo mirror [37][64][65]. No device.

**P1-3. Binhost.** A native arm64 builder publishes `sys-apps/pciutils` (it is not already in the stage), then Mesa with `video_cards_freedreno`, and a second job installs both with `emerge -G` and no compiler [35][36][40]. The builder is a GitHub-hosted `ubuntu-24.04-arm` runner. crossdev spends the job on a toolchain before Mesa, and qemu-user is several times slower than native on that runner, so neither is the build path. CFLAGS are `-O2 -pipe -march=armv8.2-a` until open question 3 is answered [54]. Global USE is `-systemd elogind`. Mesa 26.2.7 has neither of those flags; `vulkan` plus `VIDEO_CARDS=freedreno` is what turns on Turnip, and `llvm` stays off. Done when the install job's log shows the binary install and no compiler invocation. Binpkg signing is not part of this ticket.

**P1-4. Kernel and DTB.** CI builds `Image`, modules, and `qcs8550-retroidpocket-rp6.dtb` from pinned mainline `v7.4-rc6`, commit `292ac9b693fa0ccb541abb54c60a8507507ce364` [81]. Stable `linux-7.3.8` does not contain that DTS [82]. The carried patches attach the internal panel on DSI0, compatible `retroidpocket,rp6-panel` with fallback `visionox,vtdr6130`, and the two rear paddles [11][17][83][85]. ROCKNIX's `vtdr6130,rp6` is not a string the mainline driver matches [11]. P1-4 left the gamepad out. The tree this repo builds now carries Retroid's rsinput driver and the RP6 node. See [Built-in gamepad](#built-in-gamepad). Done when the CI artifact contains those three outputs and the patch header lists the still-open nodes. QEMU does not load this DTB. **Untested on device.**

**P1-5. SD image layout.** An MBR image. The first partition is type `c` and bootable, then root A, root B, and data as type `da`. The FAT partition holds OpenABL 1.2 Type #1 entries for slot A and slot B, per-slot kernels, and `\dtbs\qcom\qcs8550-retroidpocket-rp6.dtb`. No `\EFI\BOOT\BOOTAA64.EFI` and no ABL ELF. The build does not call fastboot. Done when a host-side test reads the partition table and the entry text. **Untested on device.**

**P1-6. Gamescope and Steam userspace.** An OpenRC service autologins user `gamer` on tty1 and starts Gamescope [79][76][57]. elogind is installed and, on the session proof root, added to the boot runlevel [67]. Gamescope is built with `USE="-systemd pipewire"` [76]. PipeWire is that dependency. NetworkManager is emerged with elogind and policykit, and without modemmanager, ppp, bluetooth, or introspection. wpa_supplicant is the D-Bus backend and is not its own OpenRC service. wireless-regdb and a Wayland libsdl2 (game controller, no X or PulseAudio) are installed for the Wi-Fi wizard. BlueZ is still not emerged. A fetch script knows Valve's `steam_client_linuxarm64` manifest [48]. FEX 2610 is packaged without thunks; the x86-64 rootfs is fetched, not installed in CI [45][46]. No Box64. No ES-DE, no EmulationStation. CI skips the Valve download. The QEMU proof is `gamescope --backend headless` printing `RP6OS_SESSION_UP`. The SD image's firmware boot still has to reach `RP6OS_READY`. **Untested on device.**

**P1-7. QEMU boot.** `qemu-system-aarch64 -M virt` boots the kernel and command line named by the BLS entry OpenABL 1.2 would pick. There is no AAVMF and no GRUB. The Pocket 6 DTB stays on the ESP and is not passed to QEMU. A service in the default runlevel writes `RP6OS_READY` on the serial console and blesses the counted entry. A second image, with slot A's counter already at zero, has to boot slot B. Gamescope needs a real DRM device and is not what this QEMU run has to display. Done when the CI log shows the marker and the BLS options. This does not test the panel, Turnip, or the Pocket 6 DTB. **Untested on device.**

**P1-8. First-boot wizard.** The Wi-Fi step is a Gamescope client with an on-screen keyboard. The unit test injects controller key codes and touch points and does not join a network. Steam sign-in and storage choice are not in this client. Real association is **untested on device.**

**P1-9. One-button update and rollback.** The shortcut's command writes the inactive slot and names its BLS entry with `+3` tries, leaving the slot that just booted without a counter. The counter itself is already in the image: see [Rollback](#rollback-without-touching-internal-storage). The QEMU check for an exhausted counter booting the other slot is P1-7. Done when the button's command does that write and the next boot follows the bad-entry rule [86]. The test does not use EFI variables. **Untested on device.**

**P1-10. RetroArch.** RetroArch is installed and a Steam shortcut file launches it. ES-DE is absent. Done when the shortcut file is in the image and a CI test resolves it. **Untested on device.** Main-tree Gentoo package pages for RetroArch returned HTTP 404 on 2026-12-07, so `overlay/games-emulation/retroarch` is the ebuild the image builds: Wayland, Vulkan, SDL2, ozone, ALSA through PipeWire. No core, BIOS, or game is installed. **Open question whether a later main-tree ebuild should replace it.**

**P1-11. First device checklist. Untested on device. Stop rule.** On his Pocket 6. OpenABL 1.2 is already installed [88]. Do not flash it again [89].

1. Write the card as in [FLASHING.md](FLASHING.md). Hold Volume Down at power-on. Set Device model to Retroid Pocket 6, Boot mode to Linux, and Start. If Boot source is listed, set SD card. Do not confirm any item that says flash, fastboot, or EDL.
2. If the screen stays black, power off and bring the card back. Do not run `flash_abl.sh` or `fastboot flash abl_a` / `abl_b` [20][25]. That is phase 3.
3. Only if the card did boot: display, touch, both sticks, face buttons, both rear paddles, Wi-Fi, Bluetooth, speakers, headphone jack, fan, battery report, sleep, USB-C display, Steam login, one Proton game, RetroArch from the shortcut, and a rollback drill that uses only the SD card. Putting the Armada card back is how he returns to Armada. Volume Up, or Boot mode Android, is how he reaches Android.

### Phase 2

Still SD-only. Still no internal writes. Daily-driver comparison against Armada on the same card size [20][23].

- Compatibility list for his library: which titles reach the menu, which stay at a frame cap, which hit the Turnip gaps in [51][52][53].
- Power profiles on top of the kernel's cpufreq tables [7].
- Fan curve changes only after a temperature log from P1-11.
- Sleep, once the fake-suspend versus `s2idle` conflict is resolved on the device [16][50].
- Wizard and the update button polished so he never opens a terminal.
- Audio, if and only if the topology license is settled and the calibration file is extracted from his unit under a read-only procedure he has approved. Until then, audio stays a known gap.

### Phase 3

Not started until he says so in writing, after a backup/restore procedure has been tested.

1. Read-only backup of `abl_a` and `abl_b`, copied to a PC, checked by reading them back [20].
2. A tested restore of those two partitions. A full UFS image and a public EDL flat build were not found [25][26]. **Open question.** Do not flash ABL while that is still open, even in phase 3, unless he accepts the residual risk in writing.
3. Internal install of the OS, only after the SD image has already been his daily driver and the restore drill has succeeded. The SD slots remain the update mechanism. Internal Android partitions are not the A/B pair.

## Open questions

Collected in one place. An item P1-4 resolved says so and keeps its number.

1. QCS8550 vs QCM8550 vs SM8550-AB on this board [1][2][3][4][8][29].
2. Prime-core fuse: 3.1872 GHz OPP vs briefs that also say 3.2 and 3.36 GHz [3][4][7].
3. Final CFLAGS. The first boot's `/proc/cpuinfo` has no `sve` or `sve2`, and no `bf16` or `mte`. The feature line is under [CFLAGS](#cflags). The binhost stays `-march=armv8.2-a`. A follow-up may add `+crc+crypto+fp16+dotprod+rcpc+i8mm+sha3+sm4`. `-march=armv9-a` and `+sve` are rejected by `scripts/check_repo.py` [54].
4. His unit's RAM size. Resolved from the OpenABL 1.2 info screen on 2026-12-08: 12 GB, 11 GB usable [88]. The store page still lists 8 GB and 12 GB as the two options [1]. Why usable RAM is 11 GB is not on that screen.
5. LPDDR5 vs LPDDR5x [1][2].
6. Panel compatible string. Resolved for the tree this repo builds: `retroidpocket,rp6-panel` with fallback `visionox,vtdr6130`, on DSI0 [11][83][85]. ROCKNIX's `vtdr6130,rp6` does not bind the mainline driver [17]. The unpatched v7.4-rc6 board file still has no panel node [8]. **Untested on device.**
7. Touch GPIO 14/15 versus pinctrl on gpio 24/25 [8][9].
8. Gamepad. Resolved for the tree this repo builds. The driver, the binding, and the RP6 node are Retroid's, at `2209a42da1a891d0d140293f5831c50e4aa9cc61` [92][93][94][83]. The DTB node is `retroidpocket,rsinput` on `&uart15` with `axis-range = <1024>`. The driver also matches the older `gamepad,rsinput` string ROCKNIX's AYN dtsi uses [84]. That AYN node is not the one in this DTB. v7.4-rc6 still has no in-tree driver [12]. The driver is carried as a GPL-2.0-only patch and built into `Image`. QEMU has no such UART. **Untested on device.**
9. What `qcs8550-retroidpocket-rp6-top-dpad.dts` changes, and which layout his unit is [19].
10. GMU, VPU, and Bluetooth filenames are the ones the first boot and v7.4-rc6 request: `qcom/gmu_gen70200.bin`, `qcom/vpu/vpu30_p4.mbn`, `qca/hmtbtfw20.tlv`, and `qca/hmtnv20.bin` plus the `hmtnv20.b*` board files [32][103][104]. Whether `ath12k/WCN7850/hw2.0/board-2.bin` contains this handheld's board id is still open [9][32]. Signed `adsp.mbn` is not in linux-firmware; `rp6-firmware` copies it read-only from this unit. **Untested on device.**
11. License of the published audioreach and UCM repositories. Resolved: both trees used here are SPDX BSD-3-Clause [108][109]. The image fetches the pinned commits at build time and does not vendor them. `aw883xx_acf.bin` is still device-specific and is not in those trees [8][33].
12. Volume Down on this unit opens OpenABL v1.2, not a stock UEFI list [88]. The card is MBR, with the FAT partition marked the way Armada marks it (type `c`, bootable) [87]. Whether some other Pocket 6, still on stock ABL, has a UEFI item that chainloads an SD ESP is the Reddit claim [26][27] and is **unverified** for a stock unit. Whether this unit's XBL mounts this MBR FAT partition is **untested on device**. A GPT ESP on this firmware was not the layout Armada ships, and it is not the layout this image ships.
13. Does stock firmware persist EFI variables [25][28]?
14. Is there a public EDL flat build for this handheld [25][26]?
15. Sleep: ROCKNIX fake suspend vs Holodor `s2idle` [16][50].
16. USB-C DP actually wired [1][9][30][50].
17. Fuel-gauge part and real battery behavior [1][9].
18. Haptics in mainline [34][50].
19. DX12 feature level on this Adreno 740: FauxVkDB and vkd3d-proton issues vs Holodor's release notes [50][51][52][53].
20. Where Gentoo currently packages RetroArch. The package URLs checked returned 404.
21. postmarketOS device page, and Spades Port `PORTING.md`. Not found in this pass.
22. `qcom,msm-id` / `board-id`. The `v7.4-rc6` board file does not set them [8]. Retroid's RP6 dts sets `qcom,msm-id = <603 0x20000>` and `qcom,board-id = <0x1001f 0>` [83]. ROCKNIX sets the same numbers, with 603 written as `0x25b` [17]. KettleLinux's note matches those downstream files [60]. This image does not add the properties. Whether a stock loader needs them when the DTB path is passed in is still open. **Untested on device.**

## Sources

Retrieved 2026-12-07 unless the title says otherwise.

1. Retroid store, Pocket 6 specifications. <https://www.goretroid.com/products/retroid-pocket-6-handheld>
2. LineageOS wiki, RP6. <https://wiki.lineageos.org/devices/RP6/>
3. Qualcomm, QCS8550/QCM8550 product brief (PDF). <https://docs.qualcomm.com/doc/87-61717-1/87-61717-1_REV_A_QUALCOMM_QCS8550_QCM8550_PROCESSORS_PRODUCT_BRIEF.pdf>
4. Qualcomm, Snapdragon 8 Gen 2 product brief (PDF, 2022). <https://www.qualcomm.com/content/dam/qcomm-martech/dm-assets/images/company/news-media/media-center/press-kits/summit-2022/day-1/documents/Snapdragon_8_Gen_2_Product_Brief.pdf>
5. Ars Technica, Snapdragon 8 Gen 2 core mix, 15 Nov 2022. <https://arstechnica.com/gadgets/2022/11/the-snapdragon-8-gen-2-brings-wi-fi-7-sticks-with-some-32-bit-support/>
6. Android Authority, Snapdragon 8 Gen 2 deep dive. <https://www.androidauthority.com/snapdragon-8-gen-2-explained-3231826/>
7. Linux v7.4-rc6, `arch/arm64/boot/dts/qcom/sm8550.dtsi`. <https://github.com/torvalds/linux/blob/v7.4-rc6/arch/arm64/boot/dts/qcom/sm8550.dtsi>
8. Linux v7.4-rc6, `qcs8550-retroidpocket-rp6.dts`. <https://github.com/torvalds/linux/blob/v7.4-rc6/arch/arm64/boot/dts/qcom/qcs8550-retroidpocket-rp6.dts>
9. Linux v7.4-rc6, `qcs8550-ayntec-common.dtsi`. <https://github.com/torvalds/linux/blob/v7.4-rc6/arch/arm64/boot/dts/qcom/qcs8550-ayntec-common.dtsi>
10. Linux v7.4-rc6, `qcs8550.dtsi`. <https://github.com/torvalds/linux/blob/v7.4-rc6/arch/arm64/boot/dts/qcom/qcs8550.dtsi>
11. Linux v7.4-rc6, `drivers/gpu/drm/panel/panel-visionox-vtdr6130.c`. <https://github.com/torvalds/linux/blob/v7.4-rc6/drivers/gpu/drm/panel/panel-visionox-vtdr6130.c>
12. Aaron Kling, "[PATCH v2 0/4] arm64: dts: qcom: Support Retroid Pocket QCS8550 Devices", 20 Aug 2026. <https://lists.openwall.net/linux-kernel/2026/08/21/208>
13. SoC devicetree pull for 7.4, listing the Pocket 6 commit, 22 Oct 2026. <https://lists.openwall.net/linux-kernel/2026/10/22/700>
14. Aaron Kling, "[PATCH v2 4/4] drm/panel: visionox-vtdr6130: Add Retroid Pocket 6 panel", 25 Sep 2026. <https://lists.openwall.net/linux-kernel/2026/09/25/334>
15. Mirror of the v7.4-rc3 Visionox VTDR6130 binding. <https://sbexr.rabexc.org/latest/sources/fa/0c179f7a2e2b40.html>
16. ROCKNIX wiki, Retroid Pocket 6. <https://rocknix.org/devices/retroid/retroid-pocket-6/>
17. ROCKNIX `next`, `qcs8550-retroidpocket-rp6.dts`. <https://github.com/ROCKNIX/distribution/blob/next/projects/ROCKNIX/devices/SM8550/linux/dts/qcom/qcs8550-retroidpocket-rp6.dts>
18. ROCKNIX `next`, SM8550 `options`. <https://github.com/ROCKNIX/distribution/blob/next/projects/ROCKNIX/devices/SM8550/options>
19. ROCKNIX, `qcs8550-retroidpocket-rp6-top-dpad.dts` at `7dfbc53d`. <https://github.com/ROCKNIX/distribution/blob/7dfbc53d186c62fa35abdf21543966f0419ebc6b/projects/ROCKNIX/devices/SM8550/linux/dts/qcom/qcs8550-retroidpocket-rp6-top-dpad.dts>
20. Armada, "Run from an SD Card". <https://armadaos.dev/getting-started/flashing-to-an-sd-card/>
21. Armada, supported devices. <https://armadaos.dev/devices/supported-devices/>
22. Armada repository README. <https://github.com/armada-os/armada>
23. Armada releases. <https://github.com/armada-os/armada/releases>
24. Armada `LICENSE.md`. <https://github.com/armada-os/armada/blob/main/LICENSE.md>
25. OpenABL README. <https://github.com/OpenHandheldCollective/OpenABL/blob/master/README.md>
26. Reddit, one-unit report of stock UEFI SD boot for Armada, Jul 2026. <https://www.reddit.com/r/retroid/comments/1v645v2/booting_armada_on_the_retroid_pocket_6_via_stock/>
27. Reddit, one-unit report of stock UEFI SD boot for Pocknix. <https://www.reddit.com/r/retroid/comments/1vdcc8z/booting_pocknix_on_the_retroid_pocket_6_with_zero/>
28. systemd, Automatic Boot Assessment. <https://systemd.io/AUTOMATIC_BOOT_ASSESSMENT/>
29. puzzled-pancake, RP6 CDSP/NPU unlock README. <https://github.com/puzzled-pancake/rp6-npu-unlock/blob/master/README.md>
30. Cart & Pixel, "Retroid Publishes a Linux 7.3 Kernel", 20 Oct 2026. <https://cartandpixel.com/news/retroid-linux-kernel-pocket-6-nova-duo/>
31. `RetroidPocket/linux` branch `retroidpocket/v7.3`. <https://github.com/RetroidPocket/linux/tree/retroidpocket/v7.3>
32. linux-firmware `WHENCE` (Adreno section and ath12k WCN7850 section). <https://gitlab.com/kernel-firmware/linux-firmware/-/blob/main/WHENCE>
33. Nova-Deck `qcom-firmwares` README. <https://github.com/Nova-Deck/qcom-firmwares>
34. LineageOS Gerrit, vendor QCS8550 devicetree adding the Pocket 6, including `pm8550b_haptics`. <https://review.lineageos.org/c/LineageOS/android_kernel_ayn_qcs8550-devicetrees/+/491805>
35. Gentoo wiki, crossdev. <https://wiki.gentoo.org/wiki/Crossdev>
36. Gentoo wiki, binary package guide. <https://wiki.gentoo.org/wiki/Binary_package_guide>
37. Gentoo wiki, Catalyst. <https://wiki.gentoo.org/wiki/Catalyst>
38. Gentoo wiki, systemd. <https://wiki.gentoo.org/wiki/Systemd>
39. Gentoo wiki, Steam. <https://wiki.gentoo.org/wiki/Steam>
40. Gentoo packages, `media-libs/mesa`. <https://packages.gentoo.org/packages/media-libs/mesa>
41. Gentoo packages, `gui-wm/gamescope`. <https://packages.gentoo.org/packages/gui-wm/gamescope>
42. Gentoo packages, `app-emulation/dxvk`. <https://packages.gentoo.org/packages/app-emulation/dxvk>
43. Gentoo packages, `app-emulation/vkd3d-proton`. <https://packages.gentoo.org/packages/app-emulation/vkd3d-proton>
44. Third-party overlay index, `app-emulation/FEX` in the asahi overlay. <https://gpo.zugaina.org/app-emulation/FEX>
45. FEX-Emu (MIT). <https://github.com/FEX-Emu/FEX>
46. FEX wiki, x86-64 rootfs requirement. <https://wiki.fex-emu.com/index.php/Development:Setting_up_RootFS>
47. Ars Technica, Valve's FEX and Proton layers on Steam Frame, 16 Sep 2026. <https://arstechnica.com/gaming/2026/09/not-just-proton-getting-to-know-valves-new-steamos-compatibility-layers/>
48. Example fetch script for Valve's `steam_client_linuxarm64` manifest. <https://github.com/Hi5808/steamos-mainline/blob/master/fetch-steam-arm64.sh>
49. Unofficial Steam-ARM installer README (LSE requirement and Proton/FEX split). <https://github.com/Scrumpper/Steam-ARM>
50. Holodor RP6 release notes. <https://github.com/transentient/holodor/releases>
51. vkd3d-proton issue 2647, DX12 shader compile failures on Turnip, including Adreno 740 reports. <https://github.com/HansKristian-Work/vkd3d-proton/issues/2647>
52. Turnip issue, Adreno 740 missing 16-bit shader ops, Final Fantasy VII Rebirth. <https://github.com/MrPurple666/purple-turnip/issues/39>
53. FauxVkDB, Turnip on Adreno 740 feature estimate. <https://fauxvkdb.canonspike.com/gpu/5143-43050a01/4fd2fd30311af301>
54. GCC, AArch64 options (`-mcpu`, `-march`, `-mtune`). <https://gcc.gnu.org/onlinedocs/gcc/AArch64-Options.html>
55. ROCKNIX `packages/linux/package.mk` SPDX header. <https://github.com/ROCKNIX/distribution/blob/next/packages/linux/package.mk>
56. ROCKNIX `LICENSE.md`. <https://github.com/ROCKNIX/distribution/blob/next/LICENSE.md>
57. Valve Gamescope. <https://github.com/ValveSoftware/gamescope>
58. pocknix-os. <https://github.com/shuuri-labs/pocknix-os>
59. pb-os. <https://github.com/project-barry/pb-os>
60. KettleLinux, Retroid Pocket Nova notes (U-Boot and ABL). <https://github.com/kettlelinux/kettlelinux/blob/main/docs/RPNOVA.md>
61. Liliputing, Pocket 6 announcement, storage line that conflicts with the store page. <https://liliputing.com/the-229-retroid-pocket-6-handheld-has-a-120-hz-amoled-display-snapdragon-8-gen-2/>
62. box64 (MIT). <https://github.com/ptitSeb/box64>
63. Armada issue 882, Pocket 6 bootloader upgrade to OpenABL. <https://github.com/armada-os/armada/issues/882>
64. Gentoo Handbook, choosing a stage file (OpenRC, and the desktop-stage recommendation). The arm64 handbook has no stage chapter; this is the AMD64 chapter, and the arm64 autobuild uses the same stage names [65]. <https://wiki.gentoo.org/wiki/Handbook:AMD64/Installation/Stage>
65. Gentoo arm64 autobuild `20261206T234605Z`, including `stage3-arm64-openrc` and `stage3-arm64-desktop-openrc`. <https://distfiles.gentoo.org/releases/arm64/autobuilds/20261206T234605Z/>
66. Gentoo wiki, OpenRC. <https://wiki.gentoo.org/wiki/OpenRC>
67. Gentoo wiki, elogind. <https://wiki.gentoo.org/wiki/Elogind>
68. Gentoo wiki, PipeWire. <https://wiki.gentoo.org/wiki/PipeWire>
69. Gentoo wiki, NetworkManager. <https://wiki.gentoo.org/wiki/NetworkManager>
70. Gentoo wiki, iwd. <https://wiki.gentoo.org/wiki/Iwd>
71. Gentoo wiki, Bluetooth. <https://wiki.gentoo.org/wiki/Bluetooth>
72. Gentoo wiki, greetd. <https://wiki.gentoo.org/wiki/Greetd>
73. Gentoo wiki, Sway. OpenRC seat notes (elogind or seatd, libseat). <https://wiki.gentoo.org/wiki/Sway>
74. Gentoo wiki, COSMIC. The greetd autologin example (`default_session` user and command). <https://wiki.gentoo.org/wiki/COSMIC>
75. Gentoo profile `profiles/targets/desktop/make.defaults`, read 2026-12-07. <https://gitweb.gentoo.org/repo/gentoo.git/tree/profiles/targets/desktop/make.defaults>
76. Gentoo `gui-wm/gamescope/gamescope-3.17.1.ebuild`, read 2026-12-07. IUSE includes `systemd`; the ebuild says detection is automagic. <https://gitweb.gentoo.org/repo/gentoo.git/plain/gui-wm/gamescope/gamescope-3.17.1.ebuild>
77. GNU GRUB manual, "The GRUB environment block" (preallocated 1024-byte file, `load_env` / `save_env`, plain disk and EFI). <https://www.gnu.org/software/grub/manual/grub/html_node/Environment-block.html>
78. `grub-editenv(1)`, the Linux tool that edits a GRUB environment block. <https://manpages.debian.org/unstable/grub-common/grub-editenv.1.en.html>
79. `agetty(8)`, `--autologin`. <https://man7.org/linux/man-pages/man8/agetty.8.html>
80. OpenRC agetty guide. The OpenRC service that spawns agetty when inittab does not. <https://github.com/OpenRC/openrc/blob/master/agetty-guide.md>
81. Linux tag `v7.4-rc6`, peeled commit `292ac9b693fa0ccb541abb54c60a8507507ce364`. <https://github.com/torvalds/linux/commit/292ac9b693fa0ccb541abb54c60a8507507ce364>
82. kernel.org v7.x tarball listing. The newest stable file on 2026-12-07 is `linux-7.3.8`. The `v7.3.8` tag has no `qcs8550-retroidpocket-rp6.dts`. <https://cdn.kernel.org/pub/linux/kernel/v7.x/>
83. RetroidPocket/linux `retroidpocket/v7.3` at `2209a42da1a891d0d140293f5831c50e4aa9cc61`, `qcs8550-retroidpocket-rp6.dts`. Panel on DSI0, `retroidpocket,rp6-panel`, and the supply phandles. SPDX BSD-3-Clause, copyright Teguh Sobirin. <https://github.com/RetroidPocket/linux/blob/2209a42da1a891d0d140293f5831c50e4aa9cc61/arch/arm64/boot/dts/qcom/qcs8550-retroidpocket-rp6.dts>
84. ROCKNIX `qcs8550-ayn-common.dtsi` at `caef20a647a3d0d8d3b4fc5b6507a0fa9820858a`. The `&uart15` gamepad node, `compatible = "gamepad,rsinput"`. Included by the Pocket 6 board file. SPDX BSD-3-Clause. <https://github.com/ROCKNIX/distribution/blob/caef20a647a3d0d8d3b4fc5b6507a0fa9820858a/projects/ROCKNIX/devices/SM8550/linux/dts/qcom/qcs8550-ayn-common.dtsi>
85. Linux v7.4-rc6, Visionox VTDR6130 binding. `retroidpocket,rp6-panel` falls back to `visionox,vtdr6130`. <https://github.com/torvalds/linux/blob/v7.4-rc6/Documentation/devicetree/bindings/display/panel/visionox,vtdr6130.yaml>
86. OpenABL tag `v1.2`, commit `ae7dad0eec1cbd568f270e95b6ce401527e868c9`. `VERSION` is `1.2`. File and line citations in [Boot chain](#boot-chain) are this tree. GPL-3.0-or-later. <https://github.com/OpenHandheldCollective/OpenABL/tree/v1.2>
87. Armada commit `52fb0c37360855964f985f69d0442349175c6881`. `post_process/finalize-armada-image.sh` (MBR types `c,*` and `da`, FAT label `ARMADA`), `disk_config/disk.toml` (root minimum 10 GiB), `system_files/usr/libexec/armada/armada-efi-update`, `system_files/usr/lib/armada/devices/retroid-pocket-6.conf`, and `system_files/usr/lib/armada/supported-dtbs`. Original software GPL-2.0-or-later [24]. <https://github.com/armada-os/armada/tree/52fb0c37360855964f985f69d0442349175c6881>
88. Owner's OpenABL 1.2 info screen, read on his Retroid Pocket 6, 2026-12-08. No public URL. SoC, chip, platform, PMICs, Android build, UEFI firmware, panel token, UFS/YMTC, and 12 GB RAM (11 GB usable).
89. Zaviya, "Flash OpenABL". Says to leave OpenABL 1.2 or older installed, because a newer version does not start Zaviya's boot images. This project does not follow that page's flash steps. <https://zaviyaos.github.io/getting-started/abl/>
90. Armada downloads, release 20261109. "Replaced ROCKNIX ABL with OpenABL, which boots Armada from standard BLS boot entries", and the same notes list OpenABL 1.2. <https://armadaos.dev/downloads/>
91. Linux v7.4-rc6, `include/drm/drm_mipi_dsi.h` (`MIPI_DSI_MODE_VIDEO` is "video mode", line 118) and `drivers/gpu/drm/msm/dsi/dsi_host.c` (command-mode test pattern when the flag is clear, lines 2690–2694). <https://github.com/torvalds/linux/blob/v7.4-rc6/include/drm/drm_mipi_dsi.h>
92. RetroidPocket/linux `retroidpocket/v7.3` at `2209a42da1a891d0d140293f5831c50e4aa9cc61`, `drivers/input/joystick/rsinput.c`. SPDX GPL-2.0-only. Copyright (C) 2024 Teguh Sobirin. Matches `ayntec,rsinput`, `retroidpocket,rsinput`, and `gamepad,rsinput`. Baud 115200 is set in the driver. The same commit's `arch/arm64/boot/dts/qcom/sm8550.dtsi` gives `uart15` `qup_uart15_default` on gpio 74 and gpio 75. <https://github.com/RetroidPocket/linux/blob/2209a42da1a891d0d140293f5831c50e4aa9cc61/drivers/input/joystick/rsinput.c>
93. Same commit, `Documentation/devicetree/bindings/input/ayntec,rsinput.yaml`. SPDX GPL-2.0-only OR BSD-2-Clause. The description says the UART runs at 115200 baud. <https://github.com/RetroidPocket/linux/blob/2209a42da1a891d0d140293f5831c50e4aa9cc61/Documentation/devicetree/bindings/input/ayntec,rsinput.yaml>
94. Same commit, `qcs8550-retroidpocket-common.dtsi`. SPDX BSD-3-Clause. Copyright (c) 2026, Teguh Sobirin. The `&uart15` gamepad node and `vreg_bob2`. <https://github.com/RetroidPocket/linux/blob/2209a42da1a891d0d140293f5831c50e4aa9cc61/arch/arm64/boot/dts/qcom/qcs8550-retroidpocket-common.dtsi>
95. ROCKNIX `next` at `aa954c189690584732aa16cc0bfd5ee2b07d6935`, `0031_input--Add-driver-for-RSInput-Gamepad.patch`. A later fork of the same driver. The force-feedback follow-up in that directory calls `qcom_spmi_haptics` and is not applied. <https://github.com/ROCKNIX/distribution/blob/aa954c189690584732aa16cc0bfd5ee2b07d6935/projects/ROCKNIX/devices/SM8550/patches/linux/0031_input--Add-driver-for-RSInput-Gamepad.patch>
96. SDL 3.2.28, `src/joystick/linux/SDL_sysjoystick.c`, `LINUX_JoystickGetGamepadMapping`. Maps `BTN_GAMEPAD` devices, and uses `ABS_Z` / `ABS_RZ` as triggers when the Linux hat-trigger axes are absent. <https://github.com/libsdl-org/SDL/blob/release-3.2.28/src/joystick/linux/SDL_sysjoystick.c>
97. SDL GameControllerDB, `gamecontrollerdb.txt` on `master`, read 2026-12-08. No Linux line for vendor `0x2020` product `0x3001`. <https://github.com/mdqinc/SDL_GameControllerDB/blob/master/gamecontrollerdb.txt>
98. Linux v7.4-rc6, `Documentation/admin-guide/serial-console.rst`. Multiple `console=` options all receive kernel messages. The last one is `/dev/console`. <https://github.com/torvalds/linux/blob/v7.4-rc6/Documentation/admin-guide/serial-console.rst>
99. Linux v7.4-rc6, `Documentation/fb/fbcon.rst` and `drivers/video/fbdev/core/fbcon.c`. `fbcon=rotate:1` is 90 degrees clockwise. `fbcon=rotate:3` is 90 degrees counter-clockwise. Without `CONFIG_FRAMEBUFFER_CONSOLE_ROTATION`, `fbcon_set_rotation` forces unrotated output. <https://github.com/torvalds/linux/blob/v7.4-rc6/Documentation/fb/fbcon.rst>
100. Linux v7.4-rc6, `panel-common.yaml`, `drivers/gpu/drm/drm_of.c`, and `drivers/gpu/drm/clients/drm_fbdev_helper.c`. The `rotation` property is degrees counter-clockwise (0, 90, 180, 270). 270 becomes `DRM_MODE_PANEL_ORIENTATION_LEFT_UP`, then `DRM_MODE_ROTATE_90`, then `fbcon_rotate_hint = FB_ROTATE_CCW` (`fbcon=rotate:3`). <https://github.com/torvalds/linux/blob/v7.4-rc6/Documentation/devicetree/bindings/display/panel/panel-common.yaml>
101. Gentoo snapshot `portage-20261206` (the pin in `build/pins.env`). Inside it, `sys-kernel/linux-firmware/linux-firmware-20261124.ebuild`. USE=savedconfig restores `/etc/portage/savedconfig/sys-kernel/linux-firmware` and passes it to `copy-firmware.sh --firmware-list`. The ebuild is GPL-2. The firmware tarball that ebuild names is `linux-firmware-20261124.tar.xz` on kernel.org. <https://distfiles.gentoo.org/snapshots/portage-20261206.tar.xz>
102. Same snapshot, `net-wireless/wireless-regdb/wireless-regdb-20260530.ebuild`. Installs `/lib/firmware/regulatory.db` and `regulatory.db.p7s` unchanged. License ISC. The ebuild says recompiling `db.txt` would break the signature. Upstream tarball `wireless-regdb-2026.05.30.tar.xz`. <https://distfiles.gentoo.org/snapshots/portage-20261206.tar.xz>
103. Linux v7.4-rc6, `drivers/gpu/drm/msm/adreno/a7xx_catalog.c` (chip `0x43050a01`, SQE `a740_sqe.fw`, GMU `gmu_gen70200.bin`, zap fallback `a740_zap.mdt`) and `adreno_gpu.c` (`adreno_request_fw` uses `request_firmware_direct` and "will try again later"; the zap loader prefers the DT `firmware-name`). <https://github.com/torvalds/linux/blob/v7.4-rc6/drivers/gpu/drm/msm/adreno/a7xx_catalog.c>
104. Linux v7.4-rc6, `drivers/bluetooth/btqca.c`. `QCA_WCN7850` requests `qca/hmtbtfw%02x.tlv` and an `hmtnv` board file. <https://github.com/torvalds/linux/blob/v7.4-rc6/drivers/bluetooth/btqca.c>
105. LineageOS Gerrit 489754, `proprietary-files.txt` for RP6. Lists `vendor/firmware/adsp.mdt` and `adsp.bNN` as extract-only from a device build dated 20260615. Not a redistributable firmware archive. <https://review.lineageos.org/c/LineageOS/android_device_retroidpocket_RP6/+/489754>
106. Linux v7.4-rc6, `drivers/gpu/drm/display/drm_bridge_connector.c`. `drm_panel_bridge_set_orientation` copies the panel's `get_orientation` onto the connector. <https://github.com/torvalds/linux/blob/v7.4-rc6/drivers/gpu/drm/display/drm_bridge_connector.c>
107. Linux v7.4-rc6, `sound/soc/qcom/qdsp6/topology.c` (`audioreach_tplg_init` requests `qcom/<driver>/<card>-tplg.bin`) and `sound/soc/qcom/qdsp6/audioreach.h` (`APM_CMD_GET_SPF_STATE` is `0x01001021`). <https://github.com/torvalds/linux/blob/v7.4-rc6/sound/soc/qcom/qdsp6/topology.c>
108. `RetroidPocket/audioreach-topology` commit `2c2f735ae853e450ea50142435a6585c32711509`. `SM8550-RetroidPocket-I2S.m4`. `LICENSE.BSD-3-Clause` is BSD-3-Clause. <https://github.com/RetroidPocket/audioreach-topology/tree/2c2f735ae853e450ea50142435a6585c32711509>
109. `RetroidPocket/alsa-ucm-conf` commit `81c23071ff104ce3477e7ad1155be840d101d1b5`. `ucm2/RetroidPocket/SM8550/`. `LICENSE` is BSD-3-Clause. <https://github.com/RetroidPocket/alsa-ucm-conf/tree/81c23071ff104ce3477e7ad1155be840d101d1b5>
110. Linux v7.4-rc6, `drivers/soundwire/qcom.c` `qcom_swrm_get_port_config`, and `sm8550.dtsi` `soundwire@6d30000` (`qcom,dout-ports = <0>`). The driver logs a mismatch and then uses the DT count. <https://github.com/torvalds/linux/blob/v7.4-rc6/drivers/soundwire/qcom.c>
