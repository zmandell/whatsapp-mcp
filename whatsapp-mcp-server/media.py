"""Turn a downloaded WhatsApp media file into MCP content an agent can read.

download_media used to return only a path on the server's disk. That is useless
to a remote agent (claude.ai, mobile, Cowork): it cannot open a file on the
Render container. So images come back as image content, PDFs as text (or page
images when they are scanned), and plain-text files as text.
"""

import base64
import io
import json
import mimetypes
import os
from typing import List, Optional, Sequence, Union

from mcp.types import ImageContent, TextContent

# Claude downsamples anything larger than ~1568px on the long side, and MCP
# clients cap tool-result size, so resizing here costs no fidelity the model
# would have seen anyway.
MAX_IMAGE_SIDE = 1568
JPEG_QUALITY = 85
MAX_TEXT_CHARS = 60_000
MAX_PDF_PAGE_IMAGES = 4
# Below this much extracted text per page, a PDF is treated as scanned.
MIN_TEXT_CHARS_PER_PAGE = 30

Content = Union[TextContent, ImageContent]

_TEXT_MIME_PREFIXES = ("text/",)
_TEXT_MIMES = {"application/json", "application/xml", "application/csv"}


# HEIF/HEIC brands in the ISO-BMFF "ftyp" box (iPhone photos).
_HEIF_BRANDS = {b"heic", b"heix", b"hevc", b"hevx", b"mif1", b"msf1", b"heim", b"heis"}


def guess_mime(path: str) -> str:
    with open(path, "rb") as f:
        head = f.read(16)
    # Checked before the extension: minimal Linux images often don't map .heic,
    # and WhatsApp sends iPhone photos as documents named IMG_1234.HEIC.
    if head[4:8] == b"ftyp" and head[8:12] in _HEIF_BRANDS:
        return "image/heic"
    mime, _ = mimetypes.guess_type(path)
    if mime:
        return mime
    if head.startswith(b"%PDF"):
        return "application/pdf"
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if head.startswith(b"\x89PNG"):
        return "image/png"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    return "application/octet-stream"


def _image_block(img) -> ImageContent:
    """Downscale and encode a PIL image as JPEG (PNG if it has transparency)."""
    from PIL import Image

    img.thumbnail((MAX_IMAGE_SIDE, MAX_IMAGE_SIDE), Image.LANCZOS)
    buf = io.BytesIO()
    if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
        img.save(buf, format="PNG", optimize=True)
        mime = "image/png"
    else:
        img.convert("RGB").save(buf, format="JPEG", quality=JPEG_QUALITY, optimize=True)
        mime = "image/jpeg"
    return ImageContent(
        type="image", data=base64.b64encode(buf.getvalue()).decode(), mimeType=mime
    )


def image_content(path: str) -> List[Content]:
    from PIL import Image, ImageOps
    from pillow_heif import register_heif_opener

    register_heif_opener()
    with Image.open(path) as img:
        img.seek(0)  # first frame of an animated GIF/WebP
        img = ImageOps.exif_transpose(img)  # phone photos carry rotation in EXIF
        return [_image_block(img)]


def parse_pages(spec: Optional[str], page_count: int) -> List[int]:
    """'1-3,5' -> [0, 1, 2, 4] (zero-based), clipped to the document."""
    if not spec:
        return list(range(page_count))
    pages: List[int] = []
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            start, end = part.split("-", 1)
            lo, hi = int(start), int(end)
        else:
            lo = hi = int(part)
        if lo < 1 or hi < lo:
            raise ValueError(f"invalid page range {part!r}")
        pages.extend(range(lo - 1, min(hi, page_count)))
    return sorted(set(p for p in pages if p < page_count))


def pdf_content(path: str, pages: Optional[str] = None) -> List[Content]:
    from pypdf import PdfReader

    reader = PdfReader(path)
    page_count = len(reader.pages)
    selected = parse_pages(pages, page_count)

    chunks: List[str] = []
    total = 0
    truncated_at: Optional[int] = None
    for i in selected:
        text = (reader.pages[i].extract_text() or "").strip()
        chunk = f"--- page {i + 1} ---\n{text}"
        if total + len(chunk) > MAX_TEXT_CHARS:
            truncated_at = i + 1
            break
        chunks.append(chunk)
        total += len(chunk)

    text_chars = sum(len(c.split("\n", 1)[1]) for c in chunks)
    scanned = bool(selected) and text_chars < MIN_TEXT_CHARS_PER_PAGE * len(chunks or selected)

    out: List[Content] = []
    note = {"page_count": page_count, "pages_returned": [p + 1 for p in selected][: len(chunks) or None]}
    if truncated_at:
        note["truncated"] = (
            f"Text stopped before page {truncated_at} to stay under {MAX_TEXT_CHARS} "
            "characters; call again with pages to read the rest."
        )
    if scanned:
        rendered = render_pdf_pages(path, selected[:MAX_PDF_PAGE_IMAGES])
        note["scanned"] = (
            "Little or no text layer, so pages are returned as images"
            + (
                f" (first {MAX_PDF_PAGE_IMAGES}; pass pages for others)."
                if len(selected) > MAX_PDF_PAGE_IMAGES
                else "."
            )
        )
        out.append(TextContent(type="text", text=json.dumps(note)))
        out.extend(rendered)
    else:
        out.append(TextContent(type="text", text=json.dumps(note)))
        out.append(TextContent(type="text", text="\n\n".join(chunks)))
    return out


def render_pdf_pages(path: str, pages: Sequence[int]) -> List[Content]:
    import pypdfium2 as pdfium

    pdf = pdfium.PdfDocument(path)
    try:
        blocks = []
        for i in pages:
            page = pdf[i]
            width, height = page.get_size()
            scale = MAX_IMAGE_SIDE / max(width, height)
            blocks.append(_image_block(page.render(scale=scale).to_pil()))
        return blocks
    finally:
        pdf.close()


def text_file_content(path: str) -> List[Content]:
    with open(path, "rb") as f:
        raw = f.read(MAX_TEXT_CHARS * 4 + 1)
    text = raw.decode("utf-8", errors="replace")
    if len(text) > MAX_TEXT_CHARS:
        text = text[:MAX_TEXT_CHARS] + "\n[truncated]"
    return [TextContent(type="text", text=text)]


def file_content(path: str, pdf_pages: Optional[str] = None) -> List[Content]:
    """Content blocks for a downloaded file, preceded by a metadata block."""
    mime = guess_mime(path)
    meta = {
        "file_name": os.path.basename(path),
        "mime_type": mime,
        "size_bytes": os.path.getsize(path),
        "file_path": path,
    }
    try:
        if mime.startswith("image/"):
            body = image_content(path)
        elif mime == "application/pdf":
            body = pdf_content(path, pdf_pages)
        elif mime.startswith(_TEXT_MIME_PREFIXES) or mime in _TEXT_MIMES:
            body = text_file_content(path)
        else:
            meta["note"] = (
                "This file type can't be returned as content (audio, video and "
                "Office documents aren't supported yet)."
            )
            body = []
    except Exception as e:  # a corrupt or unsupported file still reports its metadata
        meta["note"] = f"Downloaded, but the content could not be read: {e}"
        body = []
    return [TextContent(type="text", text=json.dumps(meta))] + body
