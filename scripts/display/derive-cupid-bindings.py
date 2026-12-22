#!/usr/bin/env python3
"""Emit the cupid IOMobileFramebufferLegacy binding header from the reviewed ABI fixture.

The vtable binder is not ours to rewrite: UniXNU-sheng already solves the hard part, declaring
every original slot under a name whose ptrauth discriminator equals that slot's diversity. Only the
trivial parts are sheng's: the fixture it reads, the arch guard it enforces, and the whole-machine
driver assembly that follows the header (kits/sheng probes, USB/XHCI ABI, build-sheng-source-drivers).

So take the head of that builder -- up to and including the write of OriginalLegacyFramebufferABI.h --
and point it at the cupid fixture. The sheng source is pinned by hash: if upstream changes the binder,
this refuses to run instead of silently emitting a different header.
"""
import hashlib
import os
from pathlib import Path
import sys
import urllib.request

SHENG = {'url': 'https://raw.githubusercontent.com/UniXNU/UniXNU-sheng/34d454f1d52e022dfb23951dfd33bae2123e306d/scripts/build-gop-legacy-display-27.py',
         'sha256': '809fe8fe6b4830730f7a2f52955fbc1aa2ff7f3fe4bbb54eda12ffe1dea4746f'}
FIRST, LAST = 'import argparse', "write_text(header)"

root = Path(__file__).resolve().parents[2]
cache = root / '.cache/sheng-display-builder.py'
if cache.exists():
    source = cache.read_text()
else:
    source = urllib.request.urlopen(SHENG['url'], timeout=60).read().decode()
got = hashlib.sha256(source.encode()).hexdigest()
if got != SHENG['sha256']:
    sys.exit(f'UniXNU-sheng builder changed: {got}. Re-review the binder before bumping the pin.')
lines = source.splitlines(True)
start = next(i for i, line in enumerate(lines) if line.startswith(FIRST))
end = next(i for i, line in enumerate(lines) if LAST in line) + 1
kept = []
for line in lines[start:end]:
    if line.startswith('from kernel_target import'):
        kept.append("ARCH, IOS_VERSION = 'arm64e', '27.0.1'\n")
    elif line.startswith('if ARCH !=') or line.startswith("    raise SystemExit('This Legacy"):
        continue
    elif line.startswith("sys.path.insert(0, str(ROOT / 'kits/XnuPrelink'))"):
        kept.append("ABI_PATH = Path(os.environ.get('CUPID_DISPLAY_ABI') or\n"
                    "               ROOT / 'scripts/display/legacy-display-cupid-24A446.json')\n")
    elif line.startswith('ABI_PATH = Path(__file__)'):
        continue
    elif line.startswith('MACOS = '):
        kept.append('MACOS = False\n')
    else:
        kept.append(line)
program = ''.join(kept)
program = program.replace("ROOT = Path(__file__).resolve().parents[1]",
                          "ROOT = Path(os.environ['CUPID_ROOT']).resolve()")
program = program.replace("OUT = ROOT / 'build/native-legacy-display'",
                          "OUT = Path(os.environ.get('CUPID_DISPLAY_OUT') or ROOT / 'build/cupid-legacy-display')")
program = program.replace('Opaque ABI storage for the original iPadOS 27 (24A446) class',
                          'Opaque ABI storage for the original iOS 27.0.1 (24A446) class on cupid')
generated = root / 'build/cupid-legacy-display' / 'binder.py'
generated.parent.mkdir(parents=True, exist_ok=True)
generated.write_text(program)
sys.path.insert(0, str(root / 'scripts/display'))
os.environ['CUPID_ROOT'] = str(root)
os.execv(sys.executable, [sys.executable, str(generated)])
