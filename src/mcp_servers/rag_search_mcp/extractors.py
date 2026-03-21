"""Text extraction utilities for rag-search-mcp.

Supports PDF, DOCX, and plain-text-based file formats.
Image OCR is stubbed — requires macOS Vision framework setup.
All logging goes to stderr; stdout is reserved for MCP JSON-RPC.
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path

logger = logging.getLogger("smart-desk.rag-search-mcp.extractors")

# File extensions treated as plain text and read directly
_PLAINTEXT_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".md",
        ".txt",
        ".py",
        ".js",
        ".ts",
        ".json",
        ".yaml",
        ".yml",
        ".toml",
        ".cfg",
        ".ini",
        ".sh",
        ".bash",
        ".zsh",
    }
)

_IMAGE_EXTENSIONS: frozenset[str] = frozenset({".png", ".jpg", ".jpeg"})


def _extract_pdf(path: str) -> tuple[str, str]:
    """Extract text from a PDF file using pdfminer.six.

    Args:
        path: Absolute path to the PDF file.

    Returns:
        Tuple of (text_content, extraction_method).
    """
    try:
        from pdfminer.high_level import extract_text  # noqa: PLC0415

        text = extract_text(path) or ""
        return text, "pdfminer"
    except Exception as exc:  # noqa: BLE001
        logger.warning("PDF extraction failed for %s: %s", path, exc)
        return "", f"pdfminer_error:{exc}"


def _extract_docx(path: str) -> tuple[str, str]:
    """Extract text from a .docx file using python-docx.

    Args:
        path: Absolute path to the DOCX file.

    Returns:
        Tuple of (text_content, extraction_method).
    """
    try:
        from docx import Document  # noqa: PLC0415

        doc = Document(path)
        text = "\n".join(para.text for para in doc.paragraphs)
        return text, "python-docx"
    except Exception as exc:  # noqa: BLE001
        logger.warning("DOCX extraction failed for %s: %s", path, exc)
        return "", f"python_docx_error:{exc}"


def _extract_plaintext(path: str) -> tuple[str, str]:
    """Read a plain-text file directly.

    Args:
        path: Absolute path to the text file.

    Returns:
        Tuple of (text_content, extraction_method).
    """
    try:
        text = Path(path).read_text(errors="replace")
        return text, "plaintext"
    except OSError as exc:
        logger.warning("Plaintext read failed for %s: %s", path, exc)
        return "", f"plaintext_error:{exc}"


def _extract_image(_path: str) -> tuple[str, str]:
    """Stub for image OCR — returns empty string with a warning.

    Apple Vision OCR requires macOS-specific setup that is not yet configured.

    Args:
        _path: Absolute path to the image file (unused).

    Returns:
        Tuple of ("", "image_ocr_stub").
    """
    logger.warning(
        "Image OCR is not yet implemented. "
        "Apple Vision OCR requires macOS-specific setup. Skipping: %s",
        _path,
        stacklevel=2,
    )
    return "", "image_ocr_stub"


def extract_text(path: str) -> tuple[str, str]:
    """Dispatch text extraction based on file extension.

    Args:
        path: Absolute path to the file to extract text from.

    Returns:
        Tuple of (text_content, extraction_method).
        On error, text_content is an empty string and extraction_method
        contains a description of the error.
    """
    suffix = Path(path).suffix.lower()

    if suffix == ".pdf":
        return _extract_pdf(path)

    if suffix == ".docx":
        return _extract_docx(path)

    if suffix in _PLAINTEXT_EXTENSIONS:
        return _extract_plaintext(path)

    if suffix in _IMAGE_EXTENSIONS:
        return _extract_image(path)

    logger.warning("Unsupported file type '%s' for path: %s", suffix, path)
    return "", f"unsupported_extension:{suffix}"


# Ensure all logging goes to stderr when this module is used standalone
if not logger.handlers:
    _handler = logging.StreamHandler(sys.stderr)
    _handler.setFormatter(logging.Formatter("%(asctime)s | %(levelname)s | %(name)s | %(message)s"))
    logger.addHandler(_handler)
