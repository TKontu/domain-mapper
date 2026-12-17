"""Accreditation register read from a local export file (SO-02); no network.

The file is UTF-8 CSV (RFC 4180, a byte order mark is accepted) whose header is exactly
:data:`COLUMNS`, the fields of :class:`~adapters.registers.AccreditationRecord` in order.
``country``, ``scope_text``, ``valid_from`` and ``valid_until`` may be empty; dates are
``YYYY-MM-DD``; ``status`` is ``active``, ``suspended`` or ``withdrawn``; ``register_id`` is unique
in the file. Anything else, a blank line included, raises
:class:`~adapters.registers.RegisterError` with the row number (the header is row 1): a skipped row
would later read as "not in the register". A file without entries is refused for the same reason.

Memory: the file is read and hashed line by line, its bytes are never held whole, but the index
keeps every record and its folded name, so memory grows with the number of entries. Searches scan
the index. The bound is the size of one register export; no row limit is enforced.

Production caller: ``landscape verify-claims`` (:func:`app.cli.run_verify_claims`).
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
    AccreditationRecord,
    AccreditationRegister,
    AccreditationStatus,
    RegisterError,
    _require_country,
    _require_limit,
    _require_status,
    _require_text,
)

COLUMNS: Final = (
    "register",
    "register_id",
    "organisation",
    "country",
    "status",
    "scope_text",
    "valid_from",
    "valid_until",
    "source_url",
)

_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_COUNTRY = re.compile(r"[A-Z]{2}")


class CsvAccreditationRegister(AccreditationRegister):
    """The entries of one export file, in file order.

    ``fold`` normalises names for searching; the caller passes the function it compares names
    with, so a name that is equal after folding is always among the substring matches.
    ``sha256`` is the hash of the bytes the index was built from.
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
        self._by_id: dict[str, AccreditationRecord] = {}
        self._folded: list[tuple[str, AccreditationRecord]] = []
        digest = hashlib.sha256()
        try:
            with path.open("rb") as file:
                self._read(_lines(file, digest.update, name=self.name, max_bytes=max_bytes))
        except OSError as exc:
            raise RegisterError(
                f"register {self.name}: file cannot be read ({type(exc).__name__})"
            ) from exc
        self.sha256 = digest.hexdigest()

    def _read(self, lines: Iterator[str]) -> None:
        reader = csv.reader(lines, strict=True)
        row = 1
        try:
            if tuple(next(reader, ())) != COLUMNS:
                raise ValueError(f"the header must be {','.join(COLUMNS)}")
            row = 2
            for cells in reader:
                record = _record(cells)
                if record.register_id in self._by_id:
                    raise ValueError(f"repeats register_id {record.register_id!r}")
                folded = _require_text(self._fold(record.organisation), "organisation")
                self._by_id[record.register_id] = record
                self._folded.append((folded, record))
                row += 1
        except UnicodeDecodeError as exc:
            raise RegisterError(f"register {self.name}: row {row}: not valid UTF-8") from exc
        except (ValueError, csv.Error) as exc:
            raise RegisterError(f"register {self.name}: row {row}: {exc}") from exc
        if not self._by_id:
            raise RegisterError(f"register {self.name}: the file has no entries")

    def lookup(self, register_id: str) -> AccreditationRecord | None:
        return self._by_id.get(_require_text(register_id, "register_id"))

    def entries_for(
        self,
        organisation: str,
        *,
        country: str | None = None,
        status: AccreditationStatus | None = None,
        limit: int = DEFAULT_LIMIT,
    ) -> list[AccreditationRecord]:
        query = _require_text(organisation, "organisation")
        needle = _require_text(self._fold(query), "organisation")
        country_code = _require_country(country, "country")
        wanted_status = None if status is None else _require_status(status)
        bound = _require_limit(limit)
        hits: list[AccreditationRecord] = []
        for folded, record in self._folded:
            if (
                needle in folded
                and (country_code is None or record.country == country_code)
                and (wanted_status is None or record.status == wanted_status)
            ):
                hits.append(record)
                if len(hits) == bound:
                    break
        return hits


def _lines(
    file: BinaryIO,
    update: Callable[[bytes], None],
    *,
    name: str = "",
    max_bytes: int | None = None,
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
            raise RegisterError(f"register {name}: file exceeds {max_bytes} bytes")
        if b"\x00" in line:
            raise ValueError("line contains NUL")
        update(line)
        yield line.decode(encoding)
        encoding = "utf-8"


def _record(cells: list[str]) -> AccreditationRecord:
    if len(cells) != len(COLUMNS):
        raise ValueError(f"has {len(cells)} cells, expected {len(COLUMNS)}")
    cell = dict(zip(COLUMNS, (c.strip() for c in cells), strict=True))
    country = cell["country"].upper() or None
    if country is not None and not _COUNTRY.fullmatch(country):
        raise ValueError(f"country must be a two-letter code or empty, got {cell['country']!r}")
    valid_from = _date(cell["valid_from"], "valid_from")
    valid_until = _date(cell["valid_until"], "valid_until")
    if valid_from is not None and valid_until is not None and valid_until < valid_from:
        raise ValueError("valid_until is before valid_from")
    return AccreditationRecord(
        register=_require_text(cell["register"], "register"),
        register_id=_require_text(cell["register_id"], "register_id"),
        organisation=_require_text(cell["organisation"], "organisation"),
        country=country,
        status=_require_status(cell["status"]),
        scope_text=cell["scope_text"],
        valid_from=valid_from,
        valid_until=valid_until,
        source_url=_require_text(cell["source_url"], "source_url"),
    )


def _date(text: str, column: str) -> date | None:
    if not text:
        return None
    try:
        if _DATE.fullmatch(text):
            return date.fromisoformat(text)
    except ValueError:
        pass
    raise ValueError(f"{column} must be a YYYY-MM-DD date or empty, got {text!r}")
