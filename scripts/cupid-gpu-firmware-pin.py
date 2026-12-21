#!/usr/bin/env python3
"""Re-pin package/adreno/Gts8GmuSource.h's GMU firmware checksum to cupid's own gmu_gen70000.bin.

Gts8Gmu.c verifies the GMU image's SHA-256 against sheng_gmu_firmware_sha256[] and its length against
SHENG_GMU_FIRMWARE_BYTES (57272 in gts8wifi, from the Galaxy Tab S8's /vendor/firmware/gmu_gen70000.bin).
Xiaomi's SM8450 firmware may ship the same file or a different build: run this once with cupid's blob before
building with CUPID_GPU_FIRMWARE_EXTERNAL=0.

Usage: python3 scripts/cupid-gpu-firmware-pin.py [gmu_gen70000.bin]   (default $CUPID_GPU_FIRMWARE or ~/cupid-fw/gpu)
"""
import hashlib
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
header = next(iter(sorted(ROOT.glob('kits/*/adreno/Gts8GmuSource.h'))), ROOT / 'package/adreno/Gts8GmuSource.h')
if len(sys.argv) > 1:
    image = Path(sys.argv[1])
else:
    image = Path(os.environ.get('CUPID_GPU_FIRMWARE', str(Path.home() / 'cupid-fw/gpu'))) / 'gmu_gen70000.bin'
if not image.is_file():
    sys.exit('missing %s' % image)
blob = image.read_bytes()
digest = hashlib.sha256(blob).hexdigest()
text = header.read_text()
new_bytes, n1 = re.subn(r'#define SHENG_GMU_FIRMWARE_BYTES \d+u', '#define SHENG_GMU_FIRMWARE_BYTES %du' % len(blob), text)
rows = ',\n'.join('    ' + ','.join('0x%02x' % b for b in bytes.fromhex(digest)[i:i + 16]) for i in range(0, 32, 16))
new_text, n2 = re.subn(r'(static const uint8_t sheng_gmu_firmware_sha256\[32\]=\{\n).*?(\};)',
                       lambda m: m.group(1) + rows + m.group(2), new_bytes, flags=re.S)
if n1 != 1 or n2 != 1:
    sys.exit('Gts8GmuSource.h layout not recognised (%d, %d)' % (n1, n2))
header.write_text(new_text)
print('%s: bytes=%d sha256=%s -> %s' % (image, len(blob), digest, header))