from dataclasses import replace
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest

import numpy as np
from PIL import Image
import pymupdf

from booklet import Cancelled, Job, existing_output_identity, read_sides, run_job
from formats import FORMATS, PDF_FAX_CODECS, PDF_PREDICTORS, SCAN_COLOR_MODES, TIFF_CODECS


class BookletTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.source = self.root / "scan.tif"
        scans = []
        for left, right in ((8, 1), (2, 7), (6, 3), (4, 5)):
            side = Image.new("RGB", (129, 65), self.color(right))
            side.paste(self.color(left), (0, 0, 64, 65))
            scans.append(side)
        scans[0].save(self.source, save_all=True, append_images=scans[1:], dpi=(200, 300))

    @staticmethod
    def color(number):
        return (number * 24, 100, 70)

    def export(self, format_name, name="output", sources=None, **options):
        target, count = run_job(Job(sources or (self.source,), self.root, name, format_name, options))
        self.assertEqual(count, 8)
        return [target] if target.is_file() else sorted(target.iterdir())

    def test_every_format_round_trips_and_keeps_order(self):
        for format_name in FORMATS:
            with self.subTest(format_name=format_name):
                paths = self.export(format_name, name=format_name)
                images = [image for path in paths for image in read_sides(path, 300)]
                self.assertEqual(len(images), 8)
                for number, image in enumerate(images, 1):
                    with self.subTest(number=number):
                        actual = image.getpixel((10, 10))
                        expected = self.color(number)
                        tolerance = 3 if format_name == "JPEG" else 0
                        self.assertLessEqual(max(abs(a - b) for a, b in zip(actual, expected)), tolerance)
                        if format_name != "PDF":
                            self.assertEqual(image.width, 65 if number in (1, 3, 5, 7) else 64)

    def test_pdf_and_tiff_frames_share_global_order(self):
        tiff = self.root / "first.tif"
        pdf = self.root / "rest.pdf"
        scans = list(read_sides(self.source, 300))
        scans[0].save(tiff)
        with pymupdf.open() as document:
            for index, side in enumerate(scans[1:]):
                image_path = self.root / f"side-{index}.png"
                side.save(image_path)
                page = document.new_page(width=129, height=65)
                page.insert_image(page.rect, filename=str(image_path))
            document.save(pdf)
        paths = self.export("PNG", sources=(tiff, pdf))
        for number, path in enumerate(paths, 1):
            with Image.open(path) as image:
                self.assertEqual(image.getpixel((10, 10)), self.color(number))

    def test_default_pdf_input_rendering_is_600_dpi(self):
        source = self.root / "small.pdf"
        with pymupdf.open() as document:
            document.new_page(width=72, height=36)
            document.save(source)
        output, count = run_job(Job((source,), self.root, "rendered", "PNG", {}))
        self.assertEqual(count, 2)
        with Image.open(output / "001.png") as image:
            self.assertEqual(image.size, (300, 300))
            self.assertAlmostEqual(image.info["dpi"][0], 600, places=1)

    def test_tiff_compression_tags_and_bigtiff(self):
        expected_tags = (5, 8, 32773, 1, 7, 2, 3, 4, 34925)
        for index, (codec, expected) in enumerate(zip(TIFF_CODECS, expected_tags, strict=True)):
            with self.subTest(codec=codec):
                path, = self.export("TIFF", name=f"tiff-{index}", compression=codec, big_tiff=True)
                with Image.open(path) as image:
                    self.assertEqual(image.n_frames, 8)
                    image.seek(7)
                    self.assertEqual(image.tag_v2[259], expected)
                    image.load()
                with path.open("rb") as stream:
                    self.assertEqual(stream.read(4), b"II+\x00" if expected == 1 else b"II*\x00")

    def test_rgb_jpeg_preserves_color_and_non_square_dpi(self):
        path = self.export("JPEG", rgb=True)[0]
        with Image.open(path) as image:
            self.assertEqual(image.getpixel((10, 10)), self.color(1))
        image = next(read_sides(path, 300))
        self.assertEqual(image.info["dpi"], (200, 300))

    def test_lossy_modes_and_single_page_pdf(self):
        for format_name in ("AVIF", "HEIF", "JP2", "JXL"):
            with self.subTest(format_name=format_name):
                paths = self.export(format_name, name=format_name, mode="有损")
                self.assertEqual(len(paths), 8)
                image = next(read_sides(paths[0], 300))
                self.assertEqual(image.size, (65, 65))
        paths = self.export("PDF", name="pdf-jpeg", mode="JPEG（有损）", combined=False, dpi=150)
        self.assertEqual(len(paths), 8)
        with pymupdf.open(paths[0]) as document:
            self.assertEqual(len(document), 1)
            self.assertAlmostEqual(document[0].rect.width, 65 * 72 / 150, places=4)
            xref = document[0].get_images()[0][0]
            self.assertEqual(document.xref_get_key(xref, "Filter"), ("name", "/DCTDecode"))

    def test_lossless_jp2_in_pdf(self):
        rng = np.random.default_rng(15)
        for dtype, shape, combined in ((np.uint8, (23, 69, 3), True), (np.uint16, (23, 69), False)):
            with self.subTest(dtype=dtype, combined=combined):
                data = rng.integers(0, np.iinfo(dtype).max + 1, shape, dtype=dtype)
                source = self.root / f"sample-{dtype.__name__}.png"
                Image.fromarray(data).save(source)
                result, count = run_job(Job((source,), self.root, dtype.__name__, "PDF",
                                            {"mode": "JP2（无损）", "combined": combined, "dpi": 72}))
                self.assertEqual(count, 2)
                paths = [result] if combined else sorted(result.glob("*.pdf"))
                self.assertEqual(len(paths), 1 if combined else 2)
                expected_pages = iter((data[:, 34:], data[:, :34]))
                for path in paths:
                    with pymupdf.open(path) as document:
                        for page in document:
                            expected = next(expected_pages)
                            xref = page.get_images()[0][0]
                            self.assertEqual(document.xref_get_key(xref, "Filter"), ("name", "/JPXDecode"))
                            with Image.open(BytesIO(document.extract_image(xref)["image"])) as embedded:
                                np.testing.assert_array_equal(np.asarray(embedded), expected)
                            if dtype == np.uint8:
                                pixmap = page.get_pixmap(dpi=72)
                                np.testing.assert_array_equal(
                                    np.frombuffer(pixmap.samples, dtype=np.uint8).reshape(expected.shape), expected)

    def test_pdf_native_streams_and_predictors(self):
        data = np.random.default_rng(20).integers(0, 256, (37, 83, 3), dtype=np.uint8)
        source = self.root / "random.png"
        Image.fromarray(data).save(source)
        expected = data[:, 41:]
        binary = np.asarray(Image.fromarray(expected).convert("L")) >= 170
        black_and_white = np.broadcast_to((binary * 255)[:, :, None], expected.shape)
        cases = [
            ("RunLength（无损）", "/RunLengthDecode", {}, expected),
            ("不压缩", None, {}, expected),
            ("CCITT Group 3（黑白）", "/CCITTFaxDecode", {"threshold": 170}, black_and_white),
            ("CCITT Group 4（黑白）", "/CCITTFaxDecode", {"threshold": 170}, black_and_white),
            ("JBIG2（黑白，无损）", "/JBIG2Decode", {"threshold": 170}, black_and_white),
            ("JP2（有损）", "/JPXDecode", {"quality_mode": "信噪比 dB", "quality_layer": 35}, None),
        ]
        for mode, pdf_filter in (("Deflate（无损）", "/FlateDecode"), ("LZW（无损）", "/LZWDecode")):
            cases.extend((mode, pdf_filter, {"stream_predictor": predictor, "compress_level": 3}, expected)
                         for predictor in PDF_PREDICTORS)

        for index, (mode, pdf_filter, options, original) in enumerate(cases):
            with self.subTest(mode=mode, options=options):
                name = f"pdf-codec-{index}"
                result, _ = run_job(Job((source,), self.root, name, "PDF", {"mode": mode, "dpi": 72, **options}))
                with pymupdf.open(result) as document:
                    self.assertEqual(len(document), 2)
                    page = document[0]
                    xref = page.get_images()[0][0]
                    self.assertEqual(document.xref_get_key(xref, "Filter"),
                                     ("name", pdf_filter) if pdf_filter else ("null", "null"))
                    if original is not None:
                        actual = np.frombuffer(page.get_pixmap().samples, dtype=np.uint8).reshape(expected.shape)
                        np.testing.assert_array_equal(actual, original)

    def test_lossless_jpeg_sof3(self):
        rng = np.random.default_rng(21)
        for mode, dtype, shape in (("RGB", np.uint8, (33, 71, 3)), ("I;16", np.uint16, (33, 71)),
                                   ("CMYK", np.uint8, (33, 71, 4))):
            with self.subTest(mode=mode):
                data = rng.integers(0, np.iinfo(dtype).max + 1, shape, dtype=dtype)
                source = self.root / "lossless.tif"
                image = Image.frombytes(mode, (71, 33), data.tobytes())
                image.save(source)
                result, _ = run_job(Job((source,), self.root, mode.replace(";", ""), "JPEG",
                                        {"mode": "无损", "predictor": 7}))
                output = result / "001.jpg"
                self.assertIn(b"\xff\xc3", output.read_bytes()[:128])
                np.testing.assert_array_equal(np.asarray(next(read_sides(output, 300))), data[:, 35:])

    def test_256_levels_survive_gray_exports(self):
        ramp = np.tile(np.arange(256, dtype=np.uint8), (45, 2))
        gray = Image.fromarray(ramp)
        source = self.root / "gray-in-rgb.png"
        gray.convert("RGB").save(source)
        for format_name in FORMATS:
            with self.subTest(format_name=format_name):
                options = {"mode": "无损"} if format_name == "JPEG" else {}
                target, _ = run_job(Job((source,), self.root, format_name, format_name, options))
                if format_name == "PDF":
                    with pymupdf.open(target) as document:
                        image = document[0].get_images()[0]
                        self.assertEqual((image[4], image[5]), (8, "DeviceGray"))
                        self.assertEqual(document.xref_stream(image[0]), ramp[:, 256:].tobytes())
                    continue
                path = target if target.is_file() else sorted(target.iterdir())[0]
                result = next(read_sides(path, 72))
                self.assertEqual(result.mode, "L")
                np.testing.assert_array_equal(np.asarray(result), ramp[:, 256:])

    def test_binary_scans_stay_one_bit(self):
        bitmap = np.random.default_rng(31).random((45, 131)) > 0.6
        source = self.root / "binary.png"
        Image.fromarray(bitmap).save(source)
        expected = bitmap[:, 65:]
        for format_name in ("BMP", "PNG", "TIFF", "JXL"):
            with self.subTest(format_name=format_name):
                output, _ = run_job(Job((source,), self.root, format_name, format_name, {}))
                path = output if output.is_file() else sorted(output.iterdir())[0]
                result = next(read_sides(path, 72))
                self.assertEqual(result.mode, "1")
                np.testing.assert_array_equal(np.asarray(result), expected)
        cases = [(mode, "无") for mode in ("LZW（无损）", "RunLength（无损）", "不压缩", *PDF_FAX_CODECS)]
        cases.extend(("Deflate（无损）", predictor) for predictor in PDF_PREDICTORS)
        for index, (mode, predictor) in enumerate(cases):
            with self.subTest(mode=mode, predictor=predictor):
                options = {"mode": mode, "dpi": 72, "stream_predictor": predictor, "threshold": 0}
                path, _ = run_job(Job((source,), self.root, f"binary-{index}", "PDF", options))
                with pymupdf.open(path) as document:
                    self.assertEqual(document[0].get_images()[0][4:6], (1, "DeviceGray"))
                    pix = document[0].get_pixmap(dpi=72, colorspace=pymupdf.csGRAY)
                    np.testing.assert_array_equal(np.frombuffer(pix.samples, np.uint8).reshape(expected.shape),
                                                  expected.astype(np.uint8) * 255)

    def test_two_color_indexed_images_keep_the_palette_and_bit_depth(self):
        data = np.random.default_rng(32).integers(0, 2, (45, 127), dtype=np.uint8)
        source = self.root / "双色.png"
        image = Image.frombytes("P", (127, 45), data.tobytes())
        image.putpalette([250, 80, 10, 20, 75, 205])
        image.save(source, bits=1)
        expected = np.asarray(image.convert("RGB"))[:, 63:]
        for format_name in ("BMP", "PNG", "TIFF"):
            with self.subTest(format_name=format_name):
                result, _ = run_job(Job((source,), self.root, format_name, format_name, {}))
                path = result if result.is_file() else sorted(result.iterdir())[0]
                with Image.open(path) as output:
                    np.testing.assert_array_equal(np.asarray(output.convert("RGB")), expected)
                    if format_name == "TIFF":
                        self.assertEqual(output.tag_v2[258], (1,))
                    else:
                        header = path.read_bytes()[:30]
                        bits = header[24] if format_name == "PNG" else int.from_bytes(header[28:30], "little")
                        self.assertEqual(bits, 1)

    def test_force_grayscale_and_preserve_rgb(self):
        source = self.root / "color.png"
        Image.new("RGB", (129, 65), "#2c548a").save(source)
        gray, _ = run_job(Job((source,), self.root, "gray", "PNG", {}, color_mode=SCAN_COLOR_MODES[2]))
        self.assertEqual(next(read_sides(gray / "001.png", 72)).mode, "L")
        Image.new("RGB", (129, 65), "#808080").save(source)
        color, _ = run_job(Job((source,), self.root, "preserved", "PNG", {}, color_mode=SCAN_COLOR_MODES[1]))
        self.assertEqual(next(read_sides(color / "001.png", 72)).mode, "RGB")

    def test_cancel_discards_partial_output(self):
        cancel = Event()

        def progress(done, total, message):
            if done == 1:
                cancel.set()

        with self.assertRaises(Cancelled):
            run_job(Job((self.source,), self.root, "cancelled", "PNG", {}), cancel, progress)
        self.assertEqual(list(self.root.iterdir()), [self.source])

    def test_combined_exports_are_files_in_selected_directory(self):
        for format_name, name, filename in (("PDF", "book.pdf", "book.pdf"),
                                            ("TIFF", "scans", "scans.tif"),
                                            ("TIFF", "archive.tiff", "archive.tiff")):
            with self.subTest(format_name=format_name, name=name):
                job = Job((self.source,), self.root, name, format_name, {})
                target, count = run_job(job)
                self.assertEqual(target, self.root / filename)
                self.assertEqual(count, 8)
                self.assertTrue(target.is_file())
                original = target.read_bytes()
                with self.assertRaises(FileExistsError):
                    run_job(job)
                self.assertEqual(target.read_bytes(), original)
        self.assertTrue(all(path.is_file() for path in self.root.iterdir()))

    def test_combined_export_preserves_file_created_during_export(self):
        target = self.root / "book.pdf"

        def progress(done, total, message):
            if done and done == total:
                target.write_bytes(b"already here")

        with self.assertRaises(FileExistsError):
            run_job(Job((self.source,), self.root, "book", "PDF", {}), progress=progress)
        self.assertEqual(target.read_bytes(), b"already here")
        self.assertEqual(set(self.root.iterdir()), {self.source, target})

    def test_confirmed_overwrite_replaces_file_after_success(self):
        target = self.root / "book.pdf"
        target.write_bytes(b"original")
        job = Job((self.source,), self.root, "book", "PDF", {})
        job = replace(job, overwrite_identity=existing_output_identity(job, target))
        cancel = Event()

        def progress(done, total, message):
            if done == 1:
                cancel.set()

        with self.assertRaises(Cancelled):
            run_job(job, cancel, progress)
        self.assertEqual(target.read_bytes(), b"original")
        result, _ = run_job(job)
        self.assertEqual(result, target)
        with pymupdf.open(target) as document:
            self.assertEqual(len(document), 8)

    def test_confirmed_overwrite_rejects_file_changed_during_export(self):
        target = self.root / "book.pdf"
        target.write_bytes(b"original")
        job = Job((self.source,), self.root, "book", "PDF", {})
        job = replace(job, overwrite_identity=existing_output_identity(job, target))

        def progress(done, total, message):
            if done and done == total:
                target.write_bytes(b"a different file")

        with self.assertRaises(FileExistsError):
            run_job(job, progress=progress)
        self.assertEqual(target.read_bytes(), b"a different file")

    def test_input_file_cannot_be_confirmed_for_overwrite(self):
        job = Job((self.source,), self.root, self.source.stem, "TIFF", {})
        with self.assertRaises(FileExistsError):
            existing_output_identity(job, self.source)

    def test_lossless_color_codecs_preserve_nonuniform_pixels(self):
        data = np.random.default_rng(41).integers(0, 256, (65, 128, 4), dtype=np.uint8)
        source = self.root / "alpha.png"
        Image.fromarray(data).save(source)
        for format_name in ("AVIF", "HEIF", "JP2", "JXL"):
            with self.subTest(format_name=format_name):
                target, _ = run_job(Job((source,), self.root, format_name, format_name, {}))
                path = target / ("001" + FORMATS[format_name][0])
                np.testing.assert_array_equal(np.asarray(next(read_sides(path, 300))), data[:, 64:])


if __name__ == "__main__":
    unittest.main()
