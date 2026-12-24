#!/usr/bin/env python3
"""Cupid (Xiaomi 12, SM8450) no-GPU CPU-scanout Legacy display archive:
build/native-legacy-display/libNativeLegacyDisplay.late.a + build-report.json.

Adapted from UniXNU-sheng scripts/build-gop-legacy-display-27.py (iPadOS 24A446, arm64e) for cupid's
iOS 27.0.1 (24A446, iPhone17,2 d94ap) target. Only the display pieces travel over:

  * the owned IOMobileFramebufferLegacy subclass body (GopFramebuffer NativeLegacyDisplay.cpp),
  * the GOP presenter (NativeGOPPresenter.cpp) and the cupid board probe/stub objects
    (the unused Modern-side NativeMobileDisplay.cpp is not built on the CPU-only path),
  * the ABI binding header / opaque-slot definitions generated from the reviewed cupid fixture
    scripts/display/legacy-display-cupid-24A446.json,
  * the original-class bindings (fixed fileset addresses, no original instruction or vtable changed),
  * the cupid board probe and the iOS 27 surface/progress support stubs.

The fixture is cupid's own: 379 slots, vtable 0xfffffff0082d1ff0, instance 0x1dd8, slide 0,
kernelcache fa07057b... The sheng iPadOS fixture addresses and the SM8550 DPU addresses are NOT
reused; this first revision is CPU copy scanout only (fb-gpu=0, dpu-scanout=0), no GPU path.

The archive name and build-report.json fields are the ones scripts/build-xnu-4k-baseline.sh
force-loads and verifies when CONFIG_XNU_NATIVE_LEGACY_DISPLAY=y: archive_sha256 is checked against
the archive, source_sha256 per source (any source change forces a rebuild), generated_abi_sha256
against the emitted OriginalLegacyFramebufferABI.h.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import struct
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'build/native-legacy-display'
OUT.mkdir(parents=True, exist_ok=True)

_parser = argparse.ArgumentParser(add_help=False)
_parser.add_argument('--pagesize', default=os.environ.get('UNIXNU_PAGE_SIZE') or '16384')
_cli, _ = _parser.parse_known_args()
PAGE_SIZE = int(_cli.pagesize)
if PAGE_SIZE not in (4096, 16384):
    raise SystemExit('Unsupported --pagesize %d (expected 4096 or 16384)' % PAGE_SIZE)

try:
    from kernel_target import ARCH, IOS_VERSION, TRIPLE
except ImportError:
    ARCH, IOS_VERSION, TRIPLE = 'arm64e', '27.0.1', 'arm64e-apple-ios27.0.1'

BUILD = os.environ.get('UNIXNU_IPSW_BUILD') or '24A446'
if ARCH != 'arm64e' or IOS_VERSION.split('.')[0] != '27' or BUILD != '24A446':
    raise SystemExit('build-cupid-legacy-display.py supports arm64e iOS 27.0.1 (24A446) only: ARCH=%s IOS=%s BUILD=%s'
                     % (ARCH, IOS_VERSION, BUILD))

ABI_PATH = Path(os.environ.get('CUPID_DISPLAY_ABI') or ROOT / 'scripts/display/legacy-display-cupid-24A446.json')
abi = json.loads(ABI_PATH.read_text())

# Cupid fixture provenance guards: the reviewed d94ap record must match the values scripts/display/README.md
# records. A mismatch means the wrong fixture (or a stale hand-edited copy) is bound; refuse instead of
# emitting a vtable signed for another kernelcache.
slots = [(int(t, 16), int(d, 16)) for t, d in abi['slots']]
EXPECTED = {'vtable': '0xfffffff0082d1ff0', 'instance_size': '0x1dd8', 'collection_slide': '0x0'}
for key, want in EXPECTED.items():
    if str(abi[key]) != want:
        raise SystemExit('fixture %s: %s=%s expected %s (cupid d94ap 24A446 record)' % (ABI_PATH.name, key, abi[key], want))
if len(slots) != 379:
    raise SystemExit('fixture %s: %d slots, expected 379' % (ABI_PATH.name, len(slots)))
if abi['kernelcache_sha256'] != 'fa07057bf34f33af1ec26681ad0c87c13e5aaa548a300740eddb0e92876e5f95':
    raise SystemExit('fixture kernelcache_sha256 does not match the reviewed d94ap 24A446 kernelcache')

slide = int(abi['collection_slide'], 16)
BASE = abi.get('base_slots', 168)
methods = abi['methods']
names = abi['names']
by_slot = {slot: name for name, slot in methods.items()}
pure = {int(k) for k in abi.get('caller_diversity', {}) if abi['caller_diversity'][k].get('evidence', '').startswith('pure slot')}
if not pure:
    pure_target = int(abi['pure_target'], 16) if 'pure_target' in abi else slots[214][0]
    pure = {i for i, (t, _) in enumerate(slots) if t == pure_target}


def run(cmd, **kw):
    return subprocess.check_output([str(x) for x in cmd], timeout=300, **kw)


def require(value, why):
    if not value:
        raise SystemExit(why)


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def discriminator(name):
    """clang ptrauth_string_discriminator: SipHash-2-4 with the fixed key, modulo 0xffff, plus one."""
    mask = (1 << 64) - 1
    rotl = lambda x, b: ((x << b) | (x >> (64 - b))) & mask  # noqa: E731
    key = bytes([0xb5, 0xd4, 0xc9, 0xeb, 0x79, 0x10, 0x4a, 0x79, 0x6f, 0xec, 0x8b, 0x1b, 0x42, 0x87, 0x81, 0xd4])
    k0, k1 = struct.unpack('<2Q', key)
    v = [0x736f6d6570736575 ^ k0, 0x646f72616e646f6d ^ k1, 0x6c7967656e657261 ^ k0, 0x7465646279746573 ^ k1]

    def rounds(n):
        for _ in range(n):
            v[0] = (v[0] + v[1]) & mask; v[1] = rotl(v[1], 13) ^ v[0]; v[0] = rotl(v[0], 32)
            v[2] = (v[2] + v[3]) & mask; v[3] = rotl(v[3], 16) ^ v[2]
            v[0] = (v[0] + v[3]) & mask; v[3] = rotl(v[3], 21) ^ v[0]
            v[2] = (v[2] + v[1]) & mask; v[1] = rotl(v[1], 17) ^ v[2]; v[2] = rotl(v[2], 32)
    data = name.encode()
    full = len(data) & ~7
    for i in range(0, full, 8):
        m = struct.unpack_from('<Q', data, i)[0]
        v[3] ^= m; rounds(2); v[0] ^= m
    b = len(data) << 56 & mask
    for i, c in enumerate(data[full:]):
        b |= c << (8 * i)
    v[3] ^= b; rounds(2); v[0] ^= b; v[2] ^= 0xff; rounds(4)
    return (v[0] ^ v[1] ^ v[2] ^ v[3]) % 0xffff + 1


# ptrauth provenance: every renamed behaviour slot's mangled name must hash to that slot's original
# diversity, exactly as the sheng binder checks. If the fixture binder and the compiler disagree here,
# an original caller would authenticate our entry with the wrong diversity and fail at runtime.
for base, (name, suffix) in names.items():
    if base not in methods:
        continue
    mangled = '_ZN25IOMobileFramebufferLegacy%d%s%s' % (len(name), name, suffix)
    slot = methods[base]
    require(discriminator(mangled) == slots[slot][1],
            'Reviewed name %s has the diversity of slot %d, not slot %d' % (name, slot, slot))

# ---------------------------------------------------------------------------------------------------------------------
# 1. ABI binding header + opaque-slot definitions: the cupid binder/generator already pin the sheng
#    binder head by hash and repoint it at this fixture; reuse them instead of duplicating the emitter.
# ---------------------------------------------------------------------------------------------------------------------
env = dict(os.environ)
env['CUPID_ROOT'] = str(ROOT)
env['CUPID_DISPLAY_ABI'] = str(ABI_PATH)
env['CUPID_DISPLAY_OUT'] = str(OUT)
run([sys.executable, str(ROOT / 'scripts/display/derive-cupid-bindings.py')], env=env)
run([sys.executable, str(ROOT / 'scripts/display/gen-cupid-driver.py')], env=env)
abi_header = OUT / 'OriginalLegacyFramebufferABI.h'
require(abi_header.is_file(), 'derive-cupid-bindings.py did not emit OriginalLegacyFramebufferABI.h')
abi_cpp = OUT / 'OriginalLegacyFramebufferABI.cpp'
require(abi_cpp.is_file(), 'gen-cupid-driver.py did not emit OriginalLegacyFramebufferABI.cpp')

# ---------------------------------------------------------------------------------------------------------------------
# 2. Locate the GopFramebuffer component sources. The framework links the fetched component under
#    drivers/GopFramebuffer; kits/GopFramebuffer and CUPID_GOP_DIR are fallbacks for local assembly.
# ---------------------------------------------------------------------------------------------------------------------
GOP_DIR = None
for candidate in (os.environ.get('CUPID_GOP_DIR'), ROOT / 'drivers/GopFramebuffer', ROOT / 'kits/GopFramebuffer'):
    if candidate and Path(candidate).is_dir() and (Path(candidate) / 'NativeLegacyDisplay.cpp').is_file():
        GOP_DIR = Path(candidate)
        break
if GOP_DIR is None:
    raise SystemExit('build-cupid-legacy-display.py: GopFramebuffer sources not found (set CUPID_GOP_DIR); '
                     'checked drivers/GopFramebuffer and kits/GopFramebuffer')

GOP_SOURCES = ['NativeLegacyDisplay.cpp', 'NativeLegacyRequest.h', 'NativeGOPPresenter.cpp',
               'NativeGOPWire.h', 'NativeDpuBackend.h', 'NativeHalfCodes.h', 'NativeLatchSchedule.h',
               'NativeScanReturn.h', 'NativeSnapshotPin.h', 'NativeTimedPresent.h', 'NativeGpuTrace.h',
               'OriginalMobileFramebufferABI.h']
missing_gop = [name for name in GOP_SOURCES if not (GOP_DIR / name).is_file()]
if missing_gop:
    raise SystemExit('GopFramebuffer component is missing: ' + ', '.join(missing_gop))

# The board package is mounted as kits/<kit> in the assembled tree (same lookup as
# build-cupid-adreno730.py); fall back to tree/package for standalone local runs.
KITS = ROOT / 'kits'
BOARD = next((p.parent for p in sorted(KITS.glob('*/Gts8GpuProbe.cpp'))), ROOT / 'package')
PROBE_CPP = BOARD / 'CupidLegacyDisplayProbe.cpp'
SURFACE_CPP = BOARD / 'LegacyDisplaySurface27.cpp'
SUPPORT_C = BOARD / 'LegacyDisplaySupport27.c'
missing_local = [str(p) for p in (PROBE_CPP, SURFACE_CPP, SUPPORT_C) if not p.is_file()]
if missing_local:
    raise SystemExit('missing board display sources: ' + ', '.join(missing_local))

# ---------------------------------------------------------------------------------------------------------------------
# 3. Compile with the kernel's own C/C++ flags, copied from the recorded XNU compile command json
#    (same recipe reuse as scripts/build-cupid-adreno730.py).
# ---------------------------------------------------------------------------------------------------------------------
def read_recipe(rel):
    return json.loads((ROOT / rel).read_text().strip().rstrip(','))

cxx_recipe = read_recipe('build/xnu/ios-obj/DEVELOPMENT_ARM64_BCM2837/iokit/DEVELOPMENT/IOPlatformExpert.cpo.json')
c_recipe = read_recipe('build/xnu/ios-obj/DEVELOPMENT_ARM64_BCM2837/bsd/DEVELOPMENT/bsd_init.o.json')

common_flags = ['-Wall', '-Wextra', '-Werror', '-Wno-unused-parameter', '-Wno-incompatible-sysroot',
                '-Wno-c99-designator', '-Wno-missing-field-initializers', '-Wno-missing-designated-field-initializers',
                '-Wno-reorder-init-list', '-Wno-deprecated-enum-enum-conversion',
                '-Wno-overloaded-virtual']


def compile_source(source, obj, recipe, extra_flags=()):
    command, i = [], 0
    args = recipe['arguments']
    while i < len(args):
        value = args[i]
        if value == recipe['file']:
            command.append(str(source))
        elif value == '-o':
            command += ['-o', str(obj)]
            i += 1
        elif value in ('-MF', '-MT', '-MJ', '-MD', '-MP'):
            if value == '-o':
                command += ['-o', str(obj)]
            i += 1
        elif value == '-Xclang' and i + 1 < len(args) and args[i + 1].startswith('-W'):
            i += 1
        elif not value.startswith('-W'):
            command.append(value)
        i += 1
    command += ['-I', str(OUT), '-I', str(GOP_DIR), '-I', str(BOARD),
                '-I', str(ROOT / '.cache/xnu-work/osfmk'), '-I', str(recipe['directory'])] + list(extra_flags)
    result = subprocess.run(command, cwd=recipe['directory'], capture_output=True, text=True)
    if result.returncode:
        raise SystemExit('%s:\n%s' % (source, result.stderr[-4000:]))
    return obj


objects = []
late_objects = []

# GopFramebuffer 53f49cd marks every optional Adreno/DPU/UFS/sheng hook __attribute__((weak_import)).
# Even when the weak fallback is defined in another archive member, Mach-O keeps a chained-fixup
# import record for the referenced weak_import symbol, and emit_prelink.py rejects the kernel with
# "ValueError: Chained fixup imports are not supported" (run 51372910471). Compile sanitized copies
# with the weak_import attributes stripped (file basenames preserved so __GLOBAL__sub_I_* symbol
# names are unchanged); the weak fallbacks below then satisfy every reference at static link time.
SANITIZED_GOP_DIR = OUT / 'gop-src'
SANITIZED_GOP_DIR.mkdir(parents=True, exist_ok=True)
def sanitized_gop_source(name):
    text = (GOP_DIR / name).read_text()
    count = text.count('__attribute__((weak_import))')
    require(count > 0 or name == 'NativeGOPPresenter.cpp',
            'expected weak_import declarations in %s' % name)
    text = text.replace('__attribute__((weak_import))', '')
    # With weak_import stripped, clang treats &native_ufs_dpu_state (an extern data object) as
    # always non-null and rejects the probe with -Werror,-Wpointer-bool-conversion; the high-bit
    # state test already covers the absent-strong-definition case (weak fallback is zero).
    bad_state_test = ('if(mode<2 || !&native_ufs_dpu_map || !&native_ufs_dpu_state || '
                      '!(native_ufs_dpu_state>>31) || !primary)return;')
    if bad_state_test in text:
        text = text.replace(bad_state_test,
                            'if(mode<2 || !(native_ufs_dpu_state>>31) || !primary)return;')
    dst = SANITIZED_GOP_DIR / name
    dst.write_text(text)
    return dst
sanitized_sources = [sanitized_gop_source(n) for n in ('NativeLegacyDisplay.cpp', 'NativeGOPPresenter.cpp')]

# Only the post-processed .late.o copies enter the archive; keeping the original objects here too
# duplicates every NativeLegacyDisplay/NativeGOPPresenter symbol (run 51363928507, 130 duplicates).
legacy_obj = compile_source(sanitized_sources[0], OUT / 'NativeLegacyDisplay.o', cxx_recipe, common_flags)

presenter_obj = compile_source(sanitized_sources[1], OUT / 'NativeGOPPresenter.o', cxx_recipe, common_flags)

# CPU-scanout Legacy path does not use NativeMobileDisplay.cpp (which imports the real
# IOMobileFramebuffer class not present in this no-GPU kernel); sheng 34d454f1 compiles only
# NativeLegacyDisplay.cpp and NativeGOPPresenter.cpp for the same reason.

stubs_c = OUT / 'CupidLegacyDisplayStubs.c'
stubs_c.write_text("""/* Generated by build-cupid-legacy-display.py: weak CPU-only fallbacks for GopFramebuffer 53f49cd
 * display-code references to Adreno/DPU symbols absent on the no-GPU cupid build. The six sheng
 * vblank/standby hooks are already weak-defined in package/LegacyDisplaySupport27.c (8478dd8). */
#include <stdint.h>
#include <stdbool.h>

struct IOMemoryDescriptor;

__attribute__((weak)) bool native_adreno_both_rings_fences(uint32_t *r0_sub, uint32_t *r0_hw,
                                                           uint32_t *r1_sub, uint32_t *r1_hw)
{ (void)r0_sub; (void)r0_hw; (void)r1_sub; (void)r1_hw; return false; }
__attribute__((weak)) bool native_adreno_ring_done_lockfree(uint32_t ring_done[2], uint32_t *recovery_epoch)
{ (void)ring_done; (void)recovery_epoch; return false; }
__attribute__((weak)) void native_adreno_scanout_released(void) { }
__attribute__((weak)) bool native_dpu_ubwc_ready(void) { return false; }
__attribute__((weak)) void native_dpu_set_scanout_slot(unsigned slot, uint64_t physical)
{ (void)slot; (void)physical; }
__attribute__((weak)) bool native_dpu_retain_ubwc_companion(uint64_t anchor_pa,
    struct IOMemoryDescriptor **out_comp, uint32_t *out_total_bytes, uint32_t *out_pixel_offset,
    uint32_t *out_pixel_pitch, uint32_t *out_flag_pitch)
{ (void)anchor_pa; (void)out_comp; (void)out_total_bytes; (void)out_pixel_offset; (void)out_pixel_pitch; (void)out_flag_pitch; return false; }
__attribute__((weak)) bool native_dpu_ubwc_companion_matches(uint64_t anchor_pa,
    const struct IOMemoryDescriptor *comp_desc, bool cur_active)
{ (void)anchor_pa; (void)comp_desc; (void)cur_active; return false; }
/* Remaining optional hooks referenced by NativeLegacyDisplay.cpp 53f49cd. BootProgressCupid.c
 * normally provides a strong boot_progress_display_yield (the weak fallback only keeps the
 * display archive self-contained). */
struct NativeAdrenoSurfaceFenceInfo;
__attribute__((weak)) bool native_adreno_fences(uint32_t *submitted, uint32_t *retired)
{ (void)submitted; (void)retired; return false; }
__attribute__((weak)) bool native_adreno_fences_detail(uint32_t *a, uint32_t *b, uint32_t *c)
{ (void)a; (void)b; (void)c; return false; }
__attribute__((weak)) bool native_adreno_surface_fence(uint64_t first_pa, uint64_t mid_pa,
    uint64_t last_pa, struct NativeAdrenoSurfaceFenceInfo *info)
{ (void)first_pa; (void)mid_pa; (void)last_pa; (void)info; return false; }
__attribute__((weak)) void native_adreno_register_display_wake(void (*cb)(void *ctx), void *ctx)
{ (void)cb; (void)ctx; }
__attribute__((weak)) void native_adreno_arm_display_watch(uint32_t r0Target, uint32_t r1Target,
    uint32_t globalTarget, bool useSurface)
{ (void)r0Target; (void)r1Target; (void)globalTarget; (void)useSurface; }
__attribute__((weak)) void native_adreno_disarm_display_watch(void) { }
__attribute__((weak)) uint32_t native_ufs_dpu_map(unsigned slot, const uint64_t *pages, unsigned count)
{ (void)slot; (void)pages; (void)count; return 0; }
__attribute__((weak)) volatile uint32_t native_ufs_dpu_state = 0;
__attribute__((weak)) void boot_progress_display_yield(void) { }
__attribute__((weak)) void native_legacy_status_rows(char *row1, char *row2, unsigned cap)
{ (void)cap; if (row1) row1[0] = 0; if (row2) row2[0] = 0; }
""")
objects.append(compile_source(stubs_c, OUT / 'CupidLegacyDisplayStubs.o', c_recipe,
                              [f for f in common_flags if not f.startswith('-Wno-c99')]))

# Keep the generator's OriginalLegacyFramebufferABI.cpp only as reviewed ABI provenance: it defines
# empty stubs for every non-pure opaque slot, while original-bindings.S already binds those exact
# symbols to the original kernel addresses. Compiling both causes 322 duplicate symbols in the final
# link (run 51356917433), and sheng's builder likewise links only original-bindings.o from this pair.
objects.append(compile_source(PROBE_CPP, OUT / 'CupidLegacyDisplayProbe.o', cxx_recipe, common_flags))
objects.append(compile_source(SURFACE_CPP, OUT / 'LegacyDisplaySurface27.o', cxx_recipe, common_flags))
objects.append(compile_source(SUPPORT_C, OUT / 'LegacyDisplaySupport27.o', c_recipe,
                              [f for f in common_flags if not f.startswith('-Wno-c99')]))

# ---------------------------------------------------------------------------------------------------------------------
# 4. Mach-O / ptrauth validation of the owned subclass vtable (adapted from the sheng builder's slot
#    check). Every one of the 379 entries must be signed with IA, address diversity and that slot's own
#    original diversity; pure original slots must be implemented by the owned backend.
# ---------------------------------------------------------------------------------------------------------------------
def macho(data):
    magic, cpu, _, _, count = struct.unpack_from('<5I', data)
    require(magic == 0xfeedfacf and cpu == 0x100000c, 'arm64 Mach-O object')
    commands, segments, offset = [], [], 32
    for _ in range(count):
        command, size = struct.unpack_from('<2I', data, offset)
        commands.append((command, offset, size))
        if command == 0x19:
            nsects = struct.unpack_from('<I', data, offset + 64)[0]
            sections = []
            for i in range(nsects):
                at = offset + 72 + 80 * i
                va, length, fileoff = struct.unpack_from('<QQI', data, at + 32)
                sections.append({'name': data[at:at + 16].rstrip(b'\0').decode(), 'va': va, 'size': length,
                                 'fileoff': fileoff, 'command_offset': at})
            segments.append({'sections': sections})
        offset += size
    return {'commands': commands, 'segments': segments}


raw = legacy_obj.read_bytes()
image = macho(raw)
st = next(p for c, p, _ in image['commands'] if c == 2)
sy, count, strings, _ = struct.unpack_from('<4I', raw, st + 8)
symbols = []
for i in range(count):
    ix, kind, section, _, va = struct.unpack_from('<IBBHQ', raw, sy + i * 16)
    symbols.append((raw[strings + ix:raw.index(b'\0', strings + ix)].decode(), va, kind))

vtable = next((va for name, va, _ in symbols if name == '__ZTV19NativeLegacyDisplay'), None)
require(vtable is not None, 'NativeLegacyDisplay vtable symbol not found')
entries = {}
for segment in image['segments']:
    for sec in segment['sections']:
        if sec['va'] <= vtable < sec['va'] + sec['size']:
            ro, rc = struct.unpack_from('<2I', raw, sec['command_offset'] + 56)
            for i in range(rc):
                offset, bits = struct.unpack_from('<2I', raw, ro + i * 8)
                # extern, 8 bytes, ARM64_RELOC_AUTHENTICATED_POINTER
                if bits >> 27 & 1 and bits >> 25 & 3 == 3 and bits >> 28 == 11:
                    word = struct.unpack_from('<Q', raw, sec['fileoff'] + offset)[0]
                    entries[sec['va'] + offset] = (symbols[bits & 0xffffff][0], word)

compiled = [entries.get(vtable + 16 + i * 8) for i in range(len(slots))]
require(all(compiled) and vtable + 16 + len(slots) * 8 not in entries,
        'Exact owned %d-entry vtable' % len(slots))
for i, (name, word) in enumerate(compiled):
    require(word >> 63 and word >> 48 & 1 and word >> 49 & 3 == 0 and (word >> 32) & 0xffff == slots[i][1],
            'Slot %d (%s) signed with IA, address diversity and original diversity %#x' % (i, name, slots[i][1]))

bindings = {name: int(va, 16) + slide for name, va in abi['bindings'].items()}
owned, native = [], []
for i, (name, _) in enumerate(compiled):
    if name.startswith(('__ZN19NativeLegacyDisplay', '__ZNK19NativeLegacyDisplay')):
        owned.append(i)
    elif '25IOMobileFramebufferLegacy' in name:
        require(i not in pure, 'No unresolved original abstract target at slot %d' % i)
        require(bindings.get(name, slots[i][0] + slide) == slots[i][0] + slide, 'One original address per name')
        bindings[name] = slots[i][0] + slide
    else:
        require(i < BASE, 'Slot %d (%s) is inherited unchanged by the original family' % (i, name))
        native.append(i)
require(pure <= set(owned), 'Every original abstract slot is implemented by the owned backend')
undefined = {n for n, _, k in symbols if k == 1 and 'IOMobileFramebufferLegacy' in n}
require(undefined <= set(bindings), 'Every original-class import is bound: ' + ', '.join(sorted(undefined - set(bindings))))

# ---------------------------------------------------------------------------------------------------------------------
# 5. Original-class binding stubs: absolute targets in the other object are reached through owned
#    bti/b stubs in kernel text; data symbols through plain GOT pointers (no prior build is needed).
# ---------------------------------------------------------------------------------------------------------------------
DATA = {'__ZN25IOMobileFramebufferLegacy10gMetaClassE', '__ZTV25IOMobileFramebufferLegacy'}
text, addresses = '.text\n.p2align 2\n', ''
for name, va in sorted(bindings.items()):
    target = '%#x' % va
    if name in DATA:
        addresses += '.globl %s\n.set %s, %s\n' % (name, name, target)
    else:
        addresses += '.globl %s.original\n.set %s.original, %s\n' % (name, name, target)
        text += '.globl %s\n%s:\n bti c\n b %s.original\n' % (name, name, name)
(OUT / 'original-bindings.S').write_text(text)
(OUT / 'original-addresses.S').write_text(addresses)

sdk = run(['xcrun', '--sdk', 'iphoneos', '--show-sdk-path'], text=True).strip()
bindings_o = OUT / 'original-bindings.o'
addresses_o = OUT / 'original-addresses.o'
run(['xcrun', 'clang', '-target', TRIPLE, '-isysroot', sdk, '-c', OUT / 'original-bindings.S', '-o', bindings_o])
run(['xcrun', 'clang', '-target', TRIPLE, '-isysroot', sdk, '-c', OUT / 'original-addresses.S', '-o', addresses_o])
objects += [bindings_o, addresses_o]

# Late objects: drop __mod_init_func and globalize the static-init sub_I so the probe runs class
# constructors once after preModLoad (same late treatment as the sheng builder).
llvm = Path(run(['brew', '--prefix', 'llvm'], text=True).strip()) / 'bin'
for obj, stub in ((legacy_obj, 'NativeLegacyDisplay.cpp'), (presenter_obj, 'NativeGOPPresenter.cpp')):
    late = OUT / (obj.stem + '.late.o')
    run([llvm / 'llvm-objcopy', '--remove-section=__DATA,__mod_init_func',
         '--globalize-symbol=__GLOBAL__sub_I_%s' % stub, obj, late])
    late_objects.append(late)

archive = OUT / 'libNativeLegacyDisplay.late.a'
archive.unlink(missing_ok=True)
run(['xcrun', 'ar', 'rcs', archive, *late_objects, *objects])

# Unresolved display-class imports left in the archive. Kernel/resolver externs and ptrauth locals are
# excluded; this list goes into the report so the first CI link failure names the missing board bridge
# instead of failing generically in the kernel link. It does not hard-fail here: another fetched
# component archive may resolve the same symbol.
nm = run(['xcrun', 'nm', '-gP', archive], text=True).splitlines()
undefined = {line.split()[0] for line in nm if len(line.split()) > 1 and line.split()[1] == 'U'}
unresolved = sorted(s for s in undefined if not s.startswith('l_')
                    and re.search(r'NativeLegacy|native_legacy|NativeGOP|native_gop|NativeMobile|native_mobile', s))
if unresolved:
    print('warning: legacy archive still imports display-class symbols: ' + ', '.join(unresolved), file=sys.stderr)

# ---------------------------------------------------------------------------------------------------------------------
# 6. Build report: archive/source/ABI hashes the XNU baseline verifies, plus the binding provenance.
# ---------------------------------------------------------------------------------------------------------------------
def source_name(path):
    try:
        return str(Path(path).relative_to(ROOT))
    except ValueError:
        return str(path)

sources = [GOP_DIR / name for name in GOP_SOURCES]
sources += sanitized_sources
sources += [ABI_PATH, abi_header, abi_cpp, PROBE_CPP, SURFACE_CPP, SUPPORT_C, stubs_c,
            ROOT / 'scripts/build-cupid-legacy-display.py']
source_sha = {source_name(p): sha(p) for p in sources if p.is_file()}

report = {
    'component': 'cupid-legacy-display',
    'archive': str(archive.relative_to(ROOT)),
    'archive_sha256': sha(archive),
    'source_sha256': source_sha,
    'generated_abi_sha256': sha(abi_header),
    'kernelcache_sha256': abi['kernelcache_sha256'],
    'compiled_object_sha256': sha(legacy_obj),
    'bindings': {n: hex(v) for n, v in bindings.items()},
    'virtual_entries': len(slots),
    'owned_entries': owned,
    'inherited_native_entries': native,
    'pure_entries': sorted(pure),
    'original_bindings': 'fixed-collection-addresses',
    'original_instructions_modified': False,
    'scanout': 'cpu-copy (fb-gpu=0, dpu-scanout=0, vsync=60)',
    'fixture': source_name(ABI_PATH),
    'page_size': PAGE_SIZE,
    'unresolved_symbols': unresolved,
}
(OUT / 'build-report.json').write_text(json.dumps(report, indent=2) + '\n')
print('Built the cupid Legacy backend on the %s class: %d owned, %d native, %d original bindings, %d slots'
      % (BUILD, len(owned), len(native), len(bindings), len(slots)))
