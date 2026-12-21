#!/usr/bin/env python3
"""Cupid (Xiaomi 12, SM8450, Adreno 730) GPU bring-up archive: build/adreno740/libAdreno740.a.

Adapted from UniXNU-gts8wifi scripts/build-adreno730.py (Galaxy Tab S8, same SM8450 / Adreno 730, macOS 27.3)
for cupid's iOS 27.0.1 (24A446, iPhone17,2 d94ap, xnu-12377.121.6) kernel. The output archive name is the one
scripts/build-xnu-4k-baseline.sh force-loads for CONFIG_XNU_NATIVE_ADRENO=y.

Sources:
  * kits/ArmSmmu4K + kits/AdrenoFirmware + kits/AdrenoPM4: builder components selected in board.toml
  * package/ArmSmmu4K: the board copy (ArmSmmu4KSmrMask = 0x400, SM8450 GPU/GMU route mask)
  * package/adreno: Gts8GpuProbe's A730 driver (GmuContext/GmuMemory/Memory/Pool/Cpu/Vm/SmmuContext/SmmuMemory,
    GpuContext/Ring/CpInit/Preempt/Submit/Timer/UserClient/Publish/Irq) plus Gts8Gmu.c (A730 GMU/HFI/RSC/PDC),
    ShengGmuCommandDb.c, Gts8GmuVotes.c (818 MHz OPP table, a730 DDR bandwidth table), Gts8A730Hwcg.h
  * package/Gts8GpuProbe.cpp: gts8_gpu_probe(mode) / gts8_gpu_firmware_preload()
  * build/adreno740/CupidGpuFirmware.c: generated. With CUPID_GPU_FIRMWARE_EXTERNAL=1 (default) the arrays are
    1-byte placeholders so the archive compiles in CI without vendor firmware; the probe then reads the GPU addon
    (NGPUADD2, sheng-gpu-addon=1). With CUPID_GPU_FIRMWARE_EXTERNAL=0 it embeds CUPID_GPU_FIRMWARE/{gmu_gen70000.bin,
    a730_sqe.fw,a730_zap.elf} (default ~/cupid-fw/gpu) under the gts8_* symbol names the probe expects.
  * build/adreno740/CupidGpuStubs.c: generated weak stubs for gts8-only symbols (exit report, GOP handoff until the
    GOP display stack is ported) and, when the d94ap IOAcceleratorES ABI record is absent, the accelerator entry points.

Accelerator (AGXAccelerator, deriving from IOAcceleratorES):
  iOS 27 24A446 is an arm64e FILESET collection. As UniXNU scripts/build-adreno740-accelerator.py, the constructor,
  destructor and metaclass addresses come from a recorded, kernelcache-pinned ABI JSON
  (collection_slide / protected_compatible_constructor_aliases / nondeleting_destructor / metaclass) and are bound
  through owned `bti c; b` stubs plus the GOT (the four are not interposable). The record must match cupid's own
  target kernelcache: profiles/os/ios-27.0.1-24A446/profile.toml kernelcache_sha256
  (fa07057bf34f33af1ec26681ad0c87c13e5aaa548a300740eddb0e92876e5f95, iPhone17,2 d94ap).
  Builder's scripts/data/ioaccelerator-base-abi-24A446.json is iPad17,3 (j820ap, sha 38e6d9fa...): NOT usable here.
  Look-up order: $CUPID_GPU_ABI_RECORD, scripts/data/ioaccelerator-base-abi-d94ap.json.
  If no matching record exists:
    CUPID_GPU_ACCELERATOR=auto (default) -> compile driver + stubs, mark accelerator blocked in build-report.json;
    CUPID_GPU_ACCELERATOR=1              -> fail;
    CUPID_GPU_ACCELERATOR=0              -> never build the accelerator class (stubs only).
"""
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'build/adreno740'
OUT.mkdir(parents=True, exist_ok=True)
KITS = ROOT / 'kits'
# The board package is linked as kits/<kit> (kit = "sheng" on both gts8wifi and cupid); package/ in the device repository.
BOARD = next((p.parent for p in sorted(KITS.glob('*/Gts8GpuProbe.cpp'))), ROOT / 'package')
ADRENO = BOARD / 'adreno'
SMMU = BOARD / 'ArmSmmu4K'
if not (ADRENO / 'Gts8Gmu.c').is_file() or not SMMU.is_dir():
    sys.exit('build-cupid-adreno730.py: board package not found under %s' % BOARD)


def sha256(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def read_recipe(rel):
    return json.loads((ROOT / rel).read_text().strip().rstrip(','))


c_recipe = read_recipe('build/xnu/ios-obj/DEVELOPMENT_ARM64_BCM2837/bsd/DEVELOPMENT/bsd_init.o.json')
osfmk_recipe = read_recipe('build/xnu/ios-obj/DEVELOPMENT_ARM64_BCM2837/osfmk/DEVELOPMENT/thread.o.json')
cxx_recipe = read_recipe('build/xnu/ios-obj/DEVELOPMENT_ARM64_BCM2837/iokit/DEVELOPMENT/IOPlatformExpert.cpo.json')

# ---------------------------------------------------------------------------------------------------------------------
# Firmware: never committed. Compile-first default is external (empty arrays; firmware comes from the GPU addon).
# ---------------------------------------------------------------------------------------------------------------------
firmware_dir = Path(os.environ.get('CUPID_GPU_FIRMWARE', str(Path.home() / 'cupid-fw/gpu')))
external = os.environ.get('CUPID_GPU_FIRMWARE_EXTERNAL', '1') == '1'
fw_c = OUT / 'CupidGpuFirmware.c'


def array(name, blob):
    rows = ',\n'.join(','.join('0x%02x' % b for b in blob[i:i + 24]) for i in range(0, len(blob), 24))
    return ('__attribute__((aligned(16))) const uint8_t %s[%d] = {\n%s\n};\nconst uint32_t %s_size = %d;\n'
            % (name, len(blob), rows, name, len(blob)))


if external:
    # NGPUADD2 addon path: symbols exist (probe's externs are strong) but sizes are 0 so loadFirmware() falls to the addon.
    fw_c.write_text('/* Generated by build-cupid-adreno730.py (external firmware; compile-only placeholders). */\n'
                    '#include <stdint.h>\n' + ''.join('const uint8_t %s[1] = {0};\nconst uint32_t %s_size = 0;\n' % (n, n)
                                                       for n in ('gts8_gmu_firmware', 'gts8_sqe_firmware', 'gts8_zap_firmware')))
else:
    gmu_image = firmware_dir / 'gmu_gen70000.bin'
    sqe_image = firmware_dir / 'a730_sqe.fw'
    zap_image = firmware_dir / 'a730_zap.elf'
    if not zap_image.is_file() and (firmware_dir / 'a730_zap.mbn').is_file():
        zap_image = firmware_dir / 'a730_zap.mbn'
    for image, hint in ((gmu_image, 'pull /vendor/firmware/gmu_gen70000.bin from cupid (or the stock firmware package)'),
                        (sqe_image, 'pull /vendor/firmware/a730_sqe.fw from cupid'),
                        (zap_image, 'pull /vendor/firmware/a730_zap.elf (or a730_zap.mbn) from cupid')):
        if not image.is_file():
            sys.exit('missing %s (%s; set CUPID_GPU_FIRMWARE)' % (image, hint))
    fw_c.write_text(('/* Generated from cupid\'s gmu_gen70000.bin, a730_sqe.fw and a730_zap.elf by build-cupid-adreno730.py. Do not commit. */\n'
                     '#include <stdint.h>\n' + array('gts8_gmu_firmware', gmu_image.read_bytes())
                     + array('gts8_sqe_firmware', sqe_image.read_bytes()) + array('gts8_zap_firmware', zap_image.read_bytes())))

# ---------------------------------------------------------------------------------------------------------------------
# Stubs generated per build.
# ---------------------------------------------------------------------------------------------------------------------
# Gts8ThreadPeek.c reads private osfmk internals of xnu-10002 (vm/vm_object.h is private in xnu-12377): cupid is 12377, stub.
peek_c = OUT / 'CupidThreadPeek.c'
peek_c.write_text('/* Generated by build-cupid-adreno730.py (xnu-12377): no thread peeks. */\n#include <stddef.h>\n'
                  'extern int snprintf(char *, size_t, const char *, ...);\n'
                  'void gts8_peek_threads(const char *name, char *out, size_t size) {(void)name; if (size) snprintf(out, size, "n/a");}\n'
                  'void gts8_peek_user(const char *name, unsigned want, char *out, size_t size) {(void)name; (void)want; if (size) snprintf(out, size, "n/a");}\n'
                  'void gts8_peek_cpu(char *out, size_t size) {if (size) snprintf(out, size, "n/a");}\n')

# ---------------------------------------------------------------------------------------------------------------------
# Accelerator decision: match a recorded IOAcceleratorES ABI to cupid's own kernelcache.
# ---------------------------------------------------------------------------------------------------------------------
profile = ROOT / 'profiles/os/ios-27.0.1-24A446/profile.toml'
kernelcache_sha = 'fa07057bf34f33af1ec26681ad0c87c13e5aaa548a300740eddb0e92876e5f95'
if profile.is_file():
    try:
        import tomllib
        data = tomllib.loads(profile.read_text())
        kernelcache_sha = data['kernel']['prelink']['kernelcache_sha256']
    except Exception as error:  # profile format changed: keep the known d94ap hash and report it
        print('build-cupid-adreno730.py: cannot read profile kernelcache_sha256 (%s); using %s' % (error, kernelcache_sha))

accelerator_mode = os.environ.get('CUPID_GPU_ACCELERATOR', 'auto')
# CLI overrides for CI readiness: --no-accelerator forces blocked; --accelerator fails the build without a record.
if '--no-accelerator' in sys.argv:
    accelerator_mode = '0'
elif '--accelerator' in sys.argv:
    accelerator_mode = '1'
record_candidates = []
if os.environ.get('CUPID_GPU_ABI_RECORD'):
    record_candidates.append(Path(os.environ['CUPID_GPU_ABI_RECORD']))
record_candidates += [ROOT / 'scripts/data/ioaccelerator-base-abi-d94ap.json']
plan = None
record_path = None
record_reason = None
for candidate in record_candidates:
    if not candidate.is_file():
        continue
    try:
        data = json.loads(candidate.read_text())
    except ValueError as error:
        record_reason = '%s: invalid JSON (%s)' % (candidate, error)
        continue
    if data.get('kernelcache_sha256') != kernelcache_sha:
        record_reason = ('%s: kernelcache_sha256 %s does not match cupid target %s (iPad17,3 record cannot be reused for d94ap)'
                         % (candidate, data.get('kernelcache_sha256'), kernelcache_sha))
        continue
    if data.get('operational_overrides') or data.get('instance_bytes') != 136 or data.get('virtual_entries') != 168 \
            or 'collection_slide' not in data:
        record_reason = '%s: not a 136-byte, 168-entry FILESET IOAcceleratorES record with a collection_slide' % candidate
        continue
    plan, record_path = data, candidate
    break
if record_reason is None and plan is None:
    record_reason = 'no record at ' + ', '.join(str(c) for c in record_candidates)

build_accelerator = False
if accelerator_mode == '0':
    record_reason = 'disabled by CUPID_GPU_ACCELERATOR=0'
elif plan is not None:
    build_accelerator = True
elif accelerator_mode == '1':
    sys.exit('build-cupid-adreno730.py: CUPID_GPU_ACCELERATOR=1 but no valid ABI record: %s' % record_reason)
else:
    print('build-cupid-adreno730.py: accelerator NOT built (%s); driver-only archive + stubs' % record_reason)

stubs_c = OUT / 'CupidGpuStubs.c'
stubs = ['/* Generated by build-cupid-adreno730.py: weak stubs for symbols gts8wifi\'s board files provide on gts8wifi. */',
         '#include <stdint.h>', '#include <stddef.h>', '',
         '/* gts8-exit report arrays read by gts8_gpu_probe\'s report thread (Gts8GpuProbe.cpp). */',
         '__attribute__((aligned(8))) char gts8_deaths[3][160];',
         'char gts8_exit_desc[3][120];', '',
         '/* GOP handoff: NativeAdrenoPublish hands fb-gpu frames to GopFramebuffer\'s presenter; absent on cupid until the GOP display stack lands. */',
         '__attribute__((weak)) int native_gop_handoff_call(uint32_t op, void *task, const void *in, unsigned long inSize, void *out, unsigned long outSize)',
         '{(void)op; (void)task; (void)in; (void)inSize; (void)out; (void)outSize; return (int)0xe00002c7; /* kIOReturnUnsupported */}',
         '__attribute__((weak)) void *native_gop_handoff_memory(void) { return 0; }', '',
         '/* Weak fallback if the RamBlock kit does not provide the GPU addon lookup; the real one is strong. */',
         '__attribute__((weak)) int native_ram_block_gpu_addon(const uint8_t **data, uint64_t *bytes)',
         '{ if (data) *data = 0; if (bytes) *bytes = 0; return 0; }', '',
         '/* Legacy display counters read only by gts8_gpu_probe report/panic mode (gReportSeconds > 0); the GPU bring-up path does not use them.',
         ' * Weak so a later NativeLegacyDisplay archive can provide the real counters. */',
         '__attribute__((weak)) volatile uint32_t native_legacy_formats[10];',
         '__attribute__((weak)) volatile uint32_t native_legacy_swapstat[16];',
         '__attribute__((weak)) volatile uint64_t native_legacy_swap_timeouts;',
         '__attribute__((weak)) volatile uint64_t native_legacy_c2_stats[8];', '',
         '/* xnu-12377 cupid kernel hooks that gts8wifi provides elsewhere; weak fallbacks keep the GPU archive linkable. */',
         '__attribute__((weak)) int boot_log_export_put(uint32_t generation, uint32_t total, uint32_t offset, const void *data, uint32_t size)',
         '{(void)generation; (void)total; (void)offset; (void)data; (void)size; return 0;}',
         '__attribute__((weak)) int iokit_physical_descriptor_close_notify(void *descriptor, void (*notify)(void *), void *arg)',
         '{(void)descriptor; (void)notify; (void)arg; return (int)0xe00002c7; /* kIOReturnUnsupported */}',
         '__attribute__((weak)) volatile uint32_t native_gpu_dcvs[15] = {0};',
         '__attribute__((weak)) unsigned int native_pmap_user_mappings(uint32_t page, void **pmap, uint64_t *va, char *name)',
         '{(void)page; (void)pmap; (void)va; (void)name; return 0;}',
         '__attribute__((weak)) int armcpu_spi_attach(uint32_t vector, int edge, void (*handler)(void *), void *arg, uint32_t *readback, uint64_t *router)',
         '{(void)vector; (void)edge; (void)handler; (void)arg; (void)readback; (void)router; return 0xdead;}', '']
if not build_accelerator:
    stubs += ['/* AGXAccelerator entry points: blocked until the d94ap IOAcceleratorES ABI record exists. */',
              'void *native_adreno_accelerator_allocate(void) { return 0; }',
              'unsigned native_adreno_accelerator_instance_size(void) { return 0; }',
              'void native_adreno_accelerator_static_init(void) {}', '']
stubs_c.write_text('\n'.join(stubs))

# ---------------------------------------------------------------------------------------------------------------------
# Sources
# ---------------------------------------------------------------------------------------------------------------------
sources = sorted(SMMU.glob('ArmSmmu4K*.c'))
sources += [KITS / 'AdrenoFirmware' / (n + '.c') for n in ('AdrenoFirmware', 'AdrenoHfi', 'AdrenoHfiStartup', 'AdrenoHfiVotes')]
sources += [ADRENO / (n + '.cpp') for n in ('NativeAdrenoGmuContext', 'NativeAdrenoGmuMemory', 'NativeAdrenoMemory', 'NativeAdrenoPool', 'NativeAdrenoCpu',
                                            'NativeAdrenoVm', 'NativeAdrenoSmmuContext', 'NativeAdrenoSmmuMemory',
                                            'NativeAdrenoGpuContext', 'NativeAdrenoRing', 'NativeAdrenoCpInit', 'NativeAdrenoPreempt',
                                            'NativeAdrenoSubmit', 'NativeAdrenoTimer', 'NativeAdrenoUserClient', 'NativeAdrenoPublish',
                                            'NativeAdrenoIrq')]
sources += [KITS / 'AdrenoPM4' / 'AdrenoPM4.c']
sources += [peek_c, ADRENO / 'Gts8Gmu.c', ADRENO / 'ShengGmuCommandDb.c', ADRENO / 'Gts8GmuVotes.c', BOARD / 'Gts8GpuProbe.cpp', fw_c, stubs_c]
missing = [str(s) for s in sources if not s.is_file()]
if missing:
    sys.exit('missing sources: ' + ', '.join(missing))


def compile_source(source, obj, recipe, extra_flags):
    command, i = [], 0
    args = recipe['arguments']
    while i < len(args):
        value = args[i]
        if value == recipe['file']:
            command.append(str(source))
        elif value == '-o':
            command += ['-o', str(obj)]
            i += 1
        elif value in ('-MF', '-MJ'):
            i += 1
        elif value == '-Xclang' and i + 1 < len(args) and args[i + 1].startswith('-W'):
            i += 1
        elif not value.startswith('-W') and value not in ('-MD', '-MP'):
            command.append(value)
        i += 1
    command += ['-I', str(SMMU), '-I', str(KITS / 'AdrenoFirmware'), '-I', str(KITS / 'AdrenoPM4'), '-I', str(ADRENO), '-I', str(BOARD),
                '-I', str(ROOT / '.cache/xnu-work/osfmk')] + extra_flags
    result = subprocess.run(command, cwd=recipe['directory'], capture_output=True, text=True)
    if result.returncode:
        sys.exit(str(source) + ':\n' + result.stderr[-4000:])
    return obj


common_flags = ['-Wall', '-Wextra', '-Werror', '-Wno-unused-parameter', '-Wno-incompatible-sysroot', '-Wno-c99-designator',
                '-Wno-missing-field-initializers', '-Wno-missing-designated-field-initializers', '-Wno-reorder-init-list',
                '-Wno-deprecated-enum-enum-conversion', '-Wno-unnecessary-virtual-specifier']
# Gts8GpuProbe.cpp and the adreno sources were built with -Wno-overloaded-virtual on gts8wifi.
gts8_flags = common_flags + ['-Wno-overloaded-virtual']

objects = []
for source in sources:
    recipe = osfmk_recipe if source.name == 'CupidThreadPeek.c' else c_recipe if source.suffix == '.c' else cxx_recipe
    obj = OUT / (source.stem + ('.kit.o' if source.suffix == '.c' else '.o'))
    flags = [f for f in gts8_flags if not (source.suffix == '.c' and f.startswith('-Wno-c99'))]
    objects.append(compile_source(source, obj, recipe, flags))

archive = OUT / 'libAdreno740.a'
archive.unlink(missing_ok=True)
subprocess.run(['xcrun', 'ar', 'rcs', archive, *objects], check=True)

# ---------------------------------------------------------------------------------------------------------------------
# AGXAccelerator: staged against the recorded, kernelcache-pinned IOAcceleratorES base.
# ---------------------------------------------------------------------------------------------------------------------
accelerator_state = 'blocked: ' + str(record_reason)
bindings = {}
if build_accelerator:
    from kernel_target import TRIPLE
    slide = int(plan['collection_slide'], 16)
    base = 'IOAcceleratorES'
    mangled = '%d%s' % (len(base), base)
    bindings = {
        '__ZN%sC2EPK11OSMetaClass' % mangled: int(plan['protected_compatible_constructor_aliases'][0], 16),
        '__ZN%sD2Ev' % mangled: int(plan['nondeleting_destructor'], 16),
        '__ZN%s10gMetaClassE' % mangled: int(plan['metaclass'], 16),
    }
    accel_obj = OUT / 'NativeAdrenoAccelerator.o'
    compile_source(ADRENO / 'NativeAdrenoAccelerator.cpp', accel_obj, cxx_recipe, gts8_flags)
    imports = {line.split()[0] for line in subprocess.run(['xcrun', 'nm', '-uP', accel_obj], capture_output=True, text=True,
                                                          check=True).stdout.splitlines() if line.strip()}
    base_imports = {n for n in imports if base in n}
    if not base_imports or base_imports - set(bindings):
        sys.exit('Unexpected accelerator base imports (expected %s only): %s' % (base, sorted(base_imports)))
    sdk = subprocess.run(['xcrun', '--sdk', 'iphoneos', '--show-sdk-path'], capture_output=True, text=True, check=True).stdout.strip()
    text, addresses = '.text\n.p2align 2\n', ''
    for n, a in sorted(bindings.items()):
        if n not in base_imports:
            continue
        if n.endswith('gMetaClassE'):
            addresses += '.globl %s\n.set %s, %#x\n' % (n, n, a + slide)
        else:
            addresses += '.globl %s.original\n.set %s.original, %#x\n' % (n, n, a + slide)
            text += '.globl %s\n%s:\n bti c\n b %s.original\n' % (n, n, n)
    binding_objects = []
    for stem, body in (('original-bindings', text), ('original-addresses', addresses)):
        (OUT / (stem + '.S')).write_text(body)
        subprocess.run(['xcrun', 'clang', '-target', TRIPLE, '-isysroot', sdk, '-c', str(OUT / (stem + '.S')), '-o', str(OUT / (stem + '.o'))],
                       check=True)
        binding_objects.append(OUT / (stem + '.o'))
    llvm = Path(subprocess.run(['brew', '--prefix', 'llvm'], capture_output=True, text=True, check=True).stdout.strip()) / 'bin'
    late = OUT / 'NativeAdrenoAccelerator.late.o'
    subprocess.run([str(llvm / 'llvm-objcopy'), '--remove-section=__DATA,__mod_init_func',
                    '--globalize-symbol=__GLOBAL__sub_I_NativeAdrenoAccelerator.cpp', str(accel_obj), str(late)], check=True)
    subprocess.run(['xcrun', 'ar', 'rcs', str(archive), str(late), *map(str, binding_objects)], check=True)
    accelerator_state = 'built: ' + str(record_path)
    print('cupid accelerator: %s base %s, %d bindings (%s), slide %#x' % (base, record_path.name, len(base_imports),
                                                                           ', '.join(sorted(base_imports)), slide))

# Same gap check as gts8wifi: everything NativeAdreno/A730-specific the archive imports must be defined in it.
nm = subprocess.run(['xcrun', 'nm', '-gP', archive], capture_output=True, text=True, check=True).stdout.splitlines()
defined = {f.split()[0] for f in nm if len(f.split()) > 1 and f.split()[1] in 'TSDBC'}
undefined = {f.split()[0] for f in nm if len(f.split()) > 1 and f.split()[1] == 'U'}
# arm64e objects list authenticated pointer imports as local l_<name>.ptrauth entries.
gaps = sorted(s for s in undefined - defined if not s.startswith('l_')
              and re.search(r'NativeAdreno|native_adreno|ArmSmmu4K|AdrenoHfi|AdrenoFirmware|ShengGmu|gts8_', s)
              and 'native_gop' not in s and s not in ('_gts8_deaths', '_gts8_exit_desc'))
if gaps:
    sys.exit('symbols used but not built here: ' + ', '.join(gaps))
need = ['_gts8_gpu_probe', '_NativeAdrenoGmuContextBringup', '_ShengGmuLoadAndStartHfi', '_gts8_gmu_firmware']
if build_accelerator:
    need.append('_native_adreno_accelerator_allocate')
for symbol in need:
    if symbol not in defined:
        sys.exit('missing definition ' + symbol)

report = {
    'component': 'cupid-adreno730',
    'archive': str(archive.relative_to(ROOT)),
    'archive_sha256': sha256(archive),
    'firmware': 'external (GPU addon, compile-only placeholders)' if external else str(firmware_dir),
    'accelerator': accelerator_state,
    'accelerator_mode': accelerator_mode,
    'abi_record': str(record_path) if record_path else None,
    'target_kernelcache_sha256': kernelcache_sha,
    'bindings': {n: hex(a + int(plan['collection_slide'], 16)) for n, a in bindings.items()} if build_accelerator else {},
    'source_sha256': {str(s.relative_to(ROOT)): sha256(s) for s in sources if s.is_file() and s.is_relative_to(ROOT)},
}
(OUT / 'build-report.json').write_text(json.dumps(report, indent=2) + '\n')
print('PASS: %d A730 bring-up objects archived (%s); accelerator=%s' % (len(sources), archive, accelerator_state))