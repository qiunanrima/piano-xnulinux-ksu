<!-- SPDX-License-Identifier: GPL-2.0-only -->
# KernelSU host diagnostics (phase one)

Build an installable diagnostic module with Python 3's standard library:

```sh
python3 scripts/android/package-ksu.py --output xnulinux-diagnostics.zip
python3 -m unittest discover -s tests/android -p test_ksu.py -v
```

Install the ZIP using KernelSU Manager. With KernelSU v3.2.5, tap **Execute**
to run `action.sh` in standalone BusyBox ash. This phase has no boot script,
mount payload, binaries, module loading, background work or security changes.
The archive contains only root-level `module.prop`, executable `action.sh` and
an empty `skip_mount`. Packaging normalizes CRLF to LF, fixes Unix modes and
ZIP timestamps, uses stored entries for reproducibility across Python/zlib
versions, and rejects extra files, symlinks and binary input.

For a read-only report through an already authorized ADB connection:

```sh
adb shell sh /data/adb/modules/xnulinux_diagnostics/action.sh
```

ADB shell may be unable to traverse KernelSU's module directory. In that case,
use Execute; this module does not change access permissions. Neither invocation
accepts path overrides or reads external configuration. The action uses fixed
Android system locations and prints the product codename, Android version and
full kernel release, without serial numbers, accounts or other unique device
identifiers. The local tests never invoke ADB or read the host's `/proc`.

The report checks the Android15 GKI 6.6 release family, arm64, effective
`CAP_SYS_MODULE`, `modules_disabled`, and `/proc/config.gz`: ARM64, 4K pages,
VA48, four page-table levels, PA at most 48, pointer authentication, modules,
modversions, CMA and DMA_CMA. It also reports readable kernel headers, PAC
features from all listed CPU feature lines, and active `fki` and `xnu` modules.
Missing or unreadable mandatory information is a blocker. Missing optional
observations are marked unknown. VA39 or three page-table levels explicitly
block the current native `mode=3` backend, including the documented piano
configuration. Android userspace version is shown separately from the Android15
kernel family.

`MemAvailable`, `CmaTotal` and `CmaFree` are aggregate counters only. They do
not establish the availability of a contiguous region and are never a memory
admission gate. When exposed under
`/sys/module/gh_hugepage_reserve/parameters/`, `pool_want` and
`pool_want_with_cma` are targets; `pool_avail` and `pool_cma` are actual counts.
Each counter is read separately and expressed in units of 2 MiB. Missing,
unreadable or malformed counters are marked unknown. Neither pool targets nor
actual counts guarantee a contiguous allocation usable by FKI.

Exit status 0 means the report completed, including when it lists blockers.
Exit status 1 and `Report failed` indicate an internal diagnostic error, such
as an unavailable required command or failed `uname`. The report never declares
a host bootable: EL1 execution, matching module ABI, private kernel services and
actual contiguous allocation remain unverified. Real Android execution and all
later integration phases require separate validation.

Tests use Python `unittest`, temporary synthetic files and command stand-ins.
Archive tests run on Linux and Windows without additional packages. Shell
fixtures require `sh`, `awk` and `gzip` (normally present on Linux and in Git
Bash on Windows); they are explicitly skipped when unavailable. Symlink
rejection is exercised where the OS permits creating a test symlink.

## Phase two: explicit local handshake probe

This is a separate KernelSU module (`xnulinux_probe`). Phase-one diagnostics
remain separate and read-only. Build `fki.ko` and `xnu.ko` locally from the
current source for your own kernel immediately before packaging. No prebuilt
payloads belong in the repository or releases. The packager does not build or
modify modules and cannot establish artifact freshness from metadata alone.
Use the build's configuration and symbol tables, plus an offline copy of the
target's configuration and its complete release string:

```sh
python3 scripts/android/package-probe.py \
  --kernel-release 6.6.118-android15-8-local-build \
  --config out/.config \
  --kernel-symvers out/Module.symvers \
  --module-symvers modules/Module.symvers \
  --fki modules/fki.ko --xnu modules/xnu.ko \
  --target-release 6.6.118-android15-8-local-build \
  --target-config target.config --output xnulinux-probe.zip
python3 -m unittest discover -s tests/android -p test_ksu_probe.py -v
```

Both releases must be in the Android 6.6 `android15-8` KMI generation. The
existing `verify-modules.py` runs with all six required arguments against the
snapshotted payloads, checking build vermagic, versioned imports and licenses.
The packager also requires build-side Linux `modinfo -F parmtype` to expose
`probe_only:int` exactly once; this check remains mandatory. A module exposing
`early_test` is refused by regular packaging and requires the separate opt-in
package below.
Both configurations must enable arm64, 4K pages, PAC, modules, modversions and
module unloading, and explicitly disable forced module signing. Cross-patch
KMI trials remain unproven: matching generation and build CRCs do not prove
the target's ABI compatibility. Nothing patches vermagic, CRCs or signatures.

The archive has exactly `module.prop`, `action.sh`, empty `skip_mount`,
`fki.ko`, `xnu.ko`, generated `target-release` and `SHA256SUMS`. Text requires
LF, archive modes and timestamps are fixed, and hashes cover the other six
files. Input validation and verifier failures preserve existing archives and
source inputs. There are no boot scripts, extra configuration, Apple binaries
or normal-mode options. Installation and reboot never initiate the probe.

In KernelSU Manager, tap **Execute** explicitly. Standalone ash accepts at most
one ignored Manager display label; it never treats arguments as parameters.
The action uses a fixed PATH, locates its own directory, verifies the manifest
and hashes, and refuses a different full `uname -r`, product other than
`piano`, non-arm64, non-root, missing effective `CAP_SYS_MODULE`, disabled
modules, missing tools, unsuitable configuration or runtime signing enforcement.
After SHA-256 verification of the exact payload bytes, BusyBox-compatible `tr`,
`grep -F` and `awk` under `LC_ALL=C` require exactly one complete NUL-delimited
`parmtype=probe_only:int` record in `xnu.ko`. The full binary is translated into
a temporary file: NUL becomes newline, while embedded newline and CR become
non-line bytes. A terminal sentinel prevents an unterminated tail from counting
as a record. A checked `grep -F 'parmtype='` filters that full file into the small
`xnu.records` file before the exact awk validators run, avoiding repeated awk
scans of an embedded image. No ELF offsets are trusted. Translation, sentinel
write, filter (including no matches), validation and cleanup failures all refuse
success; no pipeline hides a command's status. Both temporary files are removed
during cleanup. Missing, malformed, duplicate or
conflicting `probe_only` type records and command failures refuse loading.
Embedded newlines cannot forge records. The device does not need `modinfo`:
KernelSU v3.2.5's standalone BusyBox implementation can refuse even an absolute
module path when `/system/lib/modules/<uname>/modules.dep` is absent.

Forced signing must remain explicitly disabled. If the runtime `sig_enforce`
node exists, only a single `N` or `0` line is accepted; enabled, unreadable or
unknown policy refuses loading. If the node is absent, the configuration must
contain exactly one explicit `CONFIG_MODULE_SIG=n` (or its not-set form), or
exactly one `CONFIG_MODULE_SIG=y` and exactly one `CONFIG_MODULE_SIG_PROTECT=y`.
In ACK `kernel/module/signing.c` at `f79a8f9ddb6e`, signature protection omits
the `sig_enforce` parameter and defines it as false. This covers piano's
`SIG=y`, `PROTECT=y`, `FORCE=n` configuration without bypassing the kernel's
signature protection or normal insertion checks. Missing or contradictory
configuration cannot establish this exception.

The action verifies PAC features. An atomic directory lock serializes Execute
through cleanup; an existing lock is a refusal. Each generated package also
checks its sibling module's lock (`xnulinux_probe` or `xnulinux_early`) after
acquiring its own. Simultaneous starts can both refuse conservatively. Locks
stay inside the installed module directories; no global writable directory is
needed. Pending `update` or `remove`
markers also refuse execution. It never reclaims a lock left by an uncatchable
termination automatically.

If neither module exists in sysfs or `/proc/modules`, the action runs normal
`insmod fki.ko`, then `insmod xnu.ko probe_only=1`. Successful insertion plus
observable module state and `/sys/module/xnu/parameters/probe_only=1` proves
this invocation ran the handshake probe. Stale kernel logs are not evidence.
The fixed parameter is a read-only integer (0444); the action never requests
normal mode, XNU entry, image loading or native `mode=3`. Page-table layout
and CMA checks therefore do not apply here.

The action always attempts reverse cleanup of modules successfully inserted
by that invocation, using only normal `rmmod`; it preserves preexisting
modules. Insertion, state verification, signals and unload failures return
failure. Catchable signals defer exit until an in-flight insertion records
ownership. Uncatchable termination cannot guarantee cleanup. Other module
management must stay idle during Execute; the lock coordinates this action's
invocations. No permissions, security controls, partitions or Android services
are changed, and no background tasks persist. Success reports only the
handshake and cleanup, explicitly **no XNU entry**; it does not prove bootability.

Tests use synthetic module bytes, translated proc/sys paths and stand-in
commands, including binary NUL-delimited parameters, contradictory types,
signature protection, unavailable signing policy, command failures, load/unload
failures, pending markers and lock refusal. They never load modules or contact
a device. The Android CI job also runs the existing FKI file-operation user-space
fixtures with both Clang and GCC. Signal delivery is tested where the local shell
supports it and explicitly skipped on Windows/Git Bash. Real target execution
and cross-patch compatibility remain unverified; no device access is part of
this work.

## Explicit opt-in early XNU test

`--early-image /absolute/path/to/kernel.macho` selects a separate package at
build time, with module ID `xnulinux_early`, name `xnulinux Early XNU Test` and
a description warning that Execute runs actual kernel code and may crash.
Use a public source-built XNU with the LINUX64 patches; no Apple installation
assets are required or packaged. Build the optional early `xnu.ko` with that
same image embedded, then add the option to the phase-two packaging command:

```sh
python3 scripts/android/package-probe.py \
  --kernel-release 6.6.119-android15-8-local-build \
  --config out/.config --kernel-symvers out/Module.symvers \
  --module-symvers modules/Module.symvers \
  --fki modules/fki.ko --xnu modules/xnu.ko \
  --target-release 6.6.119-android15-8-local-build \
  --target-config target.config \
  --early-image /absolute/path/to/kernel.macho --output xnulinux-early.zip
```

The packager snapshots the module bytes, runs the same backend verifier, and
invokes `modinfo -F parmtype` once. Both `probe_only:int` and `early_test:int`
must occur exactly once. A normal build cannot be packaged with `--early-image`;
an early build cannot be packaged without it. The image must be a regular,
non-symlink, little-endian Mach-O 64 arm64 executable with structurally valid
load commands. Its complete bytes must occur exactly once in the snapshotted
`xnu.ko`. The image is protected from output overwrite. Its expected SHA256 is
printed during packaging and embedded literally in the generated action for
logging. This checks format and correspondence, not source provenance: the
builder supplies the matching open-source LINUX64 build.

There is no extra image file, runtime image path or mode configuration. The
archive still has exactly seven entries, the same modes and six-file manifest.
The shared action source is resolved into separate script bodies at packaging
time; only the early body contains the early insertion command. Arguments,
environment variables, installation paths and files cannot select early mode
in a regular package. The phase-one diagnostic ZIP remains unchanged.

Install the early ZIP and explicitly tap **Execute**. Installation and reboot
perform no work: neither package has service or boot scripts. The early action
uses all the same prechecks, hashes, release and signing-policy checks. On the
verified module it requires exact, complete NUL-delimited records for both
integer parameters. It first loads `fki.ko`, then `xnu.ko probe_only=1`, checks
the observable handshake state, unloads that xnu instance and confirms its
absence while retaining ownership of fki. After successful unload, absence
verification and the signal check, it prints exactly:

```text
Probe passed: xnu probe_only=1 confirmed a new handshake and xnu unloaded; fki retained for early test.
```

This intermediate milestone appears only in the early package, before the crash
warning. A failed handshake, unload, absence check or signal check cannot emit
it or advance to early entry. It does not assert success of the early test.
The regular phase-two success message is unchanged. Required action-template
substitutions are checked at packaging time; missing or duplicate markers and
unresolved placeholders refuse packaging.

After announcing the crash risk and expected image SHA256, the action rechecks
the package hashes and inserts that same `xnu.ko` with exactly
`early_test=1 mode=2 cpus=1 ram_mb=256 kmax=1 fb_width=0`. No external paths or
additional modules are passed. In this build, successful `xnu_init` requires
the actual first XNU kprintf. The action then requires single, exact sysfs
values for `early_test=1`, `probe_only=0`, `mode=2`, `cpus=1`, `ram_mb=256`,
`kmax=1` and `fb_width=0`. It reports **Early test passed:** only after reverse
cleanup succeeds and both owned modules are absent. This proves the limited
first-kprintf test, not a complete XNU boot.

Failures and catchable signals attempt reverse cleanup of owned modules.
An attempted handshake unload is never repeated; if it fails, the action
reports failure and still attempts fki cleanup. Preexisting modules are
preserved. Keep other module management idle during Execute; these locks
coordinate the two generated packages installed under their declared IDs,
while sysfs and proc checks conservatively refuse module contention. A kernel
crash or uncatchable termination can prevent cleanup. No persistent changes,
memory adjustments, signature manipulation, CFI changes, retries or log
clearing are performed.

Offline tests cover package separation, malformed images and metadata,
embedded-byte uniqueness, input overwrite protection, early parameters,
handshake and early partial failures, unload failures, sibling locks and
signals where supported.

The diagnostic, handshake and embedded early actions also ran in diskless
arm64 QEMU on the official Android 15 GKI 6.6.119 4K image. The guest used
KernelSU v3.2.5's standalone BusyBox shell. It exercised the parameter filter,
reported the intermediate handshake, then observed XNU's first print and
verified removal of both modules. Only the product name and Android version
reported by `getprop` were simulated. The test packages targeted the guest's
actual 6.6.119 release. The piano packages target the tablet's full 6.6.118
release. Neither their installation in KernelSU Manager nor their execution
on that OEM kernel has been tested.
