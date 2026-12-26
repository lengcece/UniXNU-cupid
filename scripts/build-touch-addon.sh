#!/usr/bin/env bash
# Build the cupid touch HID bridge as an iPhoneOS dylib and pack it as an NGPUADD2 boot-payload addon.
# Kernel 0049 injects /private/var/ngpu/lib/libtouch.dylib into backboardd through
# DYLD_INSERT_LIBRARIES (boot-arg cupid_touch_inject=1); launchd extra LaunchDaemons plists are not
# used because iOS 27's service cache ignores file-only jobs.
set -euo pipefail
DEVICE=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
OUT=${1:-$DEVICE/build/cupid-touch-addon.bin}
WORK=$DEVICE/build/touch-addon
rm -rf "$WORK"; mkdir -p "$WORK"
SDK=$(xcrun --sdk iphoneos --show-sdk-path)
xcrun --sdk iphoneos clang -target arm64-apple-ios18.0 -isysroot "$SDK" -O2 -Wall -Wextra \
  -dynamiclib -DCUPID_TOUCH_DYLIB \
  -framework CoreFoundation -framework IOKit \
  "$DEVICE/userland/cupid-touchd.c" -o "$WORK/libtouch.dylib"
codesign --force --sign - --pagesize 4096 --entitlements "$DEVICE/userland/cupid-touchd.entitlements" "$WORK/libtouch.dylib"
codesign --verify --strict "$WORK/libtouch.dylib"
python3 - "$OUT" "$WORK/libtouch.dylib" <<'PY'
import struct, sys, zlib
from pathlib import Path
out, binary = Path(sys.argv[1]), Path(sys.argv[2])
files = [('lib/libtouch.dylib', 0o755, binary.read_bytes())]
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