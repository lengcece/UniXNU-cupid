#!/usr/bin/env python3
"""Derive the d94ap IOAcceleratorES base ABI record from the stripped iOS 27 fileset kernelcache.

The builder's audit-target-accelerator-base.py consumes an unstripped prelink candidate plus runtime
gdb evidence.  The shipped d94ap kernelcache is stripped (LC_SYMTAB nsyms=0), so this script reconstructs
the same facts statically from the target kernelcache itself:

  * fileset pointers in IOGPUFamily data use the low 32 bits as the file offset (VA = base + fileoff),
    with PAC/signature bits in the upper half; no decryption or symbol table is needed.
  * IOAcceleratorES::gMetaClass is the BSS object referenced by the __TEXT_EXEC static initializer that
    passes the "IOAcceleratorES" cstring, a GOT-loaded superclass gMetaClass and size 136 (0x88) to
    OSMetaClass's constructor, then installs the metaclass vptr.
  * the class vtable is the unique 168-entry table whose slot 7 is the adrp/add/ret getter returning that
    BSS metaclass, whose trailing 24 bytes are zero, and whose only differences from IOService's own
    168-entry vtable are slots 0, 1 and 7.
  * the two protected constructor aliases call IOService::IOService(OSMetaClass const*) through the
    GOT-resolved import stub and store the signed class vptr (0x8298490 + 0x10 = 0x82984a0).
  * the non-deleting destructor is the 8-byte thunk immediately before vtable slot 0; both tail-call
    IOService::~IOService through the same import stub.
  * collection_slide is derived so the metaclass lands in the final 0xfffffff0_00000000 region
    (0x0 for d94ap's already-final kernelcache; 0x1f000000000 for the 0xfffffe00... iPad sources).

Requires only the Python standard library.  Usage:

  python3 scripts/gen-accelerator-abi-d94ap.py \
      --kernelcache /path/to/kernelcache.decompressed \
      --out scripts/data/ioaccelerator-base-abi-d94ap.json
"""
from __future__ import annotations

import argparse
import hashlib
import json
import struct
import sys
from pathlib import Path

KEXEC_ID = 'com.apple.iokit.IOGPUFamily'
CLASS_NAME = b'IOAcceleratorES'
TARGET_KERNELCACHE_SHA256 = 'fa07057bf34f33af1ec26681ad0c87c13e5aaa548a300740eddb0e92876e5f95'
INSTANCE_BYTES = 136
VIRTUAL_ENTRIES = 168
MASK32 = 0xFFFFFFFF
MASK64 = 0xFFFFFFFFFFFFFFFF

LC_SEGMENT_64 = 0x19
LC_FILESET_ENTRY = 0x80000035


def sign_extend(value: int, bits: int) -> int:
    return value - (1 << bits) if value & (1 << (bits - 1)) else value


def decode_adrp(word: int, pc: int):
    if word & 0x9F000000 != 0x90000000:
        return None
    rd = word & 0x1F
    imm = (((word >> 5) & 0x7FFFF) << 2) | ((word >> 29) & 3)
    page = ((pc & ~0xFFF) + (sign_extend(imm, 21) << 12)) & MASK64
    return rd, page


def decode_add_imm(word: int):
    # 64-bit ADD (immediate), no flags.
    if word & 0xFF800000 != 0x91000000:
        return None
    return word & 0x1F, (word >> 5) & 0x1F, ((word >> 10) & 0xFFF) << (12 if (word >> 22) & 1 else 0)


def decode_ldr_uimm(word: int):
    # LDR (immediate, unsigned offset, 64-bit).
    if word & 0xFFC00000 != 0xF9400000:
        return None
    return word & 0x1F, (word >> 5) & 0x1F, ((word >> 10) & 0xFFF) * 8


def decode_branch(word: int, pc: int, opcode: int):
    # B (0x14000000) or BL (0x94000000) with the top 6 bits masked.
    if word & 0xFC000000 != opcode:
        return None
    return (pc + sign_extend(word & 0x03FFFFFF, 26) * 4) & MASK64


def decode_movz(word: int):
    # MOVZ 32/64: (sf) opc=10 100101 hw imm16 rd.
    if word & 0xFF800000 not in (0x52800000, 0xD2800000):
        return None
    return word & 0x1F, ((word >> 5) & 0xFFFF) << (16 * ((word >> 21) & 3))


def section_flags_nobits(name: str, offset: int, flags: int) -> bool:
    return offset == 0 and ((flags & 0xFF) == 0x1 or name in ('__bss', '__common'))


class KernelCache:
    def __init__(self, raw: bytes):
        self.raw = raw
        self.base = None
        self.entries = {}
        self.main_sections = []
        self._parse_main()
        self.kext = self.entries.get(KEXEC_ID)
        if self.kext is None:
            raise SystemExit('%s not found in kernelcache fileset' % KEXEC_ID)
        self.kext_sections = self._parse_segments(self.kext['fileoff'])

    def fileoff(self, va: int) -> int:
        return va - self.base

    def va(self, fileoff: int) -> int:
        return (self.base + fileoff) & MASK64

    def read(self, va: int, size: int) -> bytes:
        fo = self.fileoff(va)
        if fo < 0 or fo + size > len(self.raw):
            raise SystemExit('VA %#x is not backed by the kernelcache' % va)
        return self.raw[fo:fo + size]

    def word(self, va: int) -> int:
        return struct.unpack('<I', self.read(va, 4))[0]

    def qword(self, va: int) -> int:
        return struct.unpack('<Q', self.read(va, 8))[0]

    def _parse_main(self):
        magic, _, _, _, ncmds, _, _ = struct.unpack_from('<IiiIIII', self.raw, 0)
        if magic != 0xFEEDFACF:
            raise SystemExit('not a 64-bit Mach-O kernelcache')
        off = 32
        for _ in range(ncmds):
            cmd, cmdsize = struct.unpack_from('<II', self.raw, off)
            if cmd == LC_SEGMENT_64:
                name = self.raw[off + 8:off + 24].split(b'\0')[0].decode()
                vmaddr, vmsize, fileoff, filesize = struct.unpack_from('<QQQQ', self.raw, off + 24)
                nsects = struct.unpack_from('<I', self.raw, off + 64)[0]
                if name == '__TEXT':
                    self.base = vmaddr - fileoff
                parsed = self._parse_sections(off, nsects)
                if not parsed and filesize and fileoff + filesize <= len(self.raw):
                    parsed = [{
                        'seg': name, 'name': name, 'va': vmaddr, 'size': filesize,
                        'offset': fileoff, 'flags': 0, 'backed': True, 'nobits': False,
                    }]
                self.main_sections.extend(parsed)
            elif cmd == LC_FILESET_ENTRY:
                vmaddr, fileoff, entry_id_off, _ = struct.unpack_from('<QQII', self.raw, off + 8)
                entry_id = self.raw[off + entry_id_off:off + cmdsize].split(b'\0')[0].decode()
                self.entries[entry_id] = {'vmaddr': vmaddr, 'fileoff': fileoff}
            off += cmdsize
        if self.base is None:
            raise SystemExit('main __TEXT segment not found')

    def _parse_segments(self, base_fileoff: int):
        magic = struct.unpack_from('<I', self.raw, base_fileoff)[0]
        if magic != 0xFEEDFACF:
            raise SystemExit('fileset entry is not a 64-bit Mach-O')
        ncmds = struct.unpack_from('<I', self.raw, base_fileoff + 16)[0]
        sections = []
        off = base_fileoff + 32
        for _ in range(ncmds):
            cmd, cmdsize = struct.unpack_from('<II', self.raw, off)
            if cmd == LC_SEGMENT_64:
                nsects = struct.unpack_from('<I', self.raw, off + 64)[0]
                sections.extend(self._parse_sections(off, nsects))
            off += cmdsize
        return sections

    def _parse_sections(self, seg_off: int, nsects: int):
        sections = []
        so = seg_off + 72
        for _ in range(nsects):
            sectname = self.raw[so:so + 16].split(b'\0')[0].decode()
            segname = self.raw[so + 16:so + 32].split(b'\0')[0].decode()
            addr, size, offset, _, _, _, flags = struct.unpack_from('<QQIIIII', self.raw, so + 32)
            sections.append({
                'seg': segname, 'name': sectname, 'va': addr, 'size': size,
                'offset': offset, 'flags': flags,
                'backed': offset != 0 and size != 0 and offset + size <= len(self.raw),
                'nobits': section_flags_nobits(sectname, offset, flags),
            })
            so += 80
        return sections


def pointer_target(kc: KernelCache, qword: int):
    """Decode a kernel-fileset pointer: low 32 bits are the file offset; high bits carry PAC/tag."""
    if qword == 0:
        return None
    fileoff = qword & MASK32
    if fileoff >= len(kc.raw):
        return None
    return kc.va(fileoff)


def scan_adrp_add_refs(kc: KernelCache, section: dict, target: int):
    """Yield PCs of ADRP+ADD pairs inside a section computing `target`."""
    if not section['backed']:
        return
    data = kc.raw[section['offset']:section['offset'] + section['size']]
    va0 = section['va']
    n = len(data) // 4
    words = struct.unpack_from('<%dI' % n, data, 0)
    for i in range(n):
        pc = va0 + i * 4
        adrp = decode_adrp(words[i], pc)
        if not adrp or adrp[0] == 31:
            continue
        reg, page = adrp
        for j in range(i + 1, min(i + 5, n)):
            add = decode_add_imm(words[j])
            if not add:
                break
            rd, rn, imm = add
            if rd == rn == reg:
                if ((page + imm) & MASK64) == target:
                    yield pc
                break


def find_getter(kc: KernelCache, sections, target: int):
    """Find the unique `bti c; adrp x0; add x0, x0, #lo; ret` getter returning target."""
    getters = []
    for sec in sections:
        if sec['seg'] not in ('__TEXT_EXEC', '__TEXT') or not sec['backed']:
            continue
        data = kc.raw[sec['offset']:sec['offset'] + sec['size']]
        va0 = sec['va']
        n = len(data) // 4
        for i in range(n - 3):
            pc = va0 + i * 4
            adrp = decode_adrp(struct.unpack_from('<I', data, i * 4)[0], pc)
            if not adrp or adrp[0] != 0:
                continue
            add = decode_add_imm(struct.unpack_from('<I', data, (i + 1) * 4)[0])
            ret = struct.unpack_from('<I', data, (i + 2) * 4)[0]
            if not add or ret != 0xD65F03C0:
                continue
            rd, rn, imm = add
            if rd == rn == 0 and ((adrp[1] + imm) & MASK64) == target:
                start = pc
                if i > 0 and struct.unpack_from('<I', data, (i - 1) * 4)[0] == 0xD503245F:
                    start = pc - 4
                getters.append(start)
    return getters


def decode_stub_target(kc: KernelCache, stub_va: int):
    """Resolve an arm64e __auth_stub (adrp x17; add x17; ldr x16,[x17]; braa) to its GOT target VA."""
    w0 = kc.word(stub_va)
    adrp = decode_adrp(w0, stub_va)
    if not adrp:
        return None
    reg, page = adrp
    add = decode_add_imm(kc.word(stub_va + 4))
    if not add or add[0] != add[1] != reg:
        return None
    got = (page + add[2]) & MASK64
    ldr = decode_ldr_uimm(kc.word(stub_va + 8))
    if not ldr or ldr[1] != reg:
        return None
    got += ldr[2]
    raw = kc.qword(got)
    target = pointer_target(kc, raw)
    return target, got, raw


def stub_for_branch(kc: KernelCache, va: int):
    """Return stub VA for a `bti c; b <stub>` thunk at va."""
    if kc.word(va) != 0xD503245F:
        return None
    stub = decode_branch(kc.word(va + 4), va + 4, 0x14000000)
    return stub


def function_installs_vtable(kc: KernelCache, func_va: int, vtable_ap: int, max_words: int = 32) -> bool:
    """Check that a small function installs the given class vtable address point via adrp+add(es)+0x10."""
    words = []
    for i in range(max_words):
        w = kc.word(func_va + i * 4)
        words.append(w)
        if w == 0xD65F03C0:  # ret
            break
    for i, w in enumerate(words):
        adrp = decode_adrp(w, func_va + i * 4)
        if not adrp or adrp[0] != 16:
            continue
        reg, page = adrp
        total = page
        applied = 0
        for j in range(i + 1, min(i + 4, len(words))):
            add = decode_add_imm(words[j])
            if not add or add[0] != reg or add[1] != reg:
                break
            total = (total + add[2]) & MASK64
            applied += 1
            if total == vtable_ap and applied >= 1:
                return True
                break
    return False


def parse_sections_for_vtable(kc: KernelCache, sections):
    for sec in sections:
        if not sec['backed'] or sec['seg'] in ('__TEXT', '__TEXT_EXEC', '__LINKEDIT'):
            continue
        yield sec


def locate_vtable(kc: KernelCache, sections, getter_va: int, expected_len: int = VIRTUAL_ENTRIES,
                  require_trailing_zeros: bool = True):
    """Locate the vtable whose slot 7 holds getter_va, checking 168 slots and trailing 24 zero bytes."""
    pattern = struct.pack('<I', kc.fileoff(getter_va))
    candidates = []
    for sec in parse_sections_for_vtable(kc, sections):
        data = kc.raw[sec['offset']:sec['offset'] + sec['size']]
        start = 0
        while True:
            hit = data.find(pattern, start)
            if hit < 0:
                break
            start = hit + 1
            if hit % 8 or hit < 7 * 8:
                continue
            ap_fileoff = sec['offset'] + hit - 7 * 8
            if ap_fileoff < 8 or ap_fileoff + expected_len * 8 + 24 > len(kc.raw):
                continue
            qs = struct.unpack_from('<%dQ' % expected_len, kc.raw, ap_fileoff)
            if (qs[7] & MASK32) != kc.fileoff(getter_va):
                continue
            after = kc.raw[ap_fileoff + expected_len * 8: ap_fileoff + expected_len * 8 + 24]
            if require_trailing_zeros and any(after):
                continue
            candidates.append((kc.va(ap_fileoff), qs))
    return candidates


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--kernelcache', required=True, type=Path)
    ap.add_argument('--out', type=Path, default=Path(__file__).resolve().parent / 'data' / 'ioaccelerator-base-abi-d94ap.json')
    ap.add_argument('--allow-other-sha256', action='store_true', help='generate for an unverified kernelcache (testing only)')
    args = ap.parse_args()

    raw = args.kernelcache.read_bytes()
    sha = hashlib.sha256(raw).hexdigest()
    if sha != TARGET_KERNELCACHE_SHA256 and not args.allow_other_sha256:
        raise SystemExit('kernelcache sha256 %s does not match cupid profile %s' % (sha, TARGET_KERNELCACHE_SHA256))
    kc = KernelCache(raw)

    # 1. Exact class-name cstring inside IOGPUFamily __TEXT.
    name_vas = []
    for sec in kc.kext_sections:
        if sec['seg'] != '__TEXT' or not sec['backed']:
            continue
        data = kc.raw[sec['offset']:sec['offset'] + sec['size']]
        needle = CLASS_NAME + b'\0'
        pos = 0
        while True:
            i = data.find(needle, pos)
            if i < 0:
                break
            pos = i + 1
            if i > 0 and data[i - 1] != 0:
                continue
            name_vas.append(sec['va'] + i)
    if not name_vas:
        raise SystemExit('IOAcceleratorES cstring not found in %s __TEXT' % KEXEC_ID)

    # 2. Static initializer: references the class name, passes size 136 to OSMetaClass's constructor,
    # loads the superclass gMetaClass through a GOT entry, and targets a BSS metaclass object.
    nobits_kext = [s for s in kc.kext_sections if s['nobits']]
    exec_kext = [s for s in kc.kext_sections if s['seg'] == '__TEXT_EXEC' and s['backed']]
    statics = []
    super_gmeta_classes = set()
    for sec in exec_kext:
        data = kc.raw[sec['offset']:sec['offset'] + sec['size']]
        va0 = sec['va']
        n = len(data) // 4
        for name_va in name_vas:
            for ref_pc in scan_adrp_add_refs(kc, sec, name_va):
                i_ref = (ref_pc - va0) // 4
                lo, hi = max(0, i_ref - 16), min(n, i_ref + 24)
                window = struct.unpack_from('<%dI' % (hi - lo), data, lo * 4)
                has_size = any((decode_movz(w) or (None, 0))[0] == 3 and decode_movz(w)[1] == INSTANCE_BYTES for w in window)
                if not has_size:
                    continue
                # collect ADRP+ADD targets in the window that fall in kext NOBITS (gMetaClass)
                metas = []
                # The gMetaClass destination is set up immediately before the name/super/size call:
                # adrp xR, page; add xR, xR, #lo (..., mov x0, xR; mov w3, #0x88; bl OSMetaClass ctor).
                for k in range(max(lo, i_ref - 4), i_ref + 1):
                    pc = va0 + k * 4
                    w = struct.unpack_from('<I', data, k * 4)[0]
                    adrp = decode_adrp(w, pc)
                    if not adrp:
                        continue
                    reg, page = adrp
                    for j in range(k + 1, min(k + 5, i_ref + 1)):
                        add = decode_add_imm(struct.unpack_from('<I', data, j * 4)[0])
                        if not add:
                            break
                        if add[0] == add[1] == reg:
                            tgt = (page + add[2]) & MASK64
                            if any(s['va'] <= tgt < s['va'] + s['size'] for s in nobits_kext):
                                metas.append(tgt)
                            break
                # collect GOT-loaded superclass gMetaClass candidates (ADRP + LDR from same reg)
                gots = []
                for k in range(lo, hi):
                    pc = va0 + k * 4
                    w = struct.unpack_from('<I', data, k * 4)[0]
                    adrp = decode_adrp(w, pc)
                    if not adrp:
                        continue
                    reg, page = adrp
                    for j in range(k + 1, min(k + 5, hi)):
                        ldr = decode_ldr_uimm(struct.unpack_from('<I', data, j * 4)[0])
                        if not ldr:
                            continue
                        rt, rn, imm = ldr
                        if rn == reg:
                            q = kc.qword(page + imm)
                            tgt = pointer_target(kc, q)
                            if tgt and not (kc.kext['vmaddr'] <= tgt < kc.kext['vmaddr'] + 0x1000):
                                gots.append(tgt)
                            break
                for meta in set(metas):
                    statics.append((meta, ref_pc))
                    super_gmeta_classes.update(g for g in gots if g != meta)
    static_metas = sorted({m for m, _ in statics})
    if len(static_metas) != 1:
        raise SystemExit('expected one IOAcceleratorES gMetaClass static initializer, got %s' % [hex(m) for m in static_metas])
    metaclass = static_metas[0]
    if not super_gmeta_classes:
        raise SystemExit('could not read superclass gMetaClass from static initializer GOT load')
    # The superclass (IOService) gMetaClass is the GOT target outside the kext.
    kext_ranges = [(s['va'], s['va'] + s['size']) for s in kc.kext_sections]
    super_candidates = sorted(g for g in super_gmeta_classes
                              if not any(lo <= g < hi for lo, hi in kext_ranges))
    if not super_candidates:
        raise SystemExit('no superclass gMetaClass outside the kext')
    super_gmeta = super_candidates[0]

    # 3. Unique getMetaClass getter returning the BSS metaclass.
    getters = find_getter(kc, kc.kext_sections, metaclass)
    if len(getters) != 1:
        raise SystemExit('expected one getMetaClass getter returning %#x, got %s' % (metaclass, [hex(g) for g in getters]))
    getter_va = getters[0]

    # 4. Class vtable: slot 7 is getter_va.
    vtables = locate_vtable(kc, kc.kext_sections, getter_va)
    if len(vtables) != 1:
        raise SystemExit('expected one 168-entry IOAcceleratorES vtable, got %d' % len(vtables))
    vtable_ap, vtable_qs = vtables[0]

    # 5. IOService's own 168-entry vtable: the getter for super_gmeta lives in a core kernel section.
    io_getters = find_getter(kc, kc.main_sections, super_gmeta)
    io_vtables = []
    for g in io_getters:
        for ap, qs in locate_vtable(kc, kc.main_sections, g, require_trailing_zeros=False):
            diffs = [i for i, (a, b) in enumerate(zip(qs, vtable_qs)) if (a & MASK32) != (b & MASK32)]
            if diffs == [0, 1, 7]:
                io_vtables.append((ap, qs, g))
    if len(io_vtables) != 1:
        raise SystemExit('expected one IOService base vtable for gMetaClass %#x, got %d' % (super_gmeta, len(io_vtables)))
    ioservice_vtable_ap, ioservice_qs, ioservice_getter = io_vtables[0]
    diffs = [i for i, (a, b) in enumerate(zip(ioservice_qs, vtable_qs)) if (a & MASK32) != (b & MASK32)]
    if diffs != [0, 1, 7]:
        raise SystemExit('unexpected override slots: %s' % diffs)

    # 6. Destructor: slot 0 thunk tail-calls IOService::~IOService through the import stub; D2 is at slot0-8.
    slot0_va = pointer_target(kc, vtable_qs[0])
    slot1_va = pointer_target(kc, vtable_qs[1])
    d2_va = slot0_va - 8
    stub0 = stub_for_branch(kc, slot0_va)
    stub2 = stub_for_branch(kc, d2_va)
    if not stub0 or not stub2 or stub0 != stub2:
        raise SystemExit('slot 0 / non-deleting destructor thunks do not share an import stub')
    resolved = decode_stub_target(kc, stub2)
    if not resolved:
        raise SystemExit('cannot resolve IOService destructor import stub')
    io_dtor_target, _, _ = resolved
    io_slot0_va = pointer_target(kc, ioservice_qs[0])
    if kc.read(io_dtor_target, 16) != kc.read(io_slot0_va, 16):
        raise SystemExit('destructor stub target does not match IOService vtable slot 0 body')

    # 7. Constructors: two identical aliases that call IOService::IOService(const OSMetaClass*) via
    #    the import stub and store the signed class vtable address point.
    constructors = []
    constructor_target = None
    for sec in exec_kext:
        data = kc.raw[sec['offset']:sec['offset'] + sec['size']]
        va0 = sec['va']
        n = len(data) // 4
        for i in range(n - 3):
            pc = va0 + i * 4
            w = struct.unpack_from('<I', data, i * 4)[0]
            adrp = decode_adrp(w, pc)
            if not adrp or adrp[0] != 16:
                continue
            total = adrp[1]
            added = 0
            for j in range(i + 1, min(i + 4, n)):
                add = decode_add_imm(struct.unpack_from('<I', data, j * 4)[0])
                if not add or add[0] != 16 or add[1] != 16:
                    break
                total = (total + add[2]) & MASK64
                added += 1
                if added == 2 and total == vtable_ap:
                    # find a BL to the IOService constructor stub within the preceding 8 words
                    bl = None
                    for k in range(i - 1, max(-1, i - 10), -1):
                        tgt = decode_branch(struct.unpack_from('<I', data, k * 4)[0], va0 + k * 4, 0x94000000)
                        if tgt:
                            bl = tgt
                            break
                    if not bl:
                        break
                    res = decode_stub_target(kc, bl)
                    if not res:
                        break
                    ctor_target = res[0]
                    if function_installs_vtable(kc, ctor_target, ioservice_vtable_ap):
                        constructor_target = ctor_target
                        # function start: bti c before pacibsp / stp prologue
                        start = None
                        for k in range(i - 1, max(-1, i - 16), -1):
                            if struct.unpack_from('<I', data, k * 4)[0] == 0xD503245F:
                                nxt = struct.unpack_from('<I', data, (k + 1) * 4)[0]
                                if nxt == 0xD503237F or nxt == 0xA9BF7BFD:
                                    start = va0 + k * 4
                                    break
                        if start is not None:
                            constructors.append(start)
                    break
    constructors = sorted(set(constructors))
    if len(constructors) != 2:
        raise SystemExit('expected two protected constructor aliases, got %s' % [hex(c) for c in constructors])

    # 8. Collection slide: align the metaclass to the final 0xfffffff0_00000000 region.
    slide = ((0xFFFFFFF0 - (metaclass >> 32)) & MASK32) << 32
    entry_hashes = {hex(a): hashlib.sha256(kc.read(a, 32)).hexdigest() for a in (*constructors, d2_va, getter_va)}

    static_ref = statics[0][1]
    evidence = (
        'Stripped d94ap iOS 27 fileset kernelcache static derivation (LC_SYMTAB nsyms=0): '
        'IOGPUFamily static initializer referencing name at %#x passes "IOAcceleratorES" (%#x), '
        'superclass gMetaClass %#x (IOService, GOT-loaded) and size 0x88 to OSMetaClass ctor to '
        'construct gMetaClass %#x; getMetaClass %#x (adrp/add/ret) returns it; 168-entry vtable at %#x '
        '(symbol %#x, address point %#x) matches IOService vtable %#x at every slot except [0,1,7] and '
        'has 24 zero bytes after slot 167; slot0 destructor %#x, slot1 %#x, non-deleting destructor %#x '
        'tail-call IOService::~IOService via stub %#x; two constructors at %#x and %#x call '
        'IOService::IOService(OSMetaClass const*) (GOT target %#x) and store signed vptr %#x. '
        'collection_slide=0x%x puts the metaclass at the final kernel VA %#x.'
        % (
            static_ref, name_vas[0], super_gmeta, metaclass, getter_va,
            vtable_ap, vtable_ap - 0x10, vtable_ap, ioservice_vtable_ap,
            slot0_va, slot1_va, d2_va, stub2,
            constructors[0], constructors[1], constructor_target,
            vtable_ap, slide, metaclass + slide,
        )
    )

    record = {
        'kernelcache_sha256': sha,
        'collection_slide': hex(slide),
        'metaclass': hex(metaclass),
        'instance_bytes': INSTANCE_BYTES,
        'virtual_entries': VIRTUAL_ENTRIES,
        'operational_overrides': [],
        'metadata_overrides': [0, 1, 7],
        'protected_compatible_constructor_aliases': [hex(c) for c in constructors],
        'nondeleting_destructor': hex(d2_va),
        'get_meta_class': hex(getter_va),
        'vptr': hex(vtable_ap),
        'vtable_symbol': hex(vtable_ap - 0x10),
        'ioservice_vtable': hex(ioservice_vtable_ap),
        'ioservice_g_meta_class': hex(super_gmeta),
        'original_entry_sha256': entry_hashes,
        'evidence': evidence,
    }
    out = args.out if args.out.is_absolute() else Path.cwd() / args.out
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(record, indent=2) + '\n')
    print('PASS: wrote %s' % out)
    print('  metaclass %s, vtable %s, constructors %s, D2 %s, getter %s, slide %s'
          % (record['metaclass'], record['vptr'], record['protected_compatible_constructor_aliases'],
             record['nondeleting_destructor'], record['get_meta_class'], record['collection_slide']))


if __name__ == '__main__':
    main()