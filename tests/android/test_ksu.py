# SPDX-License-Identifier: GPL-2.0-only
"""Synthetic KernelSU tests; never run the installed script against the host."""

import gzip
import importlib.util
import os
import re
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[2]
MODULE = ROOT / "scripts/android/ksu"
SPEC = importlib.util.spec_from_file_location("package_ksu", ROOT / "scripts/android/package-ksu.py")
PACKAGER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(PACKAGER)
TOOLS = {name: shutil.which(name) for name in ("sh", "awk", "gzip")}
CONFIG = "\n".join("CONFIG_" + item for item in (
    "ARM64=y", "ARM64_4K_PAGES=y", "ARM64_VA_BITS=48", "PGTABLE_LEVELS=4",
    "ARM64_PA_BITS=48", "ARM64_PTR_AUTH=y", "MODULES=y", "MODVERSIONS=y",
    "CMA=y", "DMA_CMA=y")) + "\n"


def shell_path(path):
    value = Path(path).resolve().as_posix()
    if os.name == "nt":
        return "/" + value[0].lower() + value[2:]
    return value


class PackageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.source = self.base / "ksu"
        shutil.copytree(MODULE, self.source)
        self.source_patch = patch.object(PACKAGER, "SOURCE", self.source)
        self.source_patch.start()
        self.addCleanup(self.source_patch.stop)

    def test_reproducible_root_allowlist_lf_and_modes(self):
        first, second = self.base / "a.zip", self.base / "b.zip"
        PACKAGER.package(first)
        for path in self.source.iterdir():
            path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))
            path.chmod(0o600)
        PACKAGER.package(second)
        self.assertEqual(first.read_bytes(), second.read_bytes())
        with zipfile.ZipFile(first) as archive:
            self.assertEqual(archive.namelist(), list(PACKAGER.FILES))
            for info in archive.infolist():
                self.assertEqual(info.date_time, (1980, 1, 1, 0, 0, 0))
                self.assertEqual(info.create_system, 3)
                self.assertEqual(info.external_attr >> 16, stat.S_IFREG | PACKAGER.FILES[info.filename])
                self.assertNotIn(b"\r", archive.read(info))
            self.assertEqual(archive.read("skip_mount"), b"")

    def test_extra_missing_binary_directory_and_symlink_rejected(self):
        output = self.base / "bad.zip"
        extra = self.source / "service.sh"
        extra.write_text("exit 0\n")
        with self.assertRaises(ValueError):
            PACKAGER.package(output)
        extra.unlink()
        action = self.source / "action.sh"
        original = action.read_bytes()
        action.unlink()
        with self.assertRaises(ValueError):
            PACKAGER.package(output)
        action.mkdir()
        with self.assertRaises(ValueError):
            PACKAGER.package(output)
        action.rmdir()
        action.write_bytes(b"\x00binary")
        with self.assertRaises(ValueError):
            PACKAGER.package(output)
        action.unlink()
        target = self.base / "target"
        target.write_bytes(original)
        try:
            action.symlink_to(target)
        except OSError:
            return  # Windows can require elevation to create symlinks.
        with self.assertRaises(ValueError):
            PACKAGER.package(output)
        self.assertFalse(output.exists())

    def test_source_cannot_be_output(self):
        with self.assertRaises(ValueError):
            PACKAGER.package(self.source / "action.sh")


@unittest.skipUnless(all(TOOLS.values()), "sh, awk and gzip required for shell fixtures")
class ReportTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.bin = self.base / "bin"
        self.bin.mkdir()
        self.stub("uname", 'case "$1" in -r) echo 6.6.118-android15-8-fixture-4k ;; -m) echo aarch64 ;; esac\n')
        self.stub("getprop", 'case "$1" in ro.product.device) echo fixture ;; ro.build.version.release) echo 15 ;; esac\n')
        self.put("/proc/config.gz", gzip.compress(CONFIG.encode(), mtime=0))
        self.put("/proc/self/status", "CapEff:\t0000000000010000\n")
        self.put("/proc/sys/kernel/modules_disabled", "0\n")
        self.put("/proc/cpuinfo", "Features : fp asimd paca pacg\n")
        self.put("/proc/modules", "fki 100 0 - Live 0\nxnu 100 0 - Live 0\n")
        self.put("/proc/meminfo", "MemAvailable: 100 kB\nCmaTotal: 9999999 kB\nCmaFree: 0 kB\n")
        self.put("/sys/kernel/kheaders.tar.xz", "fixture")
        for field, value in (("pool_want", 20), ("pool_want_with_cma", 30), ("pool_avail", 2), ("pool_cma", 1)):
            self.put("/sys/module/gh_hugepage_reserve/parameters/" + field, str(value) + "\n")

    def stub(self, name, body):
        path = self.bin / name
        path.write_bytes(("#!/bin/sh\n" + body).encode())
        path.chmod(0o755)

    def put(self, path, data):
        dest = self.base / path.lstrip("/")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data.encode() if isinstance(data, str) else data)

    def run_report(self):
        text = (MODULE / "action.sh").read_text()
        # Test-only translation of EVERY fixed /proc and /sys root. The shipped
        # script has no fixture hooks, source operation or environment overrides.
        text = re.sub(r"/(proc|sys)/", lambda match: shell_path(self.base) + match.group(0), text)
        tool_dirs = dict.fromkeys(shell_path(Path(path).parent) for path in TOOLS.values())
        test_path = ":".join([shell_path(self.bin), *tool_dirs])
        text = text.replace("PATH=/system/bin:/system/xbin", "PATH='" + test_path + "'")
        script = self.base / "report.sh"
        script.write_bytes(text.encode())
        return subprocess.run([TOOLS["sh"], str(script)], capture_output=True, text=True, timeout=10)

    def test_positive_aggregate_memory_is_not_gate(self):
        result = self.run_report()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        for expected in ("Report complete: blockers=0", "Effective CAP_SYS_MODULE: yes", "CmaFree: 0 kB (aggregate)",
                         "MemAvailable: 100 kB (aggregate)", "pool_want: 20 x 2 MiB (target)",
                         "pool_want_with_cma: 30 x 2 MiB (target)", "pool_avail: 2 x 2 MiB (actual)",
                         "pool_cma: 1 x 2 MiB (actual)", "Active module fki: yes", "Active module xnu: yes"):
            self.assertIn(expected, result.stdout)

    def test_piano_mode_three_blockers(self):
        self.put("/proc/config.gz", gzip.compress(CONFIG.replace("VA_BITS=48", "VA_BITS=39").replace("PGTABLE_LEVELS=4", "PGTABLE_LEVELS=3").encode()))
        self.stub("getprop", "echo piano\n")
        self.put("/proc/self/status", "CapEff: 0000000000000000\n")
        result = self.run_report()
        self.assertEqual(result.returncode, 0)
        for expected in ("Product: piano", "mode=3 requires CONFIG_ARM64_VA_BITS=48", "mode=3 requires CONFIG_PGTABLE_LEVELS=4",
                         "Report complete: blockers=3", "does not establish bootability"):
            self.assertIn(expected, result.stdout)

    def test_missing_and_permission_denied_complete_report(self):
        # Simulate EACCES deterministically, even under root or Windows ACLs.
        self.stub("gzip", "echo 'gzip: permission denied' >&2\nexit 1\n")
        shutil.rmtree(self.base / "sys")
        (self.base / "proc/meminfo").unlink()
        (self.base / "proc/modules").unlink()
        result = self.run_report()
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stderr, "")
        self.assertIn("mandatory kernel configuration could not be verified", result.stdout)
        for field in ("MemAvailable", "CmaTotal", "CmaFree", "pool_want", "pool_want_with_cma", "pool_avail", "pool_cma"):
            self.assertRegex(result.stdout, "UNKNOWN: .*" + field)
        self.assertIn("Report complete: blockers=1", result.stdout)

    def test_invalid_values_and_disabled_modules(self):
        self.put("/proc/config.gz", gzip.compress(CONFIG.replace("PA_BITS=48", "PA_BITS=52").replace("CMA=y", "CMA=n").encode()))
        self.put("/proc/self/status", "CapEff: invalid\n")
        self.put("/proc/sys/kernel/modules_disabled", "1\n")
        self.put("/proc/cpuinfo", "Features : paca\n")
        self.put("/proc/modules", "")
        result = self.run_report()
        self.assertEqual(result.returncode, 0)
        self.assertIn("mode=3 requires PA<=48", result.stdout)
        self.assertIn("kernel module loading disabled", result.stdout)
        self.assertIn("device PAC could not be confirmed", result.stdout)
        self.assertIn("Active module xnu: no", result.stdout)

    def test_internal_command_failure_is_distinct(self):
        self.stub("uname", "exit 1\n")
        result = self.run_report()
        self.assertEqual(result.returncode, 1)
        self.assertIn("Report failed: internal errors=2", result.stdout)
        self.assertNotIn("Report complete:", result.stdout)


if __name__ == "__main__":
    unittest.main()
