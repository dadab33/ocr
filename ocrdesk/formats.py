"""Offline document text extraction. OCR is delegated to a local Tesseract binary."""

from __future__ import annotations

from html.parser import HTMLParser
import io
import re
import zipfile
from pathlib import PurePosixPath
from typing import Callable
import xml.etree.ElementTree as ET


SUPPORTED_EXTENSIONS = {
    ".pdf", ".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp",
    ".txt", ".md", ".csv", ".tsv", ".rtf", ".html", ".htm", ".xml",
    ".docx", ".odt", ".xlsx", ".pptx",
}
MAX_EXTRACTED_CHARS = 500_000


def _decode(data: bytes) -> str:
    for encoding in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


class _TextOnlyHTML(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.hidden_depth = 0

    def handle_starttag(self, tag: str, attrs):
        if tag in {"script", "style", "noscript"}:
            self.hidden_depth += 1
        if tag in {"p", "div", "br", "tr", "li", "h1", "h2", "h3"}:
            self.parts.append("\n")

    def handle_endtag(self, tag: str):
        if tag in {"script", "style", "noscript"} and self.hidden_depth:
            self.hidden_depth -= 1
        if tag in {"p", "div", "br", "tr", "li", "h1", "h2", "h3"}:
            self.parts.append("\n")

    def handle_data(self, data: str):
        if not self.hidden_depth:
            self.parts.append(data)


def _xml_text(data: bytes) -> str:
    try:
        root = ET.fromstring(data)
    except ET.ParseError:
        return ""
    return " ".join(part.strip() for part in root.itertext() if part.strip())


def _office_text(extension: str, data: bytes) -> str:
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            infos = archive.infolist()
            if len(infos) > 10_000 or sum(item.file_size for item in infos) > 100_000_000:
                raise ValueError("Archive bureautique trop volumineuse après décompression.")
            names = [item.filename for item in infos if not item.is_dir()]
            if extension == ".docx":
                wanted = [name for name in names if re.fullmatch(r"word/(document|header\d*|footer\d*)\.xml", name)]
            elif extension == ".odt":
                wanted = ["content.xml"] if "content.xml" in names else []
            elif extension == ".pptx":
                wanted = sorted(name for name in names if re.fullmatch(r"ppt/slides/slide\d+\.xml", name))
            else:  # xlsx
                wanted = [name for name in names if name == "xl/sharedStrings.xml" or re.fullmatch(r"xl/worksheets/sheet\d+\.xml", name)]
            parts = []
            for name in wanted:
                if PurePosixPath(name).is_absolute() or ".." in PurePosixPath(name).parts:
                    continue
                parts.append(_xml_text(archive.read(name)))
            return "\n".join(parts)
    except zipfile.BadZipFile as error:
        raise ValueError("Fichier bureautique invalide ou non pris en charge.") from error


def extract_document(filename: str, data: bytes, ocr: Callable[[bytes], str] | None = None) -> tuple[str, str]:
    extension = PurePosixPath(filename.replace("\\", "/")).suffix.lower()
    if extension not in SUPPORTED_EXTENSIONS:
        raise ValueError(f"Format non pris en charge : {extension or 'sans extension'}")
    if extension == ".pdf":
        try:
            import pymupdf as fitz
        except ImportError as error:
            try:
                import fitz
            except ImportError:
                raise RuntimeError("Le lecteur PDF local n’est pas installé. Consultez le guide d’installation.") from error
        try:
            pdf = fitz.open(stream=data, filetype="pdf")
        except Exception as error:
            raise ValueError("PDF illisible ou endommagé.") from error
        if pdf.page_count > 80:
            raise ValueError("PDF trop long pour un import direct (maximum : 80 pages).")
        pages = []
        needs_ocr = False
        for page in pdf:
            text = page.get_text("text").strip()
            if len(text) < 10:
                if ocr:
                    image = page.get_pixmap(matrix=fitz.Matrix(2, 2), alpha=False).tobytes("png")
                    text = ocr(image).strip()
                else:
                    needs_ocr = True
            pages.append(text)
        result = "\n\n".join(page for page in pages if page)
        if not result and not ocr:
            raise RuntimeError("Ce PDF semble être un scan. Installez le moteur OCR local Tesseract pour le lire.")
        if needs_ocr:
            return result[:MAX_EXTRACTED_CHARS], "PDF (pages scannées sans OCR)"
        return result[:MAX_EXTRACTED_CHARS], "PDF"
    if extension in {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp"}:
        if not ocr:
            raise RuntimeError("Le moteur OCR local Tesseract n’est pas installé ou introuvable.")
        return ocr(data)[:MAX_EXTRACTED_CHARS], "Image OCR"
    if extension in {".docx", ".odt", ".xlsx", ".pptx"}:
        return _office_text(extension, data)[:MAX_EXTRACTED_CHARS], "Extraction bureautique locale"
    if extension in {".html", ".htm"}:
        parser = _TextOnlyHTML()
        parser.feed(_decode(data))
        return "".join(parser.parts)[:MAX_EXTRACTED_CHARS], "Texte HTML"
    if extension == ".rtf":
        text = _decode(data)
        text = re.sub(r"\\'[0-9a-fA-F]{2}", " ", text)
        text = re.sub(r"\\[a-zA-Z]+-?\d*\s?", " ", text)
        return re.sub(r"[{}]", " ", text)[:MAX_EXTRACTED_CHARS], "Texte RTF"
    if extension == ".xml":
        return _xml_text(data)[:MAX_EXTRACTED_CHARS], "Texte XML"
    return _decode(data)[:MAX_EXTRACTED_CHARS], "Texte brut"


def render_document_pages(filename: str, data: bytes, max_pages: int = 4) -> list[bytes]:
    """Render a few pages to PNG in memory for an optional local vision fallback."""
    extension = PurePosixPath(filename.replace("\\", "/")).suffix.lower()
    if extension == ".pdf":
        try:
            import pymupdf

            document = pymupdf.open(stream=data, filetype="pdf")
            return [
                page.get_pixmap(matrix=pymupdf.Matrix(1, 1), alpha=False).tobytes("png")
                for page in list(document)[:max_pages]
            ]
        except Exception as error:
            raise ValueError("Impossible de préparer les pages du document pour l’IA locale.") from error
    if extension in {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp"}:
        return [data]
    return []
