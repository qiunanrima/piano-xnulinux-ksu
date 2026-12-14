#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Package local, freshly built modules for an explicit KernelSU handshake probe."""

import argparse
import hashlib
import os
from pathlib import Path
import re
import stat
import struct
import subprocess
import sys
import tempfile
import zipfile

SOURCE = Path(__file__).resolve().parent / "ksu-probe"
VERIFIER = Path(__file__).resolve().parent / "verify-modules.py"
FILES = {"module.prop": 0o644, "action.sh": 0o755, "skip_mount": 0o644,
         "fki.ko": 0o644, "xnu.ko": 0o644, "target-release": 0o644, "SHA256SUMS": 0o644}
OPTIONS = ("ARM64", "ARM64_4K_PAGES", "ARM64_PTR_AUTH", "MODULES", "MODVERSIONS", "MODULE_UNLOAD")


EARLY_CHECK = """awk '/^parmtype=early_test(:|$)/ {n++; if($0=="parmtype=early_test:int") good++} END {exit !(n==1 && good==1)}' "$MODDIR/.probe-lock/xnu.records" || fail 'early_test:int required'
"""
EARLY_RUN = """# End the handshake before requesting actual XNU execution.
xnu_owned=0
rmmod xnu || fail 'cannot unload handshake xnu'
present xnu && fail 'handshake xnu remains present'
check_signal
printf 'Probe passed: xnu probe_only=1 confirmed a new handshake and xnu unloaded; fki retained for early test.\\n'
printf 'WARNING: Execute runs actual XNU kernel code and may crash the kernel.\\n'
printf 'Expected embedded image SHA256: @IMAGE_SHA256@\\n'
# Recheck the package immediately before the second insertion.
sha256sum -c SHA256SUMS || fail 'artifact hash mismatch before early insertion'
present xnu && fail 'xnu appeared before early insertion; preserving it'
check_signal
if insmod "$MODDIR/xnu.ko" early_test=1 mode=2 cpus=1 ram_mb=256 kmax=1 fb_width=0; then xnu_owned=1; else fail 'insmod xnu early_test=1 failed'; fi
check_signal
[ -d /sys/module/xnu ] && present xnu || fail 'early xnu module state missing'
for pair in early_test:1 probe_only:0 mode:2 cpus:1 ram_mb:256 kmax:1 fb_width:0; do
    key=${pair%:*}
    expected=${pair#*:}
    awk -v expected="$expected" 'NR==1 && $0==expected {good=1} END {exit !(NR==1 && good)}' "/sys/module/xnu/parameters/$key" || fail "xnu $key=$expected not observable"
done
check_signal
"""


def render_action(data, image_digest=None):
    """Resolve explicit pack-time templates; the device has no mode selector."""
    text = data.decode("utf-8")
    def replace_once(old, new):
        nonlocal text
        if text.count(old) != 1:
            raise ValueError("action template: expected one " + old)
        text = text.replace(old, new)

    replace_once("# @PEER_ID@", "peer_id=" + ("xnulinux_probe" if image_digest else "xnulinux_early"))
    replace_once("# @EARLY_CHECK@", EARLY_CHECK.rstrip() if image_digest else "")
    replace_once("# @EARLY_RUN@", EARLY_RUN.replace("@IMAGE_SHA256@", image_digest).rstrip() if image_digest else "")
    if image_digest:
        text = text.replace("Probe failed:", "Early test failed:")
        replace_once("Probe passed: fki and xnu loaded normally; xnu probe_only=1 confirmed a new handshake; both unloaded. No XNU entry or image loading.",
                     "Early test passed: handshake and first XNU kprintf confirmed; both modules unloaded.")
        replace_once("Probe did not complete successfully. No XNU entry was requested.",
                     "Early test did not complete successfully; XNU entry may have been attempted.")
    if re.search(r"@[A-Z_]+@", text):
        raise ValueError("action template: unresolved placeholder")
    return text.encode("utf-8")


def early_image(path, module):
    path = Path(path)
    if not path.is_absolute():
        raise ValueError("early image: absolute path required")
    data = regular(path)
    if len(data) < 32 or struct.unpack_from("<I", data)[0] != 0xfeedfacf:
        raise ValueError("early image: Mach-O 64 little-endian required")
    _, cpu, _, kind, commands, size, _, reserved = struct.unpack_from("<8I", data)
    if cpu != 0x100000c or kind != 2 or reserved or commands == 0 or size < commands * 8 or size > len(data) - 32:
        raise ValueError("early image: arm64 executable with valid load commands required")
    end = 32 + size
    offset = 32
    for _ in range(commands):
        if offset + 8 > end:
            raise ValueError("early image: truncated load commands")
        length = struct.unpack_from("<I", data, offset + 4)[0]
        if length < 8 or length % 8 or offset + length > end:
            raise ValueError("early image: invalid load command")
        offset += length
    if offset != end:
        raise ValueError("early image: inconsistent load commands")
    first = module.find(data)
    if first < 0 or module.find(data, first + 1) >= 0:
        raise ValueError("early image: exact bytes must occur once in xnu.ko")
    return hashlib.sha256(data).hexdigest()


def regular(path):
    path = Path(path)
    if not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError(f"{path.name}: regular file required")
    return path.read_bytes()


def check_config(path):
    lines = regular(path).decode("utf-8").splitlines()
    for key, expected in [(f"CONFIG_{x}", "y") for x in OPTIONS] + [("CONFIG_MODULE_SIG_FORCE", "n")]:
        values = [line for line in lines if line.startswith(key + "=") or line == f"# {key} is not set"]
        if len(values) != 1 or values[0] not in (f"{key}={expected}", f"# {key} is not set" if expected == "n" else ""):
            raise ValueError(f"{path.name}: {key}={expected} required")


def release(value):
    if not re.fullmatch(r"6\.6\.[0-9]+-android15-8-[A-Za-z0-9._+-]+", value):
        raise ValueError("expected complete 6.6.x-android15-8 build release")
    return value


def package(args):
    release(args.kernel_release)
    release(args.target_release)
    inputs = [Path(getattr(args, name)) for name in ("config", "target_config", "kernel_symvers", "module_symvers", "fki", "xnu")]
    output = Path(args.output)
    image = getattr(args, "early_image", None)
    protected = inputs + [Path(__file__), VERIFIER] + ([Path(image)] if image else [])
    if output.resolve() == SOURCE.resolve() or SOURCE.resolve() in output.resolve().parents:
        raise ValueError("output must be outside the module source")
    if output.is_symlink() or any(output.resolve() == p.resolve() or (output.exists() and output.samefile(p)) for p in protected):
        raise ValueError("output must not overwrite an input")
    check_config(args.config)
    check_config(args.target_config)
    if Path(args.fki).name != "fki.ko" or Path(args.xnu).name != "xnu.ko":
        raise ValueError("fixed input filenames fki.ko and xnu.ko required")
    if SOURCE.is_symlink() or not SOURCE.is_dir() or {p.name for p in SOURCE.iterdir()} != {"module.prop", "action.sh", "skip_mount"}:
        raise ValueError("module source must contain exactly module.prop, action.sh and skip_mount")
    payloads = {}
    for name in ("module.prop", "action.sh", "skip_mount"):
        data = regular(SOURCE / name)
        data.decode("utf-8")
        if any(c < 32 and c not in (9, 10) for c in data) or b"\x7f" in data:
            raise ValueError(f"{name}: LF text required")
        if name == "skip_mount" and data:
            raise ValueError("skip_mount must be empty")
        payloads[name] = data
    payloads["fki.ko"] = regular(args.fki)
    payloads["xnu.ko"] = regular(args.xnu)
    if not payloads["fki.ko"] or not payloads["xnu.ko"]:
        raise ValueError("empty module artifact")
    image_digest = early_image(image, payloads["xnu.ko"]) if image else None
    payloads["action.sh"] = render_action(payloads["action.sh"], image_digest)
    if image:
        payloads["module.prop"] = (
            "id=xnulinux_early\nname=xnulinux Early XNU Test\nversion=1.0\nversionCode=1\nauthor=xnulinux\n"
            "description=Explicit Execute runs actual source-built XNU kernel code and may crash; handshake, first kprintf, then cleanup. No boot actions.\n"
        ).encode("ascii")
    payloads["target-release"] = (args.target_release + "\n").encode("ascii")
    # Verify the exact snapshotted bytes that will enter the archive.
    with tempfile.TemporaryDirectory(dir=output.parent) as directory:
        stage = Path(directory)
        for name in ("fki.ko", "xnu.ko"):
            (stage / name).write_bytes(payloads[name])
        subprocess.run([sys.executable, str(VERIFIER), "--kernel-release", args.kernel_release,
                        "--config", str(args.config), "--kernel-symvers", str(args.kernel_symvers),
                        "--module-symvers", str(args.module_symvers), "--fki", str(stage / "fki.ko"),
                        "--xnu", str(stage / "xnu.ko")], check=True)
        metadata = subprocess.run(["modinfo", "-F", "parmtype", str(stage / "xnu.ko")],
                                  check=True, capture_output=True, text=True).stdout.splitlines()
        for parameter in ("probe_only", "early_test") if image else ("probe_only",):
            if [line for line in metadata if line.split(":", 1)[0] == parameter] != [parameter + ":int"]:
                raise ValueError(f"xnu.ko: {parameter}:int required")
        if not image and any(line.split(":", 1)[0] == "early_test" for line in metadata):
            raise ValueError("xnu.ko: early build requires --early-image")
        if image_digest:
            print(f"Expected embedded image SHA256: {image_digest}")
        payloads["SHA256SUMS"] = "".join(f"{hashlib.sha256(data).hexdigest()}  {name}\n" for name, data in payloads.items()).encode("ascii")
        temporary = stage / "probe.zip"
        with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_STORED) as archive:
            for name, mode in FILES.items():
                info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
                info.create_system = 3
                info.external_attr = (stat.S_IFREG | mode) << 16
                archive.writestr(info, payloads[name])
        os.replace(temporary, output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("kernel-release", "config", "kernel-symvers", "module-symvers", "fki", "xnu", "target-release", "target-config", "output"):
        parser.add_argument("--" + name, required=True)
    parser.add_argument("--early-image", help="absolute path to the source-built LINUX64 kernel.macho embedded in the early module")
    args = parser.parse_args()
    try:
        package(args)
    except (OSError, ValueError, UnicodeError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"package-probe: {error}\n")
    print(f"Created {args.output}; cross-patch KMI trial remains unproven.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
