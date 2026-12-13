#!/usr/bin/env python3
"""Reject a kernel image whose text segment is not 4-byte coherent.

A Mach-O text segment must map file bytes onto its vmaddr without displacement:
every AArch64 instruction is 4 bytes, so `ret`/`bti`/`nop` inside __TEXT_EXEC have to
land on 4-byte boundaries.  A single inserted or dropped byte anywhere in the build
pipeline shows up as a shifted alignment residue, and the kernel entry then lands in
the middle of an instruction (UEFI reports an undefined instruction before the kernel
ever runs).

Usage:
  verify-kernel-image.py [--native PATH] [--report-only] KERNEL [KERNEL...]

The positional kernels are the packaged images and decide the exit status; --native
adds a report-only check of the pre-prelink executable, so one build log shows whether
the displacement is already in the XNU link or only in the packaging.
"""
import argparse
import json
import struct
import sys

LC_SEGMENT_64 = 0x19
LC_UNIXTHREAD = 0x5
MH_MAGIC_64 = 0xFEEDFACF
TEXT = b'__TEXT_EXEC'
PATTERNS = (b'\xc0\x03\x5f\xd6', b'\x5f\x24\x03\xd5', b'\x1f\x20\x03\xd5')  # ret, bti, nop
WINDOW = 1 << 20


def segments(data):
    magic, _, _, _, ncmds = struct.unpack_from('<IiiII', data, 0)
    if magic != MH_MAGIC_64:
        raise SystemExit('not a 64-bit Mach-O')
    out, pc, offset = [], None, 32
    for _ in range(ncmds):
        cmd, size = struct.unpack_from('<II', data, offset)
        if cmd == LC_SEGMENT_64:
            name = data[offset + 8:offset + 24].split(b'\0')[0]
            vmaddr, vmsize, fileoff, filesize = struct.unpack_from('<QQQQ', data, offset + 24)
            out.append({'name': name.decode('ascii', 'replace'), 'va': vmaddr, 'vmsize': vmsize,
                        'fileoff': fileoff, 'filesize': filesize, 'raw': name})
        elif cmd == LC_UNIXTHREAD:
            pc = struct.unpack_from('<Q', data, offset + 16 + 32 * 8)[0]
        offset += size
    return out, pc


def census(data, start, length):
    """Best alignment residue per 1 MiB window, plus totals per residue.

    Every byte position is tried, so a window displaced by 1-3 bytes shows up at that
    residue instead of silently disappearing.
    """
    spans, totals = [], [0, 0, 0, 0]
    for base in range(0, length, WINDOW):
        chunk = data[start + base:start + min(base + WINDOW, length)]
        counts = [0, 0, 0, 0]
        for pattern in PATTERNS:
            at = chunk.find(pattern)
            while at >= 0:
                counts[at % 4] += 1
                at = chunk.find(pattern, at + 1)
        for i in range(4):
            totals[i] += counts[i]
        hit = max(range(4), key=lambda i: counts[i])
        spans.append({'at': base, 'residue': hit if counts[hit] else None,
                      'count': counts[hit], 'counts': counts,
                      'shift': (4 - hit) % 4 if counts[hit] else None})
    return spans, totals


def check(path):
    data = open(path, 'rb').read()
    segs, pc = segments(data)
    text = next((s for s in segs if s['raw'] == TEXT), None)
    if text is None or not text['filesize']:
        raise SystemExit(f'{path}: no file-backed __TEXT_EXEC')
    spans, totals = census(data, text['fileoff'], text['filesize'])
    entry = None
    if pc is not None and text['va'] <= pc < text['va'] + text['filesize']:
        at = text['fileoff'] + (pc - text['va'])
        word = struct.unpack_from('<I', data, at)[0]
        entry = {'va': pc, 'fileoff': at, 'word': word,
                 'branch': (word >> 26) == 0b000101 or (word & 0x7c000000) == 0x14000000}
    voted = sum(totals)
    dominant = max(totals) / voted if voted else 0.0
    shifted = [s for s in spans if s['residue'] not in (0, None)]
    clean = not shifted and dominant >= 0.99 and bool(entry and entry['branch'])
    return {'file': path, 'size': len(data), 'entry': entry, 'dominant': round(dominant, 4),
            'text': {'va': text['va'], 'fileoff': text['fileoff'], 'filesize': text['filesize']},
            'residues': totals, 'clean': clean, 'shifted_windows': len(shifted),
            'windows': len(spans), 'spans': spans,
            'tail_padding': len(data) - max(s['fileoff'] + s['filesize'] for s in segs if s['filesize'])}


def show(report):
    text, entry = report['text'], report['entry']
    print(f"== {report['file']}  ({report['size']} bytes)")
    print(f"   text va={text['va']:#x} fileoff={text['fileoff']:#x} size={text['filesize']:#x}")
    if entry:
        print(f"   entry va={entry['va']:#x} fileoff={entry['fileoff']:#x} "
              f"word={entry['word']:#010x} {'branch' if entry['branch'] else 'NOT A BRANCH'}")
    else:
        print('   entry not inside __TEXT_EXEC')
    print('   residues: ' + ' '.join(f'+{i}={n}' for i, n in enumerate(report['residues']))
          + f"  dominant={report['dominant']:.2%}")
    for span in report['spans']:
        if span['residue']:
            print(f"   window {span['at']:#010x} best +{span['residue']} x{span['count']} "
                  f"shift {span['shift']} counts={span['counts']}")
    print('   ' + ('OK: 4-byte coherent, entry branches' if report['clean']
                   else 'FAIL: text is displaced or the entry is not a branch'))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('kernels', nargs='+')
    ap.add_argument('--native', help='pre-prelink executable; reported, never decides the status')
    ap.add_argument('--json', help='write every report to this path')
    ap.add_argument('--report-only', action='store_true')
    args = ap.parse_args()

    reports = [check(path) for path in args.kernels]
    native = None
    if args.native:
        try:
            native = check(args.native)
        except (SystemExit, OSError, struct.error) as error:
            print(f'== {args.native}: not checked ({error})')
    for report in reports + ([native] if native else []):
        show(report)
        print()
    if args.json:
        open(args.json, 'w').write(json.dumps({'kernels': reports, 'native': native}, indent=1) + '\n')
    if native:
        print('native:', 'clean' if native['clean'] else 'DISPLACED — the XNU link is already wrong')
    bad = [r for r in reports if not r['clean']]
    if bad:
        print('VERDICT: FAIL — ' + ', '.join(r['file'] for r in bad))
        return 0 if args.report_only else 1
    print('VERDICT: OK')
    return 0


if __name__ == '__main__':
    sys.exit(main())
