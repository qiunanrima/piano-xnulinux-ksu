#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""Check built ACK module artifacts on the build host; never load a module."""
import argparse
from pathlib import Path
import re
import subprocess
import sys


def run(*args):
    return subprocess.run(args, check=True, text=True, capture_output=True).stdout.strip()


def symvers(path):
    symbols = {}
    for line in Path(path).read_text().splitlines():
        fields = line.split()
        if len(fields) < 4:
            raise ValueError(f"{path}: malformed Module.symvers line: {line!r}")
        crc, name, provider, export = fields[:4]
        if name in symbols:
            raise ValueError(f"{path}: duplicate symbol {name}")
        symbols[name] = (int(crc, 16), provider, export)
    if not symbols:
        raise ValueError(f"{path}: empty Module.symvers")
    return symbols


def verify(args):
    if not re.fullmatch(r"6\.6\.\d+-android15-\d+-.+", args.kernel_release):
        raise ValueError("expected the complete 6.6.x-android15-KMI-build kernel release")
    config = set(Path(args.config).read_text().splitlines())
    for option in ("ARM64", "ARM64_4K_PAGES", "MODULES", "MODVERSIONS"):
        if f"CONFIG_{option}=y" not in config:
            raise ValueError(f"{args.config}: CONFIG_{option}=y required")
    kernel = symvers(args.kernel_symvers)
    external = symvers(args.module_symvers)
    fki_exports = {name: value for name, value in external.items() if name.startswith("fki_")}
    if not fki_exports:
        raise ValueError("external Module.symvers contains no FKI exports")
    for name, (_, provider, export) in fki_exports.items():
        if Path(provider).name != "fki" or export != "EXPORT_SYMBOL":
            raise ValueError(f"{name}: expected a plain export from the separate fki module")
    overlap = kernel.keys() & external.keys()
    if overlap:
        raise ValueError(f"duplicate kernel/external exports: {', '.join(sorted(overlap))}")
    providers = kernel | external
    vermagics = []
    for module, name, license_name in ((args.fki, "fki", "GPL"),
                                       (args.xnu, "xnu", "Proprietary")):
        header = run("readelf", "-h", str(module))
        if not re.search(r"Class:\s+ELF64\b", header) or not re.search(r"Machine:\s+AArch64\b", header):
            raise ValueError(f"{module}: expected ELF64 AArch64")
        if not re.search(r"Type:\s+REL\b", header):
            raise ValueError(f"{module}: expected a relocatable kernel module")
        for field, expected in (("name", name), ("license", license_name)):
            if run("modinfo", "-F", field, str(module)) != expected:
                raise ValueError(f"{module}: unexpected {field} (expected {expected})")
        vermagic = run("modinfo", "-F", "vermagic", str(module))
        if not vermagic or vermagic.split()[0] != args.kernel_release:
            raise ValueError(f"{module}: vermagic does not match the exact kernel release")
        vermagics.append(vermagic)
        dependencies = run("modinfo", "-F", "depends", str(module)).split(",")
        if name == "xnu" and "fki" not in dependencies:
            raise ValueError(f"{module}: missing dependency on fki")
        versions = run("modprobe", "--show-modversions", str(module)).splitlines()
        imports = set()
        for line in versions:
            crc, symbol = line.split()
            imports.add(symbol)
            if symbol not in providers or int(crc, 16) != providers[symbol][0]:
                raise ValueError(f"{module}: missing provider or CRC mismatch for {symbol}")
            if symbol.startswith("fki_") and symbol not in fki_exports:
                raise ValueError(f"{module}: {symbol} is not provided by fki")
        if "module_layout" not in imports:
            raise ValueError(f"{module}: missing modversions/module_layout")
        if name == "xnu" and not imports.intersection(fki_exports):
            raise ValueError(f"{module}: no versioned FKI imports")
        print(f"verified {module}: {name}, {license_name}, {len(imports)} versioned imports")
    if vermagics[0] != vermagics[1]:
        raise ValueError("fki and xnu have different vermagic flags")
    print(f"kernel release: {args.kernel_release}")
    print("Artifact checks passed; device loading, GKI access policy and runtime support remain unverified.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for option in ("kernel-release", "config", "kernel-symvers", "module-symvers", "fki", "xnu"):
        parser.add_argument(f"--{option}", required=True)
    args = parser.parse_args()
    try:
        verify(args)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        print(f"verify-modules: {error}", file=sys.stderr)
        if isinstance(error, subprocess.CalledProcessError) and error.stderr:
            print(error.stderr.strip(), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
