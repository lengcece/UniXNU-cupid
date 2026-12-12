> **Resolved 2026-12-12.** The lockup was `sheng-smp=1` with no secondary CPU
> online: `pmap_enter()` waits forever on a TLB shootdown / xcall that never
> completes. With `sheng-smp=0` the kernel walks straight past this point and
> reaches userland. See [`PAC-BRK-2026-12-12.md`](PAC-BRK-2026-12-12.md).
# Early-boot lockup on cupid (iOS 27, 24A446)

Status: **resolved** 2026-12-12 (was: open). The kernel stops dead roughly two seconds
after hand-off, before any IOKit driver is probed.

## Symptom

- The on-screen boot-progress page freezes with `t=2s idle=1s IRQ=25 procs=0
  free=41902` on its first row, `UFS reads=0 verified=0 fail=0` on its second.
- No `adb`, no `fastboot`, no USB enumeration from the device.
- With the default `boot-progress=1` the phone returns to Android after ~2–3
  minutes. That is **not** a kernel panic: the progress page's own monitor
  (`state.limit = 120`) resets the SoC because the deadline expired.
- Flipping the single boot argument digit `boot-progress=1` → `2` (continuous)
  makes the phone sit on the frozen frame for 4.5 minutes without resetting, and
  adds the yellow line `monitor continuous: deadlines warn only`. This is the
  proof that the machine is hard-locked and the "reboot loop" was the page.

## Where it stops

The page mirrors the kernel console. The last console line it ever renders is

```
vm: creating swapfile creation thread
```

which is `vm_log()` at `osfmk/vm/vm_compressor_backing_store.c:507`, inside
`vm_swapout_create_threads()`, a `STARTUP(EARLY_BOOT, STARTUP_RANK_MIDDLE, …)`
entry. The very next statement is

```c
if (kernel_thread_create(vm_swapfile_create_thread_continue, NULL,
    BASEPRI_VM, &thread) != KERN_SUCCESS) {
```

and the following `vm_log("creating swapfile GC thread\n")` never appears.
`kernel_thread_create()` is the third kernel thread created in this boot (the
progress-page monitor thread is created earlier), and it runs with interrupts
disabled: `stack_alloc_internal()` does `splsched()` before touching the stack
free list / `kernel_memory_allocate()`.

The stage column agrees: its last entry is `early_boot`, and none of the stage
probes we placed in `drivers/ShengUfs/NativeUfs.cpp` (`ufs probe`, `ufs start`,
`ufs startRoot`, …) ever fires. So the machine dies **before IOKit matching** —
the UFS work is not the cause of this particular wall.

## Evidence from the device

| Attempt | Result |
| --- | --- |
| `ed64401`, 5-file parity with the tree that last reached launchd | dead at `t=2s` |
| same image, `boot-progress=2` | no reset for 4.5 min, same frozen frame |
| `379813b`, stage probes in the UFS driver | page stops at `early_boot`; no `ufs` stage ever appears |
| `9813279`, probes in `kernel_thread_create()` and `vm_swapout_create_threads()` | built, pending device run |

## Hypotheses under test

1. `kernel_thread_create()` → `stack_alloc()` → `kernel_memory_allocate()`
   deadlocks with interrupts off. Note `patches/xnu/stack-shift.patch` changes
   `stack_addr_mask` to `roundup_pow2(kernel_stack_size + ptoa(3)) - 1`; the
   first two allocations succeed, the third does not.
2. `thread_create_internal()` itself blocks (task/thread locks) rather than the
   stack allocation.
3. Something between the two `vm_log()` calls — `thread_set_thread_name()` on a
   bad `thread_t` — faults with no EL1 handler and the fault path never reports.

## Reference points

- [pawlickerr/UniXNU-negroni](https://github.com/pawlickerr/UniXNU-negroni) —
  OnePlus 10 Pro, **same SM8450**, reaches SpringBoard and touch with the iOS 16
  userland on `xnu-8796`. Its early boot clears the same startup entry, so the
  difference is in our 12377-source + 24A446-prelink hybrid, not in the SoC.
- `patches/xnu/timers-avoid-trapped-physical-timer.patch` already documents one
  Gunyah trap: EL1 does not own the physical timer. Assume more of the same
  class of problem.

## How to reproduce without hardware

The CI job (`.github/workflows/macos.yml`) builds the same kernel; the lockup is
device-only. If you want the exact image that hangs: run `kernel` on any commit
after `ed64401`, take `boot.img` from the `cupid-bootimg-macos-26` artifact, pad
it to `201326592` bytes and copy the last 64 bytes of the stock
`firmware-update/boot.img` (AVB footer `41 56 42 66 00 00 00 01`) before
`fastboot flash boot_b`.
