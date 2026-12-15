#!/usr/bin/env bash
set -euo pipefail
root="$PWD"
work="$RUNNER_TEMP/piano-xnu-tu"
mkdir -m 700 "$work"
sha=ac9718fb1af618d5ce8678d0dc6e8a58f252216f
src="$work/xnu-$sha"
archive="$work/apple-xnu.tar.gz"
curl --fail --location --proto '=https' --proto-redir '=https' --max-time 90 -o "$archive" "https://codeload.github.com/apple-oss-distributions/xnu/tar.gz/$sha"
printf '%s  %s\n' 577f4a220304296332e28c802779e7b5e6a27a46812315aacf61c0269a03e12a "$archive" | sha256sum -c -
tar --extract --gzip --file "$archive" --directory "$work" --no-same-owner --no-same-permissions
cd "$root"
sha256sum -c inputs.sha256
git -C "$src" apply --check "$root/source-tu-compat.patch"
git -C "$src" apply "$root/source-tu-compat.patch"
git -C "$src" apply --check "$root/0024-linux64-bound-mode2-boot-pages.patch"
git -C "$src" apply "$root/0024-linux64-bound-mode2-boot-pages.patch"
grep -F 'linux64_m2_boot_v1' "$src/osfmk/arm64/arm_vm_init.c" | head -1
! grep -Eq 'k27_amfi_page_shift|guarded && !linux64_hook' "$src/osfmk/arm64/arm_vm_init.c"
heads="$src/EXTERNAL_HEADERS/linux64"; mkdir -p "$heads"
cp "$root/linux64_m2_boot.h" "$heads/"
header_pin=https://raw.githubusercontent.com/qiunanrima/piano-xnulinux-ksu/526a101e80aad3344e8a1fd1e1fd4c196d444070/xnu-patches/include
curl --fail --silent --show-error --proto '=https' --max-time 45 -o "$heads/linux64.h" "$header_pin/linux64.h"
curl --fail --silent --show-error --proto '=https' --max-time 45 -o "$heads/linux64_abi.h" "$header_pin/linux64_abi.h"
(
 cd "$heads"
 printf '%s\n' 'ce263aff70a52cd8a7b57351a73a27d03a9f9351bec64cac3f01228f968f2be5  linux64.h' \
   '4dca319ef159de2f8b63ecf5a9c5c7110bd8e39ca2182cfa98592d6242e7b8b3  linux64_abi.h' | sha256sum -c -
)
objroot="$work/obj"
gen="$objroot/SETUP/config"
out="$objroot/DEVELOPMENT"
mkdir -p "$gen" "$out"
configure() (
  set -e
  cd "$gen"
  setup="$src/SETUP/config"
  bison -y -d -o parser.c "$setup/parser.y"
  flex --header-file=lexer.yy.h -o lexer.yy.c "$setup/lexer.l"
  gcc -std=gnu11 -D_GNU_SOURCE -DYY_NO_INPUT -I"$setup" -I. \
    "$setup/externs.c" "$setup/main.c" "$setup/mkheaders.c" "$setup/mkioconf.c" \
    "$setup/mkmakefile.c" "$setup/openp.c" "$setup/searchp.c" lexer.yy.c parser.c -o config
  export OBJROOT="$objroot" SRCROOT="$src" SOURCE="$src/osfmk/conf"
  cd "$out"
  tcsh -f "$setup/doconf" -c -cpu arm64 -soc vmapple -platform MacOSX \
    -d "$out" -s "$src/osfmk/conf" -m "$src/config" DEVELOPMENT
  test -s "$out/mach_kdp.h"
  test -s "$out/meta_features.h"
  echo 'Generated mach_kdp.h through upstream config; not a stand-in.'
)
set +e
configure 2>&1 | tee "$work/configure.log"
generator_status="${PIPESTATUS[0]}"
set -e
echo "CONFIG_GENERATOR_EXIT=$generator_status"
clang-19 --version
# Exact namespace export in Apple san/memory/Makefile.
exports="$objroot/exported"
mkdir -p "$exports/san"
for name in kasan.h kasan-classic.h kasan-tbi.h ubsan_minimal.h memintrinsics.h; do
  install -m 644 "$src/san/memory/$name" "$exports/san/$name"
done
# Read the exact upstream config generator output; do not evaluate shell/Make text.
python3 - "$out/Makefile" "$work/defines.nul" <<'PY'
import pathlib, re, shlex, sys
makefile = pathlib.Path(sys.argv[1]).read_text()
line = next((x.partition('=')[2] for x in makefile.splitlines()
             if x.startswith('export CONFIG_DEFINES ')), '')
assert line, "Generated Makefile has no CONFIG_DEFINES"
args = shlex.split(line, posix=True)
assert args and all(re.fullmatch(r'-D[A-Za-z_][A-Za-z0-9_]*(?:=.*)?', a) for a in args)
assert any(a.startswith('-DCONFIG_SCHED_TIMESHARE_CORE') for a in args), "Official VMAPPLE MacOSX config did not select expected scheduler"
pathlib.Path(sys.argv[2]).write_bytes(b''.join(a.encode() + b'\0' for a in args))
PY
mapfile -d '' config_defines < "$work/defines.nul"
printf 'Apple-generated CONFIG_DEFINES: %s arguments\n' "${#config_defines[@]}"
for name in kcov.h kcov_data.h kcov_ksancov.h kcov_ksancov_data.h kcov_stksz.h kcov_stksz_data.h; do
  install -m 644 "$src/san/coverage/$name" "$exports/san/$name"
done
set +e
clang-19 --target=arm64e-apple-macosx15.0 -march=armv8.5a+sme2 -std=gnu11 -ffreestanding -nostdlibinc \
  -DKERNEL -DKERNEL_PRIVATE -DXNU_KERNEL_PRIVATE -DMACH_KERNEL_PRIVATE -DPRIVATE \
  "${config_defines[@]}" -DDEVELOPMENT=1 -DDEBUG=0 -DARM64_BOARD_CONFIG_VMAPPLE -DXNU_PLATFORM_MacOSX -DXNU_TARGET_OS_OSX -DMACH_KERNEL -include "$out/meta_features.h" \
  -I"$out" -I"$src" -I"$src/osfmk" -I"$src/bsd" -I"$src/pexpert" \
  -I"$src/libkern" -I"$src/iokit" -I"$src/EXTERNAL_HEADERS" -I"$src/osfmk/libsa" -I"$exports" \
  -c "$src/osfmk/arm64/arm_vm_init.c" -o "$work/arm_vm_init.o"
compile_status=$?
set -e
echo "CLANG_EXIT=$compile_status"
test "$generator_status" = 0
test "$compile_status" = 0
test -s "$work/arm_vm_init.o"
llvm-nm-19 "$work/arm_vm_init.o" | grep -E '_linux64_m2_boot_v1$'
sha256sum "$work/arm_vm_init.o"
echo 'Actual XNU DEVELOPMENT translation unit compiled; no full kernel, no boot result.'

