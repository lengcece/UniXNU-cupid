# Legacy display bindings for cupid

Goal: drive the panel from the kernel before any user space runs, by owning a subclass of the
original `IOMobileFramebufferLegacy` instead of reimplementing it.

## Pipeline

Three stages, each generated from the one before, all run by `display-bindings.yml` on every change
to this directory:

```
legacy-display-cupid-24A446.json          reviewed ABI: 379 slots with their diversities
        |  derive-cupid-bindings.py
OriginalLegacyFramebufferABI.h            211 declared slots, 198 of them renamed
        |  gen-cupid-driver.py
OriginalLegacyFramebufferABI.cpp          192 opaque definitions (198 minus 6 pure leaves)
NativeLegacyDisplay.h/.cpp                owned subclass, 13 behaviour slots + lifecycle
```

The job asserts 211 / 198 / 192, `sizeof(IOMobileFramebufferLegacy)==0x1dd8`, and that no pure
marker leaked into a definition. A failure there means the fixture and the binder disagree, which is
exactly when a silent black screen would otherwise be the first symptom.

## Why the generator is derived, not copied

`derive-cupid-bindings.py` does not reimplement the vtable binder. It takes the head of the pinned
UniXNU-sheng builder (sha256 `3a41ddc6…`) and repoints it at our fixture. That builder is 62 KB and
only its first third emits bindings; the rest assembles sheng's whole machine (`kits/sheng/*`,
USB/XHCI ABI, `build-sheng-source-drivers.py`), which does not exist here and is not display. The
sheng repo publishes only `scripts/`, `package/` and `assets/` -- `kits/` is an empty placeholder, so
the driver body (`NativeLegacyDisplay.cpp`) and `build-arm-driver.py` are **not** obtainable. The
subclass is ours to write; only the ABI is borrowed.

## What verification buys

Every rename is checked against clang's `ptrauth_string_discriminator`: the name we emit for a slot
is only accepted if it hashes to that slot's original diversity. So the 198 names are not guesses --
they are names the compiler will sign with the discriminator the original callers authenticate.
That is what lets a mis-numbered slot fail at build time rather than on a black panel.

## The three cupid values

- vtable `0xfffffff0082d1ff0`, collection slide `0x0`, instance `0x1dd8`
- display-kext text range `0xfffffff00a1778f0..0xfffffff00a19ab20` (replaces sheng's iPad range)
- inherited slot count 168

## Order of work

1. ~~ABI fixture, binder, skeleton~~ -- done, generated in CI.
2. Compile the skeleton with the arm driver builder and parse the resulting Mach-O: all 211 entries
   must be signed with IA, address diversity, and the original slot's own discriminator.
3. Fill the behaviour slots in boot order: `start()` and `installBootDimensions` (solid colour and
   backlight), then the swap queue, then what WindowServer needs.
4. `GopFramebuffer` wiring plus `CONFIG_XNU_NATIVE_LEGACY_DISPLAY` and the `offline-legacy-*` knobs.
5. Swap the iPad display-kext range for the one above in the prelink map.

The probe comes before the driver. Without it a black screen is back to guessing from photographs.
