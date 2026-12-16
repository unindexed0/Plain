from pathlib import Path
from tempfile import TemporaryDirectory
import errno
import unittest
from unittest.mock import patch

import plain_filesystem as fs


class Filesystem(unittest.TestCase):
    def test_replacement_preserves_original_if_sync_or_publish_fails(self):
        for stage in ("fsync", "replace"):
            with self.subTest(stage=stage), TemporaryDirectory() as temp:
                root = Path(temp)
                (root / "source").write_bytes(b"new\0")
                (root / "target").write_bytes(b"original\0")
                with patch.object(fs.os, stage, side_effect=OSError(errno.EIO, "I/O error")):
                    with self.assertRaisesRegex(ValueError, "I/O error"):
                        fs.request(["replace", temp, "source", "target"])
                self.assertEqual((root / "target").read_bytes(), b"original\0")
                self.assertEqual(sorted(x.name for x in root.iterdir()), ["source", "target"])

    def test_copy_and_move_refuse_existing_destination(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "source").write_bytes(b"source")
            (root / "target").write_bytes(b"target")
            for action in ("copy", "move"):
                with self.assertRaisesRegex(ValueError, "exist"):
                    fs.request([action, temp, "source", "target"])
            self.assertEqual((root / "source").read_bytes(), b"source")
            self.assertEqual((root / "target").read_bytes(), b"target")

    def test_requires_caller_controlled_directory(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "ordinary shared folder").mkdir()
            (root / "ordinary shared folder").chmod(0o770)
            with self.assertRaisesRegex(ValueError, "not writable by group"):
                fs.request(["walk", temp, "ordinary shared folder", ""])


if __name__ == "__main__":
    unittest.main()
