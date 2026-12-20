"""Read a task file and return a bounded JPEG of one page or drawing detail."""

import asyncio
import base64
import contextlib
import io
import json
import math
import secrets
import shlex
import sys

_SOURCE_LIMIT = 64 << 20
_READ_LIMIT = 10_000_000
_PIXEL_LIMIT = 48_000_000
_TIFF_PAGES = 128
_JPEG_LIMIT = 1_500_000
_EDGE = 1600
_slots = asyncio.Semaphore(2)


async def _read(session, path):
    result = await session.read_result(path)
    if not result["ok"]:
        raise ValueError(result.get("error", "Cannot read requested file"))
    size = result["size"]
    if size > _SOURCE_LIMIT:
        raise ValueError("File too large for view (64 MiB). Export one page in the task first.")
    data = bytearray(base64.b64decode(result["content_b64"], validate=True))
    if not result["truncated"] and len(data) != size:
        raise ValueError("File changed during read")

    # read_file has no offset. Stage only the remaining requested bytes as private,
    # exclusive chunks in task scratch. Avoid binary transfers over the 100 KB shell log.
    while len(data) < size:
        count = min(size - len(data), _READ_LIMIT)
        part = "/tmp/ple-view-" + secrets.token_hex(16)
        try:
            copy = await session.exec(
                f"umask 077; dd if={shlex.quote(path)} of={part} conv=excl bs=1M "
                f"iflag=skip_bytes,count_bytes skip={len(data)} count={count} status=none",
                timeout_sec=30,
            )
            if copy["exit_code"] != 0:
                raise ValueError("Could not stage a file slice. Export just the requested page.")
            chunk = await session.read_file(part)
            if len(chunk) != count:
                raise ValueError("File changed during read")
            data.extend(chunk)
        finally:
            await session.exec(f"rm -f -- {part}", timeout_sec=10)
    return data


async def view(
    session,
    path: str,
    page: int = 1,
    crop: list[int] | None = None,
    find: str | None = None,
    occurrence: int | None = None,
) -> tuple[str, bytes]:
    """View a page, a 0–1000 display rectangle, or ink near a PDF text match."""
    if not isinstance(path, str) or not path or "\x00" in path:
        raise ValueError("Specify a file path in the task")
    if type(page) is not int or not 1 <= page < 2**31:
        raise ValueError("Use a positive integer page number starting at 1")
    if find is not None:
        if crop is not None:
            raise ValueError("Choose either find or crop")
        if not (
            isinstance(find, str) and 1 <= len(find) <= 96 and find.isprintable() and find.strip()
        ):
            raise ValueError("Use 1 to 96 printable characters for find")
        if occurrence is None:
            occurrence = 1
        if type(occurrence) is not int or not 1 <= occurrence <= 32:
            raise ValueError("Use an integer occurrence from 1 to 32")
    elif occurrence is not None:
        raise ValueError("Use occurrence with find")
    if crop is None:
        crop = [0, 0, 1000, 1000]
    if not (
        isinstance(crop, list)
        and len(crop) == 4
        and all(type(n) is int and 0 <= n <= 1000 for n in crop)
        and crop[0] < crop[2]
        and crop[1] < crop[3]
    ):
        raise ValueError("Use a nonempty crop [left, top, right, bottom] from 0 to 1000")

    # Separate processes isolate PDFium (not thread-safe) and limit decoder failures.
    # Keep text off the command line. No task path, code, or model credentials.
    header = json.dumps([page, crop, find, occurrence]).encode("ascii") + b"\n"
    async with _slots:
        data = await _read(session, path)
        data[:0] = header
        worker = await asyncio.create_subprocess_exec(
            sys.executable,
            "-I",
            "-B",
            __file__,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            env={},
        )
        try:
            async with asyncio.timeout(20):
                out, _ = await worker.communicate(data)
        except TimeoutError as exc:
            raise ValueError("Rendering timed out. Try a smaller region.") from exc
        finally:
            if worker.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    worker.kill()
                await worker.communicate()
    note, _, jpeg = out.partition(b"\n")
    if worker.returncode or not jpeg.startswith(b"\xff\xd8") or len(jpeg) > _JPEG_LIMIT:
        raise ValueError(note[:200].decode("ascii", "replace") or "Cannot decode this file")
    return note.decode("ascii"), jpeg


def _box(w, h, crop):
    """Round outward in display pixels, retaining even a subpixel sliver."""
    left, top, right, bottom = crop
    return (
        left * w // 1000,
        top * h // 1000,
        (right * w + 999) // 1000,
        (bottom * h + 999) // 1000,
    )


def _nearby(page, box):
    """Pad in page units, then let PDFium handle rotation and the page origin."""
    import pypdfium2 as pdf

    left, bottom, right, top = box
    pad = max(8 * min(right - left, top - bottom), 0.005 * min(page.get_size()))
    # Convert on a finer grid to round outward without allocating a full bitmap.
    conv = pdf.PdfPosConv(page, (0, 0, 1_000_000, 1_000_000, 0))
    a = conv.to_bitmap(left - pad, bottom - pad)
    b = conv.to_bitmap(right + pad, top + pad)
    xs, ys = zip(a, b, strict=True)
    return [
        max(0, min(xs) // 1000),
        max(0, min(ys) // 1000),
        min(1000, math.ceil(max(xs) / 1000)),
        min(1000, math.ceil(max(ys) / 1000)),
    ]


def _match_box(text, start, length):
    if not 1 <= length <= 128:
        raise ValueError("PDF match exceeds search limit. Use crop.")
    boxes = [text.get_charbox(i) for i in range(start, start + length)]
    ink = [b for b in boxes if b[0] < b[2] and b[1] < b[3]]
    if not ink:
        return None
    lefts, bottoms, rights, tops = zip(*ink, strict=True)
    return min(lefts), min(bottoms), max(rights), max(tops)


def _find(page, phrase, occurrence):
    """Count distinct views containing the full hit, even on overprinted sheets."""
    x0, y0, x1, y1 = page.get_bbox()
    views = set()
    with contextlib.closing(page.get_textpage()) as text:
        if text.count_chars() > 100_000:
            raise ValueError("PDF text exceeds search limit. Use crop.")
        with contextlib.closing(text.search(phrase, match_whole_word=True)) as search:
            for _ in range(64):
                hit = search.get_next()
                if hit is None:
                    raise ValueError(
                        f"Found {len(views)} distinct in-page crops for this PDF search. "
                        "Try another occurrence, phrase or crop."
                    )
                box = _match_box(text, *hit)
                if box is None:
                    continue
                left, bottom, right, top = box
                if x0 <= left < right <= x1 and y0 <= bottom < top <= y1:
                    crop = _nearby(page, box)
                    views.add(tuple(crop))
                    if len(views) == occurrence:
                        return crop
    raise ValueError("PDF search limit reached. Try a more specific phrase or crop.")


def _short_name(get, *args):
    """Read at most 64 UTF-16 units. Names never leave the worker."""
    import ctypes

    buf = (ctypes.c_ushort * 65)()
    size = get(*args, buf, ctypes.sizeof(buf))
    if not 2 < size <= ctypes.sizeof(buf) or size % 2 or buf[size // 2 - 1]:
        return None
    name = bytes(buf)[: size - 2].decode("utf-16-le", "replace")
    if name.isprintable() and name.strip() and "\ufffd" not in name:
        return name
    return None


def _simple_widget(raw, item):
    import ctypes

    if raw.FPDFAnnot_GetSubtype(item) != raw.FPDF_ANNOT_WIDGET:
        return False
    if any(
        raw.FPDFAnnot_HasKey(item, k)
        for k in (b"Parent", b"Kids", b"OC", b"CA", b"A", b"AA", b"Opt")
    ):
        return False
    # Allow no annotation flags or print only, and the three common field flags.
    n = ctypes.c_float()
    for key, allowed in ((b"F", (0, raw.FPDF_ANNOT_FLAG_PRINT)), (b"Ff", range(8))):
        if raw.FPDFAnnot_HasKey(item, key) and not (
            raw.FPDFAnnot_GetNumberValue(item, key, ctypes.byref(n)) and n.value in allowed
        ):
            return False
    return True


def _disagreement(raw, item, env):
    """Match Off against the single checkbox's decoded on-state name."""
    if not _simple_widget(raw, item):
        return None
    if any(raw.FPDFAnnot_GetValueType(item, k) != raw.FPDF_OBJECT_NAME for k in (b"V", b"AS")):
        return None
    value, state = (_short_name(raw.FPDFAnnot_GetStringValue, item, k) for k in (b"V", b"AS"))
    if not value or not state or (value == "Off") == (state == "Off"):
        return None
    if env is None:
        form = raw.FPDFAnnot_GetValueType(item, b"AP")
        if form in (raw.FPDF_OBJECT_DICTIONARY, raw.FPDF_OBJECT_REFERENCE):
            return value, state
        return None
    on = state if value == "Off" else value
    if (
        raw.FPDFAnnot_GetFormFieldType(env, item) == raw.FPDF_FORMFIELD_CHECKBOX
        and raw.FPDFAnnot_GetFormControlCount(env, item) == 1
        and _short_name(raw.FPDFAnnot_GetFormFieldExportValue, env, item) == on
    ):
        return value, state
    return None


def _conflicts(raw, page, env=None):
    count = raw.FPDFPage_GetAnnotCount(page)
    if count > 64:
        return set()
    result = set()
    for index in range(count):
        item = raw.FPDFPage_GetAnnot(page, index)
        if not item:
            continue
        try:
            if pair := _disagreement(raw, item, env):
                result.add((index, pair))
        finally:
            raw.FPDFPage_CloseAnnot(item)
    return result


def _checkbox_conflict(pdf, data, number, page, env):
    if env is None or not (seen := _conflicts(pdf.raw, page, env)):
        return False
    # Form filling can supply a missing appearance dictionary. Recheck only
    # apparent conflicts without form filling. A valid Off stream can be empty.
    try:
        with pdf.PdfDocument(data) as original:
            return bool(seen & _conflicts(pdf.raw, original[number - 1]))
    except (pdf.PdfiumError, MemoryError):
        return False


def _pdf(data, number, crop, find=None, occurrence=1):
    import pypdfium2 as pdf

    with pdf.PdfDocument(data) as doc:
        # Widget appearances need a form environment before any page access.
        # Keep the JavaScript platform null and XFA disabled.
        kind = doc.get_formtype()
        hybrid = kind == pdf.raw.FORMTYPE_XFA_FOREGROUND
        if kind == pdf.raw.FORMTYPE_ACRO_FORM or (hybrid and "XFA" not in pdf.PDFIUM_INFO.flags):
            doc.init_forms(pdf.raw.FPDF_FORMFILLINFO(version=2, xfa_disabled=True))
        if number > len(doc):
            raise ValueError(f"PDF has {len(doc)} pages")
        page = doc[number - 1]
        w, h = page.get_size()
        note = f"PDF page {number}/{len(doc)}, {w:g}x{h:g} units"
        if hybrid or kind == pdf.raw.FORMTYPE_XFA_FULL:
            note += ", XFA form layer unavailable, verify fields independently"
        elif kind == pdf.raw.FORMTYPE_ACRO_FORM and _checkbox_conflict(
            pdf, data, number, page, doc.formenv
        ):
            note += (
                ", conflicting saved and appearance states for a checkbox on this page"
                " (possibly outside this crop). Please verify the governing source"
            )
        if find is not None:
            crop = _find(page, find, occurrence)
            note += (
                f", match {occurrence} in PDF search order (distinct crops, verify label and marks)"
            )
        left, top, right, bottom = crop
        scale = _EDGE * 1000 / max((right - left) * w, (bottom - top) * h)
        width, height = math.ceil(w * scale), math.ceil(h * scale)
        x0, y0, x1, y1 = _box(width, height, crop)
        margins = (x0, height - y1, width - x1, y0)
        # PDFium rounds each scaled margin up. Aim at the midpoint of that interval.
        bitmap = page.render(
            scale=scale,
            crop=tuple(max(0, m - 0.5) / scale for m in margins),
            draw_annots=True,
            limit_image_cache=True,
        )
        return f"{note}, crop {crop}", bitmap.to_pil().copy()


def _select_raster(image, number):
    if image.format == "TIFF":
        # Asking for n_frames can walk every directory, even for page one.
        if number > _TIFF_PAGES:
            raise ValueError(f"View supports the first {_TIFF_PAGES} TIFF pages.")
        try:
            image.seek(number - 1)
        except EOFError as error:
            raise ValueError(f"TIFF page {number} unavailable.") from error
        if image.is_animated:
            return f"page {number} (multiple pages, total unknown)"
    elif number != 1:
        raise ValueError("Use page 1 for images other than TIFF.")
    elif getattr(image, "is_animated", False):
        return "frame 1 only"
    return "page 1/1"


def _raster(data, number, crop):
    from PIL import Image, ImageOps

    formats = ("JPEG", "PNG", "WEBP", "BMP", "TIFF", "GIF")
    with Image.open(io.BytesIO(data), formats=formats) as image:
        page = _select_raster(image, number)
        if image.width * image.height > _PIXEL_LIMIT:
            raise ValueError("Image exceeds 48 million pixels. Downsample it in task scratch.")
        ImageOps.exif_transpose(image, in_place=True)
        w, h = image.size
        note = f"{image.format} {page}, {w}x{h} px, crop {crop}"
        if image.mode in ("I", "F"):
            note += ", preview clips outside 0-255. Check the source values"
        return note, image.crop(_box(w, h, crop))


def _display_pixels(image):
    """Resolve palette, transparency and bit depth on the selected crop."""
    if image.mode.startswith("I;16"):
        key = image.info.get("transparency")
        levels = [255 if value == key else value >> 8 for value in range(65536)]
        gray = image.convert("I").point(levels, "L")
        gray.info.pop("transparency", None)
        return gray
    if image.mode == "La":
        return image.convert("LA")
    if image.has_transparency_data and image.mode not in ("RGBA", "LA"):
        return image.convert("RGBA")
    # Pillow forces nearest-neighbor resizing on bilevel and palette images.
    if image.mode in ("1", "P"):
        return image.convert("L" if image.mode == "1" else "RGB")
    return image


def _jpeg(region):
    """Consume a disposable crop, freeing replaced pixels before resizing."""
    from PIL import Image

    image = _display_pixels(region)
    if image is not region:
        region.close()
    image.thumbnail((_EDGE, _EDGE), Image.Resampling.LANCZOS)
    if image.has_transparency_data:
        rgba = image.convert("RGBA")
        image = Image.new("RGB", image.size, "white")
        image.paste(rgba, mask=rgba.getchannel("A"))
    else:
        image = image.convert("RGB")
    # Keep fine colored lines and labels crisp when possible.
    for quality, subsampling in [(92, 0), (85, 2), (70, 2), (50, 2)]:
        output = io.BytesIO()
        image.save(output, "JPEG", quality=quality, subsampling=subsampling)
        if output.tell() <= _JPEG_LIMIT:
            return f"JPEG {image.width}x{image.height} px", output.getvalue()
    raise ValueError("Image too complex to encode. Request a smaller crop.")


if __name__ == "__main__":
    import resource

    resource.setrlimit(resource.RLIMIT_AS, (768 << 20, 768 << 20))
    resource.setrlimit(resource.RLIMIT_CPU, (12, 12))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    try:
        page_number, bounds, phrase, index = json.loads(sys.stdin.buffer.readline(2048))
        source = sys.stdin.buffer.read(_SOURCE_LIMIT + 1)
        if source[:1024].lstrip().startswith(b"%PDF-"):
            description, region = _pdf(source, page_number, bounds, phrase, index)
        elif phrase is not None:
            raise ValueError("Find requires a PDF with text. Use crop for images.")
        else:
            description, region = _raster(source, page_number, bounds)
        del source
        dimensions, payload = _jpeg(region)
    except ValueError as error:
        print(str(error)[:200])
        sys.exit(1)
    except MemoryError:
        print("Page too complex. Try a manual crop or export a smaller page.")
        sys.exit(1)
    sys.stdout.buffer.write(f"{description}, {dimensions}\n".encode("ascii"))
    sys.stdout.buffer.write(payload)
