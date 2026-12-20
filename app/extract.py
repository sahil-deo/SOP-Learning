"""Text extraction from uploaded SOP files (libraries only, no LLM)."""
import io
import os

from . import config
from .errors import UserError


def extract_text(filename: str, data: bytes) -> str:
    if len(data) > config.MAX_UPLOAD_BYTES:
        raise UserError("That file is too large.", hint="The limit is 10 MB per file.")
    ext = os.path.splitext(filename or "")[1].lower()
    try:
        if ext in (".txt", ".md", ".markdown"):
            text = data.decode("utf-8", errors="replace")
        elif ext == ".pdf":
            from pypdf import PdfReader

            text = "\n\n".join((page.extract_text() or "") for page in PdfReader(io.BytesIO(data)).pages)
        elif ext == ".docx":
            text = _docx_text(data)
        else:
            raise UserError("That file type isn't supported.", hint="Upload a .txt, .md, .pdf or .docx file.")
    except UserError:
        raise
    except Exception as e:
        raise UserError("We couldn't read that file.", hint="Check that it isn't corrupted or password-protected, then try again.", detail=repr(e))
    if len(text.strip()) < 50:
        raise UserError("No readable text was found in that file.", hint="Scanned or image-only PDFs aren't supported. Upload a text-based file instead.")
    return text.strip()


def _docx_text(data: bytes) -> str:
    from docx import Document
    from docx.table import Table

    lines = []
    for block in Document(io.BytesIO(data)).iter_inner_content():
        if isinstance(block, Table):
            for row in block.rows:
                lines.append(" | ".join(cell.text.strip() for cell in row.cells))
        elif block.text.strip():
            lines.append(block.text.strip())
    return "\n".join(lines)
