# SPDX-License-Identifier: GPL-2.0-only
"""Exercise the external Make wrapper with a stand-in kernel, without compiling."""
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
MAKE = shutil.which("make") or shutil.which("mingw32-make")


@unittest.skipUnless(MAKE, "GNU make is required")
class ExternalBuildTest(unittest.TestCase):
    def test_kleaf_build_and_install_share_kernel_arguments(self):
        with tempfile.TemporaryDirectory() as directory:
            kernel = Path(directory) / "kernel"
            kernel.mkdir()
            record = (Path(directory) / "calls").as_posix()
            (kernel / "Makefile").write_text(
                ".PHONY: modules modules_install\n"
                "modules modules_install:\n"
                "\t$(file >>$(RECORD),$@|$(M)|$(O)|$(CC)|$(LLVM))\n")
            output = (Path(directory) / "out").as_posix()
            command = [MAKE, "--no-print-directory", "-C", str(ROOT),
                       f"KERNEL_SRC={kernel.as_posix()}", "M=../external/xnulinux",
                       f"O={output}", "CC=clang", "LLVM=1", f"RECORD={record}"]
            subprocess.run(command, check=True, capture_output=True, text=True)
            subprocess.run(command + ["modules_install"], check=True, capture_output=True, text=True)
            self.assertEqual(Path(record).read_text().splitlines(), [
                f"modules|../external/xnulinux|{output}|clang|1",
                f"modules_install|../external/xnulinux|{output}|clang|1",
            ])

    def test_ubuntu_kdir_entry_point(self):
        with tempfile.TemporaryDirectory() as directory:
            kernel = Path(directory) / "kernel"
            kernel.mkdir()
            record = (Path(directory) / "calls").as_posix()
            (kernel / "Makefile").write_text(
                ".PHONY: modules\nmodules:\n\t$(file >$(RECORD),$(M))\n")
            subprocess.run([MAKE, "--no-print-directory", "-C", str(ROOT),
                            f"KDIR={kernel.as_posix()}", f"RECORD={record}", "modules"],
                           check=True, capture_output=True, text=True)
            self.assertEqual(Path(record).read_text().strip(), ROOT.as_posix())


if __name__ == "__main__":
    unittest.main()
