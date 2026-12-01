"""Real bsdtar GNU/PAX sparse archives retain logical bytes and verification."""
import hashlib
import importlib.util
from pathlib import Path
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

DASH = Path(__file__).resolve().parents[1] / "tools/local-dashboard"
with patch.object(sys, "path", [str(DASH), *sys.path]):
    spec = importlib.util.spec_from_file_location("runtime_sparse_test", DASH / "runtime_updates.py")
    runtime = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(runtime)
FIXTURE = Path(__file__).with_name("fixtures") / "sparse-vm-bsdtar.tar.gz"


class SparseRuntimeArchiveTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        scratch = bytearray(8 * 1024 * 1024 + 123)
        for offset, data in ((8192, b"first extent\n"),
                             (4 * 1024 * 1024 + 17, b"second extent\n")):
            scratch[offset:offset + len(data)] = data
        self.files = {
            "Image": b"test kernel\n",
            "scratch-template.ext4": bytes(scratch),
            "zero-template.ext4": bytes(2 * 1024 * 1024 + 17),
            "trailer": b"after the sparse files\n",
        }
        self.vm = {"root": "sparse-vm", "files": {
            name: {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
            for name, data in self.files.items()}}

    def test_sparse_files_and_following_member_extract_with_exact_hashes(self):
        with tarfile.open(FIXTURE, "r|gz") as archive:
            sparse = [entry.name for entry in archive if entry.issparse()]
        self.assertEqual(sparse, ["sparse-vm/scratch-template.ext4", "sparse-vm/zero-template.ext4"])
        destination = self.root / "vm"
        runtime.extract_vm(FIXTURE, destination, self.vm)
        for name, data in self.files.items():
            with self.subTest(name=name):
                path = destination / name
                self.assertEqual(path.read_bytes(), data)
                runtime.verify_file(path, self.vm["files"][name])
                if name.endswith(".ext4"):
                    stat = path.stat()
                    self.assertLess(stat.st_blocks * 512, stat.st_size // 2,
                                    "Zero-filled holes must remain sparse on disk")

    def test_sparse_logical_size_must_match_signed_inventory(self):
        self.vm["files"]["scratch-template.ext4"]["bytes"] += 1
        with self.assertRaisesRegex(ValueError, "Unexpected file"):
            runtime.extract_vm(FIXTURE, self.root / "vm", self.vm)

    def test_sparse_holes_are_included_in_signed_hash_check(self):
        for name in ("scratch-template.ext4", "zero-template.ext4"):
            with self.subTest(name=name):
                original = self.vm["files"][name]["sha256"]
                self.vm["files"][name]["sha256"] = "0" * 64
                with self.assertRaisesRegex(ValueError, "Unpacked VM checksum mismatch"):
                    runtime.extract_vm(FIXTURE, self.root / name, self.vm)
                self.vm["files"][name]["sha256"] = original


if __name__ == "__main__":
    unittest.main()
