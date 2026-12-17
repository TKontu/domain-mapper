"""Business register read from a local export file (SO-09); no network.

The file is UTF-8 CSV (RFC 4180, a byte order mark is accepted) whose header is exactly
:data:`COLUMNS`, or :data:`COLUMNS` followed by :data:`OPTIONAL_COLUMNS` (ENRICH-PRH: business line
and sites); the fields of :class:`~adapters.registers.BusinessRecord` in order. ``founded``,
``employees_band``, ``owner``, ``ultimate_owner``, ``business_line`` and ``sites`` may be
empty; ``founded`` is ``YYYY-MM-DD``; ``country`` is a two-letter code; ``register_id`` is
unique in the file. Anything else, a blank
line included, raises :class:`~adapters.registers.RegisterError` with the row number (the header
is row 1), and a file without entries is refused: a skipped row would read as "not registered".

Memory: rows are read and hashed line by line, the file's bytes are never held whole, but the
index keeps every record by id and by folded name and country, so memory grows with the number of
entries. The bound is the size of one register export.

Production caller: ``landscape attributes-from-register``
(:func:`app.cli.run_attributes_from_register`).
"""

from __future__ import annotations

import csv
import hashlib
import re
from collections.abc import Callable, Iterator
from datetime import date
from pathlib import Path
from typing import BinaryIO, Final

from adapters.registers import (
    DEFAULT_LIMIT,
    BusinessRecord,
    BusinessRegister,
    RegisterError,
    _require_country,
    _require_limit,
    _require_text,
)

COLUMNS: Final = (
    "register",
    "register_id",
    "name",
    "country",
    "founded",
    "employees_band",
    "status",
    "source_url",
    "owner",
    "ultimate_owner",
)
# ENRICH-PRH: optional trailing columns; a file has all of them or none.
OPTIONAL_COLUMNS: Final = ("business_line", "sites")

_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_COUNTRY = re.compile(r"[A-Z]{2}")


class CsvBusinessRegister(BusinessRegister):
    """The entries of one export file, in file order.

    ``fold`` normalises names; :meth:`named` returns entries whose folded name equals the folded
    query in one country. ``sha256`` is the hash of the bytes the index was built from.
    """

    def __init__(
        self,
        path: Path,
        *,
        name: str,
        fold: Callable[[str], str],
        max_bytes: int | None = None,
    ) -> None:
        if not isinstance(path, Path):
            raise ValueError("path must be a Path")
        self.name = _require_text(name, "name")
        if not callable(fold):
            raise ValueError("fold must be callable")
        if max_bytes is not None and (
            isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or max_bytes < 1
        ):
            raise ValueError("max_bytes must be an integer >= 1")
        self._fold = fold
        self._by_id: dict[str, BusinessRecord] = {}
        self._by_name: dict[tuple[str, str], list[BusinessRecord]] = {}
        self._folded: list[tuple[str, BusinessRecord]] = []
        digest = hashlib.sha256()
        try:
            with path.open("rb") as file:
                self._read(
                    _lines(
                        file,
                        digest.update,
                        max_bytes=max_bytes,
                        register_name=self.name,
                    )
                )
        except OSError as exc:
            raise RegisterError(
                f"register {self.name}: file cannot be read ({type(exc).__name__})"
            ) from exc
        self.sha256 = digest.hexdigest()

    def _read(self, lines: Iterator[str]) -> None:
        reader = csv.reader(lines, strict=True)
        row = 1
        try:
            header = tuple(next(reader, ()))
            if header not in (COLUMNS, COLUMNS + OPTIONAL_COLUMNS):
                raise ValueError(
                    f"the header must be {','.join(COLUMNS)}, optionally followed by "
                    f"{','.join(OPTIONAL_COLUMNS)}"
                )
            row = 2
            for cells in reader:
                record = _record(cells, header)
                if record.register_id in self._by_id:
                    raise ValueError(f"repeats register_id {record.register_id!r}")
                folded = _require_text(self._fold(record.name), "name")
                self._by_id[record.register_id] = record
                self._by_name.setdefault((folded, record.country), []).append(record)
                self._folded.append((folded, record))
                row += 1
        except UnicodeDecodeError as exc:
            raise RegisterError(f"register {self.name}: row {row}: not valid UTF-8") from exc
        except (ValueError, csv.Error) as exc:
            raise RegisterError(f"register {self.name}: row {row}: {exc}") from exc
        if not self._by_id:
            raise RegisterError(f"register {self.name}: the file has no entries")

    def lookup(self, register_id: str) -> BusinessRecord | None:
        return self._by_id.get(_require_text(register_id, "register_id"))

    def search(
        self, name: str, *, country: str | None = None, limit: int = DEFAULT_LIMIT
    ) -> list[BusinessRecord]:
        needle = _require_text(self._fold(_require_text(name, "name")), "name")
        country_code = _require_country(country, "country")
        bound = _require_limit(limit)
        hits: list[BusinessRecord] = []
        for folded, record in self._folded:
            if needle in folded and (country_code is None or record.country == country_code):
                hits.append(record)
                if len(hits) == bound:
                    break
        return hits

    def named(self, name: str, country: str) -> list[BusinessRecord]:
        """Entries whose folded name equals ``name`` folded, in ``country``; file order."""
        raw_name = _require_text(name, "name")
        country_code = _require_text(country, "country").strip().upper()
        folded = self._fold(raw_name)
        if not folded:
            return []
        return list(self._by_name.get((folded, country_code), ()))


def _lines(
    file: BinaryIO,
    update: Callable[[bytes], None],
    *,
    max_bytes: int | None = None,
    register_name: str = "",
) -> Iterator[str]:
    """Yield decoded lines, passing every raw line to ``update``."""
    encoding = "utf-8-sig"
    total = 0
    while True:
        line = file.readline() if max_bytes is None else file.readline(max_bytes - total + 1)
        if not line:
            break
        total += len(line)
        if max_bytes is not None and total > max_bytes:
            raise RegisterError(f"register {register_name}: file exceeds {max_bytes} bytes")
        if b"\x00" in line:
            raise ValueError("line contains NUL")
        update(line)
        yield line.decode(encoding)
        encoding = "utf-8"


def _record(cells: list[str], header: tuple[str, ...] | None = None) -> BusinessRecord:
    """One record; without ``header`` the width picks :data:`COLUMNS` with or without optionals."""
    if header is None:
        full = COLUMNS + OPTIONAL_COLUMNS
        header = full if len(cells) == len(full) else COLUMNS
    if len(cells) != len(header):
        raise ValueError(f"has {len(cells)} cells, expected {len(header)}")
    cell = dict(zip(header, (c.strip() for c in cells), strict=True))
    country = cell["country"].upper()
    if not _COUNTRY.fullmatch(country):
        raise ValueError(f"country must be a two-letter code, got {cell['country']!r}")
    return BusinessRecord(
        register=_require_text(cell["register"], "register"),
        register_id=_require_text(cell["register_id"], "register_id"),
        name=_require_text(cell["name"], "name"),
        country=country,
        founded=_date(cell["founded"]),
        employees_band=cell["employees_band"] or None,
        status=_require_text(cell["status"], "status"),
        source_url=_require_text(cell["source_url"], "source_url"),
        owner=cell["owner"] or None,
        ultimate_owner=cell["ultimate_owner"] or None,
        business_line=cell.get("business_line") or None,
        sites=cell.get("sites") or None,
    )


def _date(text: str) -> date | None:
    if not text:
        return None
    try:
        if _DATE.fullmatch(text):
            return date.fromisoformat(text)
    except ValueError:
        pass
    raise ValueError(f"founded must be a YYYY-MM-DD date or empty, got {text!r}")
