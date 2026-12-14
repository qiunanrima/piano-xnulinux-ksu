#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Build the userspace tests with an official NDK and run them over ADB."""

import argparse
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parents[2]
TESTS = (("xnutest", "xnu.ko loader: pass"),
         ("chantest", "fki channels: pass"))


def run(command):
    result = subprocess.run(command, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, encoding="utf-8",
                            errors="replace")
    if result.stdout:
        print(result.stdout, end="", flush=True)
    if result.stderr:
        print(result.stderr, end="", file=sys.stderr, flush=True)
    result.check_returncode()
    return result.stdout


def find_clang(ndk):
    if sys.platform == "win32":
        host, executable = "windows", "clang.exe"
    elif sys.platform.startswith("linux"):
        host, executable = "linux", "clang"
    else:
        raise RuntimeError("This script supports Windows and Linux hosts")
    prebuilt = ndk / "toolchains" / "llvm" / "prebuilt"
    candidates = sorted(prebuilt.glob(host + "-*/bin/" + executable))
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    raise RuntimeError(f"No {host} NDK bin/{executable} found under {prebuilt}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ndk", required=True, type=Path,
                        help="official Android NDK directory")
    parser.add_argument("--serial", help="ADB device serial")
    args = parser.parse_args()
    clang = find_clang(args.ndk.expanduser().resolve())
    adb = ["adb"]
    if args.serial:
        adb += ["-s", args.serial]
    serial = run(adb + ["get-serialno"]).strip()
    if not serial or serial == "unknown" or any(c.isspace() for c in serial):
        raise RuntimeError("ADB did not return a valid device serial")
    adb = ["adb", "-s", serial]

    def shell(*arguments):
        # ADB joins shell arguments; quote once for the Android shell.
        return run(adb + ["shell", shlex.join(arguments)])

    abi = shell("getprop", "ro.product.cpu.abi").strip()
    api = shell("getprop", "ro.build.version.sdk").strip()
    if abi != "arm64-v8a":
        raise RuntimeError(f"Expected an arm64 Android device, got ABI {abi!r}")
    if not re.fullmatch(r"[0-9]+", api) or int(api) < 35:
        raise RuntimeError(f"Android API 35 or newer required, got {api!r}")

    with tempfile.TemporaryDirectory(prefix="xnulinux-test-") as temporary:
        work = Path(temporary)
        source = ROOT / "fki-ko" / "fki_chan.c"
        headers = re.findall(r"^#include <linux/([^>]+)>",
                             source.read_text(encoding="utf-8"), re.MULTILINE)
        for header in headers:
            destination = work / "linux" / header
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_text('#include "host.h"\n', encoding="utf-8")
        common = [clang, "--target=aarch64-linux-android35", "-O1", "-g"]
        loader = ROOT / "xnu-ko" / "test"
        channels = ROOT / "fki-ko" / "test" / "chan"
        run(common + ["-ftrivial-auto-var-init=zero", "-w", f"-I{loader}",
                      str(loader / "test.c"), str(loader / "reader.c"),
                      "-o", str(work / "xnutest")])
        run(common + ["-pthread", "-Wall", "-Wextra",
                      "-Wno-unused-parameter", "-Wno-pointer-arith",
                      f"-I{work}", f"-I{channels}", f"-I{ROOT / 'fki-ko'}",
                      str(channels / "test.c"), "-o", str(work / "chantest")])

        output = shell("mktemp", "-d", "/data/local/tmp/xnulinux-test.XXXXXXXX")
        match = re.fullmatch(r"(/data/local/tmp/xnulinux-test\.[A-Za-z0-9]{8})\r?\n?",
                             output)
        if match is None:
            raise RuntimeError(f"Unexpected remote temporary directory: {output!r}")
        remote = match.group(1)
        try:
            for name, _ in TESTS:
                run(adb + ["push", str(work / name), f"{remote}/{name}"])
            shell("chmod", "700", *(f"{remote}/{name}" for name, _ in TESTS))
            for name, marker in TESTS:
                output = shell("env", f"TMPDIR={remote}", f"{remote}/{name}")
                if marker not in output.splitlines():
                    raise RuntimeError(f"{name}: missing pass marker {marker!r}")
        finally:
            failed = sys.exc_info()[0] is not None
            cleanup_errors = []
            commands = [
                ("rm", "-f", "--", *(f"{remote}/{name}" for name, _ in TESTS)),
                ("rmdir", "--", remote),
            ]
            for command in commands:
                try:
                    shell(*command)
                except (OSError, subprocess.CalledProcessError) as error:
                    cleanup_errors.append(str(error))
            if cleanup_errors:
                message = "Device cleanup failed: " + "; ".join(cleanup_errors)
                if failed:
                    print(message, file=sys.stderr)
                else:
                    raise RuntimeError(message)


if __name__ == "__main__":
    try:
        main()
    except (OSError, RuntimeError, subprocess.CalledProcessError) as error:
        print(f"error: {error}", file=sys.stderr)
        sys.exit(1)
