"""Read scan sides in order and publish the resulting pages in reading order."""

from dataclasses import dataclass
from io import BytesIO
import math
from pathlib import Path
import re
import shutil
from stat import S_ISREG
from tempfile import TemporaryDirectory
from threading import Event

import imagecodecs
import numpy as np
from PIL import Image, ImageOps, TiffImagePlugin, UnidentifiedImageError
import pillow_heif
import pymupdf

from formats import FORMATS, PDF_STREAM_MODES, SCAN_COLOR_MODES, export_options, save_page, scan_color
from pdf_images import embed_pdf_image


pillow_heif.register_heif_opener()

INPUT_EXTENSIONS = (".jpg", ".jpeg", ".jpe", ".png", ".tif", ".tiff", ".pdf", ".avif",
                    ".heif", ".heic", ".hif", ".jp2", ".j2k", ".j2c", ".jpc", ".jpx", ".jxl", ".bmp", ".dib")
DEFAULT_DPI = (600, 600)
DEFAULT_PDF_RENDER_DPI = 600
JPEG_EXTENSIONS = {".jpg", ".jpeg", ".jpe"}


class Cancelled(Exception):
    pass


@dataclass(frozen=True)
class Job:
    sources: tuple[Path, ...]
    output_dir: Path
    name: str
    format_name: str
    options: dict
    render_dpi: int = DEFAULT_PDF_RENDER_DPI
    rotate_backs: bool = False
    overwrite_identity: tuple[int, int, int, int] | None = None
    color_mode: str = SCAN_COLOR_MODES[0]


def natural_key(path: Path):
    return tuple(int(part) if part.isascii() and part.isdigit() else part.casefold()
                 for part in re.split(r"([0-9]+)", path.name))


def page_numbers(side_index, total_pages):
    """Return the left and right page numbers for a zero-based scan side."""
    outer = total_pages - side_index
    inner = side_index + 1
    return (outer, inner) if side_index % 2 == 0 else (inner, outer)


def check_cancelled(cancel):
    if cancel.is_set():
        raise Cancelled()


def open_pdf(path):
    pdf = pymupdf.open(path)
    if pdf.needs_pass:
        pdf.close()
        raise ValueError("PDF 有密码保护。请先解锁后再导入。")
    return pdf


def count_sides(path):
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        with open_pdf(path) as pdf:
            return len(pdf)
    if suffix == ".jxl":
        return imagecodecs.jpegxl_decode(path.read_bytes(), _info=True)["frames"]
    try:
        image = Image.open(path)
    except UnidentifiedImageError:
        if suffix not in JPEG_EXTENSIONS:
            raise
        # Pillow does not identify every sample precision of lossless JPEG.
        return 1
    with image:
        return getattr(image, "n_frames", 1)


def read_sides(path, render_dpi, *, grayscale_pdf=False):
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        with open_pdf(path) as pdf:
            for page in pdf:
                colorspace = pymupdf.csGRAY if grayscale_pdf else pymupdf.csRGB
                pixmap = page.get_pixmap(dpi=render_dpi, colorspace=colorspace, alpha=False)
                image = Image.frombytes("L" if grayscale_pdf else "RGB", (pixmap.width, pixmap.height), pixmap.samples)
                image.info["dpi"] = (render_dpi, render_dpi)
                yield image
    elif suffix == ".jxl":
        data = path.read_bytes()
        info = imagecodecs.jpegxl_decode(data, _info=True)
        if info["planar"]:
            raise ValueError("暂不支持带额外平面通道的 JXL。")
        for index in range(info["frames"]):
            pixels = imagecodecs.jpegxl_decode(data, index=index, numthreads=0)
            if pixels.dtype == np.uint16 and pixels.ndim == 3:
                pixels = np.rint(pixels / 257).astype(np.uint8)
            elif np.issubdtype(pixels.dtype, np.floating):
                pixels = np.rint(np.clip(pixels, 0, 1) * 255).astype(np.uint8)
            image = Image.fromarray(pixels != 0 if pixels.ndim == 2 and info["bitspersample"] == 1 else pixels)
            if info.get("iccprofile"):
                image.info["icc_profile"] = info["iccprofile"]
            yield image
    else:
        try:
            source = Image.open(path)
        except UnidentifiedImageError:
            if suffix not in JPEG_EXTENSIONS:
                raise
            yield Image.fromarray(imagecodecs.jpeg8_decode(path.read_bytes()))
            return
        with source as image:
            for index in range(getattr(image, "n_frames", 1)):
                image.seek(index)
                orientation = image.getexif().get(274, 1)
                image.load()
                dpi = source_dpi(image)
                oriented = ImageOps.exif_transpose(image)
                oriented.info["dpi"] = dpi[::-1] if orientation in (5, 6, 7, 8) else dpi
                yield oriented


def source_dpi(image):
    exif = image.getexif()
    try:
        if exif.get(296) in (2, 3) and 282 in exif and 283 in exif:
            multiplier = 2.54 if exif[296] == 3 else 1
            x, y = float(exif[282]) * multiplier, float(exif[283]) * multiplier
        else:
            x, y = map(float, image.info["dpi"])
        if all(math.isfinite(value) and 1 <= value <= 100_000 for value in (x, y)):
            return x, y
    except (KeyError, TypeError, ValueError, OverflowError):
        pass
    return DEFAULT_DPI


def split_side(image):
    width, height = image.size
    midpoint = width // 2
    if not midpoint:
        raise ValueError("扫描面至少需要 2 个像素宽。")
    return (image.crop((0, 0, midpoint, height)), image.crop((midpoint, 0, width, height)))


def write_pdf(path, pages, options, cancel, advance):
    mode = options["mode"]
    with pymupdf.open() as document:
        for image_path, (pixel_width, pixel_height), dpi in pages:
            check_cancelled(cancel)
            dpi_x, dpi_y = (options["dpi"],) * 2 if options["dpi"] else dpi
            page = document.new_page(width=pixel_width * 72 / dpi_x, height=pixel_height * 72 / dpi_y)
            embed_pdf_image(page, image_path, options)
            image_path.unlink()
            advance()
        compress = mode != "不压缩"
        document.save(path, deflate=compress, deflate_images=compress, garbage=3)


def write_tiff(path, pages, cancel, advance):
    with path.open("w+b") as stream:
        writer = TiffImagePlugin.AppendingTiffWriter(stream)
        try:
            for image_path, _, _ in pages:
                check_cancelled(cancel)
                with image_path.open("rb") as frame:
                    shutil.copyfileobj(frame, writer)
                writer.newFrame()
                image_path.unlink()
                advance()
        finally:
            # All complete frames were finalized by newFrame. Mark the BytesIO
            # wrapper closed so its destructor cannot touch the underlying file.
            BytesIO.close(writer)


def validate_job(job):
    if not job.sources:
        raise ValueError("请添加扫描文件。")
    if not job.output_dir.is_dir():
        raise ValueError("请选择一个已存在的输出文件夹。")
    if (not job.name or job.name.endswith((".", " ")) or
            any(ord(char) < 32 or char in '<>:"/\\|?*' for char in job.name) or
            re.fullmatch(r"(?i)(CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])(?:\..*)?", job.name)):
        raise ValueError("请填写有效的输出名称。")
    if not 36 <= job.render_dpi <= 1200:
        raise ValueError("PDF 输入 DPI 须在 36–1200 之间。")
    if job.color_mode not in SCAN_COLOR_MODES:
        raise ValueError("不支持的灰阶处理方式。")
    return export_options(job.format_name, job.options)


def output_suffix(format_name, name):
    extension = FORMATS[format_name][0]
    suffixes = (".tif", ".tiff") if format_name == "TIFF" else (extension,)
    return "" if name.lower().endswith(suffixes) else extension


def output_path(job, options):
    suffix = output_suffix(job.format_name, job.name) if options.get("combined") else ""
    return job.output_dir / (job.name + suffix)


def existing_output_identity(job, path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not S_ISREG(info.st_mode):
        raise FileExistsError(f"此路径无法作为输出文件覆盖：{path}")
    resolved = path.resolve()
    if any(source.resolve() == resolved for source in job.sources):
        raise FileExistsError(f"输出文件与扫描源文件同名，请更改输出名称：{path}")
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def run_job(job, cancel=None, progress=None):
    cancel = cancel if cancel is not None else Event()
    if progress is None:
        def progress(done, total, message):
            pass

    options = validate_job(job)
    extension = FORMATS[job.format_name][0]
    combined = options.get("combined", False)
    target = output_path(job, options)
    conflict_message = f"输出路径已存在，请更改名称：{target}"
    if combined and job.overwrite_identity is not None:
        if existing_output_identity(job, target) != job.overwrite_identity:
            raise FileExistsError(f"同名文件已发生变化，请重新确认：{target}")
    elif target.exists() or target.is_symlink():
        raise FileExistsError(conflict_message)
    counts = []
    for path in job.sources:
        check_cancelled(cancel)
        progress(0, 0, f"正在检查 {path.name}")
        try:
            count = count_sides(path)
            if count < 1:
                raise ValueError("文件没有扫描页。")
        except Exception as exc:
            raise ValueError(f"无法读取 {path.name}：{exc}") from exc
        counts.append(count)

    total_pages = 2 * sum(counts)
    digits = max(3, len(str(total_pages)))
    is_pdf = job.format_name == "PDF"
    part_extension = PDF_STREAM_MODES[options["mode"]] if is_pdf else extension
    work_total = total_pages * (2 if combined or is_pdf else 1)
    completed = 0

    def advance(message="正在合并输出页"):
        nonlocal completed
        completed += 1
        progress(completed, work_total, message)

    with TemporaryDirectory(prefix=".booklet-", dir=job.output_dir) as staging:
        work = Path(staging)
        output = work / ("result" + extension if combined else "result")
        if not combined:
            output.mkdir()
        pages = {}
        side_index = 0
        for path, expected_count in zip(job.sources, counts):
            frame_index = 0
            try:
                for image in read_sides(path, job.render_dpi, grayscale_pdf=job.color_mode == SCAN_COLOR_MODES[2]):
                    check_cancelled(cancel)
                    frame_index += 1
                    if frame_index > expected_count:
                        raise ValueError("处理时文件页数发生变化。")
                    if job.rotate_backs and side_index % 2:
                        image = image.transpose(Image.Transpose.ROTATE_180)
                    dpi = image.info.get("dpi", DEFAULT_DPI)
                    for number, half in zip(page_numbers(side_index, total_pages), split_side(image)):
                        check_cancelled(cancel)
                        stem = f"{number:0{digits}d}"
                        if is_pdf or combined:
                            part = work / (stem + part_extension)
                            pages[number] = (part, half.size, dpi)
                        else:
                            part = output / (stem + extension)
                        save_page(scan_color(half, job.color_mode), part, job.format_name, options, dpi)
                        advance(f"{path.name} · 扫描面 {side_index + 1}/{total_pages // 2} · 第 {number} 页")
                    side_index += 1
                if frame_index != expected_count:
                    raise ValueError("处理时文件页数发生变化。")
            except Cancelled:
                raise
            except Exception as exc:
                raise ValueError(f"{path.name}（文件内第 {max(1, frame_index)} 个扫描面）：{exc}") from exc

        if combined:
            ordered = (pages[number] for number in range(1, total_pages + 1))
            if is_pdf:
                write_pdf(output, ordered, options, cancel, advance)
            else:
                write_tiff(output, ordered, cancel, advance)
        elif is_pdf:
            for number in range(1, total_pages + 1):
                write_pdf(output / f"{number:0{digits}d}.pdf", [pages[number]], options, cancel, advance)

        check_cancelled(cancel)
        if combined and job.overwrite_identity is not None:
            if existing_output_identity(job, target) != job.overwrite_identity:
                raise FileExistsError(f"同名文件已发生变化，请重新确认：{target}")
            output.replace(target)
        elif combined:
            # Reserve the filename exclusively so a concurrent export cannot be overwritten.
            try:
                target.touch(exist_ok=False)
            except FileExistsError as exc:
                raise FileExistsError(conflict_message) from exc
            try:
                output.replace(target)
            except OSError:
                target.unlink(missing_ok=True)
                raise
        else:
            if target.exists() or target.is_symlink():
                raise FileExistsError(conflict_message)
            output.rename(target)
    return target, total_pages
