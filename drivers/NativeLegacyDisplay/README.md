# NativeLegacyDisplay

Owned subclass of the original `IOMobileFramebufferLegacy` for cupid, built against the reviewed
24A446 ABI record instead of reimplementing the framebuffer family.

**Status: sources generated, not compiled, and deliberately absent from `[components]` in
`board.toml`.** Adding it there before it builds would red the kernel job for no information.

## The contract

- ABI record: `scripts/display/legacy-display-cupid-24A446.json` -- 379 slots with the ptrauth
diversity each original caller authenticates with, vtable `0xfffffff0082d1ff0`, instance `0x1dd8`.
- Generated: `OriginalLegacyFramebufferABI.h/.cpp` (211 declared slots, 198 renames, 192 opaque
definitions) and `NativeLegacyDisplay.h/.cpp` (13 behaviour slots plus lifecycle). Nothing in that
directory is hand-edited; `scripts/display/*.py` owns it and `display-bindings.yml` checks it.
- Split: **215 slots target this class's own code** (`0xfffffff00a1778f0..0xfffffff00a19ab20`) and
**164 target other kexts** at `0xb2/0xb3/0xb4`. Only the 215 are ours to displace. See
`scripts/display/abi-ranges.md`.

## Build

The arm64e `build-arm-driver.py NativeLegacyDisplay` entry in the UniXNU tree selects the driver
compiler; that script and the sibling display driver are not public (the sheng repo publishes only
`scripts/`, `package/` and `assets/`, and `kits/` is an empty placeholder), so the compile step here
is ours to write.

After linking, the object must be parsed the way the reference builder does: every one of the 211
entries carries `ARM64_RELOC_AUTHENTICATED_POINTER`, is signed with **IA**, address diversity, and
the original slot's own discriminator. A mis-numbered slot must fail there, not as a black panel.

## Panel

Xiaomi L3 `42 02 0a`, 1080x2400, DSI command mode with DSC, 60/90/120 Hz. Backlight and panel
supplies L7C (AVDD) and L2C (VDD). Cont splash framebuffer at `0xb8000000` + `0x2b00000`. The
iPhone17,2 profile advertises 1320x2868 and must be corrected when the panel binds.

## Configuration

`CONFIG_XNU_NATIVE_LEGACY_DISPLAY` stays unset until the component links; `[payload]` binds no
display component yet. The `offline-legacy-*` knobs belong to the same switch.

## Order

1. Compile the skeleton, parse the Mach-O, prove the 211 signatures.
2. `start()` and `installBootDimensions`: solid colour and backlight.
3. Swap queue, then what WindowServer needs.
4. Only then add the component to `board.toml` and flip the config.

The probe ships before the driver body: without stage reporting a black screen is back to guessing
from photographs.
