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
