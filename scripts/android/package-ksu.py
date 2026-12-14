#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Build the fixed, diagnostic-only KernelSU ZIP with Python's standard library."""

import argparse
from pathlib import Path
import stat
import sys
import zipfile

FILES = {"module.prop": 0o644, "action.sh": 0o755, "skip_mount": 0o644}
SOURCE = Path(__file__).resolve().parent / "ksu"


def package(output):
    """Validate every source before creating the archive; timestamps are fixed."""
    output = Path(output)
    if output.resolve() == Path(__file__).resolve() or SOURCE.resolve() in output.resolve().parents:
        raise ValueError("output must be outside the module source")
    if SOURCE.is_symlink() or not SOURCE.is_dir():
        raise ValueError("module source must be a real directory")
    if {path.name for path in SOURCE.iterdir()} != set(FILES):
        raise ValueError("module source must contain exactly the archive allowlist")
    payloads = {}
    for name in FILES:
        path = SOURCE / name
        if not stat.S_ISREG(path.lstat().st_mode):
            raise ValueError(f"{name}: regular file required")
        data = path.read_bytes().replace(b"\r\n", b"\n")
        data.decode("utf-8")
        if any(byte < 32 and byte not in (9, 10) for byte in data) or b"\x7f" in data:
            raise ValueError(f"{name}: text with LF line endings required")
        if name == "skip_mount" and data:
            raise ValueError("skip_mount: empty marker required")
        payloads[name] = data
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_STORED) as archive:
        for name, mode in FILES.items():
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = (stat.S_IFREG | mode) << 16
            archive.writestr(info, payloads[name])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True, help="destination ZIP")
    args = parser.parse_args()
    try:
        package(args.output)
    except (OSError, ValueError, UnicodeError, zipfile.BadZipFile) as error:
        parser.exit(1, f"package-ksu: {error}\n")
    print(f"Created {args.output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
