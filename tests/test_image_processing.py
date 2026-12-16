import importlib.util
from pathlib import Path
import tempfile
import unittest

try:
    from PIL import Image
except ImportError:
    Image = None


@unittest.skipIf(Image is None, "Pillow is an optional image dependency")
class ImageProcessing(unittest.TestCase):
    def setUp(self):
        code = Path(__file__).resolve().parents[1] / "runtime/plain_image.py"
        spec = importlib.util.spec_from_file_location("plain_image", code)
        self.api = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.api)
        fixture = tempfile.TemporaryDirectory()
        self.addCleanup(fixture.cleanup)
        self.folder = Path(fixture.name)
        self.source = self.folder / "original.png"
        with Image.new("RGBA", (12, 8), (20, 40, 60, 123)) as image:
            image.save(self.source)

    def test_fit_does_not_enlarge_and_crop_preserves_alpha(self):
        fit = self.folder / "fit.png"
        crop = self.folder / "crop.png"
        self.assertEqual(self.api.resize(self.source, fit, 99, 30), str(fit))
        self.assertEqual(self.api.crop(self.source, crop, 10, 5, 2, 3), str(crop))
        for path, size in ((fit, (12, 8)), (crop, (2, 3))):
            with Image.open(path) as image:
                self.assertEqual(image.size, size)
                self.assertEqual(image.getpixel((0, 0)), (20, 40, 60, 123))

    def test_invalid_operations_preserve_destination(self):
        target = self.folder / "kept.png"
        target.write_bytes(b"existing result")
        broken = self.folder / "truncated.png"
        broken.write_bytes(self.source.read_bytes()[:40])
        with self.assertRaises(ValueError):
            self.api.resize(broken, target, 3, 3)
        with self.assertRaisesRegex(ValueError, "outside"):
            self.api.crop(self.source, target, 11, 0, 2, 2)
        with self.assertRaisesRegex(ValueError, "bounds"):
            self.api.resize(self.source, target, 8192, 8192)
        self.assertEqual(target.read_bytes(), b"existing result")
        jpeg = self.folder / "absent.jpg"
        with self.assertRaisesRegex(ValueError, "transparency"):
            self.api.resize(self.source, jpeg, 3, 3)
        self.assertFalse(jpeg.exists())
        self.assertEqual(list(self.folder.glob(".plain-image-*")), [])
