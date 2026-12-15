# Legacy display bindings for cupid

Goal: drive the panel from the kernel before any user space runs, by owning a subclass of the
original `IOMobileFramebufferLegacy` instead of reimplementing it.

## What is here

- `legacy-display-cupid-24A446.json` — the reviewed iOS 27.0.1 (24A446) ABI for this device.
  Synced from `obaosp/UniXNU-cupid` by `sync-display-abi.yml`, hash `c01a3529…`, and the workflow
  refuses anything else. 379 slots with their ptrauth diversities, 211 resolved method names, 13
  prototypes, 10 instruction checks.
- `derive-cupid-bindings.py` — produces `build/cupid-legacy-display/OriginalLegacyFramebufferABI.h`.
  It does not reimplement the vtable binder; it takes the head of the pinned UniXNU-sheng builder
  (sha256 `3a41ddc6…`) and repoints it at our fixture.

```
python3 scripts/display/derive-cupid-bindings.py
```

Output, verified locally: 211 virtual slots (`379 − 168` inherited from `IOService`), 198
`#define opaque<slot>` renames, six leaves, `static_assert(sizeof(IOMobileFramebufferLegacy)==0x1dd8)`.

## Why the head, not the whole script

That builder is 62 KB and only its first third emits the bindings. The rest assembles sheng's whole
machine: `kits/sheng/*` probes, USB and XHCI ABI fixtures, `build-sheng-source-drivers.py`. None of
that exists here and none of it is display. Taking the head keeps one source of truth for the
discriminator maths while staying independent of sheng's board.

## The three cupid values

- vtable `0xfffffff0082d1ff0`, collection slide `0x0`, instance `0x1dd8`
- display-kext text range `0xfffffff00a1778f0..0xfffffff00a19ab20` (replaces sheng's iPad range)
- inherited slot count 168

## Still to do

1. `drivers/NativeLegacyDisplay/` — the owned subclass implementing the 13 prototypes.
2. Compile it with `scripts/build-arm-driver.py` and parse the resulting Mach-O the way the sheng
   builder does: every one of the 211 entries must be signed with IA, address diversity, and the
   original slot's own discriminator. This check is the whole point — it catches a mis-numbered
   slot at build time instead of as a blank panel.
3. `GopFramebuffer` wiring plus `CONFIG_XNU_NATIVE_LEGACY_DISPLAY` and the `offline-legacy-*` knobs.
4. Swap the iPad display-kext range for the one above in the prelink map.
