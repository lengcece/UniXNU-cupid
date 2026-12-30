#!/usr/bin/env bash
# Build the cupid touch HID bridge as a standalone launchd daemon plus the older backboardd
# dylib fallback, and pack them as an NGPUADD2 boot-payload addon.
#
# Primary route: the iOS 27 launchd service cache is authoritative, so the addon carries a
# modified /System/Library/xpc/launchd.plist whose com.apple.backboardd job has
# DYLD_INSERT_LIBRARIES=/private/var/ngpu/lib/libtouch.dylib. Kernel patch 0050 union-mounts
# /private/var/ngpu/xpc over /System/Library/xpc before launchd runs and the touch variant
# boots with launchd_unsecure_cache=1, making launchd_cache_loader accept the edited cache
# without a detached signature. The dylib then runs inside backboardd, the route zizhan proved
# for IOHID virtual-service creation. The standalone binary is packed for the next fallback.
set -euo pipefail
DEVICE=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
OUT=${1:-$DEVICE/build/cupid-touch-addon.bin}
WORK=$DEVICE/build/touch-addon
rm -rf "$WORK"; mkdir -p "$WORK"
SDK=$(xcrun --sdk iphoneos --show-sdk-path)

# Standalone daemon (primary path), started by the launchd cache job org.cupid.touchd.
xcrun --sdk iphoneos clang -target arm64e-apple-ios18.0 -isysroot "$SDK" -O2 -Wall -Wextra \
  -framework CoreFoundation -framework IOKit \
  "$DEVICE/userland/cupid-touchd.c" -o "$WORK/cupid-touchd"
codesign --force --sign - --pagesize 4096 --entitlements "$DEVICE/userland/cupid-touchd.entitlements" "$WORK/cupid-touchd"
codesign --verify --strict "$WORK/cupid-touchd"

# Injected dylib (runs inside arm64e backboardd). Build the native arm64e slice with
# iOS 27's normal chained-fixups linker output: xNekom's working iOS 27.2 touch dylib is
# a normal arm64e chained-fixups binary injected by the kernel, and kernel-env injection
# has not yet been tested with an arm64e slice on cupid (0054 used an arm64 slice, which
# AMFI allowed but whose constructor stayed at the kernel -20 marker). The arm64 slice
# is kept only as an explicit diagnostic fallback (it cannot run in arm64e backboardd).
DYLIB_ARCH=${CUPID_TOUCH_DYLIB_ARCH:-arm64e}
if [ "$DYLIB_ARCH" = "arm64" ]; then
  xcrun --sdk iphoneos clang -target ${DYLIB_ARCH}-apple-ios18.0 -isysroot "$SDK" -O2 -Wall -Wextra \
    -dynamiclib -DCUPID_TOUCH_DYLIB -Wl,-no_fixup_chains \
    -framework CoreFoundation -framework IOKit \
    "$DEVICE/userland/cupid-touchd.c" -o "$WORK/libtouch.dylib"
else
  xcrun --sdk iphoneos clang -target ${DYLIB_ARCH}-apple-ios18.0 -isysroot "$SDK" -O2 -Wall -Wextra \
    -dynamiclib -DCUPID_TOUCH_DYLIB \
    -framework CoreFoundation -framework IOKit \
    "$DEVICE/userland/cupid-touchd.c" -o "$WORK/libtouch.dylib"
fi
xcrun otool -l "$WORK/libtouch.dylib" > "$WORK/libtouch.loads"
if [ "$DYLIB_ARCH" = "arm64" ]; then
  grep -q 'sectname __mod_init_func' "$WORK/libtouch.loads" || {
    echo "build-touch-addon: arm64 libtouch.dylib has no classic __mod_init_func" >&2; exit 1; }
  if grep -q 'LC_DYLD_CHAINED_FIXUPS' "$WORK/libtouch.loads"; then
    echo "build-touch-addon: arm64 libtouch.dylib still has LC_DYLD_CHAINED_FIXUPS" >&2; exit 1
  fi
else
  grep -Eq 'sectname __(mod_init_func|init_offsets)' "$WORK/libtouch.loads" || {
    echo "build-touch-addon: $DYLIB_ARCH libtouch.dylib has no constructor section" >&2; exit 1; }
  # otool -hv prints cputype/cpusubtype numerically (it does not print the string
  # "ARM64E"), so verify the Mach-O header directly: CPU_TYPE_ARM64 (0x0100000c)
  # with CPU_SUBTYPE_ARM64E (2 in the low 24 bits).
  python3 - "$WORK/libtouch.dylib" <<'PY'
import struct, sys
b = open(sys.argv[1], 'rb').read(16)
magic, cputype, cpusubtype = struct.unpack_from('<Iii', b, 0)
sub = cpusubtype & 0x00ffffff
print(f'libtouch.dylib Mach-O magic=0x{magic:08x} cputype=0x{cputype:x} cpusubtype=0x{sub:x}')
if magic != 0xfeedfacf or cputype != 0x0100000c or sub != 2:
    sys.exit('libtouch.dylib is not arm64e (expected cpu 0x100000c subtype 2)')
PY
fi
# The injected dylib runs inside backboardd, which already owns the HID entitlements;
# pong signs its injected UI dylib without a separate entitlement blob.
codesign --force --sign - --pagesize 4096 "$WORK/libtouch.dylib"
codesign --verify --strict "$WORK/libtouch.dylib"

# Add DYLD_INSERT_LIBRARIES to the cached com.apple.backboardd job. launchd builds the job
# environment straight from this cache, so the touch dylib is loaded in-process regardless of
# how backboardd is spawned (the kernel 0049 exec-path hook stays available but is not needed).
python3 - "$DEVICE/userland/ios27-launchd-cache.plist.gz" "$WORK/launchd.plist" <<'PY'
import gzip, plistlib, sys
base = plistlib.loads(gzip.open(sys.argv[1], 'rb').read())
jobs = base['LaunchDaemons']
matches = [j for j in jobs.values() if j.get('Label') == 'com.apple.backboardd']
assert len(matches) == 1, 'expected exactly one cached backboardd job, found %d' % len(matches)
env = matches[0].setdefault('EnvironmentVariables', {})
assert 'DYLD_INSERT_LIBRARIES' not in env, 'backboardd job already has DYLD_INSERT_LIBRARIES'
env['DYLD_INSERT_LIBRARIES'] = '/private/var/ngpu/lib/libtouch.dylib'
data = plistlib.dumps(base, fmt=plistlib.FMT_BINARY, sort_keys=False)
open(sys.argv[2], 'wb').write(data)
check = plistlib.loads(data)
assert check['VersionNumber'] == 7 and len(check['LaunchDaemons']) == 729
job = next(j for j in check['LaunchDaemons'].values() if j.get('Label') == 'com.apple.backboardd')
assert job['EnvironmentVariables']['DYLD_INSERT_LIBRARIES'] == '/private/var/ngpu/lib/libtouch.dylib'
print('launchd cache: %d bytes, backboardd DYLD_INSERT_LIBRARIES=/private/var/ngpu/lib/libtouch.dylib' % len(data))
PY

python3 - "$OUT" "$WORK" <<'PY'
import struct, sys, zlib
from pathlib import Path
out, work = Path(sys.argv[1]), Path(sys.argv[2])
files = [
    ('bin/cupid-touchd', 0o755, (work / 'cupid-touchd').read_bytes()),
    ('xpc/launchd.plist', 0o644, (work / 'launchd.plist').read_bytes()),
    ('lib/libtouch.dylib', 0o755, (work / 'libtouch.dylib').read_bytes()),
]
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