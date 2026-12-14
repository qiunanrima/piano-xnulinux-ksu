# Xiaomi Pad 8 Pro (piano): stock GKI module bring-up

This is a source-only archive of the local piano experiment, kept separate from
the Xiaomi 8 Linux 4.9 built-in integration. It preserves the base snapshot,
then overlays the Android GKI / KernelSU changes. Upstream:
https://github.com/AFK-surf/xnulinux. See LICENSE and LICENSES/ for per-component
licensing. The exact upstream commit was not verified from the local archive.

## Verified on hardware (2026-12-15, Beijing time)

- piano, Android 16, stock GKI 6.6.118, 4 KiB pages, three page-table levels,
  39-bit virtual addresses. The original Android kernel stayed running.
- The existing 6.6.119-built fki.ko and xnu.ko passed the normal module loader
  and the probe_only handshake. No forced load or protection changes.
- The existing standalone early-test package entered XNU arm_init and emitted
  its first kprintf. The bounded single-CPU, 256 MiB test then stopped at the
  intended checkpoint. Modules were unloaded; Android did not reboot.
- Test artefacts were staged in tmpfs only. The tested device shell needed
  portable reading of its large kernel config and module metadata; package
  binaries were unchanged. No macOS disk was connected or mounted.

This is not a macOS system boot, a reproducible rebuild of the tested binaries,
or a desktop/driver validation. The checked-in early loader references a separate
embedded Mach-O input, which is not included. No Apple binaries, existing module
binaries, disk images, user logs, or active CI workflows are committed.
