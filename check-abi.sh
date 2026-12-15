#!/usr/bin/env bash
set -euo pipefail
xcodebuild -version
xcrun --sdk iphoneos --show-sdk-version
cc="$(xcrun --find clang)"
ld="$(xcrun --find ld-classic || xcrun --find ld)"
"$cc" --version
"$ld" -v
cd "$(mktemp -d)"
cat > tiny.s <<'EOF'
.section __TEXT,__text,regular,pure_instructions
.globl _fixture_start
.p2align 2
_fixture_start:
  ret
.section __DATA,__data
.globl _fixture_pointer
.p2align 3
_fixture_pointer:
  .quad _fixture_start
EOF
"$cc" -target arm64e-apple-ios17.0 -c tiny.s -o user.o
"$cc" -target arm64e-apple-ios17.0 -mkernel -c tiny.s -o kernel.o
cat > verify.py <<'PY'
import struct, sys
from pathlib import Path
p = Path(sys.argv[1])
d = p.read_bytes()
magic, cpu, sub, typ, n = struct.unpack_from('<5I', d)
assert (magic, cpu, sub & 0xffffff) == (0xfeedfacf, 0x100000c, 2)
print(f"{p.name}: subtype={sub:#010x} versioned={bool(sub & 0x80000000)} kernel_abi={bool(sub & 0x40000000)} abi_version={(sub >> 24) & 15}")
if len(sys.argv) == 2: sys.exit(0)
j=32
segments = {}
starts = None
for i in range(n):
    cmd,siz=struct.unpack_from('<II',d,j)
    if cmd == 0x19:
        name = d[j+8:j+24].split(bytes(1))[0].decode()
        segments[name] = struct.unpack_from('<Q',d,j+24)[0]
        for t in range(struct.unpack_from('<I',d,j+64)[0]):
            b=j+72+80*t
            if name == "__TEXT" and d[b:b+16].split(bytes(1))[0] == b"__thread_starts":
                sz,off=struct.unpack_from('<QI',d,b+40)
                starts=d[off:off+sz]
    j+=siz
assert segments['__TEXT']==0x100000000 and segments['__DATA']==0x100008000
assert starts is not None and len(starts)>=8
print(f"segments={segments} thread_starts_bytes={len(starts)} payload={starts.hex()}")
PY
python3 verify.py user.o
python3 verify.py kernel.o
status=0
"$ld" -fatal_warnings -arch arm64e -preload -Z -platform_version ios 17.0 17.0 -e _fixture_start -segaddr __TEXT 0x100000000 -segaddr __DATA 0x100008000 -threaded_starts_section -o kernel.macho kernel.o || status=$?
echo "APPLE_STRICT_LINK_STATUS=$status"
test "$status" = 0
python3 verify.py kernel.macho inspect-layout
shasum -a 256 user.o kernel.o kernel.macho
