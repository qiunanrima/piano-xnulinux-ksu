#!/usr/bin/env bash
set -euo pipefail
ack_sha=f79a8f9ddb6e174b3279f3a3925edc2357efb0fa
config_sha=a6df98831da5208d7947c37e0608270aa58b3155677dfcfac587e75875821cb4
allow_sha=c0ae17919ff542a7d25e1b1b275f77ec258cf44f28fc8f02393774493bde4754
src="$PWD"
(
  cd ci/piano
  sha256sum -c patches.sha256
)
python3 - <<'PY_NL'
from pathlib import Path
for p in ('xnu-ko/xnu_main.c', 'xnu-ko/test/test.c', 'BUILD.bazel'):
    f = Path(p)
    f.write_bytes(f.read_bytes().replace(bytes((13,10)), bytes((10,))))
PY_NL
for patch in ci/piano/0001-* ci/piano/0002-* ci/piano/0003-*; do
  git apply --check "$patch"
  git apply "$patch"
done
dir="$RUNNER_TEMP/piano-gki"; mkdir -m 700 "$dir"
ack="$dir/ack"; out="$dir/out"
mkdir "$ack" "$out"
image_sha=1b38f400616f07b0f5f69b7e5acc5ff99259fca762bc2c4bcaa1245fccece153
prebuilt=https://android.googlesource.com/kernel/prebuilts/6.6/arm64/+/4fc4fc9930221fbce6f079648949be33f6e7f7e3
fetch_b64_checked() {
  curl --proto '=https' --proto-redir '=https' --tlsv1.2 --retry 2 --max-time 300 --fail --show-error --silent --location "$1" |
    base64 -d > "$3"
  printf '%s  %s\n' "$2" "$3" | sha256sum -c -
}
fetch_b64_checked "$prebuilt/kernel-6.6-gz?format=TEXT" "$image_sha" "$dir/Image.gz"
fetch_b64_checked "$prebuilt/abi_symbollist.raw?format=TEXT" "$allow_sha" "$out/abi_symbollist.raw"
git -C "$ack" init -q
git -C "$ack" remote add origin https://android.googlesource.com/kernel/common
git -C "$ack" fetch --depth=1 origin "$ack_sha"
git -C "$ack" checkout --detach FETCH_HEAD
test "$(git -C "$ack" rev-parse HEAD)" = "$ack_sha"
bash "$ack/scripts/extract-ikconfig" "$dir/Image.gz" > "$out/.config"
printf '%s  %s\n' "$config_sha" "$out/.config" | sha256sum -c -
check_config() {
  grep -qx 'CONFIG_ARM64_VA_BITS=39' "$out/.config"
  grep -qx 'CONFIG_ARM64_4K_PAGES=y' "$out/.config"
  grep -qx 'CONFIG_MODVERSIONS=y' "$out/.config"
  grep -qx 'CONFIG_MODULE_SIG_PROTECT=y' "$out/.config"
  grep -xE 'CONFIG_CFI(_CLANG)?=y' "$out/.config"
}
check_config
# Label this source rebuild as local CI, never as official Google/OEM build.
printf "%s\n" "-android15-8-piano-ci" > "$out/localversion.piano"
clang-18 --version
df -h "$dir"
make -C "$ack" O="$out" ARCH=arm64 LLVM=-18 olddefconfig
check_config
make -C "$ack" O="$out" ARCH=arm64 LLVM=-18 -j2 Image modules
test -s "$out/Module.symvers"
make -C "$src" KDIR="$out" ARCH=arm64 LLVM=-18 -j2 modules
rel="$(cat "$out/include/config/kernel.release")"
python3 scripts/android/verify-modules.py \
  --kernel-release "$rel" --config "$out/.config" \
  --kernel-symvers "$out/Module.symvers" --module-symvers "$src/Module.symvers" \
  --fki "$src/fki-ko/fki.ko" --xnu "$src/xnu-ko/xnu.ko"
mkdir "$dir/compile-evidence"
{
  printf 'ACK=%s\nKERNEL_RELEASE=%s\n' "$ack_sha" "$rel"
  clang-18 --version
  sha256sum "$src"/fki-ko/fki.ko "$src"/xnu-ko/xnu.ko "$out"/Module.symvers
} > "$dir/compile-evidence/manifest.txt"
cat "$dir/compile-evidence/manifest.txt"
printf '%s\n' 'GKI compile evidence only. No XNU Mach-O image or bootable package was built.'

