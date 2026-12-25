#!/usr/bin/env bash
# Build cupid-touchd for iPhoneOS and pack it as an NGPUADD2 boot-payload addon.
# The daemon lands in /private/var/ngpu/bin, its launchd job in /private/var/ngpu/daemons
# (the kernel's native_gpu_addon_prepare mounts that over /System/Library/LaunchDaemons).
set -euo pipefail
DEVICE=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
OUT=${1:-$DEVICE/build/cupid-touch-addon.bin}
WORK=$DEVICE/build/touch-addon
rm -rf "$WORK"; mkdir -p "$WORK"
SDK=$(xcrun --sdk iphoneos --show-sdk-path)
xcrun --sdk iphoneos clang -target arm64-apple-ios18.0 -isysroot "$SDK" -O2 -Wall -Wextra \
  -framework CoreFoundation -framework IOKit \
  "$DEVICE/userland/cupid-touchd.c" -o "$WORK/cupid-touchd"
codesign --force --sign - --pagesize 4096 --entitlements "$DEVICE/userland/cupid-touchd.entitlements" "$WORK/cupid-touchd"
codesign --verify --strict "$WORK/cupid-touchd"
python3 - "$OUT" "$WORK/cupid-touchd" <<'PY'
import plistlib, struct, sys, zlib
from pathlib import Path
out, binary = Path(sys.argv[1]), Path(sys.argv[2])
job = dict(Label='org.cupid.touchd', ProgramArguments=['/private/var/ngpu/bin/cupid-touchd'],
           RunAtLoad=True, KeepAlive=True, UserName='root', ProcessType='Interactive',
           StandardOutPath='/private/var/ngpu/touchd.out', StandardErrorPath='/private/var/ngpu/touchd.err')
files = [('bin/cupid-touchd', 0o755, binary.read_bytes()),
         ('daemons/org.cupid.touchd.plist', 0o644, plistlib.dumps(job, fmt=plistlib.FMT_XML))]
def pad(b): return b + bytes(-len(b) % 8)
body = b''
for name, mode, data in files:
    raw = name.encode() + b'\0'
    packed = zlib.compress(data, 9)
    body += struct.pack('<IIQQ', len(raw), mode, len(data), len(packed)) + pad(raw) + pad(packed)
blob = b'NGPUADD2' + struct.pack('<IIQ', len(files), 0, 24 + len(body)) + body
out.write_bytes(blob)
print(f'{out}: {len(files)} files, {len(blob)} bytes')
PY
