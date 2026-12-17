"""Offline unit tests for adapters.scope_document hardening (AD-769A)."""

from __future__ import annotations

import io
import os
from pathlib import Path
from typing import Any

import pytest

import adapters.scope_document as sd
from adapters.scope_document import (
    DEFAULT_MAX_BYTES,
    DEFAULT_MAX_PAGES,
    ScopeDocumentError,
    read_pages,
)

type Text = tuple[float, float, str]
type Rect = tuple[float, float, float, float]


def _make_pdf(*pages: tuple[list[Text], list[Rect]]) -> bytes:
    """Build a minimal valid PDF with ``(x, y, text)`` runs and filled rectangles."""
    kids = " ".join(f"{4 + 2 * i} 0 R" for i in range(len(pages)))
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Kids [{kids}] /Count {len(pages)} >>".encode(),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    for i, (texts, rects) in enumerate(pages):
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 600 800] /Resources"
            f" << /Font << /F1 3 0 R >> >> /Contents {5 + 2 * i} 0 R >>".encode()
        )
        ops = [f"{x} {y} {w} {h} re f" for x, y, w, h in rects]
        ops += [f"BT /F1 10 Tf {x} {y} Td ({t}) Tj ET" for x, y, t in texts]
        stream = "\n".join(ops).encode("latin-1")
        objects.append(b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream")
    out, offsets = bytearray(b"%PDF-1.4\n"), []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % o for o in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n" % (len(objects) + 1, xref)
    return bytes(out) + b"%%EOF\n"


def _sample_page(label: str = "Alpha") -> tuple[list[Text], list[Rect]]:
    rects: list[Rect] = [
        (40.0, 670.0, 160.0, 1.0),
        (40.0, 620.0, 160.0, 1.0),
    ]
    texts: list[Text] = [(50.0, 650.0, label)]
    return texts, rects


def test_default_limits_are_exported() -> None:
    assert DEFAULT_MAX_BYTES == 20 * 1024 * 1024
    assert DEFAULT_MAX_PAGES == 500


@pytest.mark.parametrize("bad", [0, -1, True, False, 1.5, "100", None])
def test_read_pages_rejects_invalid_max_bytes_eagerly(bad: Any) -> None:
    opened = False

    class SpyStream:
        def read(self, _n: int = -1) -> bytes:
            nonlocal opened
            opened = True
            return b""

    with pytest.raises(ValueError, match="max_bytes"):
        read_pages(SpyStream(), max_bytes=bad)  # type: ignore[arg-type]
    assert not opened


@pytest.mark.parametrize("bad", [0, -1, True, False, 1.5, "10", None])
def test_read_pages_rejects_invalid_max_pages_eagerly(bad: Any) -> None:
    opened = False

    class SpyStream:
        def read(self, _n: int = -1) -> bytes:
            nonlocal opened
            opened = True
            return b""

    with pytest.raises(ValueError, match="max_pages"):
        read_pages(SpyStream(), max_pages=bad)  # type: ignore[arg-type]
    assert not opened


@pytest.mark.parametrize(
    "bad_source",
    [
        "some/path.pdf",
        b"%PDF-1.4",
        bytearray(b"%PDF-1.4"),
        io.StringIO("hello"),
        io.StringIO(""),
        object(),
        123,
        None,
    ],
)
def test_read_pages_rejects_invalid_source_types(bad_source: Any) -> None:
    with pytest.raises(ScopeDocumentError) as exc_info:
        list(read_pages(bad_source))
    assert "PDF unreadable: ScopeDocumentError" not in str(exc_info.value)


def test_read_pages_rejects_stream_yielding_str() -> None:
    class TextLikeStream:
        def read(self, _n: int = -1) -> str:
            return "%PDF-1.4"

    with pytest.raises(ScopeDocumentError, match="bytes") as exc_info:
        list(read_pages(TextLikeStream()))  # type: ignore[arg-type]
    assert "PDF unreadable: ScopeDocumentError" not in str(exc_info.value)


def test_read_pages_missing_file_raises_scope_document_error(tmp_path: Path) -> None:
    missing = tmp_path / "does-not-exist.pdf"
    with pytest.raises(ScopeDocumentError, match="FileNotFoundError"):
        list(read_pages(missing))


def test_read_pages_corrupt_pdf_raises_scope_document_error() -> None:
    with pytest.raises(ScopeDocumentError, match="PDF unreadable:"):
        list(read_pages(io.BytesIO(b"not a valid pdf")))


def test_read_pages_preserves_scope_document_error_without_mangling() -> None:
    class FailingStream:
        def read(self, _n: int = -1) -> bytes:
            raise ScopeDocumentError("custom failure reason")

    with pytest.raises(ScopeDocumentError) as exc_info:
        list(read_pages(FailingStream()))  # type: ignore[arg-type]
    assert str(exc_info.value) == "custom failure reason"


def test_read_pages_max_bytes_exact_and_plus_one_stream() -> None:
    raw = _make_pdf(_sample_page("Exact"))
    exact = list(read_pages(io.BytesIO(raw), max_bytes=len(raw)))
    assert len(exact) == 1
    assert exact[0][0] == 1
    assert "Exact" in exact[0][1]

    with pytest.raises(ScopeDocumentError, match=f"exceeds {len(raw) - 1} bytes") as exc_info:
        list(read_pages(io.BytesIO(raw), max_bytes=len(raw) - 1))
    assert "PDF unreadable: ScopeDocumentError" not in str(exc_info.value)


def test_read_pages_max_bytes_exact_and_plus_one_path(tmp_path: Path) -> None:
    raw = _make_pdf(_sample_page("FromPath"))
    pdf_path = tmp_path / "sample.pdf"
    pdf_path.write_bytes(raw)

    pages = list(read_pages(pdf_path, max_bytes=len(raw)))
    assert len(pages) == 1
    assert "FromPath" in pages[0][1]

    with pytest.raises(ScopeDocumentError, match=f"exceeds {len(raw) - 1} bytes"):
        list(read_pages(pdf_path, max_bytes=len(raw) - 1))


def test_read_pages_accepts_custom_pathlike(tmp_path: Path) -> None:
    raw = _make_pdf(_sample_page("PathLike"))
    pdf_path = tmp_path / "custom.pdf"
    pdf_path.write_bytes(raw)

    class CustomPath(os.PathLike[str]):
        def __fspath__(self) -> str:
            return str(pdf_path)

    pages = list(read_pages(CustomPath()))
    assert len(pages) == 1
    assert "PathLike" in pages[0][1]


def test_read_pages_stops_reading_stream_at_max_bytes_plus_one() -> None:
    class CountingStream:
        def __init__(self) -> None:
            self.total_read = 0

        def read(self, n: int = -1) -> bytes:
            size = 4096 if n < 0 else n
            self.total_read += size
            return b"x" * size

    stream = CountingStream()
    with pytest.raises(ScopeDocumentError, match="exceeds 1024 bytes"):
        list(read_pages(stream, max_bytes=1024))  # type: ignore[arg-type]
    assert stream.total_read <= 1025


def test_read_pages_max_pages_exact_and_plus_one() -> None:
    two_pages = _make_pdf(_sample_page("One"), _sample_page("Two"))
    pages = list(read_pages(io.BytesIO(two_pages), max_pages=2))
    assert [p[0] for p in pages] == [1, 2]

    three_pages = _make_pdf(_sample_page("One"), _sample_page("Two"), _sample_page("Three"))
    with pytest.raises(ScopeDocumentError, match="exceeds 2 pages") as exc_info:
        list(read_pages(io.BytesIO(three_pages), max_pages=2))
    assert "PDF unreadable: ScopeDocumentError" not in str(exc_info.value)


def test_page_skips_malformed_operands_and_non_finite_coordinates() -> None:
    identity = [1.0, 0.0, 0.0, 1.0, 0.0, 0.0]
    nan_cm = [float("nan"), 0.0, 0.0, 1.0, 0.0, 0.0]
    inf_cm = [float("inf"), 0.0, 0.0, 1.0, 0.0, 0.0]

    class MalformedPage:
        def extract_text(self, *, visitor_text: Any, visitor_operand_before: Any) -> str:
            # Short / non-numeric / non-finite operands must be ignored cleanly.
            visitor_operand_before(b"re", [10.0, 20.0], identity, identity)
            visitor_operand_before(b"re", ["bad", 1.0, 2.0, 3.0], identity, identity)
            visitor_operand_before(b"re", [float("nan"), 1.0, 100.0, 1.0], identity, identity)
            visitor_operand_before(b"re", [10.0, float("inf"), 100.0, 1.0], identity, identity)
            visitor_operand_before(b"re", [10.0, 20.0, 100.0, 1.0], nan_cm, identity)
            visitor_operand_before(b"m", [10.0], identity, identity)
            visitor_operand_before(b"m", [float("nan"), 10.0], identity, identity)
            visitor_operand_before(b"m", [40.0, 670.0], identity, identity)
            visitor_operand_before(b"l", [200.0], identity, identity)
            visitor_operand_before(b"l", [float("inf"), 670.0], identity, identity)
            visitor_operand_before(b"l", [200.0, 670.0], identity, identity)
            visitor_operand_before(b"S", [], identity, identity)

            # Valid lower horizontal rule.
            visitor_operand_before(b"re", [40.0, 620.0, 160.0, 1.0], identity, identity)
            visitor_operand_before(b"f", [], identity, identity)

            # Non-finite text coordinates skipped; valid text kept.
            visitor_text("BadNan", nan_cm, [1, 0, 0, 1, 50.0, 650.0], None, 10.0)
            visitor_text("BadInf", inf_cm, [1, 0, 0, 1, 50.0, 650.0], None, 10.0)
            visitor_text("BadTm", identity, [1, 0, 0, 1, float("nan"), 650.0], None, 10.0)
            visitor_text("GoodCell", identity, [1, 0, 0, 1, 50.0, 650.0], None, 10.0)
            return "GoodCell"

    number, plain, cells, has_vertical = sd._page(1, MalformedPage())
    assert number == 1
    assert plain == "GoodCell"
    assert not has_vertical
    assert len(cells) == 1
    assert cells[0][4] == [(650.0, 50.0, "GoodCell")]


def test_cells_skips_non_finite_segments_and_runs() -> None:
    across = [
        (40.0, 200.0, 670.0),
        (40.0, 200.0, 620.0),
        (float("nan"), 200.0, 650.0),
        (40.0, 200.0, float("inf")),
    ]
    down = [
        (600.0, 700.0, float("nan")),
    ]
    runs = [
        (float("nan"), 650.0, "SkipNan"),
        (50.0, float("inf"), "SkipInf"),
        (50.0, 650.0, "Valid"),
    ]
    cells = sd._cells(across, down, runs)
    assert len(cells) == 1
    assert cells[0][4] == [(650.0, 50.0, "Valid")]
