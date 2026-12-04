import hashlib
import io
import json
import stat
import struct
import unittest
from unittest.mock import patch
import warnings
import zipfile

from openrsi_space.common import (
    RESERVED,
    OpenRSIError,
    canonical,
    digest_files,
    make_bundle,
    open_bundle,
)


def zip_members(members):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, data in members:
            archive.writestr(name, data)
    return buffer.getvalue()


class BundleValidationTests(unittest.TestCase):
    def setUp(self):
        self.document = {
            "schema_version": 1, "kind": "harness", "id": "example",
            "title": "Café", "agent": "example",
        }
        self.files = {
            "harness.json": json.dumps(self.document, indent=2).encode() + b"\n",
            "evidence.json": b'{"score": 1, "notes": "sample"}\n',
            "assets/café.bin": b"\x00\xff",
        }

    def bundle(self, *, snapshot=None, extra=()):
        if snapshot is None:
            snapshot, _ = make_bundle(self.files)
        if isinstance(snapshot, dict):
            snapshot = json.dumps(snapshot, indent=2, ensure_ascii=False).encode()
        return zip_members([*self.files.items(), (RESERVED, snapshot), *extra])

    def assert_bundle_error(self, content, message, error_type=OpenRSIError):
        with self.assertRaises(error_type) as caught:
            open_bundle(content)
        self.assertIs(type(caught.exception), error_type)
        self.assertEqual(str(caught.exception), message)

    def test_round_trip_hashes_raw_members_and_returns_exact_snapshot(self):
        hashes = {name: hashlib.sha256(data).hexdigest()
                  for name, data in sorted(self.files.items())}
        version = hashlib.sha256(
            json.dumps(hashes, separators=(",", ":"), ensure_ascii=False).encode()
        ).hexdigest()
        expected = {
            "schema_version": 1, "kind": "harness", "id": "example",
            "version": version, "document": self.document, "files": hashes,
        }
        snapshot, archive = make_bundle(self.files)
        self.assertEqual(snapshot, expected)
        self.assertEqual(digest_files(self.files), version)
        self.assertEqual(open_bundle(archive), (expected, self.files))
        self.assertEqual(open_bundle(self.bundle()), (expected, self.files))
        self.assertEqual(list(open_bundle(self.bundle())[1]), list(self.files))

    def test_open_does_not_write_an_archive(self):
        snapshot, archive = make_bundle(self.files)
        with patch.object(zipfile.ZipFile, "writestr", side_effect=AssertionError("Unexpected ZIP write")):
            self.assertEqual(open_bundle(archive), (snapshot, self.files))

    def test_open_hashes_each_payload_once(self):
        snapshot, archive = make_bundle(self.files)
        with patch("openrsi_space.common.hashlib.sha256", wraps=hashlib.sha256) as sha256:
            self.assertEqual(open_bundle(archive), (snapshot, self.files))
        self.assertCountEqual([call.args[0] for call in sha256.call_args_list],
                              [*self.files.values(), canonical(snapshot["files"])])

    def test_legacy_json_duplicate_keys_and_bom(self):
        self.files["harness.json"] = (
            json.dumps(self.document).replace('"id": "example"', '"id": NaN, "id": "example"')
            .encode("utf-16")
        )
        snapshot, _ = make_bundle(self.files)
        declared = json.dumps(snapshot).replace('"kind": "harness"', '"kind": "run", "kind": "harness"', 1)
        self.assertEqual(open_bundle(self.bundle(snapshot=declared.encode("utf-8-sig"))),
                         (snapshot, self.files))

    def test_equivalent_declaration_returns_the_rebuilt_snapshot(self):
        snapshot, _ = make_bundle(self.files)
        recovered, _ = open_bundle(self.bundle(snapshot={**snapshot, "schema_version": True}))
        self.assertEqual(recovered, snapshot)
        self.assertIs(type(recovered["schema_version"]), int)

    def test_nonfinite_manifest_fails_even_when_snapshot_disagrees(self):
        for literal in (b"NaN", b"Infinity", b"-Infinity", b"1e999"):
            with self.subTest(literal=literal):
                self.files["harness.json"] = canonical(self.document)[:-1] + b',"extra":' + literal + b"}"
                with self.assertRaises(ValueError) as expected:
                    canonical(float(literal))
                self.assert_bundle_error(self.bundle(snapshot={}), str(expected.exception), ValueError)

    def test_nonfinite_snapshot_disagrees(self):
        snapshot, _ = make_bundle(self.files)
        snapshot["extra"] = float("nan")
        self.assert_bundle_error(self.bundle(snapshot=snapshot), "Bundle does not match its content hashes.")

    def test_invalid_json_and_encoding_in_either_document(self):
        for name in ("harness.json", RESERVED):
            with self.subTest(name=name):
                members = dict(self.files, **{RESERVED: b"{}"})
                members[name] = b"!"
                self.assert_bundle_error(
                    zip_members(members.items()), "Invalid bundle: Expecting value: line 1 column 1 (char 0)",
                )
                members[name] = b'{"extra":"\xff"}'
                self.assert_bundle_error(
                    zip_members(members.items()),
                    "'utf-8' codec can't decode byte 0xff in position 10: invalid start byte",
                    UnicodeDecodeError,
                )

    def test_unpaired_surrogate_in_manifest_fails_serialization(self):
        self.files["harness.json"] = canonical(self.document)[:-1] + b',"extra":"\\ud800"}'
        with self.assertRaises(UnicodeEncodeError) as caught:
            open_bundle(self.bundle(snapshot={}))
        self.assertEqual(caught.exception.encoding, "utf-8")
        self.assertEqual(caught.exception.reason, "surrogates not allowed")

    def test_missing_snapshot_manifest_or_payload(self):
        self.assert_bundle_error(zip_members(self.files.items()), f"Invalid bundle: {RESERVED!r}")
        snapshot, _ = make_bundle(self.files)
        del self.files["evidence.json"]
        self.assert_bundle_error(self.bundle(snapshot=snapshot), "Bundle does not match its content hashes.")
        del self.files["harness.json"]
        self.assert_bundle_error(
            self.bundle(snapshot=snapshot),
            "A bundle must contain exactly one problem, harness, or run manifest.",
        )

    def test_conflicting_and_invalid_manifests(self):
        self.assert_bundle_error(
            self.bundle(snapshot={}, extra=[("problem.json", b"{}")]),
            "A bundle must contain exactly one problem, harness, or run manifest.",
        )
        self.files["harness.json"] = b"{}"
        self.assert_bundle_error(self.bundle(snapshot={}), "Expected a schema_version: 1 document.")
        self.files["problem.json"] = canonical(self.document)
        del self.files["harness.json"]
        self.assert_bundle_error(self.bundle(snapshot={}), "Manifest filename and kind disagree.")

    def test_wrong_snapshot_or_member_hashes(self):
        snapshot, _ = make_bundle(self.files)
        for declared in (
            {**snapshot, "version": "0" * 64},
            {**snapshot, "files": {**snapshot["files"], "evidence.json": "0" * 64}},
            {**snapshot, "document": {**self.document, "title": "Another title"}},
            {**snapshot, "extra": True},
        ):
            with self.subTest(declared=declared):
                self.assert_bundle_error(self.bundle(snapshot=declared), "Bundle does not match its content hashes.")
        for name in ("harness.json", "evidence.json"):
            with self.subTest(member=name), patch.dict(self.files, {name: self.files[name].strip()}):
                self.assert_bundle_error(self.bundle(snapshot=snapshot), "Bundle does not match its content hashes.")

    def test_bad_zip_and_crc(self):
        self.assert_bundle_error(b"invalid", "Invalid bundle: File is not a zip file")
        archive = self.bundle()
        corrupted = archive.replace(self.files["evidence.json"], b"x" * len(self.files["evidence.json"]))
        self.assertNotEqual(corrupted, archive)
        self.assert_bundle_error(corrupted, "Invalid bundle: Bad CRC-32 for file 'evidence.json'")

    def test_duplicate_archive_paths(self):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            archive = self.bundle(extra=[("evidence.json", b"duplicate")])
        self.assert_bundle_error(archive, "Duplicate paths in bundle.")

    def test_path_and_entry_restrictions(self):
        for name in ("../outside", "/absolute", "sub/../outside", "sub\\file", "sub//file", "directory/"):
            with self.subTest(name=name):
                self.assert_bundle_error(self.bundle(extra=[(name, b"")]), f"Unsafe relative path: {name!r}")
        symlink = zipfile.ZipInfo("link")
        symlink.create_system = 3
        symlink.external_attr = (stat.S_IFLNK | 0o777) << 16
        self.assert_bundle_error(
            self.bundle(extra=[(symlink, b"target")]),
            "Directory entries and symlinks are not supported.",
        )
        for name in ("nested/.git/config", ".env.local", "nested/.venv/config"):
            with self.subTest(name=name):
                self.assert_bundle_error(self.bundle(extra=[(name, b"")]), f"Excluded file in bundle: {name}")

    def test_legacy_filename_must_fit_when_encoded_as_utf8(self):
        for name in ("x" + "é" * 32767, "é" * 32768):
            utf8_length = len(name.encode())
            with self.subTest(utf8_length=utf8_length):
                files = {**self.files, name: b""}
                wire_name = "y" * len(name)
                members = [*self.files.items(), (wire_name, b"")]
                if utf8_length == 65535:
                    snapshot, _ = make_bundle(files)
                    archive = zip_members([*members, (RESERVED, canonical(snapshot))])
                    archive = archive.replace(wire_name.encode(), name.encode("cp437"))
                    self.assertEqual(open_bundle(archive), (snapshot, files))
                else:
                    with self.assertRaises(struct.error) as expected:
                        make_bundle(files)
                    archive = zip_members([*members, (RESERVED, b"{}")])
                    archive = archive.replace(wire_name.encode(), name.encode("cp437"))
                    self.assert_bundle_error(archive, str(expected.exception), struct.error)

    def test_compressed_size_expanded_size_and_entry_count_limits(self):
        archive = self.bundle()
        with patch("openrsi_space.common.MAX_BUNDLE_BYTES", len(archive) - 1):
            self.assert_bundle_error(archive, "Bundle exceeds 64 MiB.")
        self.files["compressible.txt"] = b"x" * (128 * 1024)
        _, compressed = make_bundle(self.files)
        with patch("openrsi_space.common.MAX_BUNDLE_BYTES", len(compressed)):
            self.assert_bundle_error(compressed, "Expanded bundle exceeds the allowed size.")
        too_many = zip_members((f"entry-{index}", b"") for index in range(2002))
        self.assert_bundle_error(too_many, "Expanded bundle exceeds the allowed size.")


if __name__ == "__main__":
    unittest.main()
