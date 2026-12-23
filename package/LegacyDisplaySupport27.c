/* SPDX-License-Identifier: BSD-2-Clause-Patent
 * Cupid (SM8450, iOS 27 24A446) kernel-link stubs for optional hooks the Legacy display archive links
 * against. Adapted from UniXNU-sheng package/LegacyDisplaySupport27.c: the sheng devauth RPMB hooks are
 * dropped (cupid has no devauth probe on this bring-up); the descriptor close-notify and static-free
 * prepare hooks stay as unsupported weak fallbacks.
 */
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#ifndef XNU_TARGET_OS_OSX
#define XNU_TARGET_OS_OSX 0
#endif

#if !XNU_TARGET_OS_OSX

#ifdef __cplusplus
extern "C" {
#endif

int iokit_physical_descriptor_close_notify(void *md, void (*handler)(void *), void *ctx);
bool ml_static_mfree_prepare(uintptr_t vaddr, size_t size);

int __attribute__((weak))
iokit_physical_descriptor_close_notify(void *md, void (*handler)(void *), void *ctx)
{
    (void)md;
    (void)handler;
    (void)ctx;
    return 46; /* KERN_NOT_SUPPORTED */
}


/* Cupid has no sheng DPU vblank/standby hooks (CPU scanout bring-up). These weak
 * definitions satisfy the ptrauth address-taken references in GopFramebuffer's
 * NativeLegacyDisplay.cpp without enabling any hardware vblank path. */
void __attribute__((weak))
sheng_gpu_note_display_wait(void)
{
}

int __attribute__((weak))
sheng_dpu_vblank_register(void (*cb)(void *), void *ctx)
{
    (void)cb;
    (void)ctx;
    return -1;
}

void __attribute__((weak))
sheng_dpu_vblank_arm(bool enable)
{
    (void)enable;
}

uint64_t __attribute__((weak))
sheng_dpu_vblank_last_abs(void)
{
    return 0;
}

void __attribute__((weak))
sheng_display_standby_notify(bool off)
{
    (void)off;
}

void __attribute__((weak))
sheng_display_standby_wait_awake(void)
{
}

bool __attribute__((weak))
ml_static_mfree_prepare(uintptr_t vaddr, size_t size)
{
    (void)vaddr;
    (void)size;
    return false;
}

#ifdef __cplusplus
}
#endif

#endif
