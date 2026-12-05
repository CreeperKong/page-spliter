"""Write native PDF image streams from staged scan pages."""

from io import BytesIO
from struct import pack, unpack_from
from zlib import compress, decompress

import imagecodecs
import numpy as np
from PIL import Image

from formats import PDF_FAX_CODECS, PDF_PREDICTORS, compression_sample


def fax_data(image, codec):
    # A single strip keeps fax coding state continuous across the page.
    buffer = BytesIO()
    strip_size = ((image.width + 7) // 8) * image.height
    image.save(buffer, "TIFF", compression=codec, strip_size=strip_size,
               tiffinfo={262: 0})  # WhiteIsZero, as required by the fax bitstream.
    with Image.open(buffer) as tiff:
        offset, = tiff.tag_v2[273]  # StripOffsets
        length, = tiff.tag_v2[279]  # StripByteCounts
        buffer.seek(offset)
        return buffer.read(length)


def jbig2_data(image, mmr):
    # PDF uses embedded JBIG2 segments without the standalone file header.
    # A lossless generic region can carry the same MMR data as CCITT Group 4.
    page_info = pack(">IIIIBH", image.width, image.height, 0, 0, 1, 0)
    region = pack(">IIIIBB", image.width, image.height, 0, 0, 0, 1) + mmr
    page_header = pack(">IBBBI", 0, 48, 0, 1, len(page_info))  # Page information
    region_header = pack(">IBBBI", 1, 39, 0, 1, len(region))  # Immediate lossless generic region
    return page_header + page_info + region_header + region


def replace_stream(document, xref, data, filter_name, decode_params=None):
    document.update_stream(xref, data, compress=False)
    if filter_name:
        document.xref_set_key(xref, "Filter", filter_name)
    document.xref_set_key(xref, "DecodeParms", decode_params or "null")


def png_filtered_stream(image, predictor, level):
    # A PNG's IDAT stream is already a PDF-compatible zlib stream with one
    # filter byte per row. Ask libpng to generate the requested row filters.
    filter_mask = 1 << (predictor - 7) if predictor < 15 else imagecodecs.PNG.FILTER.ALL
    if image.mode == "1":
        # PNG filters operate on packed bytes for sub-byte images.
        data = np.frombuffer(image.tobytes(), dtype=np.uint8).reshape(image.height, -1)
    else:
        data = np.asarray(image)
    png = imagecodecs.png_encode(data, level=level, filter=filter_mask)
    chunks = []
    offset = 8  # PNG signature
    while offset < len(png):
        length, kind = unpack_from(">I4s", png, offset)
        if kind == b"IDAT":
            chunks.append(png[offset + 8:offset + 8 + length])
        offset += 12 + length
    return b"".join(chunks)


def pdf_samples(image, bits, horizontal_difference=False):
    if bits != 16 and not horizontal_difference:
        return image.tobytes()
    data = np.asarray(image)
    if bits == 1:
        delta = data.copy()
        delta[:, 1:] = data[:, 1:] ^ data[:, :-1]
        return np.packbits(delta, axis=1).tobytes()
    if horizontal_difference:
        data = imagecodecs.delta_encode(data, axis=1)
    if bits == 16:
        data = data.astype(">u2", copy=False)
    return data.tobytes()


def encode_pixels(image, bits, predictor, level):
    if predictor >= 10:
        png_data = png_filtered_stream(image, predictor, level if level is not None else 0)
        return png_data if level is not None else imagecodecs.lzw_encode(decompress(png_data))
    pixels = pdf_samples(image, bits, horizontal_difference=predictor == 2)
    return compress(pixels, level) if level is not None else imagecodecs.lzw_encode(pixels)


def compressed_pixels(image, options, bits):
    predictor = PDF_PREDICTORS[options["stream_predictor"]]
    level = options.get("compress_level")
    if predictor == 0:
        predictor = 1
        if image.mode == "L":
            sample = compression_sample(image)
            predictor = min((1, 2, 11, 12, 15), key=lambda value: len(encode_pixels(sample, bits, value, level)))
    params = None
    if predictor != 1:
        params = (f"<< /Predictor {predictor} /Columns {image.width} "
                  f"/Colors {len(image.getbands())} /BitsPerComponent {bits} >>")
    return encode_pixels(image, bits, predictor, level), params


def embed_pdf_image(page, path, options):
    mode = options["mode"]
    document = page.parent
    xref = page.insert_image(page.rect, filename=str(path), keep_proportion=False)
    if path.suffix == ".jp2":
        # JPX declares sample precision itself. PyMuPDF writes 8 even for 16-bit JP2.
        document.xref_set_key(xref, "BitsPerComponent", "null")
        return
    if mode == "JPEG（有损）":
        return

    with Image.open(path) as image:
        bits = 16 if image.mode.startswith("I;16") else 1 if image.mode == "1" else 8
        if bits != 8:
            document.xref_set_key(xref, "BitsPerComponent", str(bits))
        if image.mode in ("1", "L") or bits == 16:
            document.xref_set_key(xref, "ColorSpace", "/DeviceGray")
        if mode in PDF_FAX_CODECS:
            codec = PDF_FAX_CODECS[mode]
            data = fax_data(image, codec)
            document.xref_set_key(xref, "BitsPerComponent", "1")
            document.xref_set_key(xref, "ColorSpace", "/DeviceGray")
            if mode == "JBIG2（黑白，无损）":
                replace_stream(document, xref, jbig2_data(image, data), "/JBIG2Decode")
            else:
                k, end_of_line = (-1, "false") if codec == "group4" else (0, "true")
                params = (f"<< /K {k} /Columns {image.width} /Rows {image.height} "
                          f"/EndOfLine {end_of_line} /EndOfBlock false >>")
                replace_stream(document, xref, data, "/CCITTFaxDecode", params)
        elif mode in ("Deflate（无损）", "LZW（无损）"):
            data, params = compressed_pixels(image, options, bits)
            filter_name = "/FlateDecode" if mode == "Deflate（无损）" else "/LZWDecode"
            replace_stream(document, xref, data, filter_name, params)
        elif mode == "RunLength（无损）":
            # TIFF PackBits and PDF RunLength share packet coding. PDF adds EOD.
            pixels = pdf_samples(image, bits)
            replace_stream(document, xref, imagecodecs.packbits_encode(pixels) + b"\x80", "/RunLengthDecode")
        else:
            replace_stream(document, xref, pdf_samples(image, bits), None)
