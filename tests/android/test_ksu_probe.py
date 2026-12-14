# SPDX-License-Identifier: GPL-2.0-only
"""Offline packaging and synthetic shell tests; never access real module state."""

import gzip
import hashlib
import importlib.util
import os
from pathlib import Path
import re
import shutil
import stat
import struct
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "scripts/android/ksu-probe"
SPEC = importlib.util.spec_from_file_location("package_probe", ROOT / "scripts/android/package-probe.py")
PACK = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(PACK)
RELEASE = "6.6.118-android15-8-fixture"
CONFIG = "".join(f"CONFIG_{key}=y\n" for key in PACK.OPTIONS) + "# CONFIG_MODULE_SIG_FORCE is not set\n"
TOOLS = {name: shutil.which(name) for name in ("sh", "awk", "tr", "grep", "gzip", "sha256sum")}
XNU = b"\x7fELF\x02\x01\xff\x00parmtype=other:bool\x00parmtype=probe_only:int\x00\x80tail\n\x00"


IMAGE = struct.pack("<8I", 0xfeedfacf, 0x100000c, 0, 2, 1, 8, 0, 0) + struct.pack("<2I", 0x1b, 8)
EARLY_XNU = XNU + b"parmtype=early_test:int\x00" + IMAGE


def shell_path(path):
    value = Path(path).resolve().as_posix()
    return "/" + value[0].lower() + value[2:] if os.name == "nt" else value


class PackageTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.source = self.base / "source"
        shutil.copytree(SOURCE, self.source)
        self.args = SimpleNamespace(kernel_release=RELEASE, target_release=RELEASE,
                                    output=self.base / "probe.zip")
        for name in ("config", "target_config", "kernel_symvers", "module_symvers", "fki", "xnu"):
            path = self.base / ({"fki": "fki.ko", "xnu": "xnu.ko"}.get(name, name))
            path.write_bytes(CONFIG.encode() if "config" in name else b"synthetic artifact\n")
            setattr(self.args, name, path)
        self.source_patch = patch.object(PACK, "SOURCE", self.source)
        self.source_patch.start()
        self.addCleanup(self.source_patch.stop)
        self.calls = []

    def command(self, argv, **kwargs):
        self.calls.append(argv)
        return SimpleNamespace(stdout=getattr(self, "metadata", "probe_only:int\n"))

    def package(self):
        with patch.object(PACK.subprocess, "run", self.command):
            PACK.package(self.args)

    def test_reproducible_archive_verifier_flags_hashes_and_modes(self):
        self.package()
        first = self.args.output.read_bytes()
        self.package()
        self.assertEqual(first, self.args.output.read_bytes())
        verify = self.calls[0]
        self.assertEqual(verify[1], str(PACK.VERIFIER))
        self.assertEqual(verify[2::2], ["--kernel-release", "--config", "--kernel-symvers", "--module-symvers", "--fki", "--xnu"])
        self.assertEqual(self.calls[1][:3], ["modinfo", "-F", "parmtype"])
        with zipfile.ZipFile(self.args.output) as archive:
            self.assertEqual(archive.namelist(), list(PACK.FILES))
            for info in archive.infolist():
                self.assertEqual(info.external_attr >> 16, stat.S_IFREG | PACK.FILES[info.filename])
                if not info.filename.endswith(".ko"):
                    self.assertNotIn(b"\r", archive.read(info))
            for line in archive.read("SHA256SUMS").decode().splitlines():
                digest, name = line.split("  ")
                self.assertEqual(hashlib.sha256(archive.read(name)).hexdigest(), digest)
            self.assertEqual(archive.read("target-release"), (RELEASE + "\n").encode())
            self.assertEqual(archive.read("skip_mount"), b"")

    def test_early_package_separation_and_validation(self):
        image = self.base / "kernel.macho"
        image.write_bytes(IMAGE)
        self.args.early_image = image
        self.args.xnu.write_bytes(EARLY_XNU)
        self.metadata = "probe_only:int\nearly_test:int\n"
        self.package()
        self.assertEqual(len(self.calls), 2)
        with zipfile.ZipFile(self.args.output) as archive:
            self.assertEqual(archive.namelist(), list(PACK.FILES))
            self.assertIn(b"id=xnulinux_early\n", archive.read("module.prop"))
            action = archive.read("action.sh")
            self.assertIn(b"early_test=1 mode=2 cpus=1 ram_mb=256 kmax=1 fb_width=0", action)
            self.assertIn(hashlib.sha256(IMAGE).hexdigest().encode(), action)
            self.assertIn(b"Early test passed:", action)
            self.assertNotIn(b"@EARLY", action)
            for line in archive.read("SHA256SUMS").decode().splitlines():
                digest, name = line.split("  ")
                self.assertEqual(hashlib.sha256(archive.read(name)).hexdigest(), digest)
        self.args.early_image = None
        with self.assertRaisesRegex(ValueError, "early build requires"):
            self.package()
        self.args.early_image = image
        for metadata in ("probe_only:int\n", "early_test:int\n", "probe_only:int\nearly_test:bool\n",
                         "probe_only:int\nearly_test:int\nearly_test:int\n"):
            self.metadata = metadata
            with self.assertRaises(ValueError):
                self.package()
        self.metadata = "probe_only:int\n"
        self.args.early_image = None
        self.package()
        with zipfile.ZipFile(self.args.output) as archive:
            self.assertIn(b"id=xnulinux_probe\n", archive.read("module.prop"))
            self.assertNotIn(b"early_test=", archive.read("action.sh"))
            self.assertNotIn(b"Early test passed:", archive.read("action.sh"))

    def test_action_template_substitutions_are_checked(self):
        source = (SOURCE / "action.sh").read_bytes()
        for digest in (None, "a" * 64):
            for marker in (b"# @PEER_ID@", b"# @EARLY_CHECK@", b"# @EARLY_RUN@"):
                for changed in (source.replace(marker, b""), source + b"\n" + marker):
                    with self.assertRaisesRegex(ValueError, "action template"):
                        PACK.render_action(changed, digest)
        for message in (b"Probe passed: fki", b"Probe did not complete successfully."):
            with self.assertRaisesRegex(ValueError, "action template"):
                PACK.render_action(source.replace(message, b"Changed message"), "a" * 64)
        with self.assertRaisesRegex(ValueError, "unresolved placeholder"):
            PACK.render_action(source + b"\n# @UNKNOWN@\n")

    def test_early_image_validation_and_overwrite_protection(self):
        image = self.base / "kernel.macho"
        self.args.early_image = image
        self.metadata = "probe_only:int\nearly_test:int\n"
        for data in (b"", IMAGE[:31], b"bad!" + IMAGE[4:],
                     IMAGE[:4] + struct.pack("<I", 7) + IMAGE[8:],
                     IMAGE[:12] + struct.pack("<I", 1) + IMAGE[16:],
                     IMAGE[:36] + struct.pack("<I", 16),
                     IMAGE[:16] + struct.pack("<I", 2) + IMAGE[20:]):
            image.write_bytes(data)
            self.args.xnu.write_bytes(XNU + data)
            with self.assertRaises(ValueError):
                self.package()
        image.write_bytes(IMAGE)
        for module in (XNU, EARLY_XNU + IMAGE):
            self.args.xnu.write_bytes(module)
            with self.assertRaisesRegex(ValueError, "occur once"):
                self.package()
        self.args.xnu.write_bytes(EARLY_XNU)
        self.args.early_image = Path("kernel.macho")
        with self.assertRaisesRegex(ValueError, "absolute"):
            self.package()
        self.args.early_image = image
        self.args.output = image
        with self.assertRaisesRegex(ValueError, "overwrite"):
            self.package()
        self.assertEqual(image.read_bytes(), IMAGE)
        self.args.output = self.base / "probe.zip"
        link = self.base / "link.macho"
        try:
            link.symlink_to(image)
        except OSError:
            return
        self.args.early_image = link
        with self.assertRaisesRegex(ValueError, "regular file"):
            self.package()

    def test_failures_preserve_archive_and_inputs(self):
        self.args.output.write_bytes(b"existing archive")
        for field, value in (("target_release", "6.6.1-android15-9-other"), ("kernel_release", "6.12.1-android16-0-other")):
            old = getattr(self.args, field)
            setattr(self.args, field, value)
            with self.assertRaises(ValueError):
                self.package()
            setattr(self.args, field, old)
        for config in ("CONFIG_MODULE_UNLOAD=y", "CONFIG_ARM64_PTR_AUTH=y", "# CONFIG_MODULE_SIG_FORCE is not set"):
            self.args.target_config.write_text(CONFIG.replace(config, ""))
            with self.assertRaises(ValueError):
                self.package()
        self.args.target_config.write_text(CONFIG)
        with patch.object(PACK.subprocess, "run", side_effect=subprocess.CalledProcessError(1, "verifier")):
            with self.assertRaises(subprocess.CalledProcessError):
                PACK.package(self.args)
        with patch.object(PACK.subprocess, "run", return_value=SimpleNamespace(stdout="probe_only:bool\n")):
            with self.assertRaisesRegex(ValueError, "probe_only:int"):
                PACK.package(self.args)
        self.assertEqual(self.args.output.read_bytes(), b"existing archive")
        self.assertEqual(self.args.fki.read_bytes(), b"synthetic artifact\n")

    def test_fixed_names_missing_source_and_symlink_rejected(self):
        original = self.args.fki
        self.args.fki = self.base / "other.ko"
        self.args.fki.write_bytes(b"synthetic")
        with self.assertRaisesRegex(ValueError, "fixed input filenames"):
            self.package()
        self.args.fki = original
        action = self.source / "action.sh"
        action.unlink()
        with self.assertRaises(ValueError):
            self.package()
        try:
            action.symlink_to(SOURCE / "action.sh")
        except OSError:
            return
        with self.assertRaisesRegex(ValueError, "regular file"):
            self.package()

    def test_source_allowlist_and_input_output_protection(self):
        self.assertEqual({p.name for p in SOURCE.iterdir()}, {"action.sh", "module.prop", "skip_mount"})
        for extra in ("service.sh", "post-fs-data.sh", "fki.ko", "config"):
            path = self.source / extra
            path.write_text("unexpected")
            with self.assertRaises(ValueError):
                self.package()
            path.unlink()
        for output in (self.args.fki, self.args.config, self.source / "action.sh"):
            self.args.output = output
            with self.assertRaises(ValueError):
                self.package()
        self.args.output = self.base / "new.zip"
        path = self.source / "action.sh"
        path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))
        with self.assertRaises(ValueError):
            self.package()
        self.assertFalse(self.args.output.exists())


@unittest.skipUnless(all(TOOLS.values()), "sh, awk, tr, grep, gzip and sha256sum required")
class ActionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=ROOT)
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.module = self.base / "module"
        shutil.copytree(SOURCE, self.module)
        self.bin = self.base / "bin"
        self.bin.mkdir()
        self.log = self.base / "calls"
        self.log.write_text("")
        self.put("/proc/modules", "")
        self.put("/proc/config.gz", gzip.compress(CONFIG.encode(), mtime=0))
        self.put("/proc/self/status", "CapEff: 0000000000010000\n")
        self.put("/proc/sys/kernel/modules_disabled", "0\n")
        self.put("/proc/cpuinfo", "Features : fp asimd paca pacg\n")
        self.put("/sys/module/module/parameters/sig_enforce", "N\n")
        self.stub("uname", f'case "$1" in -r) echo {RELEASE} ;; -m) echo aarch64 ;; esac\n')
        self.stub("getprop", "echo piano\n")
        self.stub("id", "echo 0\n")
        self.stub("modinfo", "echo 'device modinfo must not run' >&2\nexit 1\n")
        self.insmod()
        self.rmmod()
        self.put_module("fki.ko", b"synthetic fki\n")
        self.put_module("xnu.ko", XNU)
        self.put_module("target-release", (RELEASE + "\n").encode())
        text = PACK.render_action((SOURCE / "action.sh").read_bytes()).decode()
        text = re.sub(r"/(proc|sys)/", lambda m: shell_path(self.base) + m.group(0), text)
        dirs = dict.fromkeys(shell_path(Path(p).parent) for p in TOOLS.values())
        text = text.replace("PATH=/system/bin:/system/xbin", "PATH='" + ":".join([shell_path(self.bin), *dirs]) + "'")
        (self.module / "action.sh").write_bytes(text.encode())
        self.hashes()

    def put(self, name, data):
        path = self.base / name.lstrip("/")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data.encode() if isinstance(data, str) else data)

    def put_module(self, name, data):
        (self.module / name).write_bytes(data)

    def hashes(self):
        names = [n for n in PACK.FILES if n != "SHA256SUMS"]
        self.put_module("SHA256SUMS", "".join(f"{hashlib.sha256((self.module / n).read_bytes()).hexdigest()}  {n}\n" for n in names).encode())

    def stub(self, name, body):
        path = self.bin / name
        path.write_bytes(("#!/bin/sh\n" + body).encode())
        path.chmod(0o755)

    def insmod(self, failure="", param="1", interrupt=False):
        base = shell_path(self.base)
        self.stub("insmod", f'''name=${{1##*/}}
name=${{name%.ko}}
printf 'insmod %s %s\\n' "$name" "$2" >> '{base}/calls'
[ "$name" != '{failure}' ] || exit 1
mkdir -p '{base}/sys/module/'"$name"/parameters || exit 1
if [ "$name" = xnu ]; then echo '{param}' > '{base}/sys/module/xnu/parameters/probe_only'; fi
''' + ('kill -TERM "$PPID"\n' if interrupt else '') + "exit 0\n")

    def rmmod(self, failure=""):
        base = shell_path(self.base)
        self.stub("rmmod", f'''echo "rmmod $1" >> '{base}/calls'
[ "$1" != '{failure}' ] || exit 1
rm -r '{base}/sys/module/'"$1"
''')

    def run_action(self, *args):
        return subprocess.run([TOOLS["sh"], str(self.module / "action.sh"), *args], capture_output=True, text=True, timeout=10)

    def test_success_and_label_launch(self):
        for args in ((), ("Execute",)):
            self.log.write_text("")
            result = self.run_action(*args)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("No XNU entry or image loading", result.stdout)
            self.assertEqual([line for line in result.stdout.splitlines() if line.startswith("Probe passed:")], [
                "Probe passed: fki and xnu loaded normally; xnu probe_only=1 confirmed a new handshake; both unloaded. No XNU entry or image loading."])
            self.assertNotIn("fki retained for early test", result.stdout)
            self.assertEqual(self.log.read_text().splitlines(), ["insmod fki ", "insmod xnu probe_only=1", "rmmod xnu", "rmmod fki"])
            self.assertFalse((self.module / ".probe-lock").exists())

    def test_hash_and_manifest_refusal(self):
        self.put_module("xnu.ko", b"corrupt")
        result = self.run_action()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.log.read_text(), "")
        self.hashes()
        with (self.module / "SHA256SUMS").open("ab") as stream:
            stream.write(b"0" * 64 + b"  /etc/passwd\n")
        self.assertNotEqual(self.run_action().returncode, 0)
        self.assertEqual(self.log.read_text(), "")

    def test_generated_release_and_extra_entries_refused(self):
        self.put_module("target-release", b"6.6.118-android15-8-fixture\nextra\n")
        self.hashes()
        self.assertNotEqual(self.run_action().returncode, 0)
        self.put_module("target-release", (RELEASE + "\n").encode())
        self.hashes()
        self.put_module("service.sh", b"exit 0\n")
        self.assertNotEqual(self.run_action().returncode, 0)
        self.assertEqual(self.log.read_text(), "")

    def test_mismatched_host_and_policy_refusal(self):
        cases = [("uname", "echo wrong\n"), ("getprop", "echo other\n"), ("id", "echo 2000\n")]
        for name, body in cases:
            original = (self.bin / name).read_bytes()
            self.stub(name, body)
            self.assertNotEqual(self.run_action().returncode, 0, name)
            self.assertEqual(self.log.read_text(), "")
            (self.bin / name).write_bytes(original)
        for path, data in (("/proc/self/status", "CapEff: 0\n"), ("/proc/sys/kernel/modules_disabled", "1\n"),
                           ("/proc/cpuinfo", "Features : fp\n"), ("/sys/module/module/parameters/sig_enforce", "Y\n"),
                           ("/proc/config.gz", gzip.compress(CONFIG.replace("CONFIG_MODULE_UNLOAD=y", "CONFIG_MODULE_UNLOAD=n").encode())),
                           ("/proc/config.gz", gzip.compress(CONFIG.replace("# CONFIG_MODULE_SIG_FORCE is not set", "CONFIG_MODULE_SIG_FORCE=y").encode()))):
            original = (self.base / path.lstrip("/")).read_bytes()
            self.put(path, data)
            self.assertNotEqual(self.run_action().returncode, 0, path)
            self.assertEqual(self.log.read_text(), "")
            self.put(path, original)

    def test_binary_parameter_records(self):
        record = b"parmtype=probe_only:int"
        for payload in (
            b"\x7fELF\x00",
            b"\x00parmtype=probe_only:bool\x00",
            XNU + record + b"\x00",
            XNU + b"parmtype=probe_only:bool\x00",
            XNU + b"parmtype=probe_only\x00",
            b"\x00" + record,
            b"\x00" + record + b"\n\x00",
            b"\x00prefix" + record + b"\x00",
            b"\x00prefix\n" + record + b"\x00",
            b"\x00" + record + b"\nforged\x00",
            b"\x00" + record + b"\r\x00",
            b"\x00parmtype=probe_only:integer\x00",
            b"\x00parmtype=probe_only:int\xff\x00",
        ):
            with self.subTest(payload=payload):
                self.put_module("xnu.ko", payload)
                self.hashes()
                result = self.run_action()
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("cannot filter xnu parameters" if b"parmtype=" not in payload else "probe_only:int required", result.stderr)
                self.assertEqual(self.log.read_text(), "")
                self.assertFalse((self.module / ".probe-lock").exists())

    def test_large_binary_filters_before_exact_validation(self):
        self.put_module("xnu.ko", b"image-record\x00" * (24 * 1024 * 1024 // 13) + XNU)
        self.hashes()
        self.stub("awk", f'''for last do :; done
case "$*" in *xnu.records*)
    [ "$(wc -c < "$last")" -lt 256 ] || exit 1 ;;
esac
exec '{shell_path(TOOLS["awk"])}' "$@"
''')
        result = self.run_action()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse((self.module / ".probe-lock").exists())

    def test_parameter_command_failures(self):
        self.stub("tr", "printf 'parmtype=probe_only:int\\n'\nexit 1\n")
        result = self.run_action()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("cannot inspect xnu parameters", result.stderr)
        self.assertEqual(self.log.read_text(), "")
        (self.bin / "tr").unlink()
        for status in (1, 2):
            self.stub("grep", f"printf 'parmtype=probe_only:int\\n'\nexit {status}\n")
            result = self.run_action()
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("cannot filter xnu parameters", result.stderr)
            self.assertEqual(self.log.read_text(), "")
            self.assertFalse((self.module / ".probe-lock").exists())
        (self.bin / "grep").unlink()
        # Fail only the parameter awk after every earlier awk has succeeded.
        self.stub("awk", f'''case "$*" in *xnu.records*) exit 1 ;; esac
exec '{shell_path(TOOLS["awk"])}' "$@"
''')
        result = self.run_action()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("probe_only:int required", result.stderr)
        self.assertEqual(self.log.read_text(), "")

    def test_absent_signing_policy_requires_exact_configuration(self):
        (self.base / "sys/module/module/parameters/sig_enforce").unlink()
        cases = (
            ("CONFIG_MODULE_SIG=y\nCONFIG_MODULE_SIG_PROTECT=y\n", True),
            ("# CONFIG_MODULE_SIG is not set\n", True),
            ("CONFIG_MODULE_SIG=n\n", True),
            ("", False),
            ("CONFIG_MODULE_SIG=y\n", False),
            ("CONFIG_MODULE_SIG=y\n# CONFIG_MODULE_SIG_PROTECT is not set\n", False),
            ("CONFIG_MODULE_SIG=y\nCONFIG_MODULE_SIG_PROTECT=n\n", False),
            ("CONFIG_MODULE_SIG=y\nCONFIG_MODULE_SIG_PROTECT=unknown\n", False),
            ("CONFIG_MODULE_SIG=y\nCONFIG_MODULE_SIG=y\nCONFIG_MODULE_SIG_PROTECT=y\n", False),
            ("CONFIG_MODULE_SIG=y\nCONFIG_MODULE_SIG=n\nCONFIG_MODULE_SIG_PROTECT=y\n", False),
            ("CONFIG_MODULE_SIG=y\n# CONFIG_MODULE_SIG is not set\nCONFIG_MODULE_SIG_PROTECT=y\n", False),
            ("CONFIG_MODULE_SIG=y\nCONFIG_MODULE_SIG_PROTECT=y\nCONFIG_MODULE_SIG_PROTECT=y\n", False),
            ("CONFIG_MODULE_SIG=y\nCONFIG_MODULE_SIG_PROTECT=y\nCONFIG_MODULE_SIG_PROTECT=n\n", False),
            ("CONFIG_MODULE_SIG=y\nCONFIG_MODULE_SIG_PROTECT=y\n# CONFIG_MODULE_SIG_PROTECT is not set\n", False),
        )
        for extra, accepted in cases:
            with self.subTest(config=extra):
                self.log.write_text("")
                self.put("/proc/config.gz", gzip.compress((CONFIG + extra).encode(), mtime=0))
                result = self.run_action()
                self.assertEqual(result.returncode == 0, accepted, result.stdout + result.stderr)
                if not accepted:
                    self.assertIn("runtime module signing policy unavailable", result.stderr)
                    self.assertEqual(self.log.read_text(), "")

    def test_signature_protection_preserves_enforcement_checks(self):
        protected = CONFIG + "CONFIG_MODULE_SIG=y\nCONFIG_MODULE_SIG_PROTECT=y\n"
        for policy in ("Y\n", "1\n", "unknown\n", "", "N\nY\n", "N\nN\n", "N extra\n"):
            with self.subTest(policy=policy):
                self.put("/proc/config.gz", gzip.compress(protected.encode(), mtime=0))
                self.put("/sys/module/module/parameters/sig_enforce", policy)
                result = self.run_action()
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(self.log.read_text(), "")
        (self.base / "sys/module/module/parameters/sig_enforce").unlink()
        for force in ("CONFIG_MODULE_SIG_FORCE=y", "CONFIG_MODULE_SIG_FORCE=unknown",
                      "# CONFIG_MODULE_SIG_FORCE is not set\nCONFIG_MODULE_SIG_FORCE=n"):
            self.put("/proc/config.gz", gzip.compress(protected.replace("# CONFIG_MODULE_SIG_FORCE is not set", force).encode(), mtime=0))
            self.assertNotEqual(self.run_action().returncode, 0)
            self.assertEqual(self.log.read_text(), "")

    def test_signing_policy_read_failure(self):
        self.stub("awk", f'''case "$*" in *sig_enforce*) exit 1 ;; esac
exec '{shell_path(TOOLS["awk"])}' "$@"
''')
        self.assertNotEqual(self.run_action().returncode, 0)
        self.assertEqual(self.log.read_text(), "")

    def test_pending_update_and_remove_refused(self):
        for marker in ("update", "remove"):
            path = self.module / marker
            path.touch()
            result = self.run_action()
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(f"pending module {marker}", result.stderr)
            self.assertEqual(self.log.read_text(), "")
            self.assertTrue(path.exists())
            self.assertFalse((self.module / ".probe-lock").exists())
            path.unlink()

    def test_preexisting_modules_sysfs_and_proc_preserved(self):
        for name in ("fki", "xnu"):
            self.put("/proc/modules", f"{name} 100 0 - Live 0\n")
            self.assertNotEqual(self.run_action().returncode, 0)
            self.put("/proc/modules", "")
            path = self.base / "sys/module" / name
            path.mkdir(parents=True)
            self.assertNotEqual(self.run_action().returncode, 0)
            path.rmdir()
        self.assertEqual(self.log.read_text(), "")

    def test_partial_failure_and_parameter_cleanup(self):
        for failure, param, expected in (("fki", "1", ["insmod fki "]),
                                          ("xnu", "1", ["insmod fki ", "insmod xnu probe_only=1", "rmmod fki"]),
                                          ("", "0", ["insmod fki ", "insmod xnu probe_only=1", "rmmod xnu", "rmmod fki"])):
            self.log.write_text("")
            self.insmod(failure=failure, param=param)
            result = self.run_action()
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(self.log.read_text().splitlines(), expected)

    def test_missing_observable_state_cleans_successful_insertion(self):
        base = shell_path(self.base)
        self.stub("insmod", f'echo "insmod ${{1##*/}}" >> \'{base}/calls\'\nexit 0\n')
        self.stub("rmmod", f'echo "rmmod $1" >> \'{base}/calls\'\nexit 0\n')
        result = self.run_action()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("fki module state missing", result.stderr)
        self.assertEqual(self.log.read_text().splitlines(), ["insmod fki.ko", "rmmod fki"])

    def test_unload_failure_propagates_and_reverse_cleanup_continues(self):
        self.rmmod(failure="xnu")
        result = self.run_action()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("cannot unload own xnu", result.stderr)
        self.assertEqual(self.log.read_text().splitlines()[-2:], ["rmmod xnu", "rmmod fki"])

    @unittest.skipIf(os.name == "nt", "Git Bash does not reliably deliver process signals")
    def test_signal_after_insertion_cleans_owned_module(self):
        self.insmod(interrupt=True)
        result = self.run_action()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.log.read_text().splitlines(), ["insmod fki ", "rmmod fki"])

    def test_parallel_lock_refusal_preserves_owner_lock(self):
        lock = self.module / ".probe-lock"
        lock.mkdir()
        result = self.run_action()
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue(lock.is_dir())
        self.assertEqual(self.log.read_text(), "")

    def test_peer_lock_refusal(self):
        peer = self.module.parent / "xnulinux_early"
        peer.mkdir()
        (peer / ".probe-lock").mkdir()
        result = self.run_action()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("peer probe locked", result.stderr)
        self.assertEqual(self.log.read_text(), "")
        self.assertFalse((self.module / ".probe-lock").exists())
        self.assertTrue((peer / ".probe-lock").exists())

    def test_no_boot_scripts_payload_sources_or_arbitrary_arguments(self):
        self.assertEqual({p.name for p in SOURCE.iterdir()}, {"action.sh", "module.prop", "skip_mount"})
        text = (SOURCE / "action.sh").read_text()
        self.assertNotIn("modinfo", text)
        self.assertNotIn("dmesg", text)
        self.assertNotIn("chmod", text)
        self.assertNotIn("probe_only=0", text)
        self.assertNotEqual(self.run_action("one", "two").returncode, 0)
        self.assertEqual(self.log.read_text(), "")


@unittest.skipUnless(all(TOOLS.values()), "sh, awk, tr, grep, gzip and sha256sum required")
class EarlyActionTests(unittest.TestCase):
    put = ActionTests.put
    put_module = ActionTests.put_module
    hashes = ActionTests.hashes
    stub = ActionTests.stub
    insmod = ActionTests.insmod
    rmmod = ActionTests.rmmod
    run_action = ActionTests.run_action

    def setUp(self):
        ActionTests.setUp(self)
        # Render before translating paths so the inserted early body is translated.
        text = PACK.render_action((SOURCE / "action.sh").read_bytes(), "a" * 64).decode()
        text = re.sub(r"/(proc|sys)/", lambda m: shell_path(self.base) + m.group(0), text)
        dirs = dict.fromkeys(shell_path(Path(p).parent) for p in TOOLS.values())
        text = text.replace("PATH=/system/bin:/system/xbin", "PATH='" + ":".join([shell_path(self.bin), *dirs]) + "'")
        (self.module / "action.sh").write_bytes(text.encode())
        self.put_module("xnu.ko", EARLY_XNU)
        self.hashes()
        self.early_insmod()

    def early_insmod(self, failure="", wrong="", interrupt=""):
        base = shell_path(self.base)
        self.stub("insmod", f'''name=${{1##*/}}
name=${{name%.ko}}
printf 'insmod %s' "$name" >> '{base}/calls'
shift
printf ' %s' "$@" >> '{base}/calls'
printf '\\n' >> '{base}/calls'
phase=$name
[ "$name" != xnu ] || {{ phase=handshake; [ "$1" != early_test=1 ] || phase=early; }}
[ "$phase" != '{failure}' ] || exit 1
mkdir -p '{base}/sys/module/'"$name"/parameters || exit 1
if [ "$phase" = handshake ]; then echo 1 > '{base}/sys/module/xnu/parameters/probe_only'; fi
if [ "$phase" = early ]; then
    for pair in early_test:1 probe_only:0 mode:2 cpus:1 ram_mb:256 kmax:1 fb_width:0; do
        key=${{pair%:*}}; value=${{pair#*:}}
        [ "$key" != '{wrong}' ] || value=99
        echo "$value" > '{base}/sys/module/xnu/parameters/'"$key"
    done
fi
[ "$phase" != '{interrupt}' ] || kill -TERM "$PPID"
exit 0
''')

    def test_early_success_and_exact_parameters(self):
        for name in ("insmod", "rmmod"):
            path = self.bin / name
            body = path.read_text().removeprefix("#!/bin/sh\n")
            self.stub(name, body + f'printf "Completed {name} %s\\n" "$*"\n')
            # insmod explicitly exits; emit only after its successful return.
            if name == "insmod":
                self.stub(name, body.replace("exit 0\n", 'printf "Completed insmod %s\\n" "$phase"\nexit 0\n'))
        result = self.run_action("Execute")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual([line for line in result.stdout.splitlines() if line.startswith(
            ("Completed ", "Probe passed:", "WARNING:", "Expected embedded", "Early test passed:"))], [
            "Completed insmod fki", "Completed insmod handshake", "Completed rmmod xnu",
            "Probe passed: xnu probe_only=1 confirmed a new handshake and xnu unloaded; fki retained for early test.",
            "WARNING: Execute runs actual XNU kernel code and may crash the kernel.",
            "Expected embedded image SHA256: " + "a" * 64,
            "Completed insmod early", "Completed rmmod xnu", "Completed rmmod fki",
            "Early test passed: handshake and first XNU kprintf confirmed; both modules unloaded."])
        self.assertEqual(self.log.read_text().splitlines(), ["insmod fki ", "insmod xnu probe_only=1",
            "rmmod xnu", "insmod xnu early_test=1 mode=2 cpus=1 ram_mb=256 kmax=1 fb_width=0", "rmmod xnu", "rmmod fki"])
        self.assertFalse((self.module / ".probe-lock").exists())

    def test_early_partial_failure_cleanup(self):
        for failure, unloads in (("fki", []), ("handshake", ["rmmod fki"]),
                                 ("early", ["rmmod xnu", "rmmod fki"])):
            self.log.write_text("")
            self.early_insmod(failure=failure)
            result = self.run_action()
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn("Early test passed:", result.stdout)
            self.assertEqual("Probe passed:" in result.stdout, failure == "early")
            self.assertEqual("WARNING:" in result.stdout, failure == "early")
            calls = self.log.read_text().splitlines()
            self.assertEqual([c for c in calls if c.startswith("rmmod")], unloads)
            if failure != "early":
                self.assertNotIn("early_test=1", "\n".join(calls))

    def test_early_observable_parameters_and_cleanup(self):
        for key in ("early_test", "probe_only", "mode", "cpus", "ram_mb", "kmax", "fb_width"):
            self.log.write_text("")
            self.early_insmod(wrong=key)
            result = self.run_action()
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("not observable", result.stderr)
            self.assertNotIn("Early test passed:", result.stdout)
            self.assertEqual(self.log.read_text().splitlines()[-2:], ["rmmod xnu", "rmmod fki"])

    def test_early_host_policy_and_peer_refusal(self):
        self.stub("getprop", "echo other\n")
        self.assertNotEqual(self.run_action().returncode, 0)
        self.assertEqual(self.log.read_text(), "")
        self.stub("getprop", "echo piano\n")
        peer = self.module.parent / "xnulinux_probe"
        peer.mkdir()
        (peer / ".probe-lock").mkdir()
        result = self.run_action()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("peer probe locked", result.stderr)
        self.assertEqual(self.log.read_text(), "")

    def test_early_metadata_refusal(self):
        for suffix in (b"", b"parmtype=early_test:bool\x00", b"parmtype=early_test:int",
                       b"parmtype=early_test:int\n\x00", b"prefix\nparmtype=early_test:int\x00",
                       b"parmtype=early_test:int\x00parmtype=early_test:int\x00"):
            self.put_module("xnu.ko", XNU + suffix)
            self.hashes()
            result = self.run_action()
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("early_test:int required", result.stderr)
            self.assertEqual(self.log.read_text(), "")

    def test_early_final_cleanup_failure_never_passes(self):
        base = shell_path(self.base)
        self.stub("rmmod", f'''echo "rmmod $1" >> '{base}/calls'
if [ "$1" = xnu ] && [ -f '{base}/sys/module/xnu/parameters/early_test' ]; then exit 1; fi
rm -r '{base}/sys/module/'"$1"
''')
        result = self.run_action()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("cannot unload own xnu", result.stderr)
        self.assertNotIn("Early test passed:", result.stdout)
        self.assertEqual(self.log.read_text().splitlines()[-2:], ["rmmod xnu", "rmmod fki"])

    def test_handshake_residual_state_never_enters(self):
        base = shell_path(self.base)
        self.stub("rmmod", f'''echo "rmmod $1" >> '{base}/calls'
[ "$1" != xnu ] || exit 0
rm -r '{base}/sys/module/'"$1"
''')
        result = self.run_action()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("handshake xnu remains present", result.stderr)
        self.assertEqual(self.log.read_text().splitlines(), ["insmod fki ", "insmod xnu probe_only=1", "rmmod xnu", "rmmod fki"])
        self.assertNotIn("Early test passed:", result.stdout)
        self.assertNotIn("Probe passed:", result.stdout)
        self.assertNotIn("WARNING:", result.stdout)

    def test_handshake_unload_failure_never_enters_or_double_unloads(self):
        self.rmmod(failure="xnu")
        result = self.run_action()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.log.read_text().splitlines(), ["insmod fki ", "insmod xnu probe_only=1", "rmmod xnu", "rmmod fki"])
        self.assertIn("cannot unload handshake xnu", result.stderr)
        self.assertNotIn("Early test passed:", result.stdout)
        self.assertNotIn("Probe passed:", result.stdout)
        self.assertNotIn("WARNING:", result.stdout)

    @unittest.skipIf(os.name == "nt", "Git Bash does not reliably deliver process signals")
    def test_handshake_unload_signal_never_announces_pass(self):
        base = shell_path(self.base)
        self.stub("rmmod", f'''echo "rmmod $1" >> '{base}/calls'
rm -r '{base}/sys/module/'"$1" || exit 1
[ "$1" != xnu ] || kill -TERM "$PPID"
exit 0
''')
        result = self.run_action()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("interrupted", result.stderr)
        self.assertNotIn("Probe passed:", result.stdout)
        self.assertNotIn("WARNING:", result.stdout)
        self.assertNotIn("Early test passed:", result.stdout)
        self.assertEqual(self.log.read_text().splitlines(), ["insmod fki ", "insmod xnu probe_only=1", "rmmod xnu", "rmmod fki"])
        self.assertFalse((self.module / ".probe-lock").exists())

    @unittest.skipIf(os.name == "nt", "Git Bash does not reliably deliver process signals")
    def test_early_signal_cleanup(self):
        for phase in ("handshake", "early"):
            self.log.write_text("")
            self.early_insmod(interrupt=phase)
            result = self.run_action()
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(self.log.read_text().splitlines()[-2:], ["rmmod xnu", "rmmod fki"])
            self.assertNotIn("Early test passed:", result.stdout)


if __name__ == "__main__":
    unittest.main()
