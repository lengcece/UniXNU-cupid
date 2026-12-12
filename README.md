> [!IMPORTANT]
> **Work in progress — the kernel reaches iOS userland; `launchd` dies on a pointer-authentication trap.**
>
> iOS 27.0.1 (24A446) on the Xiaomi 12 (`cupid`, SM8450) is under active
> development by a very small team. **No cupid port has reached SpringBoard on
> any iOS version yet**, so there is no finished build to copy from.
>
> Current state (2026-12-12): CI produces a real `boot.img`; it flashes to
> `boot_b`; the kernel mounts the iOS 27 root from the userdata `SHNGROOT`
> windows with its own SM8450 UFS driver and APFS, then execs `/sbin/launchd`,
> which dies immediately on an EL0 pointer-auth failure
> (`OS_REASON_PAC_EXCEPTION` / `EXC_ARM_PAC_FAIL`, from an `autda` that faults as an undefined instruction in EL0: this SM8450 has no FEAT_FPAC, and the arm64-built kernel clears the SCTLR_EL1 PAC-enable bits)
> and takes the kernel down with `initproc failed to start`.
> `notes/PAC-BRK-2026-12-12.md` records the evidence trail; the earlier 2-second
> lockup (`notes/EARLY-BOOT-LOCKUP.md`) is resolved by `sheng-smp=0`.
>
> **Contributions welcome** — see [How to help](#how-to-help). Build failures
> and panics are expected; please attach the boot-progress reading instead of a
> bare "it does not boot".

# UniXNU cupid — iOS 27 on the Xiaomi 12

## 中文导读

**目标**：在小米 12（`cupid`，高通 SM8450）上跑 **iOS 27.0.1（24A446）**，对 iOS 呈现为 **iPhone 16 Pro Max（iPhone17,2 / D94AP）**。

**现在到哪一步**：CI 能产出真正的 `boot.img`，能刷进 `boot_b`；内核用自己的 SM8450 UFS 驱动读 userdata 的 `SHNGROOT` 窗口、挂上 APFS 根卷，随后 exec `/sbin/launchd`——launchd 立刻死于 EL0 指针认证失败
（`OS_REASON_PAC_EXCEPTION` / `EXC_ARM_PAC_FAIL`；v4 探针抓到的是 launchd 里一条 `autda` 被判成非法指令——这颗 SM8450 没有 FEAT_FPAC，而 arm64 构建的内核把 SCTLR_EL1 的 PAC 使能位清掉了），
内核随之 `initproc failed to start` panic。证据见 [`notes/PAC-BRK-2026-12-12.md`](notes/PAC-BRK-2026-12-12.md)；此前的“2 秒硬死”已由 `sheng-smp=0` 解决。

**重要背景**：到目前为止**没有任何小米 12 的 iOS 移植进过桌面**（iOS 16、17 也没有），
没有成品可以照抄；同 SoC 唯一跑进 SpringBoard 的参考是一加 10 Pro（negroni，iOS 16 用户层）。

**最需要的帮助**：arm64e 用户态在**非 Apple 核**上的 PAC 语义——内核是否必须自己写入 EL0 的
PAC key（`APIA/APIB/APDA/APDB/APGA`）、`TFRO_PAC_ENFORCE_USER_STATE` 的签名与用户态验证是否
必须用同一套 key，以及 `BRK #0xC47x` 这只 trap 究竟由谁发出。证据见
[`notes/PAC-BRK-2026-12-12.md`](notes/PAC-BRK-2026-12-12.md)。

**怎么参与**：开 Discussion 或 issue，中英文都行；只想复现构建的话不需要手机，CI 日志全公开。

Bring-up of **iOS 27.0.1 (24A446, arm64e)** on the **Xiaomi 12** (`cupid`,
Qualcomm **SM8450**), presented to iOS as an **iPhone 16 Pro Max**
(`iPhone17,2`, `D94AP`).

This is a phone port, so it uses an **iPhone-flavoured** OS profile. It does
**not** boot the iPadOS 27 profile that ships in UniXNU main: different IPSW,
original kexts and product identity.

## Why iOS 27

iOS 27 is the current target. The sheng port boots 24A446 with XnuPrelink's
upstream 156-binding `fileset-24A446-symbols.json`, not the earlier shim list.
Retargeted to the iPhone17,2 24A446 kernelcache and merged with the surviving
shims, the fixture leaves **36 stubbed targets / 17 missing** in CI. The
kernel passes every remaining import stub and reaches BSD init. The next
blocker is storage: no SM8450 UFS block driver is selected, so no root
`IOMedia` appears. `notes/ROOT-UFS.md` records this milestone.

## Hardware

| Block | cupid |
| --- | --- |
| SoC | SM8450 (Snapdragon 8 Gen 1), 8 cores: 4x A510, 3x A710, 1x X2 |
| RAM | 8 / 12 GiB LPDDR5 |
| Storage | UFS 3.1; UFS HC `0x1d84000`, QMP PHY `0x1d87000` |
| Display | 1080x2400, DSI command mode + DSC, 60/90/120 Hz, cont-splash `0xb8000000` |
| Touch | STMicroelectronics FTS over QUPv3 SE4 SPI, IRQ GPIO 21, reset GPIO 20 |
| GPU | Adreno 730 `0x3d00000`, GMU 730.1 `0x3d6a000`, SMMU `0x3da0000` |
| PMIC | PM8550 / PMK8550 |
| Identity | iPhone17,2 / D94AP, `qcom,msm-id = <457>` |

Sources: mainline Linux `sm8450.dtsi` at
`f1586048fb1dabb91c82fbe11557e505587973d3`; LineageOS
`android_kernel_xiaomi_sm8450-devicetrees` (`cupid-sm8450.dtsi`,
`waipio-sde-display.dtsi`, `dsi-panel-l3-42-02-0a-dsc-cmd.dtsi`).

## Structure

| Path | Contents |
| --- | --- |
| `board.toml` | Format 2 board: SM8450 source, iOS 27 profile, stage-0 components |
| `profiles/os/ios-27.0.1-24A446/` | The iPhone17,2 iOS 27 profile |
| `configs/cupid_ios27_defconfig` | Stage-0 iOS 27 kernel configuration |
| `dts/cupid.dts` | Memory, splash, CPU clusters; peripherals as they are enabled |
| `feeds.toml` | Pinned [`UniXNU-sm8450-common`](https://github.com/obaosp/UniXNU-sm8450-common) source |
| `porting.toml` | Per-area inputs, findings, limits and next action |
| `scripts/install-os-profile.sh` | Copies the iOS 27 profile into a UniXNU checkout |
| `scripts/package.sh` | Standard UniXNU packaging script (do not edit) |

## Why a shipped profile

UniXNU resolves `profiles/os/<name>` from its own checkout and main has only
`ipados-17.7.11`, `ipados-26.5.2` and `ipados-27.0.1`. The iPhone 27 profile
here is built from the iPhone17,2 27.0.1 kernelcache (`xnu-13432.2.10~2`) and
XnuPrelink's retargeted 24A446 fixture: iPhone17,2 IPSW pins, the AMFI
early-init wrapper `0xfffffff00921000c`, the iPhone prelink roots (no
`IOHIDEventDriver` bundle), and the OS/SystemOS volume UUIDs and image digests
from the macOS AEA pass. `patches/xnuprelink/fileset-cupid-24A446-symbols.json`
binds the reviewed functions and the 13 vnode descriptors.
`scripts/install-os-profile.sh` installs the profile before `defconfig`.

## Build (host)

```sh
git clone https://github.com/UniXNU/UniXNU ../UniXNU
scripts/install-os-profile.sh ../UniXNU
cd ../UniXNU
./unixnu defconfig cupid_ios27_defconfig -D ../UniXNU-cupid
./unixnu fetch -D ../UniXNU-cupid
./unixnu status --json -D ../UniXNU-cupid
./unixnu build kernel -D ../UniXNU-cupid      # Xcode + iphoneos SDK
```

Full images need the current `uefi-sheng` firmware checkout with this
repository's cupid overlay copied in (see `.github/workflows/macos.yml`), the
platform seed `UNIXNU_UNIQUE_CHIP_ID` and a Data seed:

```sh
scripts/package.sh --os ios-27.0.1-24A446 --uefi ../uefi-sheng
```

## CI

`.github/workflows/macos.yml` runs resolve + `build kernel` + prelink on a
`macos-26` runner and uploads text logs. It needs no firmware and no secrets.
The prelink builds the fileset reference, applies the reviewed fixture and
publishes the stub/missing counts; `logs/*.log` and `kernel/*.json` are uploaded
even when the kernel step fails. `.github/workflows/package.yml` is the full
image build and still needs the platform seed and Data seed.

## Status

| Area | State |
| --- | --- |
| Configuration, CPU/interrupts | `implemented` (host) |
| Boot image + flashing | `hardware-verified`: CI `boot.img` padded to 201326592 B with the stock AVB footer, flashed to `boot_b` with `--set-active=b`; ABL rolls back to `boot_a` when the boot fails |
| Progress page + watchdog | `hardware-verified`: on-screen stage history, console mirror and UFS counters. Setting `boot-progress=2` proved the "reboot loop" was this page's own 120 s watchdog, not a kernel panic |
| Early kernel (before IOKit) | **hard lockup at t≈2 s** inside `vm_swapout_create_threads()`; see `notes/EARLY-BOOT-LOCKUP.md` |
| Kernel build + prelink | CI job; iOS 27 prelink with the retargeted fixture (**36 stubs / 17 missing**) |
| Storage / root | `planned`: SM8450 UFS block driver + iOS 27 userdata image (`notes/ROOT-UFS.md`, `.github/workflows/userdata.yml`) |
| Firmware, storage, display, input, GPU, network, audio, power | `planned` |

Device-side work now runs on real hardware: a Xiaomi 12 test unit (broken volume rocker, so fastboot is entered from `adb reboot bootloader`), real `boot.img` builds flashed to `boot_b`, and a boot-progress page that survives the lockup. The arm64e PAC gates from <https://unixnu.com/porting/arm64e> (PAuth keys writable at EL1, PAC instructions not trapped, native 4 KiB stage 1) pass.

## How to help

The blocker is narrow and instrumented. A few hours from the right person can
save weeks:

1. **Early-boot deadlock.** `vm_swapout_create_threads()`
   (`osfmk/vm/vm_compressor_backing_store.c`) prints
   `vm: creating swapfile creation thread` and never reaches the next line, on a
   single CPU with interrupts off, in `kernel_thread_create()` →
   `stack_alloc()` → `kernel_memory_allocate()`. If you have debugged that path
   on a non-Apple arm64 platform (Gunyah hypervisor, 4 KiB pages, third thread
   of the boot), open a discussion.
2. **A working SM8450 reference.** [pawlickerr/UniXNU-negroni](https://github.com/pawlickerr/UniXNU-negroni)
   (OnePlus 10 Pro, same SM8450) reaches SpringBoard with the iOS 16 userland on
   `xnu-8796`. Its early boot clears the same startup entry, which means the
   difference is in this repository's 12377-source + 24A446-prelink hybrid.
   Diffing the two early-boot paths is the fastest route we know of.
3. **24A446 prelink.** The retargeted fixture still carries 36 stubs / 17
   missing; help from anyone who has retargeted a fileset fixture before.
4. **Display and touch.** `NativeDisplay` for `l3_42_02_0a` (DSC command mode)
   and the FTS SPI panel are unported. A working SM8450 panel driver would be
   directly reusable.

Not useful: build-error reports (the CI logs are public), or "does it boot yet".
Useful: source-level reasoning about the early-boot lockup, or a second device
to test on.

中文交流可以直接开 Discussion，或者在 issue 里用中文写；项目进度会持续更新到
`notes/EARLY-BOOT-LOCKUP.md` 和 `porting.toml`。
## Documentation

- [Porting](https://unixnu.com/porting/) · [arm64e profiles](https://unixnu.com/porting/arm64e)
- [Device repository](https://unixnu.com/porting/device-repository) · [Records](https://unixnu.com/porting/records)
- [Building](https://unixnu.com/building) · [Bring-up](https://unixnu.com/porting/bring-up)
- [UFS](https://unixnu.com/porting/ufs) · [Display](https://unixnu.com/porting/display) · [Input](https://unixnu.com/porting/input)

Released under the BSD-2-Clause-Patent License.
