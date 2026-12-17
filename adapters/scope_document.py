"""Pages of a ruled-table PDF as text cells (SCOPE-707); offline, read with ``pypdf``.

:func:`read_pages` yields, page by page, the plain text of the page (the same ``extract_text`` as
:mod:`adapters.pdf_text`) and its cells: every text run is put into
the cell formed by the drawn lines around it. A drawn line is a painted rectangle or path at most
:data:`THIN` points thick; clip paths do not count.

* Left and right: the vertical lines beside the run. A page without vertical lines (or with such
  lines at less than half of its horizontal ones: a framed note under a table) takes the ends
  of the horizontal line under (else above) the run, which such documents draw per column. The last
  row of a table has no line of its own under it: if the next line has other columns, the text down
  to the first line of text that starts where the columns of the next line start takes the upper.
* Top and bottom: the horizontal lines of that column. If every horizontal line of a page with
  vertical ones spans the whole table, the rows are the pieces of the vertical lines instead.

Bound: input capped at ``max_bytes`` (read in chunks, stopped at ``max_bytes + 1``) and at most
``max_pages`` pages; one page's runs and lines in memory besides ``pypdf``'s document.
Production caller: ``landscape scope-lines`` (``app/cli.py``).
"""

from __future__ import annotations

import io
import os
from collections.abc import Iterator
from math import isfinite, isinf
from pathlib import Path
from typing import Any, BinaryIO, Final

DEFAULT_MAX_BYTES: Final = 20 * 1024 * 1024
DEFAULT_MAX_PAGES: Final = 500
_READ_CHUNK: Final = 64 * 1024
THIN: Final = 1.6
_MIN_LENGTH: Final = 4.0
_SAME_LINE: Final = 8.0
_SNAP: Final = 3.0
_INDENT: Final = 12.0
_PAINT: Final = frozenset({b"f", b"F", b"f*", b"B", b"B*", b"b", b"b*", b"S", b"s"})

type _Segment = tuple[float, float, float]  # from, to, position on the other axis
type _Run = tuple[float, float, str]
type Line = tuple[float, float, str]  # baseline, left end, text with single spaces
type Cell = tuple[float, float, float, float, list[Line]]  # left, right, top, bottom, lines
type Page = tuple[int, str, list[Cell], bool]  # number, plain text, cells, has vertical lines


class ScopeDocumentError(ValueError):
    """The PDF cannot be read."""


def _require_positive_int(value: int, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{name} must be a positive integer")
    return value


def _read_stream(stream: Any, max_bytes: int) -> bytes:
    buf = bytearray()
    while (remaining := max_bytes + 1 - len(buf)) > 0:
        chunk = stream.read(min(_READ_CHUNK, remaining))
        if not isinstance(chunk, bytes):
            raise ScopeDocumentError("PDF source must yield bytes")
        if not chunk:
            break
        buf.extend(chunk)
        if len(buf) > max_bytes:
            raise ScopeDocumentError(f"PDF exceeds {max_bytes} bytes")
    return bytes(buf)


def _read_bytes(source: object, max_bytes: int) -> bytes:
    if isinstance(source, os.PathLike):
        with open(source, "rb") as fh:
            return _read_stream(fh, max_bytes)
    if isinstance(source, (str, bytes, bytearray, io.TextIOBase)):
        raise ScopeDocumentError("PDF source must be a path or binary stream")
    if not callable(getattr(source, "read", None)):
        raise ScopeDocumentError("PDF source must be a path or binary stream")
    return _read_stream(source, max_bytes)


def read_pages(
    source: Path | os.PathLike[str] | BinaryIO,
    *,
    max_bytes: int = DEFAULT_MAX_BYTES,
    max_pages: int = DEFAULT_MAX_PAGES,
) -> Iterator[Page]:
    """Yield the pages of one PDF; :class:`ScopeDocumentError` if unreadable."""
    max_bytes = _require_positive_int(max_bytes, "max_bytes")
    max_pages = _require_positive_int(max_pages, "max_pages")
    return _iter_pages(source, max_bytes=max_bytes, max_pages=max_pages)


def _iter_pages(
    source: Path | os.PathLike[str] | BinaryIO,
    *,
    max_bytes: int,
    max_pages: int,
) -> Iterator[Page]:
    from pypdf import PdfReader  # local: keeps CLI start-up free of the import

    try:
        data = _read_bytes(source, max_bytes)
        reader = PdfReader(io.BytesIO(data))
        if len(reader.pages) > max_pages:
            raise ScopeDocumentError(f"PDF exceeds {max_pages} pages")
        for number, page in enumerate(reader.pages, start=1):
            yield _page(number, page)
    except ScopeDocumentError:
        raise
    except Exception as exc:  # noqa: BLE001 - any reader failure means the document is unusable
        raise ScopeDocumentError(f"PDF unreadable: {type(exc).__name__}") from None


def _at(cm: Any, x: float, y: float) -> tuple[float, float] | None:
    if len(cm) < 6:
        return None
    px = x * cm[0] + y * cm[2] + cm[4]
    py = x * cm[1] + y * cm[3] + cm[5]
    if not (isfinite(px) and isfinite(py)):
        return None
    return px, py


def _floats(operands: Any, count: int) -> tuple[float, ...] | None:
    if len(operands) < count:
        return None
    try:
        vals = tuple(float(operands[i]) for i in range(count))
    except (TypeError, ValueError):
        return None
    return vals if all(isfinite(v) for v in vals) else None


def _page(number: int, page: Any) -> Page:
    across: list[_Segment] = []
    down: list[_Segment] = []
    runs: list[_Run] = []
    path: list[list[tuple[float, float]]] = []

    def text(body: str, cm: Any, tm: Any, _font: object, _size: object) -> None:
        if body and len(tm) >= 6:
            pt = _at(cm, float(tm[4]), float(tm[5]))
            if pt is not None:
                runs.append((*pt, body))

    def operand(operator: bytes, operands: Any, cm: Any, _tm: object) -> None:
        if operator == b"re":
            vals = _floats(operands, 4)
            if vals is None:
                return
            x, y, w, h = vals
            p0, p1 = _at(cm, x, y), _at(cm, x + w, y + h)
            if p0 is not None and p1 is not None:
                path.append([p0, p1])
        elif operator == b"m":
            vals = _floats(operands, 2)
            if vals is None:
                return
            pt = _at(cm, vals[0], vals[1])
            if pt is not None:
                path.append([pt])
        elif operator == b"l" and path:
            vals = _floats(operands, 2)
            if vals is None:
                return
            pt = _at(cm, vals[0], vals[1])
            if pt is not None:
                path[-1].append(pt)
        elif operator in _PAINT or operator == b"n":
            for points in path if operator != b"n" else ():
                xs, ys = [p[0] for p in points], [p[1] for p in points]
                x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
                if not (isfinite(x1 - x0) and isfinite(y1 - y0)):
                    continue
                if y1 - y0 <= THIN and x1 - x0 > _MIN_LENGTH:
                    mid = (y0 + y1) / 2
                    if isfinite(mid):
                        across.append((x0, x1, mid))
                elif x1 - x0 <= THIN and y1 - y0 > _MIN_LENGTH:
                    mid = (x0 + x1) / 2
                    if isfinite(mid):
                        down.append((y0, y1, mid))
            path.clear()

    plain = page.extract_text(visitor_text=text, visitor_operand_before=operand) or ""
    touched = sum(any(s[0] - _SNAP <= y <= s[1] + _SNAP for s in down) for *_, y in across)
    if 2 * touched < len(across):  # a framed note, not the sides of the tables
        down = []
    return number, plain, _cells(across, down, runs), bool(down)


def _cells(across: list[_Segment], down: list[_Segment], runs: list[_Run]) -> list[Cell]:
    across = [s for s in across if isfinite(s[0]) and isfinite(s[1]) and isfinite(s[2])]
    down = [s for s in down if isfinite(s[0]) and isfinite(s[1]) and isfinite(s[2])]
    runs = [r for r in runs if isfinite(r[0]) and isfinite(r[1])]
    left = min((s[2] for s in down), default=0.0)
    right = max((s[2] for s in down), default=0.0)
    by_column = any(s[0] > left + _SNAP or s[1] < right - _SNAP for s in across)
    last_row = {} if down else _last_rows(across, runs)
    found: dict[tuple[float, ...], tuple[tuple[float, float, float, float], list[_Run]]] = {}
    for run in runs:
        box = _box(across, down, by_column, run, last_row)
        if box is None:
            continue
        key = tuple(v if isinf(v) else round(v / 3) for v in box)
        _, inside = found.setdefault(key, (box, []))
        inside.append(run)
    return [(*box, lines) for box, inside in found.values() if (lines := _lines(inside))]


def _around(across: list[_Segment], run: _Run) -> tuple[_Segment | None, _Segment | None]:
    """The nearest horizontal line above and below ``run``."""
    x, y, _ = run
    over = [s for s in across if s[0] - _SNAP <= x + 1 <= s[1]]
    below = max((s for s in over if s[2] <= y + 1), key=lambda s: (s[2], s[0] - s[1]), default=None)
    above = min((s for s in over if s[2] > y + 1), key=lambda s: (s[2], s[1] - s[0]), default=None)
    return above, below


def _last_rows(across: list[_Segment], runs: list[_Run]) -> dict[tuple[int, int], float]:
    """Between two lines with other columns: the height down to which the upper columns hold.

    The key is the height of the line above and below. At each height of text the columns that
    start just left of a run are counted for both lines; the table above ends where the line below
    gets more hits.
    """
    hits: dict[tuple[int, int], dict[int, list[int]]] = {}
    for run in runs:
        above, below = _around(across, run)
        if above is None or below is None or not run[2].strip():
            continue
        score = hits.setdefault((round(above[2]), round(below[2])), {})
        count = score.setdefault(round(run[1]), [0, 0])
        for n, line in enumerate((above, below)):
            count[n] += -1 <= run[0] - line[0] <= _INDENT
    out: dict[tuple[int, int], float] = {}
    for key, score in hits.items():
        for y, (upper, lower) in sorted(score.items(), reverse=True):
            if upper > lower or (upper == lower > 0 and key in out):
                out[key] = y
            elif lower > upper or key in out:  # below that: centred titles of the next table
                break
    return out


def _box(
    across: list[_Segment],
    down: list[_Segment],
    by_column: bool,
    run: _Run,
    last_row: dict[tuple[int, int], float],
) -> tuple[float, float, float, float] | None:
    """Left, right, top and bottom of the cell around ``run``; open sides are infinite."""
    x, y, _ = run
    above, below = _around(across, run)
    beside = [s for s in down if s[0] - 1 <= y <= s[1] + 1]
    if down:
        x0 = max((s for s in beside if s[2] <= x + 2), key=lambda s: s[2], default=None)
        x1 = min((s for s in beside if s[2] > x + 2), key=lambda s: s[2], default=None)
        if x0 is None or x1 is None:
            return None
        if not by_column:
            return x0[2], x1[2], x0[1], x0[0]
        sides = x0[2], x1[2]
    else:
        line = below or above
        if line is None:
            return None
        if above and below:
            end = last_row.get((round(above[2]), round(below[2])), float("inf"))
            line = above if y >= end - 1 else below
        sides = line[0], line[1]
    top = above[2] if above else float("inf")
    return *sides, top, below[2] if below else float("-inf")


def _lines(runs: list[_Run]) -> list[Line]:
    """The text lines of one cell, in the order of the document (as ``extract_text`` has it).

    A run stays on its line when it goes on to the right at about the same height: a raised or
    lowered exponent belongs to the line it stands in.
    """
    rows: list[list[_Run]] = []
    for run in runs:
        if rows and abs(run[1] - rows[-1][0][1]) < _SAME_LINE and run[0] >= rows[-1][-1][0] - 1:
            rows[-1].append(run)
        else:
            rows.append([run])
    out = []
    for row in rows:
        text = " ".join("".join(r[2] for r in row).split())
        if text:
            first = next(r for r in row if r[2].strip())
            out.append((first[1], first[0], text))
    return sorted(out, key=lambda ln: -ln[0])
