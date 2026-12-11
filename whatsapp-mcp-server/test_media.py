import asyncio
import base64
import io
import json
import os
import tempfile
import unittest
from unittest import mock

from PIL import Image

import media


def _write(dirname, name, data):
    path = os.path.join(dirname, name)
    with open(path, "wb") as f:
        f.write(data)
    return path


def _text_pdf(pages):
    """A minimal valid PDF whose pages contain real (extractable) text."""
    objs = ["<< /Type /Catalog /Pages 2 0 R >>", None,
            "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    kids = []
    for text in pages:
        stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode()
        objs.append(f"<< /Length {len(stream)} >>\nstream\n{stream.decode()}\nendstream")
        content_ref = len(objs)
        objs.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
                    f"/Contents {content_ref} 0 R /Resources << /Font << /F1 3 0 R >> >> >>")
        kids.append(f"{len(objs)} 0 R")
    objs[1] = f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(kids)} >>"
    out = io.BytesIO(); out.write(b"%PDF-1.4\n"); offsets = []
    for i, body in enumerate(objs, 1):
        offsets.append(out.tell()); out.write(f"{i} 0 obj\n{body}\nendobj\n".encode())
    xref = out.tell()
    out.write(f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode())
    for off in offsets:
        out.write(f"{off:010d} 00000 n \n".encode())
    out.write(f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    return out.getvalue()


def _image_bytes(size=(64, 48), fmt="JPEG", mode="RGB", **save):
    buf = io.BytesIO()
    Image.new(mode, size, (200, 30, 30) if mode == "RGB" else (200, 30, 30, 128)).save(buf, fmt, **save)
    return buf.getvalue()


def _decode(block):
    return Image.open(io.BytesIO(base64.b64decode(block.data)))


class FileContentTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = self.tmp.name

    def meta(self, blocks):
        self.assertEqual(blocks[0].type, "text")
        return json.loads(blocks[0].text)

    def test_photo_is_returned_as_an_image(self):
        path = _write(self.dir, "photo.jpg", _image_bytes())
        blocks = media.file_content(path)
        self.assertEqual(self.meta(blocks)["mime_type"], "image/jpeg")
        self.assertEqual(blocks[1].type, "image")
        self.assertEqual(blocks[1].mimeType, "image/jpeg")
        self.assertEqual(_decode(blocks[1]).size, (64, 48))

    def test_large_photo_is_downscaled(self):
        path = _write(self.dir, "big.png", _image_bytes((4000, 3000), "PNG"))
        img = _decode(media.file_content(path)[1])
        self.assertEqual(max(img.size), media.MAX_IMAGE_SIDE)
        self.assertEqual(img.size, (1568, 1176))

    def test_exif_rotation_is_applied(self):
        exif = Image.Exif(); exif[0x0112] = 6  # rotate 90 degrees on display
        path = _write(self.dir, "rotated.jpg", _image_bytes((80, 40), exif=exif.tobytes()))
        self.assertEqual(_decode(media.file_content(path)[1]).size, (40, 80))

    def test_transparent_image_stays_png(self):
        path = _write(self.dir, "logo.png", _image_bytes(fmt="PNG", mode="RGBA"))
        self.assertEqual(media.file_content(path)[1].mimeType, "image/png")

    def test_webp_without_extension_is_detected(self):
        path = _write(self.dir, "sticker", _image_bytes(fmt="WEBP"))
        blocks = media.file_content(path)
        self.assertEqual(self.meta(blocks)["mime_type"], "image/webp")
        self.assertEqual(blocks[1].type, "image")

    def test_iphone_heic_is_converted_to_jpeg(self):
        from pillow_heif import register_heif_opener
        register_heif_opener()
        buf = io.BytesIO()
        Image.new("RGB", (120, 80), (200, 30, 30)).save(buf, "HEIF")
        path = _write(self.dir, "IMG_0603", buf.getvalue())  # no extension: detected from the header
        blocks = media.file_content(path)
        self.assertEqual(self.meta(blocks)["mime_type"], "image/heic")
        self.assertEqual(blocks[1].mimeType, "image/jpeg")
        self.assertEqual(_decode(blocks[1]).size, (120, 80))

    def test_mp4_is_not_mistaken_for_heic(self):
        path = _write(self.dir, "clip.mp4", b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00")
        self.assertEqual(media.guess_mime(path), "video/mp4")

    def test_text_pdf_returns_text_per_page(self):
        path = _write(self.dir, "invoice.pdf", _text_pdf(
            ["Invoice 1042 total due 1250 dollars", "Payment terms net 30 days thank you"]))
        blocks = media.file_content(path)
        self.assertEqual(self.meta(blocks)["mime_type"], "application/pdf")
        note = json.loads(blocks[1].text)
        self.assertEqual(note["page_count"], 2)
        self.assertNotIn("scanned", note)
        self.assertIn("--- page 1 ---", blocks[2].text)
        self.assertIn("Invoice 1042", blocks[2].text)
        self.assertIn("net 30", blocks[2].text)

    def test_pdf_page_selection(self):
        path = _write(self.dir, "doc.pdf", _text_pdf(
            [f"This is page number {n} of the document" for n in range(1, 6)]))
        blocks = media.file_content(path, pdf_pages="2,4-5")
        text = blocks[2].text
        self.assertIn("page number 2", text)
        self.assertNotIn("page number 1", text)
        self.assertIn("page number 5", text)

    def test_long_pdf_text_is_truncated_with_a_note(self):
        path = _write(self.dir, "long.pdf", _text_pdf(["word " * 50] * 6))
        with mock.patch.object(media, "MAX_TEXT_CHARS", 400):
            blocks = media.file_content(path)
        note = json.loads(blocks[1].text)
        self.assertIn("truncated", note)
        self.assertLessEqual(len(blocks[2].text), 400)

    def test_scanned_pdf_returns_page_images(self):
        pdf = io.BytesIO()
        Image.new("RGB", (850, 1100), "white").save(pdf, "PDF")  # image-only PDF, no text layer
        path = _write(self.dir, "scan.pdf", pdf.getvalue())
        blocks = media.file_content(path)
        note = json.loads(blocks[1].text)
        self.assertIn("scanned", note)
        self.assertEqual(blocks[2].type, "image")
        self.assertEqual(max(_decode(blocks[2]).size), media.MAX_IMAGE_SIDE)

    def test_scanned_pdf_page_images_are_capped(self):
        pdf = io.BytesIO()
        pages = [Image.new("RGB", (200, 260), "white") for _ in range(6)]
        pages[0].save(pdf, "PDF", save_all=True, append_images=pages[1:])
        path = _write(self.dir, "scan6.pdf", pdf.getvalue())
        blocks = media.file_content(path)
        self.assertEqual(sum(1 for b in blocks if b.type == "image"), media.MAX_PDF_PAGE_IMAGES)
        self.assertIn("pass pages", json.loads(blocks[1].text)["scanned"])

    def test_text_file_returns_its_text(self):
        path = _write(self.dir, "list.csv", b"item,qty\nflour,20\n")
        blocks = media.file_content(path)
        self.assertEqual(blocks[1].text, "item,qty\nflour,20\n")

    def test_unsupported_type_returns_metadata_only(self):
        path = _write(self.dir, "clip.mp4", b"\x00\x00\x00\x18ftypmp42")
        blocks = media.file_content(path)
        self.assertEqual(len(blocks), 1)
        self.assertIn("can't be returned", self.meta(blocks)["note"])

    def test_corrupt_file_still_reports_metadata(self):
        path = _write(self.dir, "broken.jpg", b"not really a jpeg")
        blocks = media.file_content(path)
        self.assertEqual(len(blocks), 1)
        self.assertIn("could not be read", self.meta(blocks)["note"])

    def test_parse_pages(self):
        self.assertEqual(media.parse_pages(None, 3), [0, 1, 2])
        self.assertEqual(media.parse_pages("1-2, 5", 10), [0, 1, 4])
        self.assertEqual(media.parse_pages("8-20", 10), [7, 8, 9])
        with self.assertRaises(ValueError):
            media.parse_pages("0", 5)


class DownloadMediaToolTests(unittest.TestCase):
    """The tool as an MCP client calls it, through FastMCP's content conversion."""

    def setUp(self):
        import main
        self.main = main
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def call(self, **args):
        return asyncio.run(self.main.mcp.call_tool(
            "download_media", {"message_id": "m1", "chat_jid": "c@s.whatsapp.net", **args}))

    def test_returns_image_content_to_the_client(self):
        path = _write(self.tmp.name, "photo.jpg", _image_bytes())
        with mock.patch.object(self.main, "whatsapp_fetch_media", return_value=(path, None)):
            blocks = self.call()
        self.assertEqual([b.type for b in blocks], ["text", "image"])
        self.assertEqual(json.loads(blocks[0].text)["file_name"], "photo.jpg")

    def test_metadata_only_when_content_not_wanted(self):
        path = _write(self.tmp.name, "photo.jpg", _image_bytes())
        with mock.patch.object(self.main, "whatsapp_fetch_media", return_value=(path, None)):
            blocks = self.call(include_content=False)
        self.assertEqual([b.type for b in blocks], ["text"])
        self.assertEqual(json.loads(blocks[0].text)["file_path"], path)

    def test_failed_download(self):
        with mock.patch.object(self.main, "whatsapp_fetch_media",
                               return_value=(None, "failed to download media: 410 Gone")):
            blocks = self.call()
        result = json.loads(blocks[0].text)
        self.assertFalse(result["success"])
        self.assertIn("410 Gone", result["message"])


if __name__ == "__main__":
    unittest.main()
