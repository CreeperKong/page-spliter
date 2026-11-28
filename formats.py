"""Export settings and encoders for split scan pages."""

from dataclasses import dataclass
from io import BytesIO
from pathlib import Path

import imagecodecs
import numpy as np
from PIL import Image, ImageCms
from PIL.TiffImagePlugin import IFDRational


@dataclass(frozen=True)
class Setting:
    key: str
    label: str
    default: object
    choices: tuple = ()
    bounds: tuple | None = None
    when: tuple | None = None

    def enabled(self, values):
        return self.when is None or values.get(self.when[0]) in self.when[1:]

    def parse(self, value):
        if self.bounds is None:
            return value
        low, high = self.bounds
        try:
            result = type(self.default)(value)
        except (ValueError, TypeError):
            result = None
        if result is None or not low <= result <= high:
            raise ValueError(f"{self.label}须为 {low}–{high} 之间的数值。")
        return result


SUBSAMPLING = ("4:4:4", "4:2:2", "4:2:0")
TIFF_CODECS = {
    "LZW（无损）": "tiff_lzw",
    "Deflate（无损）": "tiff_adobe_deflate",
    "PackBits（无损）": "packbits",
    "不压缩": "raw",
    "JPEG（有损）": "jpeg",
    "CCITT RLE（黑白）": "tiff_ccitt",
    "CCITT Group 3（黑白）": "group3",
    "CCITT Group 4（黑白）": "group4",
    "LZMA（无损）": "lzma",
}

LOSSY = ("mode", "有损")
JPEG_PDF = ("mode", "JPEG（有损）")
JP2_PDF = ("mode", "JP2（有损）")
PDF_FAX_CODECS = {
    "CCITT Group 3（黑白）": "group3",
    "CCITT Group 4（黑白）": "group4",
    "JBIG2（黑白，无损）": "group4",
}
PDF_STREAM_MODES = {
    "Deflate（无损）": ".png",
    "JPEG（有损）": ".jpg",
    "JP2（无损）": ".jp2",
    "JP2（有损）": ".jp2",
    "LZW（无损）": ".png",
    "RunLength（无损）": ".png",
    "不压缩": ".png",
    **dict.fromkeys(PDF_FAX_CODECS, ".png"),
}
PDF_PREDICTORS = {
    "无": 1,
    "TIFF 水平差分": 2,
    "PNG None": 10,
    "PNG Sub": 11,
    "PNG Up": 12,
    "PNG Average": 13,
    "PNG Paeth": 14,
    "PNG 自适应": 15,
}
JPEG_TIFF = ("compression", "JPEG（有损）")
TIFF_FAX = {"tiff_ccitt", "group3", "group4"}

FORMATS = {
    "JPEG": (".jpg", (
        Setting("mode", "压缩模式", "有损", ("有损", "无损")),
        Setting("quality", "质量", 95, bounds=(1, 100), when=LOSSY),
        Setting("rgb", "直接存储 RGB", False, when=LOSSY),
        Setting("subsampling", "色度抽样", "4:4:4", SUBSAMPLING, when=("rgb", False)),
        Setting("optimize", "优化 Huffman 表", True),
        Setting("progressive", "渐进式", False, when=LOSSY),
        Setting("restart_marker_rows", "重启标记间隔（MCU 行，0 关闭）", 0, bounds=(0, 65535), when=LOSSY),
        Setting("predictor", "无损预测器", 1, bounds=(1, 7), when=("mode", "无损")),
    )),
    "PNG": (".png", (
        Setting("compress_level", "压缩等级", 6, bounds=(0, 9), when=("optimize", False)),
        Setting("optimize", "优化压缩（相当于等级 9）", False),
        Setting("colors", "色彩模式", "保留", ("保留", "灰度", "黑白", "索引色")),
        Setting("palette", "最大调色板颜色数", 256, bounds=(2, 256), when=("colors", "索引色")),
        Setting("threshold", "黑白阈值", 128, bounds=(0, 255), when=("colors", "黑白")),
    )),
    "TIFF": (".tif", (
        Setting("combined", "合并为多页 TIFF", True),
        Setting("compression", "压缩方式", "LZW（无损）", tuple(TIFF_CODECS)),
        Setting("quality", "JPEG 质量", 95, bounds=(1, 100), when=JPEG_TIFF),
        Setting("threshold", "黑白阈值", 128, bounds=(0, 255),
                when=("compression", *(name for name, key in TIFF_CODECS.items() if key in TIFF_FAX))),
        Setting("predictor", "水平差分预测", False,
                when=("compression", "LZW（无损）", "Deflate（无损）", "LZMA（无损）")),
        Setting("big_tiff", "BigTIFF（支持超过 4 GiB）", False, when=("compression", "不压缩")),
    )),
    "PDF": (".pdf", (
        Setting("combined", "合并为多页 PDF", True),
        Setting("mode", "图像压缩", "Deflate（无损）", tuple(PDF_STREAM_MODES)),
        Setting("quality", "JPEG 质量", 95, bounds=(1, 100), when=JPEG_PDF),
        Setting("rgb", "JPEG 直接存储 RGB", False, when=JPEG_PDF),
        Setting("subsampling", "JPEG 色度抽样", "4:4:4", SUBSAMPLING, when=JPEG_PDF),
        Setting("optimize", "优化 JPEG Huffman 表", False, when=JPEG_PDF),
        Setting("progressive", "渐进式 JPEG", False, when=JPEG_PDF),
        Setting("restart_marker_rows", "JPEG 重启标记间隔（MCU 行）", 0, bounds=(0, 65535), when=JPEG_PDF),
        Setting("quality_mode", "JP2 质量单位", "压缩倍率", ("压缩倍率", "信噪比 dB"), when=JP2_PDF),
        Setting("quality_layer", "JP2 压缩倍率或 dB", 10.0, bounds=(1.0, 1000.0), when=JP2_PDF),
        Setting("progression", "JP2 数据渐进顺序", "LRCP", ("LRCP", "RLCP", "RPCL", "PCRL", "CPRL"),
                when=("mode", "JP2（无损）", "JP2（有损）")),
        Setting("resolutions", "JP2 分辨率层数（0 自动）", 0, bounds=(0, 32),
                when=("mode", "JP2（无损）", "JP2（有损）")),
        Setting("tile_size", "JP2 分块边长（0 不分块）", 0, bounds=(0, 32768),
                when=("mode", "JP2（无损）", "JP2（有损）")),
        Setting("mct", "JP2 多分量颜色变换（RGB）", True, when=("mode", "JP2（无损）", "JP2（有损）")),
        Setting("plt", "JP2 写入数据包长度（PLT）", False, when=("mode", "JP2（无损）", "JP2（有损）")),
        Setting("compress_level", "Deflate 压缩等级", 6, bounds=(0, 9), when=("mode", "Deflate（无损）")),
        Setting("stream_predictor", "预测滤波", "无", tuple(PDF_PREDICTORS),
                when=("mode", "Deflate（无损）", "LZW（无损）")),
        Setting("threshold", "黑白阈值", 128, bounds=(0, 255), when=("mode", *PDF_FAX_CODECS)),
        Setting("dpi", "页面 DPI（0 跟随原图）", 0, bounds=(0, 2400)),
    )),
    "AVIF": (".avif", (
        Setting("mode", "压缩模式", "无损", ("无损", "有损")),
        Setting("quality", "质量", 85, bounds=(1, 100), when=LOSSY),
        Setting("subsampling", "色度抽样", "4:4:4", SUBSAMPLING, when=LOSSY),
        Setting("speed", "编码速度（0 慢，10 快）", 6, bounds=(0, 10)),
        Setting("tile_rows", "分块行数的 log₂", 0, bounds=(0, 6), when=LOSSY),
        Setting("tile_cols", "分块列数的 log₂", 0, bounds=(0, 6), when=LOSSY),
    )),
    "HEIF": (".heic", (
        Setting("mode", "压缩模式", "无损", ("无损", "有损")),
        Setting("quality", "质量", 90, bounds=(1, 100), when=LOSSY),
        Setting("subsampling", "色度抽样", "4:4:4", SUBSAMPLING, when=LOSSY),
        Setting("preset", "编码速度（x265）", "medium",
                ("ultrafast", "superfast", "veryfast", "faster", "fast", "medium", "slow", "slower", "veryslow", "placebo")),
    )),
    "JP2": (".jp2", (
        Setting("mode", "压缩模式", "无损", ("无损", "有损")),
        Setting("quality_mode", "质量单位", "压缩倍率", ("压缩倍率", "信噪比 dB"), when=LOSSY),
        Setting("quality_layer", "压缩倍率或 dB", 10.0, bounds=(1.0, 1000.0), when=LOSSY),
        Setting("progression", "数据渐进顺序", "LRCP", ("LRCP", "RLCP", "RPCL", "PCRL", "CPRL")),
        Setting("resolutions", "分辨率层数（0 自动）", 0, bounds=(0, 32)),
        Setting("tile_size", "正方形分块边长（0 不分块）", 0, bounds=(0, 32768)),
        Setting("mct", "多分量颜色变换（RGB）", True),
        Setting("plt", "写入数据包长度（PLT）", False),
    )),
    "JXL": (".jxl", (
        Setting("mode", "压缩模式", "无损", ("无损", "有损")),
        Setting("metric", "有损质量单位", "质量", ("质量", "Butteraugli 距离"), when=LOSSY),
        Setting("quality", "质量（0–100）", 92, bounds=(0, 100), when=LOSSY),
        Setting("distance", "Butteraugli 距离（越低越好）", 1.0, bounds=(0.01, 25.0), when=LOSSY),
        Setting("effort", "编码强度（1 快，10 慢）", 5, bounds=(1, 10)),
        Setting("decodingspeed", "解码速度档位", 0, bounds=(0, 4)),
        Setting("usecontainer", "使用 JPEG XL 容器", True),
    )),
    "BMP": (".bmp", (
        Setting("colors", "像素格式（不压缩）", "24 位 RGB", ("24 位 RGB", "8 位灰度", "8 位索引色", "1 位黑白")),
        Setting("palette", "最大调色板颜色数", 256, bounds=(2, 256), when=("colors", "8 位索引色")),
        Setting("threshold", "黑白阈值", 128, bounds=(0, 255), when=("colors", "1 位黑白")),
    )),
}

# JXL's two quality controls are mutually exclusive.
def setting_enabled(format_name, setting, values):
    if format_name in ("JPEG", "PDF") and setting.key == "subsampling":
        if values.get("rgb") and (format_name == "JPEG" or values.get("mode") == "JPEG（有损）"):
            return False
        if format_name == "JPEG" and values.get("mode") == "无损":
            return False
    if format_name == "JXL" and setting.key in {"quality", "distance"}:
        metric = "质量" if setting.key == "quality" else "Butteraugli 距离"
        return setting.enabled(values) and values.get("metric") == metric
    return setting.enabled(values)


def export_options(format_name, overrides):
    settings = FORMATS[format_name][1]
    values = {item.key: overrides.get(item.key, item.default) for item in settings}
    return {item.key: item.parse(values[item.key]) for item in settings
            if setting_enabled(format_name, item, values)}


def has_alpha(image):
    return "A" in image.getbands() or "transparency" in image.info


def white_background(image):
    if has_alpha(image):
        rgba = image.convert("RGBA")
        return Image.alpha_composite(Image.new("RGBA", rgba.size, "white"), rgba).convert("RGB")
    return image


def grayscale(image):
    if image.mode.startswith("I;16"):
        return Image.fromarray(((np.asarray(image, dtype=np.uint32) + 128) // 257).astype(np.uint8))
    return white_background(image).convert("L")


def bilevel(image, threshold):
    return grayscale(image).point([255 if i >= threshold else 0 for i in range(256)], "1")


def to_srgb(image):
    profile = image.info.get("icc_profile")
    if not profile:
        return image
    alpha = image.convert("RGBA").getchannel("A") if has_alpha(image) else None
    source = image if image.mode in ("RGB", "CMYK", "L", "LAB") else image.convert("RGB")
    try:
        rgb = ImageCms.profileToProfile(source, BytesIO(profile), ImageCms.createProfile("sRGB"), outputMode="RGB")
    except (ImageCms.PyCMSError, OSError, ValueError):
        return image
    if alpha is not None:
        rgb.putalpha(alpha)
    return rgb


def jpeg_image(image):
    image = white_background(image)
    if image.mode.startswith("I;16"):
        return grayscale(image)
    return image if image.mode in ("L", "RGB", "CMYK") else image.convert("L" if image.mode == "1" else "RGB")


def rgb_image(image):
    if image.mode in ("RGB", "RGBA"):
        return image
    if image.mode.startswith("I;16"):
        image = grayscale(image)
    return to_srgb(image).convert("RGBA" if has_alpha(image) else "RGB")


def jpeg_parameters(options):
    result = {"quality": options["quality"]}
    if "subsampling" in options:
        result["subsampling"] = options["subsampling"]
    return result


def jpeg_file_parameters(options, image):
    kwargs = jpeg_parameters(options)
    kwargs.update(optimize=options["optimize"], progressive=options["progressive"],
                  restart_marker_rows=options["restart_marker_rows"])
    if options["rgb"] and image.mode == "RGB":
        kwargs["keep_rgb"] = True
    return kwargs


def _save_lossless_jpeg(source, path, options):
    if source.mode.startswith("I;16"):
        pixels = source
        data = np.asarray(pixels, dtype=np.uint16)
        colorspace = "GRAY"
    else:
        pixels = jpeg_image(source)
        data = np.asarray(pixels)
        colorspace = "GRAY" if pixels.mode == "L" else pixels.mode
        if colorspace == "CMYK":
            # Adobe-marked CMYK JPEG stores inverted components.
            data = 255 - data
    profile = metadata(source, pixels, None).get("icc_profile")
    path.write_bytes(imagecodecs.jpeg8_encode(data, colorspace=colorspace, outcolorspace=colorspace,
                                              lossless=True, predictor=options["predictor"],
                                              optimize=options["optimize"], iccprofile=profile))


def metadata(source, image, dpi, *, profile=True):
    result = {"dpi": dpi}
    icc = source.info.get("icc_profile")
    if profile and icc and (source.mode == image.mode
                            or {source.mode, image.mode} <= {"RGB", "RGBA", "P"}
                            or {source.mode, image.mode} <= {"L", "LA", "1"}):
        result["icc_profile"] = icc
    return result


def _save_tiff(source, path, options, dpi):
    compression = TIFF_CODECS[options["compression"]]
    image = source
    if compression == "jpeg":
        image = jpeg_image(image)
    elif compression in TIFF_FAX:
        image = bilevel(image, options["threshold"])
    elif image.mode in ("I;16B", "I;16N"):
        image = Image.fromarray(np.asarray(image, dtype=np.uint16))
    elif image.mode in ("P", "PA") and has_alpha(image):
        image = image.convert("RGBA")
    elif image.mode == "LAB":
        image = to_srgb(image).convert("RGB")
    kwargs = {"compression": compression, "big_tiff": options.get("big_tiff", False)}
    if compression == "jpeg":
        kwargs["quality"] = options["quality"]
    if options.get("predictor") and image.mode not in ("1", "F"):
        kwargs["tiffinfo"] = {317: 2}
    image.save(path, "TIFF", **kwargs, **metadata(source, image, dpi))


def _save_png(source, path, options, dpi):
    image = source
    colors = options["colors"]
    if colors == "灰度":
        image = grayscale(to_srgb(image))
    elif colors == "黑白":
        image = bilevel(to_srgb(image), options["threshold"])
    elif colors == "索引色":
        image = rgb_image(image).quantize(colors=options["palette"])
    elif image.mode == "I;16N":
        image = Image.fromarray(np.asarray(image, dtype=np.uint16))
    elif image.mode not in ("1", "L", "LA", "P", "RGB", "RGBA", "I;16", "I;16B"):
        image = rgb_image(image)
    image.save(path, "PNG", compress_level=options.get("compress_level", 9),
               optimize=options["optimize"], **metadata(source, image, dpi, profile=colors == "保留"))


def _save_avif(source, path, options):
    image = rgb_image(source)
    profile = metadata(source, image, None).get("icc_profile")
    if options["mode"] == "无损":
        path.write_bytes(imagecodecs.avif_encode(
            np.asarray(image), level=100, speed=options["speed"],
            matrix=imagecodecs.AVIF.MATRIX_COEFFICIENTS.IDENTITY,
            pixelformat=imagecodecs.AVIF.PIXEL_FORMAT.YUV444, iccprofile=profile))
    else:
        image.save(path, "AVIF", **jpeg_parameters(options), speed=options["speed"],
                   tile_rows=options["tile_rows"], tile_cols=options["tile_cols"], icc_profile=profile)


def _save_heif(source, path, options):
    image = rgb_image(source)
    kwargs = ({"quality": -1, "chroma": 444, "matrix_coefficients": 0}
              if options["mode"] == "无损"
              else {"quality": options["quality"], "subsampling": options["subsampling"]})
    # The source page has already been oriented. Drop container transforms and EXIF.
    profile = metadata(source, image, None).get("icc_profile")
    clean = image.copy()
    clean.info.clear()
    if profile:
        kwargs["icc_profile"] = profile
    clean.save(path, "HEIF", enc_params={"preset": options["preset"]}, **kwargs)


def _save_jp2(image, path, options):
    if image.mode not in ("L", "LA", "RGB", "RGBA", "I;16", "I;16B"):
        image = to_srgb(image).convert("RGBA" if has_alpha(image) else "L" if image.mode == "1" else "RGB")
    lossy = options["mode"] == "有损"
    kwargs = {"irreversible": lossy, "progression": options["progression"],
              "mct": int(options["mct"] and image.mode == "RGB"), "plt": options["plt"]}
    limit = min(image.size)
    if options["tile_size"]:
        size = options["tile_size"]
        kwargs["tile_size"] = (min(size, image.width), min(size, image.height))
        limit = min(limit, size)
    max_resolutions = limit.bit_length()
    if options["resolutions"] > max_resolutions:
        raise ValueError(f"JP2 分辨率层数超过此页或分块尺寸允许的上限 {max_resolutions}。")
    kwargs["num_resolutions"] = options["resolutions"] or min(6, max_resolutions)
    if lossy:
        kwargs["quality_mode"] = "rates" if options["quality_mode"] == "压缩倍率" else "dB"
        kwargs["quality_layers"] = [options["quality_layer"]]
    image.save(path, "JPEG2000", **kwargs)


def _save_jxl(image, path, options):
    image = to_srgb(image)
    if image.mode.startswith("I;16"):
        data = np.asarray(image, dtype=np.uint16)
    else:
        if image.mode not in ("L", "LA", "RGB", "RGBA"):
            image = image.convert("RGBA" if has_alpha(image) else "L" if image.mode == "1" else "RGB")
        data = np.asarray(image)
    path.write_bytes(imagecodecs.jpegxl_encode(
        data, lossless=options["mode"] == "无损", level=options.get("quality"),
        distance=options.get("distance"), effort=options["effort"],
        decodingspeed=options["decodingspeed"], usecontainer=options["usecontainer"],
        transfer="SRGB", numthreads=0))


def _save_bmp(image, path, options, dpi):
    if image.mode.startswith("I;16"):
        image = grayscale(image)
    image = white_background(to_srgb(image))
    colors = options["colors"]
    if colors == "1 位黑白":
        image = bilevel(image, options["threshold"])
    elif colors == "8 位灰度":
        image = grayscale(image)
    elif colors == "8 位索引色":
        image = image.convert("RGB").quantize(colors=options["palette"])
    else:
        image = image.convert("RGB")
    image.save(path, "BMP", dpi=dpi)


def save_page(image: Image.Image, path: Path, format_name, options, dpi):
    """Write an image, or the intermediate image to be embedded in a PDF."""
    if format_name == "JPEG":
        if options["mode"] == "无损":
            _save_lossless_jpeg(image, path, options)
            return
        pixels = jpeg_image(image)
        kwargs = jpeg_file_parameters(options, pixels)
        file_metadata = metadata(image, pixels, dpi)
        if kwargs.get("keep_rgb"):
            # JFIF signals YCbCr, so record RGB JPEG density in EXIF instead.
            del file_metadata["dpi"]
            exif = Image.Exif()
            exif[282], exif[283] = (IFDRational(round(value * 1000), 1000) for value in dpi)
            exif[296] = 2
            file_metadata["exif"] = exif
        pixels.save(path, "JPEG", **kwargs, **file_metadata)
    elif format_name == "PDF":
        mode = options["mode"]
        if mode in PDF_FAX_CODECS:
            bilevel(to_srgb(image), options["threshold"]).save(path, "PNG")
            return
        if mode != "JPEG（有损）" and image.mode.startswith("I;16"):
            pixels = Image.fromarray(np.asarray(image, dtype=np.uint16))
        else:
            pixels = jpeg_image(to_srgb(image))
        if pixels.mode == "CMYK":
            pixels = pixels.convert("RGB")
        if PDF_STREAM_MODES[mode] == ".jp2":
            jp2_options = {**options, "mode": "无损" if mode == "JP2（无损）" else "有损"}
            _save_jp2(pixels, path, export_options("JP2", jp2_options))
        elif mode == "JPEG（有损）":
            pixels.save(path, "JPEG", **jpeg_file_parameters(options, pixels))
        else:
            pixels.save(path, "PNG")
    elif format_name == "TIFF":
        _save_tiff(image, path, options, dpi)
    elif format_name == "PNG":
        _save_png(image, path, options, dpi)
    elif format_name == "AVIF":
        _save_avif(image, path, options)
    elif format_name == "HEIF":
        _save_heif(image, path, options)
    elif format_name == "JP2":
        _save_jp2(image, path, options)
    elif format_name == "JXL":
        _save_jxl(image, path, options)
    elif format_name == "BMP":
        _save_bmp(image, path, options, dpi)
    else:
        raise ValueError(f"不支持的输出格式：{format_name}")
