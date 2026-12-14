<!-- SPDX-License-Identifier: GPL-2.0-only -->
# Android 15 GKI 6.6 on arm64 with 4K pages

The Kleaf target builds two external modules in one Kbuild invocation. A single modpost sees the ordinary
exports of `fki.ko` (GPL) and the imports of `xnu.ko` (Proprietary). Ubuntu builds can still use the individual module Makefiles.

**The full XNU boot path (`mode=3`) is blocked on the Xiaomi Pad 8 Pro configuration below.**
The native backend expects a four-level kernel page table. The tablet uses three levels and Linux can allocate
vmalloc addresses in XNU's fixed kernel window. An empty slot can be allocated later. FKI returns
`-EOPNOTSUPP` from `fki_window_l1` on this layout before walking the table. The loader checks the image's
window before requesting contiguous RAM, then queries it again before installing a mapping. Supporting this layout requires
a host-owned reservation for the window or a different address-space backend, plus a compatible user address
space at world switch. Building a module alone cannot provide that reservation.

The four-level path also rejects a host with Stage-1 Permission Indirection enabled
(`ARM64_HAS_S1PIE`). The fixed foreign mapping format and XNU's own descriptors require direct
permission encoding and do not support the host's PIE permission encoding. `fki_window_l1` returns
`-EOPNOTSUPP` with an S1PIE diagnostic before reading TTBR1 or walking a translation table; the loader's
initial window check therefore fails before requesting contiguous RAM for mode 3. This is independent
of the VA39 restriction: a 4K, VA48, four-level host can still be unsupported because it enables S1PIE.
The check uses the Linux capability without reading optional permission-indirection registers and is
compiled out when the kernel headers do not define `ARM64_HAS_S1PIE`, including Android 6.6 headers.
It adds no external symbol requirement there. CFI and other protections remain enabled; no descriptor
or world-switch workaround is applied.

In arm64 QEMU with Ubuntu `7.0.0-44-generic`, a 4K VA48 host with S1PIE enabled previously faulted
on the first write in `macho_copy`. With the check in place the same guest on the `max` CPU refused
mode 3 with `-95` and unloaded cleanly. On the Cortex-A710 CPU model without S1PIE, that Ubuntu
kernel reached a PureDarwin shell. See the RAM root test below for its scope.

## Xiaomi Pad 8 Pro (piano)

One device running HyperOS `OS3.0.308.0.WPYCNXM` on Android 16 reported
`6.6.118-android15-8-gc44b714366cc-abogki519650608-4k`. Its kernel module interface is
`6.6-android15-8`. Check each installed kernel separately after an OTA.
[MiCode's published piano source](https://github.com/MiCode/Xiaomi_Kernel_OpenSource/commit/45fb9bd6ae5ba2942fc1d53e4b6b46ef76992f71)
identifies Linux 6.6.57 and the same KMI generation. Use the running build's configuration, generated headers
and symbol versions for device verification.

| Observation | Value on that build |
| --- | --- |
| Architecture and page size | aarch64, 4096 bytes |
| Address space | 39-bit VA, 48-bit PA, three page-table levels |
| PAC | `paca` and `pacg` exposed, `CONFIG_ARM64_PTR_AUTH=y` |
| Module ABI | `MODULES`, `MODVERSIONS`, `MODULE_SIG_PROTECT` and `TRIM_UNUSED_KSYMS` enabled |
| Memory | CMA enabled, `ZONE_DEVICE` disabled |
| Compiler features | Clang 18, CFI and shadow call stack enabled |

The device reported 696 MiB of total CMA across all pools. Only the default pool is available to FKI,
and the hosted desktop configuration calls for 8 GiB of guest RAM. The current ADB shell has no effective
capabilities, including the capability to load a kernel module.

Read these details over an authorized ADB connection. The shell may have access to the configuration even
when access to `/sys/kernel/kheaders.tar.xz` is restricted.

```sh
adb shell getprop ro.product.device
adb shell uname -r
adb shell getconf PAGESIZE
adb shell "grep -m1 '^Features' /proc/cpuinfo"
adb pull /proc/config.gz piano.config.gz
gzip -dc piano.config.gz > piano.config
grep -E 'CONFIG_(ARM64_(4K_PAGES|VA_BITS|PA_BITS|PTR_AUTH)|PGTABLE_LEVELS|MODULES|MODVERSIONS|MODULE_SIG_PROTECT|TRIM_UNUSED_KSYMS|ZONE_DEVICE|CMA|CFI_CLANG|SHADOW_CALL_STACK)\b' piano.config
```

## Run the user-space tests on Android

With an authorized arm64 Android device at API level 35 or newer, run the following from the repository
root on Windows or Linux. Supply the path to an installed Android NDK with API 35 support and put
`adb` on the host's search path. With multiple devices, add `--serial SERIAL`.

```sh
python3 scripts/android/test-device.py --ndk /path/to/android-ndk-r27d
```

The script builds the Mach-O loader and byte-channel test programs, runs them under the Android shell
and removes the temporary executables. The loader uses generated images and a stand-in host. These tests
cover image preparation, error handling and communication. Kernel execution requires a separate module build
and a host with the prerequisites above.

## Build on a Linux host

Use the [ACK manifest](https://android.googlesource.com/kernel/manifest/+/refs/heads/common-android15-6.6/default.xml)
and a Linux host with Android's `repo` prerequisites, Python 3.9+, binutils and kmod. Start in an empty
workspace. Copy a clean source directory with the root `BUILD.bazel`, `Makefile` and `Kbuild` into the workspace.
Keep the pinned manifest and the xnulinux source revision with the artifacts.

```sh
repo init -u https://android.googlesource.com/kernel/manifest -b common-android15-6.6
repo sync -c
repo manifest -r -o ack.lock.xml
mkdir -p external
cp -a /path/to/xnulinux external/xnulinux

tools/bazel build //common:kernel_aarch64 //common:kernel_aarch64_config \
  --output_groups=+Module.symvers,+include/config/kernel.release
tools/bazel build //external/xnulinux:android_modules
tools/bazel test //external/xnulinux:android_modules_test
```

The [Kleaf external module rule](https://android.googlesource.com/kernel/build/+/6f897fc44f44c099b4418c6bef380de348fa2ddd/kleaf/impl/kernel_module.bzl)
passes `KERNEL_SRC`, a kernel-relative `M` and `O` to the root Makefile for both build and install.
The joint build can also use a matching prepared kernel tree with `make KDIR=/path/to/kernel/build ARCH=arm64 LLVM=1 modules`.
A versioned build requires the kernel's matching `Module.symvers`.

After a successful Kleaf build, verify the artifacts from the workspace root.

```sh
python3 external/xnulinux/scripts/android/verify-modules.py \
  --kernel-release "$(cat bazel-bin/common/kernel_aarch64/include/config/kernel.release)" \
  --config bazel-bin/common/kernel_aarch64_config/out_dir/.config \
  --kernel-symvers bazel-bin/common/kernel_aarch64/Module.symvers \
  --module-symvers bazel-bin/external/xnulinux/android_modules/Module.symvers \
  --fki bazel-bin/external/xnulinux/android_modules/fki-ko/fki.ko \
  --xnu bazel-bin/external/xnulinux/android_modules/xnu-ko/xnu.ko
```

The check compares ELF class and architecture, module names, licenses, dependency, release, vermagic,
FKI exports and recorded symbol CRCs. For a device build, supply the full device release to
`--kernel-release` and its matching config and kernel symbol table. Run the wrapper and verifier fixtures
with `python3 -m unittest discover -s tests/android -v` from the xnulinux tree.

## Android host services

On kernels with `CONFIG_MODULE_SIG_PROTECT`, pass host backing files as `fd:N` in `disk`, `hostdisk`,
`keystore`, `input_in` and `fb_dump`. For example, `disk=fd:3` refers to descriptor 3 in the process loading XNU.
Open each descriptor before loading, keep it open across exec, and use a readable, seekable regular file or
block device with buffered I/O. Writable disks and output files need read/write access. Keep `O_APPEND` and
`O_DIRECT` off on every descriptor sharing that open file description. FKI holds a reference and performs
positional I/O with `vfs_iter_read` and `vfs_iter_write`. The loader opens the framebuffer handle before
starting the worker. Firmware blobs still use `request_firmware`.

For GKI file I/O, FKI retains at most one idle 256 KiB transfer buffer per open handle.
Each concurrent operation takes exclusive ownership of a buffer and releases it on completion.
This avoids repeated allocation in the common serial path. It does not cache disk contents.
The host page cache still handles buffered writes, and a guest flush still calls `vfs_fsync`.
Close the handle only after its users have stopped.

The GKI path uses `schedule_hrtimeout` for idle waits. Loading before the random generator is seeded returns
`-EAGAIN`. With `CONFIG_ZONE_DEVICE` disabled, supplying `carve_base` or `carve_mb` fails explicitly.
CMA availability alone does not guarantee a contiguous allocation of the required size.

## Optional FKI file and firmware interface checks in QEMU

Exercise `fki-ko/test/iface/run.sh file blob` only inside a disposable, isolated AArch64 QEMU Linux
guest with 4K pages, EL1 and PAC, matching prepared kernel headers, `Module.symvers` and a built
`fki-ko/fki.ko`. Do not run this host harness on a tablet. It loads and unloads FKI, writes firmware
fixtures and may create a loop device. Keep any hosted XNU system stopped and use a disposable guest
root filesystem; the harness creates `/lib/firmware/fki-ifacetest.bin` exclusively, refuses an existing
file or symlink, and removes the fixture only after creating it itself.

For example, inside that guest only, provide disposable tmpfs storage for the temporary fixtures and
firmware directory. Start with `/lib/firmware` present and empty in the guest image:

```sh
mkdir -p /tmp/fki-iface
mount -t tmpfs -o size=64M tmpfs /tmp/fki-iface
mount -t tmpfs -o size=16M tmpfs /lib/firmware
TMPDIR=/tmp/fki-iface KDIR=/path/to/matching/kernel/build bash fki-ko/test/iface/run.sh file blob
umount /lib/firmware
umount /tmp/fki-iface
rmdir /tmp/fki-iface
```

Run these commands as root in the guest, with the checkout available there. The script reads
`KDIR/.config`: with `CONFIG_MODULE_SIG_PROTECT=y`, it opens descriptors in a fixed shell body after
sudo and then execs the test-only `insert` helper built with `cc` alongside `fpload` in the Linux guest.
The helper selects only the fixed file, file-with-device or blob parameter string and calls
`finit_module` once with flags 0. The test module intentionally returns `-EAGAIN` after its checks;
the helper requires that result and never retries. Some BusyBox `insmod` implementations retry with
`init_module` after `-EAGAIN`, which would mutate the file fixture twice. Open, close and other load
errors stop the harness. Fresh log output must have exactly one final verdict, end with the exact
successful group summary and contain no `FAIL`; timestamp and numeric printk caller prefixes are stripped.
The file group passes `path=fd:3` for the same read/write regular fixture
throughout, and `dev=fd:4` when a loop fixture is available. A read-only FKI handle must still reject
writes even though descriptor 3 is read/write. The blob group passes `path=fd:3` for the reference regular
file and `blob=fki-ifacetest.bin` for the normal firmware request. It checks both matching firmware data
and a missing firmware name.

The independent GKI reference reader accepts strict decimal `fd:N` only, holds the file with
`fget`/`fput` and uses `vfs_iter_read` with a destination kvec and a local position. It requires readable,
seekable, buffered regular files or block devices; short reads and errors remain test failures when full
data is expected. It never falls back to opening paths. Ordinary Linux builds retain the pathname and
`kernel_read` reference path. Check both target builds with modpost and run both guest variants.

In the reported isolated QEMU simulation on the official GKI 6.6.119 image
`6.6.119-android15-8-gf79a8f9ddb6e-ab14880967-4k`, the test module's `main.c` enter, file and blob
checks ran successfully using an independent single-call helper with fd:3. The file check used a
deterministic 1048581-byte tmpfs fixture; its whole final contents were verified at 1052777 bytes,
including the 4096-byte hole. The negative firmware request returned `-2` (`ENOENT`).

A second diskless test used the cross-compiled `insert.c` helper for the file and blob groups.
In addition to fd:3, it passed a read-only 8 MiB Linux RAM block device on fd:4. Reads of the
last 4096 bytes and at EOF returned 4096 and 0. Both groups passed and the final file matched
its expected SHA-256 after unloading. These runs used a separate initramfs harness. They did
not exercise a loop device or all of `run.sh`.

A separate 8 MiB tmpfs test verified three generations of data, 4096-byte I/O, misaligned
262281-byte transfers crossing the buffer boundary, positional writes, synchronization and a
whole-file comparison after unloading. RAM-backed tests do not measure flash performance
or establish persistence across power loss.

## CFI and runtime checks on official GKI 6.6.119

The unmodified official GKI image
`6.6.119-android15-8-gf79a8f9ddb6e-ab14880967-4k` was tested inside AArch64 QEMU.
Both modules loaded and unloaded, and `probe_only=1` completed the FKI handshake without entering XNU.
With `mode=2 cpus=1 ram_mb=256 fb_width=0 kmax=1`, execution reached XNU's `arm_init`,
printed the first XNU kprintf line, stopped at the kprintf budget and unloaded. This proves entry into
`arm_init` and one XNU-to-host print callback on that official image; it does not establish a full XNU boot.
These runtime checks were in QEMU, not on piano. The piano 6.6.118 build remains untested for module loading
and XNU execution.

For a diskless QEMU test only, after loading the matching `fki.ko` and making the locally built patched
XNU image available as `xnu/kernel.macho` firmware:

```sh
insmod xnu.ko probe_only=1
rmmod xnu
insmod xnu.ko mode=2 cpus=1 ram_mb=256 fb_width=0 kmax=1
rmmod xnu
rmmod fki
```

The same official QEMU kernel reproduced a CFI failure in `run_m1+0xfc` with `mode=1`.
That mode calls foreign Mach-O function pointers which lack Linux KCFI type information.
On builds with `CONFIG_CFI_CLANG` or `CONFIG_CFI`, the loader now rejects actual `mode=1` with
`-EOPNOTSUPP` (`-95`) immediately after the `probe_only` path, before boot state, images or callbacks
are prepared. The diagnostic identifies the missing Linux CFI types. `probe_only=1 mode=1` still works;
non-CFI mode 1 is unchanged. CFI and other security features remain enabled. The mode 2 proof above
covers only the exercised entry and callback; it does not validate every foreign callback or world switch.
The official 6.6.119 guest also exercised both refusal paths after the changes. Mode 1 under
CFI and mode 3 on three-level VA39 each stopped before entering the foreign kernel. FKI was
then unloaded without a Linux panic.

## RAM root with a second disk

Firmware RAM root (`ramdisk`, `rd=md0`), host-file root (`hostdisk`, `rd=md0`) and a nonempty
`root_uuid` are mutually exclusive. Conflicting selections fail before opening backing files or fetching
firmware. `disk=` remains available with a RAM root as a second block device. Probe-only checks do not
validate root selection because they do not prepare a boot.

In the Ubuntu 7.0 Cortex-A710 guest, a raw HFS+ RAM disk supplied through `ramdisk` became
`BSD root: md0`. After the HFS mount, XnuDisk published the two GPT partitions of an independent
file-backed virtual disk. PureDarwin's launchd started zsh. Its mount listing showed an HFS root,
and the shell listed `/dev/disk0`, `/dev/disk0s1` and `/dev/disk0s2`. After `sync` and `halt`, both
modules unloaded and the disposable disk compared byte-for-byte equal to its base. This verifies
device discovery with a live RAM root. It does not demonstrate an APFS mount from that shell
or a switch to a macOS root.

Run `bash xnu-ko/test/run.sh` on a supported userspace host to exercise the normal build and separate
`CONFIG_CFI_CLANG` and `CONFIG_CFI` variants with stand-in host operations. These deterministic tests
check early rejection, probe-only behavior and root selection; defining the configuration macros does not
instrument the test executable with kernel CFI. The Android NDK test runner can still compile and run
`test.c` as a single normal variant.

## Optional local embedded early self-test

`XNU_EARLY_IMAGE=/absolute/path/to/kernel.macho` opts into a separate local `xnu.ko` build for
arm64 Linux 6.6 with `CONFIG_MODULE_SIG_PROTECT=y`. Use a locally source-built, open-source patched
LINUX64 bare Mach-O executable, kept outside this checkout. This option downloads nothing and needs
no Android firmware partition. Do not use a kernel collection, Apple-distributed binary, ramdisk or disk.
The build checks the target configuration and that the input is a readable regular file; runtime checks
require an arm64 bare Mach-O and the existing LINUX64 ABI/hook validation. These checks cannot establish
the source provenance of your input.

The path must be absolute and contain only ASCII letters, digits, `/`, `.`, `_` and `-`; no whitespace,
quotes, backslashes, dollar signs or other shell/make-sensitive characters are accepted. An empty value
is an error: omit the variable entirely for a normal build. Kbuild tracks both the path in the assembly
command and the image as an object prerequisite, so replacing the image with a newer file rebuilds
`early_image.o`. Keep normal timestamp semantics when replacing it. No image or generated binary belongs
in this checkout or a release.

With a matching prepared GKI tree and its `Module.symvers`, build both modules together on Linux:

```sh
make KDIR=/path/to/gki/build ARCH=arm64 LLVM=1 \
  XNU_EARLY_IMAGE=/path/to/local-xnu/kernel.macho modules
modinfo -p xnu-ko/xnu.ko
llvm-nm -S xnu-ko/xnu.ko | grep xnu_early_
llvm-readelf -SW xnu-ko/xnu.ko
```

This is a local Kbuild option; the Kleaf target above does not declare the external image as an input.
`early_image.S` embeds exactly one read-only byte array through `.incbin`. Its stable symbols are
`xnu_early_start` and `xnu_early_end`; their address difference is the byte size. Check that their containing
section is allocated without write or execute flags. Kbuild may merge `.rodata.xnu_early` into `.rodata`,
so use the symbols rather than requiring a particular final section name. The module remains non-GPL,
uses only FKI and the Linux module ABI, and requires the matching `fki.ko` without changing GKI restrictions.

Only this build exposes `early_test` in `modinfo`. Every parameter in this build is read-only (`0444`),
including the normally writable stop and diagnostic controls. The test requires an explicit
`early_test=1`, with fixed defaults `mode=2 cpus=1 ram_mb=256 kmax=1 fb_width=0 vm16k=1`. Conflicting
values fail before image loading. File and boot overrides (`image`, `ramdisk`, `trustcache`, `hostdisk`,
`disk`, root/boot UUIDs, `bootargs`, `input_in`, `fb_dump`, `keystore`) are rejected even when given an empty
string. Changed unrelated settings, including `stop_run` and execution/protection overrides, are also
rejected before boot operations. These parameters remain declared so rejection is explicit: Linux may
otherwise warn and ignore unknown parameters. There is no firmware fallback, framebuffer worker or
monitor thread in this test. EL1 and PAC are required.

On an authorized official GKI emulator with the matching FKI module already loaded, the explicit sequence is:

```sh
insmod xnu.ko probe_only=1
rmmod xnu
insmod xnu.ko early_test=1
rmmod xnu
```

`probe_only=1` remains handshake-only and never enters the image. Combining it with `early_test=1` fails.
Supplying neither selector fails before boot operations. The actual test uses the embedded bytes instead
of `fki_blob_get(image, ...)`, enters mode 2 and stops at the first kprintf callback. Only after entry has
returned successfully with private `kcount == 1` does it print the exact positive marker:

```text
xnu: early test passed; first kprintf observed
```

Returning without that callback fails module initialization and releases the loader's resources. Image and
entry failures also clean up without reporting success. A successful load retains resources until `rmmod`.
This is a first-print test only: it does not boot user space, shut down the host or arrange automatic boot.
A broken image or world switch can hang or crash the kernel before control returns; `kmax=1` is a callback
bound, not a timeout or crash guarantee.

`bash xnu-ko/test/run.sh` adds one focused `early` variant with generated stand-in bytes and `CONFIG_CFI=1`,
without repeating the unrelated loader cases. It checks parameter exposure at compile time, opt-in and bound
rejections, probe isolation, embedded loading, callback-only success, failure cleanup and no firmware fallback.
The regular variants retain their existing coverage. These user-space tests do not execute XNU or implement
kernel CFI. The separate embedded build also ran on the official GKI 6.6.119 image under QEMU.
The guest observed `vm_cache_geometry_colors: 16`, stopped at the first print and logged the early
test marker. See [the KernelSU test details](android-ksu.md) for the action and cleanup checks.

## Verification limits

ACK commit `f79a8f9ddb6e` was built with the extracted official 6.6.119 4K configuration and Ubuntu
Clang 18.1.3. The joint module build passed modpost. The regular and embedded builds each matched
the official 6.6.119 ABI symbol CRCs for all 137 Linux imports of FKI and all seven Linux imports of
the XNU module. Its other 81 versioned imports matched FKI. The locally generated module BTF
initially disagreed with the official kernel's debug data. Removing the optional `.BTF` and
`.BTF.ext` sections and stripping debug information before local packaging removed the warning.
The versioned imports were checked again and the final modules loaded and unloaded in the official
image. None of these comparisons substitutes for the OEM kernel's own symbol versions.

The module sources were also cross-compiled and partially linked against the AOSP 4K headers for
[6.6.30](https://android.googlesource.com/kernel/prebuilts/6.6/arm64/+/refs/heads/android15-release/).
That older check remains partial and stopped before modpost, signing and runtime loading.
Direct kernel imports matched the generated unprotected symbol lists, and all 81 XNU imports named
`fki_*` matched FKI exports.

The native backend still depends on kernel-private executable-memory operations and internal exception
handlers. The [ACK source](https://android.googlesource.com/kernel/common/+/9957fce3cd68bfbf272e7032cf36bb4668c7a9e2/)
provides no stable GKI interface for those operations. Direct import checks cannot validate dynamically resolved services, CFI compatibility of world
switches, or the host's exception level. Linux must run at EL1 with PAC. A full boot on the tablet remains
unverified. See the [GKI module access rules](https://source.android.com/docs/core/architecture/kernel/modules)
and [stable KMI requirements](https://source.android.com/docs/core/architecture/kernel/stable-kmi).
