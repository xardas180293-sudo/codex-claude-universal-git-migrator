"""Synthetic K8 fixtures, including an internally consistent false prefix CRC."""
import hashlib
import io
import os
from pathlib import Path
import struct
import sys
import tempfile
import tracemalloc
import unittest
from unittest.mock import patch
import zipfile
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import bounded_zip
import capsule
import txcript_pack


def digest(body):
    return hashlib.sha256(body).hexdigest()


def package(files, method=zipfile.ZIP_DEFLATED):
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=method) as archive:
        for name, body in sorted(files.items()):
            archive.writestr(name, body)
    return output.getvalue()


def prefix_claim(raw, prefix):
    altered = bytearray(raw)
    central = altered.rindex(b"PK\x01\x02")
    for start in (14, central + 16):
        struct.pack_into("<I", altered, start, zlib.crc32(prefix))
        struct.pack_into("<I", altered, start + 8, len(prefix))
    return bytes(altered)


class ArchiveTests(unittest.TestCase):
    def test_roundtrip_chunk_boundaries_and_empty_members(self):
        files = {"first": b"", "second": b"x" * (3 * bounded_zip.CHUNK),
                 "other/nested": bytes(range(256)) * 1025}
        for method in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            raw = package(files, method)
            with patch.object(zipfile.ZipFile, "read", side_effect=AssertionError):
                self.assertEqual(capsule._read(raw), files)
                with bounded_zip.open_zip(raw, capsule.MAX) as archive:
                    for item in archive.infolist():
                        self.assertTrue(all(0 < len(block) <= bounded_zip.CHUNK
                                            for block in bounded_zip.chunks(raw, archive, item)))

    def test_false_prefix_does_not_expand_in_memory(self):
        raw = package({"body": b"x" * (12 << 20)})
        for prefix in (b"", b"x" * 1024):
            altered = prefix_claim(raw, prefix)
            tracing = tracemalloc.is_tracing()
            if not tracing:
                tracemalloc.start()
            try:
                with self.assertRaises(ValueError):
                    capsule._read(altered)
                if not tracing:
                    self.assertLess(tracemalloc.get_traced_memory()[1], 2 << 20)
            finally:
                if not tracing:
                    tracemalloc.stop()

    def test_independent_crc_and_compression_checks(self):
        raw = bytearray(package({"body": b"data"}, zipfile.ZIP_STORED))
        raw[raw.index(b"data")] ^= 1
        with self.assertRaises(ValueError):
            capsule._read(bytes(raw))
        with self.assertRaises(ValueError):
            capsule._read(prefix_claim(package({"body": b"hello"}, zipfile.ZIP_STORED), b"he"))
        compressed = bytearray(package({"body": b"hello"}))
        for pos in (18, compressed.rindex(b"PK\x01\x02") + 20):
            compressed[pos] -= 1
        with self.assertRaises(ValueError):
            capsule._read(bytes(compressed))

    def test_directory_and_total_budget_before_inflation(self):
        raw = package({"a": b"abc", "b": b"def"})
        with patch.object(zipfile.ZipFile, "open", side_effect=AssertionError):
            with self.assertRaises(ValueError), bounded_zip.open_zip(raw, 5):
                pass
        altered = bytearray(raw)
        struct.pack_into("<HH", altered, len(raw) - 14, 1, 1)
        with patch.object(zipfile, "ZipFile", side_effect=AssertionError):
            with self.assertRaises(ValueError):
                capsule._read(bytes(altered))
            with self.assertRaises(ValueError), bounded_zip.open_zip(raw, 32, 1):
                pass

    def test_runtime_and_dotfile_readback(self):
        import runtime_backup
        import backup_inspect
        files = {"module.py": b"data" * 2048}
        with tempfile.TemporaryDirectory(dir=os.getenv("MIGRATION_TEST_TARGET")) as tmp:
            root = Path(tmp).resolve()
            path = root / "local.zip"
            with zipfile.ZipFile(path, "w") as archive:
                item = zipfile.ZipInfo("module.py")
                item.external_attr = 0o100600 << 16
                archive.writestr(item, files["module.py"], compress_type=zipfile.ZIP_DEFLATED)
            with patch.object(runtime_backup, "NAMES", list(files)), \
                    patch.object(runtime_backup, "_verify", side_effect=lambda items: items), \
                    patch.object(zipfile.ZipFile, "read", side_effect=AssertionError):
                data = path.read_bytes()
                self.assertEqual(runtime_backup._checked(path, digest(data)), (files, data))
        raw = package({"folder/": b"", "folder/file": b"test"})
        with backup_inspect.bounded_zip.open_zip(raw, 32 << 20) as archive:
            self.assertEqual(bounded_zip.member(raw, archive, archive.getinfo("folder/")), b"")

    def test_streaming_writer_and_zip64_local_header(self):
        class NonSeekable(io.BytesIO):
            def seek(self, *args):
                raise io.UnsupportedOperation()
        for stream in (NonSeekable(), io.BytesIO()):
            with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED) as out:
                out.comment = b"synthetic"
                with out.open("body", "w", force_zip64=True) as writer:
                    writer.write(b"content")
            self.assertEqual(capsule._read(stream.getvalue()), {"body": b"content"})

    def test_txcript_checks_every_member_before_output(self):
        files = {"a": b"a" * (2 << 20), "sub/item": b"body"}
        expected = {key: digest(value) for key, value in files.items()}
        raw = package(files)
        with tempfile.TemporaryDirectory(dir=os.getenv("MIGRATION_TEST_TARGET")) as tmp:
            folder = Path(tmp).resolve() / "output"
            with self.assertRaises(ValueError):
                txcript_pack._unpack(raw, folder, {**expected, "sub/item": digest(b"bad")}, digest(raw))
            self.assertFalse(folder.exists())
            forged = prefix_claim(package({"one": files["a"]}), b"a")
            with self.assertRaises(ValueError):
                txcript_pack._unpack(forged, folder, {"one": digest(b"a")}, digest(forged))
            self.assertFalse(folder.exists())
            with patch.object(zipfile.ZipFile, "read", side_effect=AssertionError):
                txcript_pack._unpack(raw, folder, expected, digest(raw))
            for name, data in files.items():
                self.assertEqual((folder / name).read_bytes(), data)


if __name__ == "__main__":
    unittest.main()
