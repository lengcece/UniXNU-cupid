> [!IMPORTANT]
> **Work in progress — the kernel mounts the iOS 27 root and execs `/sbin/launchd`; `launchd` dies on an EL0 pointer-authentication failure, which is the current blocker.**
>
> iOS 27.0.1 (24A446) on the Xiaomi 12 (`cupid`, SM8450) is under active
> development by a very small team. **No cupid port has reached SpringBoard on
> any iOS version yet**, so there is no finished build to copy from.
>
> Current state (2026-12-16): CI produces a real `boot.img`; it flashes to
> `boot_b`; the kernel mounts the iOS 27 root from the userdata `SHNGROOT`
> windows with its own SM8450 UFS driver and APFS, then execs `/sbin/launchd`,
> which dies on an EL0 pointer-auth failure (`ESR_EC_PAC_FAIL`, an `autda` in
> launchd) and takes the kernel down with `initproc failed to start`.
>
> The arm64e pointer-auth changes that answer the 2026-12-13 panic are in the
> device patch series and were built by CI (run `49119054713`, 2026-12-13):
> native per-boot PAC keys, the arm64e subtype classification, key-off handling
> for plain arm64 threads, the forced SCTLR_EL1 PAC enable bits, and a new PAC
> probe (`pac-probe.patch`, added to the series on 2026-12-16). **That image has
> not been flashed yet** — the test phone's volume keys are broken and the
> replacement parts are on order. `notes/PAC-BRK-2026-12-12.md` records the
> evidence trail; the earlier 2-second lockup (`notes/EARLY-BOOT-LOCKUP.md`) is
> resolved by `sheng-smp=0`.
>
> **Contributions welcome** — see [How to help](#how-to-help). Build failures
> and panics are expected; please attach the boot-progress reading instead of a
> bare "it does not boot".

# UniXNU cupid — iOS 27 on the Xiaomi 12

## 中文导读

**目标**：在小米 12（`cupid`，高通 SM8450）上跑 **iOS 27.0.1（24A446）**，对 iOS 呈现为 **iPhone 16 Pro Max（iPhone17,2 / D94AP）**。

**现在到哪一步**：CI 能产出真正的 `boot.img`，能刷进 `boot_b`；内核用自己写的 SM8450 UFS 驱动读 userdata 的 `SHNGROOT` 窗口、挂上 APFS 根卷，随后 exec `/sbin/launchd`——launchd 死于 EL0 指针认证失败（`ESR_EC_PAC_FAIL`，现场是 launchd 里一条 `autda`，2026-12-13 的 panic 行：`cupid pacfail key=2 esr=72000002 pc=1004ddb74 ins=dac11a30 … sctlr=fc54799d en=c8002000`），内核随之 `initproc failed to start` panic。

针对这次 panic 的改动已进设备补丁系列，并由 CI 构建（run `49119054713`，2026-12-13）：arch 系列的 `native-pac-keys` 每开机从 `CNTPCT_EL0` 派生一组 key 写进 APIA/APIB/APDA/APDB/APGA、`pac-subtype` 把所有 ARM64E slice 都按使用 ptrauth 处理（24A446 的 ptrauth ABI 版本比 xnu-12377 认识的新）、`native-pac-arm64-user-jop` 让普通 arm64 线程回 EL0 时关 key、`pac-sctlr` 强制 SCTLR_EL1 的 EnIA/EnIB/EnDA/EnDB，外加新的诊断探针 `pac-probe.patch`（2026-12-16 加入系列）。**这版镜像还没刷过**：测试机音量键损坏、配件在途。证据见 [`notes/PAC-BRK-2026-12-12.md`](notes/PAC-BRK-2026-12-12.md)；此前的“2 秒硬死”已由 `sheng-smp=0` 解决。

**重要背景**：到目前为止**没有任何小米 12 的 iOS 移植进过桌面**（iOS 16、17 也没有），
没有成品可以照抄；同 SoC 唯一跑进 SpringBoard 的参考是一加 10 Pro（negroni，iOS 16 用户层）。

**最需要的帮助**：arm64e 用户态在**非 Apple 核**上的 PAC 语义——EL0/EL1 共享的 PAC key
在 iOS 27 用户态（dyld 共享缓存的签名指针、launchd 的 `autda`）里按什么规则使用，
`TFRO_PAC_ENFORCE_USER_STATE` 和 ptrauth ABI 版本对内核提了什么要求。证据见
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
shims, the fixture leaves **36 stubbed targets / 17 missing** in CI; the kernel
passes every remaining import stub and reaches BSD init. Storage is no longer
the blocker: the SM8450 UFS driver reads the iOS 27 userdata windows and the
APFS root is mounted (`notes/ROOT-UFS.md`). The blocker now is pointer
authentication in arm64e userland.

## Pointer authentication

The iOS 27 kernel and userland are arm64e. This kernel is built with the
`arm64e` arch profile from the public xnu-12377.121.6 source on a non-Apple
ARMv8.3 core (`HAS_APPLE_PAC` and `HAS_NATIVE_PAC` on): the arch series'
`native-pac-keys.patch` derives one key set per boot from `CNTPCT_EL0`
(splitmix64) and loads APIA/APIB/APDA/APDB/APGA when a CPU first enters the
kernel (`osfmk/arm64/start.s`); every later entry, including warm resets, loads
the stored set.

Device series patches on top of that:

| Patch | What it does |
| --- | --- |
| `pac-sctlr.patch` | Forces SCTLR_EL1 `EnIA/EnIB/EnDA/EnDB` (bits 31, 30, 27, 13) on at `arm_init` |
| `pac-subtype.patch` | Treats every ARM64E slice as using pointer authentication: the 24A446 ptrauth ABI version is newer than xnu-12377 knows, which marked every arm64e image `IMGPF_NOJOP` |
| `native-pac-arm64-user-jop.patch` | Clears the key enable bits when a plain arm64 thread returns to EL0 and puts them back on entry |
| `pac-probe.patch` | Diagnostic: on an EL0 PAC failure it panics with `cupid pacfail …` — esr, key, instruction kind, pc, ins, registers, SCTLR enable bits, slide, feature bits, task/thread/CPU JOP state and the stored key set |

The full context dump of the 2026-12-13 failure, and what the probe was built
to answer, is in [`notes/PAC-BRK-2026-12-12.md`](notes/PAC-BRK-2026-12-12.md).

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
| `patches/xnu/series` | Device XNU patch series (16 patches, see table above) |
| `scripts/display/` | Display ABI fixture, binding derivation, driver skeleton generator ([README](scripts/display/README.md)) |
| `drivers/NativeLegacyDisplay/` | Display component contract and generated skeleton — **not** in `board.toml` yet ([README](drivers/NativeLegacyDisplay/README.md)) |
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
`macos-26` runner and uploads the boot image artifact (`cupid-bootimg-*`) and
text logs. It needs no firmware and no secrets. `.github/workflows/ci-status.yml`
writes the last run's id, conclusion and artifact list to `ci-status.json`.
`.github/workflows/display-bindings.yml` re-derives the cupid display bindings
from the pinned fixture on every `scripts/display/**` change and asserts the
211-slot / 198-opaque / 192-stub contract. `.github/workflows/package.yml` is
the full image build and still needs the platform seed and Data seed.

## Status

| Area | State |
| --- | --- |
| Configuration, CPU/interrupts | `implemented` (host) |
| Boot image + flashing | `hardware-verified`: CI `boot.img` padded to 201326592 B with the stock AVB footer, flashed to `boot_b` with `--set-active=b`; ABL rolls back to `boot_a` when the boot fails |
| Progress page + watchdog | `hardware-verified`: on-screen stage history, console mirror and UFS counters. Setting `boot-progress=2` proved the "reboot loop" was this page's own 120 s watchdog, not a kernel panic |
| Early kernel (before IOKit) | Resolved: the "hard lockup at t≈2 s" was the SMP start-up path; `sheng-smp=0` boots to BSD init (`notes/EARLY-BOOT-LOCKUP.md`) |
| Kernel build + prelink | CI job; arm64e kernel from xnu-12377.121.6 with the 24A446 prelink fixture |
| Storage / root | `device-verified` to the `launchd` exec: SM8450 UFS driver reads the userdata `SHNGROOT` windows, APFS root mounts (`notes/ROOT-UFS.md`) |
| Pointer authentication | Fix built (run `49119054713`) but **not yet flashed** — volume keys broken, parts on order; probe reports the full EL0 PAC context on the next failure |
| Display | In progress (offline): 24A446 ABI fixture (211 slots), derived bindings, driver skeleton and CI gate in tree; not yet in `board.toml` |
| Input, GPU, network, audio, power | `planned` |

Device-side work now runs on real hardware: a Xiaomi 12 test unit (broken volume rocker, so fastboot is entered from `adb reboot bootloader`), real `boot.img` builds flashed to `boot_b`, and a boot-progress page that survives the lockup. The arm64e PAC gates from <https://unixnu.com/porting/arm64e> (PAuth keys writable at EL1, PAC instructions not trapped, native 4 KiB stage 1) pass.

## How to help

The blocker is narrow and instrumented. A few hours from the right person can
save weeks:

1. **EL0 pointer authentication on a non-Apple arm64e kernel.** How iOS arm64e
   userland expects the shared EL0/EL1 PAC keys to behave: what the dyld shared
   cache's signed pointers and the first `autda` in launchd assume, whether
   `TFRO_PAC_ENFORCE_USER_STATE` or the ptrauth ABI version requires anything an
   arm64e kernel built from xnu-12377 lacks.
2. **A working SM8450 reference.** [pawlickerr/UniXNU-negroni](https://github.com/pawlickerr/UniXNU-negroni)
   (OnePlus 10 Pro, same SM8450) reaches SpringBoard with the iOS 16 userland on
   `xnu-8796`. Comparing its early-boot and pointer-auth paths with this
   repository's 12377-source + 24A446-prelink hybrid would be valuable.
3. **24A446 prelink.** The retargeted fixture still carries 36 stubs / 17
   missing; help from anyone who has retargeted a fileset fixture before.
4. **Display and touch.** `NativeLegacyDisplay` for `l3_42_02_0a` (DSC command
   mode) and the FTS SPI panel are unported. A working SM8450 panel driver would
   be directly reusable.

Not useful: build-error reports (the CI logs are public), or "does it boot yet".
Useful: source-level reasoning about pointer authentication above, or a second
device to test on.

中文交流可以直接开 Discussion，或者在 issue 里用中文写；项目进度会持续更新到
`notes/` 和 `porting.toml`。

## Documentation

- [Porting](https://unixnu.com/porting/) · [arm64e profiles](https://unixnu.com/porting/arm64e)
- [Device repository](https://unixnu.com/porting/device-repository) · [Records](https://unixnu.com/porting/records)
- [Building](https://unixnu.com/building) · [Bring-up](https://unixnu.com/porting/bring-up)
- [UFS](https://unixnu.com/porting/ufs) · [Display](https://unixnu.com/porting/display) · [Input](https://unixnu.com/porting/input)

Released under the BSD-2-Clause-Patent License.
