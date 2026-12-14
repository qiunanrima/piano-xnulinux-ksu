# SPDX-License-Identifier: GPL-2.0-only
"""Deterministic verifier tests: fixtures are metadata, not built kernel modules."""
import contextlib
import importlib.util
import io
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

SPEC = importlib.util.spec_from_file_location(
    "verify_modules", Path(__file__).resolve().parents[2] / "scripts/android/verify-modules.py")
VERIFY = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(VERIFY)


class VerifyModulesTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.args = SimpleNamespace(kernel_release="6.6.1-android15-8-fixture",
                                    config=root / "config", kernel_symvers=root / "kernel.symvers",
                                    module_symvers=root / "Module.symvers", fki="fki.ko", xnu="xnu.ko")
        self.args.config.write_text("\n".join(f"CONFIG_{x}=y" for x in
                                             ("ARM64", "ARM64_4K_PAGES", "MODULES", "MODVERSIONS")))
        self.args.kernel_symvers.write_text("0x123 module_layout vmlinux EXPORT_SYMBOL\n")
        self.args.module_symvers.write_text("0x456 fki_version external/xnulinux/fki-ko/fki EXPORT_SYMBOL\n")
        self.metadata = {
            "fki.ko": {"name": "fki", "license": "GPL", "depends": ""},
            "xnu.ko": {"name": "xnu", "license": "Proprietary", "depends": "fki"},
        }
        self.crc = "0x456"
        self.machine = "AArch64"
        self.extra_flags = ""

    def command(self, *argv):
        if argv[0] == "readelf":
            return f"Class: ELF64\nMachine: {self.machine}\nType: REL (Relocatable file)"
        if argv[0] == "modinfo":
            if argv[2] == "vermagic":
                return self.args.kernel_release + " SMP modversions aarch64" + (
                    self.extra_flags if argv[3] == "xnu.ko" else "")
            return self.metadata[argv[3]][argv[2]]
        if argv[0] == "modprobe":
            return "0x123 module_layout\n" + (f"{self.crc} fki_version\n" if argv[2] == "xnu.ko" else "")
        raise AssertionError(argv)

    def verify(self):
        with patch.object(VERIFY, "run", self.command), contextlib.redirect_stdout(io.StringIO()):
            VERIFY.verify(self.args)

    def test_matching_artifact_metadata(self):
        self.verify()

    def test_wrong_fki_crc(self):
        self.crc = "0x999"
        with self.assertRaisesRegex(ValueError, "CRC mismatch for fki_version"):
            self.verify()

    def test_wrong_architecture(self):
        self.machine = "X86-64"
        with self.assertRaisesRegex(ValueError, "ELF64 AArch64"):
            self.verify()

    def test_wrong_license(self):
        self.metadata["xnu.ko"]["license"] = "GPL"
        with self.assertRaisesRegex(ValueError, "license"):
            self.verify()

    def test_missing_dependency(self):
        self.metadata["xnu.ko"]["depends"] = ""
        with self.assertRaisesRegex(ValueError, "dependency on fki"):
            self.verify()

    def test_non_4k_config(self):
        self.args.config.write_text("CONFIG_ARM64=y\nCONFIG_ARM64_16K_PAGES=y\n")
        with self.assertRaisesRegex(ValueError, "ARM64_4K_PAGES"):
            self.verify()

    def test_different_vermagic_flags(self):
        self.extra_flags = " extra"
        with self.assertRaisesRegex(ValueError, "different vermagic flags"):
            self.verify()

    def test_wrong_release(self):
        self.args.kernel_release = "6.12.1-android16-0-fixture"
        with self.assertRaisesRegex(ValueError, "complete 6.6"):
            self.verify()

    def test_gpl_only_fki_export(self):
        self.args.module_symvers.write_text("0x456 fki_version fki-ko/fki EXPORT_SYMBOL_GPL\n")
        with self.assertRaisesRegex(ValueError, "plain export"):
            self.verify()

    def test_duplicate_kernel_export(self):
        with self.args.kernel_symvers.open("a") as stream:
            stream.write("0x456 fki_version vmlinux EXPORT_SYMBOL\n")
        with self.assertRaisesRegex(ValueError, "duplicate kernel/external"):
            self.verify()


if __name__ == "__main__":
    unittest.main()
