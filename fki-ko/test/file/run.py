#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Compile and exercise the actual host file implementation with Linux stubs."""
import os
from pathlib import Path
import shlex
import subprocess
import tempfile


def main():
    here = Path(__file__).resolve().parent
    source = (here / "../../fki_common.c").resolve().read_text()
    start = source.index("/* ---- host file backing store ---- */")
    end = source.index("/* ---- module init / exit ---- */", start)
    with tempfile.TemporaryDirectory(prefix="build-", dir=here) as tmp:
        tmp = Path(tmp)
        (tmp / "file_impl.h").write_text(source[start:end])
        compiler = shlex.split(os.environ.get("CC", "cc"))
        for gki in (1, 0):
            binary = tmp / f"file-test-{gki}"
            subprocess.run(compiler + ["-std=gnu11", "-O2", "-Wall", "-Wextra", "-Werror",
                           "-Wno-unused-parameter",
                           f"-DFKI_GKI={gki}", "-I", str(tmp), str(here / "test.c"),
                           "-o", str(binary)], check=True)
            subprocess.run([str(binary)], check=True)


if __name__ == "__main__":
    main()
