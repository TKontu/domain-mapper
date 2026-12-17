"""Tests for core.screen_store (SC-02): screen result rows and bounded entity text."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session

from core.chunk_store import ChunkRow
from core.entity_store import STATUS_UNSCREENED, Entity
from core.runs import Run, create_all
from core.screen import ScreenResult
from core.screen_store import (
    DEFAULT_MAX_CHARS,
    STATUS_BORDERLINE,
    STATUS_IN_SCOPE,
    STATUS_INSUFFICIENT_TEXT,
    STATUS_OUT_OF_SCOPE,
    ScreenOverride,
    ScreenResultRow,
    ScreenReview,
    iter_screen_reviews,
    latest_screen_segments,
    latest_screen_segments_many,
    load_entity_text,
    record_screen_result,
    set_screen_status,
    status_for_result,
)
from core.snapshot_store import SnapshotRow


@pytest.fixture
def engine(tmp_path):
    engine = sa.create_engine(f"sqlite:///{tmp_path}/dm.sqlite")
    create_all(engine)
    try:
        yield engine
    finally:
        engine.dispose()


def add_entity(engine, name="Acme", *, status=STATUS_UNSCREENED) -> int:
    with Session(engine) as session, session.begin():
        entity = Entity(
            scope_id="example",
            name=name,
            primary_domain=f"{name.lower()}.example",
            status=status,
        )
        session.add(entity)
        session.flush()
        return entity.id


def add_run(engine) -> int:
    with Session(engine) as session, session.begin():
        run = Run(stage="screen", status="running", started_at=datetime.now(UTC))
        session.add(run)
        session.flush()
        return run.id


def add_chunks(
    engine,
    entity_id: int,
    chunks: list[list[tuple[int, str]]],
    paths: list[str] | None = None,
) -> list[int]:
    """Insert one snapshot per ``chunks`` group, in the given order; return snapshot ids.

    Each group is its own page unless ``paths`` names the pages.
    """
    snapshot_ids: list[int] = []
    with Session(engine) as session, session.begin():
        for index, group in enumerate(chunks):
            path = paths[index] if paths else f"page-{index}"
            snapshot = SnapshotRow(
                entity_id=entity_id,
                url=f"https://acme.example/{path}",
                final_url=f"https://acme.example/{path}",
                content_type="text/html",
                sha256="0" * 64,
                fetched_at=datetime.now(UTC),
                source_kind="web",
            )
            session.add(snapshot)
            session.flush()
            snapshot_ids.append(snapshot.id)
            for seq, text in group:
                session.add(
                    ChunkRow(
                        snapshot_id=snapshot.id,
                        seq=seq,
                        text=text,
                        lang=None,
                        page=None,
                        heading_path=[],
                        char_start=0,
                        char_end=len(text),
                    )
                )
    return snapshot_ids


def test_create_all_creates_screen_result_table(engine) -> None:
    assert "screen_result" in sa.inspect(engine).get_table_names()


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        (
            ScreenResult(
                in_scope=True,
                segments=("agency",),
                confidence=0.9,
                reason="fits",
                borderline=False,
            ),
            STATUS_IN_SCOPE,
        ),
        (
            ScreenResult(
                in_scope=False,
                segments=(),
                confidence=0.9,
                reason="does not fit",
                borderline=False,
            ),
            STATUS_OUT_OF_SCOPE,
        ),
        (
            ScreenResult(
                in_scope=True,
                segments=("agency",),
                confidence=0.5,
                reason="unknown",
                borderline=True,
            ),
            STATUS_BORDERLINE,
        ),
    ],
)
def test_status_for_result(result: ScreenResult, expected: str) -> None:
    assert status_for_result(result) == expected


def test_record_writes_one_row_and_updates_entity_status(engine) -> None:
    entity_id = add_entity(engine)
    run_id = add_run(engine)
    result = ScreenResult(
        in_scope=True,
        segments=("agency", "freelancer_network"),
        confidence=0.82,
        reason="sells translation",
        borderline=False,
    )

    status = record_screen_result(engine, entity_id=entity_id, run_id=run_id, result=result)

    assert status == STATUS_IN_SCOPE
    with Session(engine) as session:
        rows = list(session.scalars(sa.select(ScreenResultRow)))
        entity = session.get(Entity, entity_id)
    assert len(rows) == 1
    row = rows[0]
    assert row.entity_id == entity_id
    assert row.run_id == run_id
    assert row.in_scope is True
    assert row.segments == ["agency", "freelancer_network"]
    assert row.confidence == 0.82
    assert row.reason == "sells translation"
    assert row.borderline is False
    assert row.enough_text is True
    assert row.created_at.tzinfo is not None
    assert row.created_at.utcoffset() == timedelta(0)
    assert entity is not None and entity.status == STATUS_IN_SCOPE


@pytest.mark.parametrize("in_scope", [True, False])
@pytest.mark.parametrize("borderline", [True, False])
@pytest.mark.parametrize("confidence", [0.2, 0.95])
def test_too_little_text_row_and_entity_status_agree(
    engine, in_scope: bool, borderline: bool, confidence: float
) -> None:
    entity_id = add_entity(engine)
    result = ScreenResult(
        in_scope=in_scope,
        segments=(),
        confidence=confidence,
        reason="the pages say little",
        borderline=borderline,
        enough_text=False,
    )

    status = record_screen_result(
        engine, entity_id=entity_id, run_id=add_run(engine), result=result
    )

    assert status == STATUS_INSUFFICIENT_TEXT == "insufficient_text"
    with Session(engine) as session:
        row = session.scalars(sa.select(ScreenResultRow)).one()
        assert row.enough_text is False and row.segments == []
        assert session.get(Entity, entity_id).status == status


def test_out_of_scope_status(engine) -> None:
    entity_id = add_entity(engine)
    run_id = add_run(engine)
    result = ScreenResult(
        in_scope=False, segments=(), confidence=0.95, reason="off topic", borderline=False
    )
    assert (
        record_screen_result(engine, entity_id=entity_id, run_id=run_id, result=result)
        == STATUS_OUT_OF_SCOPE
    )
    with Session(engine) as session:
        assert session.get(Entity, entity_id).status == STATUS_OUT_OF_SCOPE


def test_missing_entity_rolls_back_the_result_row(engine) -> None:
    run_id = add_run(engine)
    result = ScreenResult(
        in_scope=True, segments=("agency",), confidence=0.9, reason="ok", borderline=False
    )
    with pytest.raises(ValueError, match="entity 999"):
        record_screen_result(engine, entity_id=999, run_id=run_id, result=result)
    with Session(engine) as session:
        assert session.scalar(sa.select(sa.func.count()).select_from(ScreenResultRow)) == 0


def test_load_entity_text_orders_snapshot_then_seq(engine) -> None:
    entity_id = add_entity(engine)
    add_chunks(
        engine,
        entity_id,
        [
            [(1, "two"), (0, "one")],  # written out of seq order on purpose
            [(0, "three")],
        ],
    )
    assert load_entity_text(engine, entity_id) == "one\n\ntwo\n\nthree"


def test_load_entity_text_caps_at_max_chars(engine) -> None:
    entity_id = add_entity(engine)
    add_chunks(engine, entity_id, [[(0, "x" * 50), (1, "MIDDLE"), (2, "y" * 50)]])
    text = load_entity_text(engine, entity_id, max_chars=60)
    assert len(text) == 60
    assert "MIDDLE" in text
    assert "y" * 50 not in text


# --- SC-03: a bounded sample over the current pages ------------------------------

BANNER = "We use cookies. Accept all. Reject all. Manage preferences."


def test_sample_takes_text_from_several_pages_within_the_bound(engine) -> None:
    entity_id = add_entity(engine)
    add_chunks(engine, entity_id, [[(0, letter * 20_000)] for letter in "abcd"])
    text = load_entity_text(engine, entity_id)
    assert len(text) == DEFAULT_MAX_CHARS
    excerpts = text.split("\n\n")
    assert [set(e) for e in excerpts] == [{"a"}, {"b"}, {"c"}, {"d"}]
    assert min(map(len, excerpts)) >= 1500


def test_sample_gives_the_room_short_pages_leave_to_long_ones(engine) -> None:
    entity_id = add_entity(engine)
    add_chunks(engine, entity_id, [[(0, "short")], [(0, "x" * 3000), (1, "y" * 20_000)]])
    text = load_entity_text(engine, entity_id)
    assert len(text) == DEFAULT_MAX_CHARS
    assert text.startswith("short\n\n" + "x" * 3000 + "\n\n" + "y" * 1000)


def test_sample_reads_past_one_batch_of_small_chunks(engine) -> None:
    entity_id = add_entity(engine)
    words = [f"w{i}" for i in range(50)]
    add_chunks(engine, entity_id, [list(enumerate(words))])
    assert load_entity_text(engine, entity_id) == "\n\n".join(words)


def test_superseded_snapshot_is_not_sampled(engine) -> None:
    entity_id = add_entity(engine)
    add_chunks(engine, entity_id, [[(0, "old")], [(0, "other")], [(0, "new")]], ["p", "q", "p"])
    assert load_entity_text(engine, entity_id) == "new\n\nother"


def test_refetching_the_same_text_in_another_order_keeps_the_sample(engine) -> None:
    entity_id = add_entity(engine)
    add_chunks(engine, entity_id, [[(0, "one")], [(0, "two")]], ["p", "q"])
    before = load_entity_text(engine, entity_id)
    add_chunks(engine, entity_id, [[(0, "two")], [(0, "one")]], ["q", "p"])
    assert load_entity_text(engine, entity_id) == before


def test_furniture_page_comes_last_and_only_in_room_left(engine) -> None:
    entity_id = add_entity(engine)
    add_chunks(
        engine,
        entity_id,
        [[(0, "FURNITURE")], [(0, "m" * 600)]],
        ["privacy-policy", "services"],
    )
    assert load_entity_text(engine, entity_id) == "m" * 600 + "\n\nFURNITURE"
    assert load_entity_text(engine, entity_id, max_chars=600) == "m" * 600


def test_boilerplate_paragraph_is_skipped(engine) -> None:
    entity_id = add_entity(engine)
    add_chunks(engine, entity_id, [[(0, f"before\n\n{BANNER}\n\nafter"), (1, BANNER), (2, "end")]])
    assert load_entity_text(engine, entity_id) == "before\n\nafter\n\nend"


def test_entity_with_only_boilerplate_still_gets_text(engine) -> None:
    entity_id = add_entity(engine)
    add_chunks(engine, entity_id, [[(0, BANNER)]])
    assert load_entity_text(engine, entity_id) == BANNER


SCRIPT_TEXT = "window.dataLayer=window.dataLayer||[];function gtag(){dataLayer.push(arguments);}"
STYLE_TEXT = ".hero{color:#fff;margin:0} .nav a{display:none;padding:2px}"
JSON_TEXT = '{"props":{"pageProps":{"id":1}},"page":"/","buildId":"abc"}'


@pytest.mark.parametrize("code", [SCRIPT_TEXT, STYLE_TEXT, JSON_TEXT])
def test_script_style_or_data_paragraph_is_skipped(engine, code: str) -> None:
    # SC-06: code text that reached the chunks must not take the room of the prose.
    entity_id = add_entity(engine)
    add_chunks(engine, entity_id, [[(0, f"{code}\n\nWe repair bicycles."), (1, code)]])
    assert load_entity_text(engine, entity_id) == "We repair bicycles."


def test_prose_with_a_few_symbols_is_kept(engine) -> None:
    prose = "Prices: a = 10 EUR; b = 12 EUR. See [our shop](https://acme.example/?a=1&b=2)."
    entity_id = add_entity(engine)
    add_chunks(engine, entity_id, [[(0, prose)]])
    assert load_entity_text(engine, entity_id) == prose


@pytest.mark.parametrize("max_chars", [1, 2, 3, 499, 500, 501, 502, 503, 1003, 8000])
def test_sample_never_exceeds_max_chars_and_is_repeatable(engine, max_chars: int) -> None:
    entity_id = add_entity(engine)
    add_chunks(
        engine,
        entity_id,
        [[(0, "a" * 700), (1, "b" * 10)], [(0, "c")], [(0, "d" * 2000)], [(0, "e" * 900)]],
        ["a", "b", "cookies", "d"],
    )
    text = load_entity_text(engine, entity_id, max_chars=max_chars)
    assert 0 < len(text) <= max_chars
    assert load_entity_text(engine, entity_id, max_chars=max_chars) == text


# --- SCREEN-713: notices in any language and repeated text take no room -----------

NOTICE_EN = (
    "We use cookies to personalise content and ads, to provide social media features and to "
    "measure our traffic. We also share information about your use of our site with our social "
    "media and advertising partners."
)
NOTICE_FI = (
    "Käytämme evästeitä sisällön ja mainosten räätälöimiseen, sosiaalisen median ominaisuuksien "
    "tukemiseen ja kävijämäärämme mittaamiseen. Lisäksi jaamme kumppaneillemme tietoja siitä, "
    "miten käytät sivustoamme."
)
NOTICE_SV = (
    "Vi använder cookies för att förbättra din upplevelse, anpassa annonser och mäta vår trafik. "
    "Genom att klicka på Acceptera alla samtycker du till att vi delar information med partners."
)
NOTICE_DE = (
    "Wir verwenden Cookies, um Inhalte und Anzeigen zu personalisieren und die Zugriffe auf "
    "unsere Website zu messen. Ihre Einwilligung können Sie in den Einstellungen widerrufen."
)
CATEGORY_EN = (
    "These cookies let the site offer more functions. They may be set by us or by third party "
    "providers. If you do not allow them, personalised parts may not work."
)
CATEGORY_FI = (
    "Nämä evästeet ovat tarpeellisia sivuston toiminnan kannalta. Voit estää ne selaimesi "
    "asetuksista, mutta osa sivuston osista ei sen jälkeen välttämättä toimi."
)
PLACEHOLDER = "[Cross-domain consent[#CONSENT_DOMAINS_COUNT#]](#)"
LISTING_EN = "- Necessary 40\n" + "\n".join(
    f"  - id_{i}Pending\n  - Maximum Storage Duration: {i} daysType: HTTP Cookie" for i in range(60)
)
LISTING_FI = "- Välttämätön 40\n" + "\n".join(
    f"  - id_{i}Odottaa\n  - Säilytyksen enimmäiskesto: {i} päivääTyyppi: HTTP-eväste"
    for i in range(60)
)


@pytest.mark.parametrize(
    "notice",
    [
        NOTICE_EN,
        NOTICE_FI,
        NOTICE_SV,
        NOTICE_DE,
        CATEGORY_EN,
        CATEGORY_FI,
        PLACEHOLDER,
        LISTING_EN,
        LISTING_FI,
    ],
)
def test_site_notice_is_skipped_in_several_languages(engine, notice: str) -> None:
    entity_id = add_entity(engine)
    add_chunks(engine, entity_id, [[(0, f"{notice}\n\nWe repair bicycles.")]])
    assert load_entity_text(engine, entity_id) == "We repair bicycles."


def test_page_that_opens_with_a_long_notice_shows_its_own_text(engine) -> None:
    # The notice is cut over more chunks than one batch, as a long cookie list is when stored.
    entity_id = add_entity(engine)
    pages = []
    for page in range(8):
        listing = [(i, LISTING_EN.replace("id_", f"p{page}c{i}_")) for i in range(12)]
        pages.append([(99, f"Service {page}: we repair bicycles."), *listing])
    add_chunks(engine, entity_id, pages)
    assert load_entity_text(engine, entity_id) == "\n\n".join(
        f"Service {page}: we repair bicycles." for page in range(8)
    )


def test_paragraph_repeated_on_many_pages_is_sampled_once(engine) -> None:
    entity_id = add_entity(engine)
    menu = "Our workshop is open every weekday. " * 20
    add_chunks(engine, entity_id, [[(0, f"{menu}\n\nPage {n}.")] for n in range(6)])
    text = load_entity_text(engine, entity_id)
    assert text.count(menu.strip()) == 1
    assert all(f"Page {n}." in text for n in range(6))


def test_repeat_is_found_across_case_and_spacing(engine) -> None:
    entity_id = add_entity(engine)
    add_chunks(engine, entity_id, [[(0, "Spare  parts")], [(0, "SPARE parts\n\nWheels")]])
    assert load_entity_text(engine, entity_id) == "Spare  parts\n\nWheels"


def test_repeat_is_dropped_only_when_the_first_copy_is_in_the_sample(engine) -> None:
    # Page one holds the paragraph far down, beyond its share; page two opens with it.
    entity_id = add_entity(engine)
    shared = "We repair bicycles in two towns."
    add_chunks(
        engine,
        entity_id,
        [[(0, "a" * 5000 + f"\n\n{shared}")], [(0, f"{shared}\n\n" + "b" * 5000)]],
    )
    assert shared in load_entity_text(engine, entity_id, max_chars=2000)


def test_every_page_still_gets_its_turn_after_notices_and_repeats(engine) -> None:
    entity_id = add_entity(engine)
    pages = [
        [(0, f"{NOTICE_FI}\n\nSame footer."), (1, LISTING_FI), (2, f"{letter} " * 10_000)]
        for letter in "abcdefgh"
    ]
    add_chunks(engine, entity_id, pages)
    text = load_entity_text(engine, entity_id)
    assert len(text) <= DEFAULT_MAX_CHARS
    assert all(text.count(letter + " ") > 300 for letter in "abcdefgh")


@pytest.mark.parametrize("notice", [NOTICE_EN, NOTICE_FI, LISTING_EN])
def test_nothing_but_notices_still_yields_text(engine, notice: str) -> None:
    entity_id = add_entity(engine)
    add_chunks(engine, entity_id, [[(0, notice)], [(0, notice)]])
    assert load_entity_text(engine, entity_id) == notice[:DEFAULT_MAX_CHARS]


@pytest.mark.parametrize(
    "prose",
    [
        "We advise web shops on cookie consent, analytics and privacy policies.",
        "We test cookie banners, cookie consent and privacy settings for web shops.",
        "Our bakery sells oat cookies, chocolate cookies and gift cookies in every size.",
        "Autamme yrityksiä evästeiden ja tietosuojan kanssa sekä suunnittelemme verkkokauppoja.",
        "Vi hjälper företag med cookies, samtycke och integritetspolicy.",
        "Our crawler test lab checks that a site works when the browser blocks cookies. "
        + "The team measures load time, repairs broken forms and trains the staff. " * 12,
    ],
)
def test_prose_that_mentions_cookies_is_kept(engine, prose: str) -> None:
    entity_id = add_entity(engine)
    add_chunks(engine, entity_id, [[(0, prose.strip())]])
    add_chunks(engine, entity_id, [[(0, "Other page.")]], ["other"])
    assert prose.strip() in load_entity_text(engine, entity_id)


@pytest.mark.parametrize("max_chars", [1, 2, 3, 40, 499, 500, 501, 502, 503, 1003, 8000])
def test_bound_and_repeatability_hold_with_notices_and_repeats(engine, max_chars: int) -> None:
    entity_id = add_entity(engine)
    page = f"{NOTICE_SV}\n\nSame header.\n\n"
    add_chunks(
        engine,
        entity_id,
        [
            [(0, page + letter * size), (1, LISTING_FI)]
            for letter, size in zip("abcd", (7, 900, 3, 9000), strict=True)
        ],
    )
    text = load_entity_text(engine, entity_id, max_chars=max_chars)
    assert 0 < len(text) <= max_chars
    assert load_entity_text(engine, entity_id, max_chars=max_chars) == text


def test_load_entity_text_empty_without_chunks(engine) -> None:
    entity_id = add_entity(engine)
    assert load_entity_text(engine, entity_id) == ""


def test_load_entity_text_ignores_other_entities(engine) -> None:
    other = add_entity(engine, "Other")
    entity_id = add_entity(engine)
    add_chunks(engine, other, [[(0, "other text")]])
    add_chunks(engine, entity_id, [[(0, "mine")]])
    assert load_entity_text(engine, entity_id) == "mine"


def test_default_max_chars_matches_screen_default() -> None:
    assert DEFAULT_MAX_CHARS == 8000


@pytest.mark.parametrize("bad", [0, -1])
def test_load_entity_text_rejects_non_positive_max_chars(engine, bad: int) -> None:
    entity_id = add_entity(engine)
    with pytest.raises(ValueError):
        load_entity_text(engine, entity_id, max_chars=bad)


def add_screen_row(engine, entity_id: int, run_id: int, segments: list[str], created_at) -> int:
    with Session(engine) as session, session.begin():
        row = ScreenResultRow(
            entity_id=entity_id,
            run_id=run_id,
            in_scope=True,
            segments=segments,
            confidence=0.9,
            reason="r",
            borderline=False,
            created_at=created_at,
        )
        session.add(row)
        session.flush()
        return row.id


def test_latest_screen_segments_returns_latest_row(engine) -> None:
    run_id = add_run(engine)
    t0 = datetime(2026, 1, 1, tzinfo=UTC)
    add_screen_row(engine, 1, run_id, ["new"], t0 + timedelta(days=1))
    add_screen_row(engine, 1, run_id, ["old"], t0)
    add_screen_row(engine, 2, run_id, ["other"], t0 + timedelta(days=5))
    assert latest_screen_segments(engine, 1) == ("new",)


def test_latest_screen_segments_ties_by_highest_id(engine) -> None:
    run_id = add_run(engine)
    t0 = datetime(2026, 1, 1, tzinfo=UTC)
    add_screen_row(engine, 1, run_id, ["first"], t0)
    add_screen_row(engine, 1, run_id, ["a", "b"], t0)
    assert latest_screen_segments(engine, 1) == ("a", "b")


def test_latest_screen_segments_none_without_row(engine) -> None:
    assert latest_screen_segments(engine, 1) is None


def test_latest_screen_segments_many_latest_per_entity_and_omits_unscreened(engine) -> None:
    run_id = add_run(engine)
    t0 = datetime(2026, 1, 1, tzinfo=UTC)
    add_screen_row(engine, 1, run_id, ["old"], t0)
    add_screen_row(engine, 1, run_id, ["a", "b"], t0 + timedelta(days=1))
    add_screen_row(engine, 2, run_id, ["other"], t0 + timedelta(days=5))
    many = latest_screen_segments_many(engine, [1, 2, 3])
    assert many == {1: ("a", "b"), 2: ("other",)}
    for entity_id in (1, 2):
        assert many[entity_id] == latest_screen_segments(engine, entity_id)
    assert 3 not in many


def test_latest_screen_segments_many_empty_input_does_not_query(engine) -> None:
    statements: list[str] = []
    sa.event.listen(engine, "before_cursor_execute", lambda *a: statements.append(a[2]))
    assert latest_screen_segments_many(engine, []) == {}
    assert statements == []


def add_entity_full(
    engine,
    name: str,
    *,
    scope_id: str = "example",
    domain: str | None = None,
    status: str = STATUS_UNSCREENED,
    merged_into: int | None = None,
) -> int:
    with Session(engine) as session, session.begin():
        entity = Entity(
            scope_id=scope_id,
            name=name,
            primary_domain=domain or f"{name.lower().replace(' ', '-')}.example",
            status=status,
            merged_into=merged_into,
        )
        session.add(entity)
        session.flush()
        return entity.id


def add_full_screen_row(
    engine,
    entity_id: int,
    run_id: int,
    *,
    in_scope: bool = True,
    segments: list[str] | None = None,
    confidence: float = 0.5,
    reason: str = "unclear",
    borderline: bool = True,
    enough_text: bool | None = True,
    created_at: datetime,
) -> int:
    with Session(engine) as session, session.begin():
        row = ScreenResultRow(
            entity_id=entity_id,
            run_id=run_id,
            in_scope=in_scope,
            segments=[] if segments is None else segments,
            confidence=confidence,
            reason=reason,
            borderline=borderline,
            enough_text=enough_text,
            created_at=created_at,
        )
        session.add(row)
        session.flush()
        return row.id


def test_iter_screen_reviews_pages_across_batches_and_honors_limit(engine) -> None:
    run_id = add_run(engine)
    t0 = datetime(2026, 2, 1, 12, 0, tzinfo=UTC)
    ids = [add_entity_full(engine, f"Org{i}", status=STATUS_BORDERLINE) for i in range(5)]
    for idx, entity_id in enumerate(ids):
        add_full_screen_row(
            engine,
            entity_id,
            run_id,
            in_scope=True,
            segments=["agency"],
            confidence=0.4 + idx * 0.05,
            reason=f"reason-{idx}",
            borderline=True,
            enough_text=True,
            created_at=t0 + timedelta(minutes=idx),
        )

    reviews = list(iter_screen_reviews(engine, "example", batch=2))
    assert [r.entity_id for r in reviews] == ids
    assert all(isinstance(r, ScreenReview) for r in reviews)
    assert reviews[0] == ScreenReview(
        entity_id=ids[0],
        primary_domain="org0.example",
        name="Org0",
        status=STATUS_BORDERLINE,
        in_scope=True,
        segments=("agency",),
        confidence=0.4,
        reason="reason-0",
        borderline=True,
        enough_text=True,
        screened_at=t0,
    )

    limited = list(iter_screen_reviews(engine, "example", limit=3, batch=2))
    assert [r.entity_id for r in limited] == ids[:3]


def test_iter_screen_reviews_filters_status_scope_and_merged(engine) -> None:
    run_id = add_run(engine)
    t0 = datetime(2026, 2, 1, 12, 0, tzinfo=UTC)
    e_border = add_entity_full(engine, "Border", status=STATUS_BORDERLINE)
    e_in = add_entity_full(engine, "InScope", status=STATUS_IN_SCOPE)
    e_unscreened = add_entity_full(engine, "Unscreened", status=STATUS_UNSCREENED)
    e_merged = add_entity_full(engine, "Merged", status=STATUS_BORDERLINE, merged_into=e_in)
    e_other_scope = add_entity_full(
        engine, "OtherScope", scope_id="other", status=STATUS_BORDERLINE
    )

    add_full_screen_row(engine, e_border, run_id, reason="b", borderline=True, created_at=t0)
    add_full_screen_row(engine, e_in, run_id, reason="in", borderline=False, created_at=t0)
    add_full_screen_row(engine, e_merged, run_id, reason="m", borderline=True, created_at=t0)
    add_full_screen_row(engine, e_other_scope, run_id, reason="o", borderline=True, created_at=t0)

    assert [r.entity_id for r in iter_screen_reviews(engine, "example")] == [e_border]
    assert [
        r.entity_id for r in iter_screen_reviews(engine, "example", status=STATUS_IN_SCOPE)
    ] == [e_in]
    unscreened_reviews = list(iter_screen_reviews(engine, "example", status=STATUS_UNSCREENED))
    assert unscreened_reviews == [
        ScreenReview(
            entity_id=e_unscreened,
            primary_domain="unscreened.example",
            name="Unscreened",
            status=STATUS_UNSCREENED,
            in_scope=None,
            segments=(),
            confidence=None,
            reason=None,
            borderline=None,
            enough_text=None,
            screened_at=None,
        )
    ]
    assert [r.entity_id for r in iter_screen_reviews(engine, "example", status=None)] == [
        e_border,
        e_in,
        e_unscreened,
    ]


def test_iter_screen_reviews_picks_latest_by_created_at_then_id(engine) -> None:
    run_id = add_run(engine)
    t0 = datetime(2026, 2, 1, 12, 0, tzinfo=UTC)
    t1 = t0 + timedelta(hours=1)
    entity_id = add_entity_full(engine, "TieOrg", status=STATUS_BORDERLINE)

    add_full_screen_row(
        engine, entity_id, run_id, segments=["old"], confidence=0.2, reason="old", created_at=t0
    )
    add_full_screen_row(
        engine,
        entity_id,
        run_id,
        segments=["tie-first"],
        confidence=0.4,
        reason="tie-first",
        created_at=t1,
    )
    add_full_screen_row(
        engine,
        entity_id,
        run_id,
        segments=["tie-second", "extra"],
        confidence=0.6,
        reason="tie-second",
        enough_text=None,
        created_at=t1,
    )

    reviews = list(iter_screen_reviews(engine, "example"))
    assert len(reviews) == 1
    assert reviews[0].segments == ("tie-second", "extra")
    assert reviews[0].confidence == 0.6
    assert reviews[0].reason == "tie-second"
    assert reviews[0].enough_text is None
    assert reviews[0].screened_at == t1


@pytest.mark.parametrize(
    ("scope_id", "kwargs"),
    [
        ("", {}),
        ("   ", {}),
        ("example", {"batch": 0}),
        ("example", {"batch": -5}),
        ("example", {"batch": True}),
        ("example", {"batch": False}),
        ("example", {"limit": 0}),
        ("example", {"limit": -1}),
        ("example", {"limit": True}),
        ("example", {"limit": False}),
        ("example", {"status": ""}),
        ("example", {"status": "   "}),
        ("example", {"status": "unknown_status"}),
        ("example", {"status": "all"}),
    ],
)
def test_iter_screen_reviews_rejects_invalid_args_before_opening_db(
    engine, scope_id: str, kwargs: dict[str, object]
) -> None:
    statements: list[str] = []
    sa.event.listen(engine, "before_cursor_execute", lambda *a: statements.append(a[2]))
    with pytest.raises(ValueError):
        iter_screen_reviews(engine, scope_id, **kwargs)  # type: ignore[arg-type]
    assert statements == []


def test_set_screen_status_overrides_borderline_and_preserves_segments(engine) -> None:
    run_id = add_run(engine)
    t0 = datetime(2026, 2, 1, 12, 0, tzinfo=UTC)
    t1 = t0 + timedelta(hours=1)
    entity_id = add_entity_full(engine, "BorderOrg", status=STATUS_BORDERLINE)
    add_full_screen_row(
        engine,
        entity_id,
        run_id,
        segments=["old_seg"],
        confidence=0.4,
        reason="initial",
        borderline=True,
        created_at=t0,
    )
    add_full_screen_row(
        engine,
        entity_id,
        run_id,
        segments=["agency", "freelancer_network"],
        confidence=0.55,
        reason="still unsure",
        borderline=True,
        created_at=t1,
    )

    override = set_screen_status(
        engine,
        scope_id="example",
        entity_id=entity_id,
        status=STATUS_IN_SCOPE,
        reason="  confirmed on homepage  ",
    )

    assert isinstance(override, ScreenOverride)
    assert override.entity_id == entity_id
    assert override.primary_domain == "borderorg.example"
    assert override.name == "BorderOrg"
    assert override.previous_status == STATUS_BORDERLINE
    assert override.status == STATUS_IN_SCOPE
    assert override.segments == ("agency", "freelancer_network")
    assert override.reason == "confirmed on homepage"

    with Session(engine) as session:
        entity = session.get(Entity, entity_id)
        assert entity is not None
        assert entity.status == STATUS_IN_SCOPE
        run = session.get(Run, override.run_id)
        assert run is not None
        assert run.stage == "screen_set"
        assert run.status == "finished"
        assert run.finished_at == run.started_at
        row = session.get(ScreenResultRow, override.screen_result_id)
        assert row is not None
        assert row.entity_id == entity_id
        assert row.run_id == override.run_id
        assert row.in_scope is True
        assert row.segments == ["agency", "freelancer_network"]
        assert row.confidence == 1.0
        assert row.reason == "confirmed on homepage"
        assert row.borderline is False
        assert row.enough_text is True

    assert list(iter_screen_reviews(engine, "example", status=STATUS_BORDERLINE)) == []
    in_scope = list(iter_screen_reviews(engine, "example", status=STATUS_IN_SCOPE))
    assert len(in_scope) == 1
    assert in_scope[0].entity_id == entity_id
    assert in_scope[0].segments == ("agency", "freelancer_network")
    assert in_scope[0].confidence == 1.0
    assert in_scope[0].reason == "confirmed on homepage"


def test_set_screen_status_flags_and_explicit_segments(engine) -> None:
    entity_id = add_entity_full(engine, "FreshOrg", status=STATUS_UNSCREENED)

    # No prior screen_result and segments=None -> empty segments tuple
    ov1 = set_screen_status(
        engine,
        scope_id="example",
        entity_id=entity_id,
        status=STATUS_OUT_OF_SCOPE,
        reason="unrelated business",
    )
    assert ov1.previous_status == STATUS_UNSCREENED
    assert ov1.segments == ()
    with Session(engine) as session:
        row1 = session.get(ScreenResultRow, ov1.screen_result_id)
        assert row1 is not None
        assert row1.in_scope is False
        assert row1.borderline is False
        assert row1.enough_text is True

    # Explicit segments stripped and deduplicated preserving order
    ov2 = set_screen_status(
        engine,
        scope_id="example",
        entity_id=entity_id,
        status=STATUS_BORDERLINE,
        reason="needs second look",
        segments=[" freelancer_network ", "agency", "freelancer_network"],
    )
    assert ov2.previous_status == STATUS_OUT_OF_SCOPE
    assert ov2.segments == ("freelancer_network", "agency")
    with Session(engine) as session:
        row2 = session.get(ScreenResultRow, ov2.screen_result_id)
        assert row2 is not None
        assert row2.in_scope is False
        assert row2.borderline is True
        assert row2.enough_text is True
        assert row2.segments == ["freelancer_network", "agency"]

    # Explicit empty segments clears previous segments, and insufficient_text sets enough_text=False
    ov3 = set_screen_status(
        engine,
        scope_id="example",
        entity_id=entity_id,
        status=STATUS_INSUFFICIENT_TEXT,
        reason="parked domain",
        segments=[],
    )
    assert ov3.previous_status == STATUS_BORDERLINE
    assert ov3.segments == ()
    with Session(engine) as session:
        row3 = session.get(ScreenResultRow, ov3.screen_result_id)
        assert row3 is not None
        assert row3.in_scope is False
        assert row3.borderline is False
        assert row3.enough_text is False
        assert row3.segments == []


def test_set_screen_status_rejects_missing_wrong_scope_and_merged_without_writing(engine) -> None:
    target_id = add_entity_full(engine, "Target", status=STATUS_IN_SCOPE)
    merged_id = add_entity_full(engine, "Merged", status=STATUS_BORDERLINE, merged_into=target_id)
    other_scope_id = add_entity_full(engine, "Other", scope_id="other", status=STATUS_BORDERLINE)

    with pytest.raises(ValueError, match="not found"):
        set_screen_status(
            engine,
            scope_id="example",
            entity_id=999999,
            status=STATUS_IN_SCOPE,
            reason="missing",
        )
    with pytest.raises(ValueError, match="scope"):
        set_screen_status(
            engine,
            scope_id="example",
            entity_id=other_scope_id,
            status=STATUS_IN_SCOPE,
            reason="wrong scope",
        )
    with pytest.raises(ValueError, match="merged"):
        set_screen_status(
            engine,
            scope_id="example",
            entity_id=merged_id,
            status=STATUS_IN_SCOPE,
            reason="merged entity",
        )

    with Session(engine) as session:
        assert session.scalar(sa.select(sa.func.count()).select_from(Run)) == 0
        assert session.scalar(sa.select(sa.func.count()).select_from(ScreenResultRow)) == 0
        other = session.get(Entity, other_scope_id)
        merged = session.get(Entity, merged_id)
        assert other is not None and other.status == STATUS_BORDERLINE
        assert merged is not None and merged.status == STATUS_BORDERLINE


@pytest.mark.parametrize(
    "kwargs",
    [
        {"scope_id": "", "entity_id": 1, "status": STATUS_IN_SCOPE, "reason": "ok"},
        {"scope_id": "   ", "entity_id": 1, "status": STATUS_IN_SCOPE, "reason": "ok"},
        {"scope_id": "a\nb", "entity_id": 1, "status": STATUS_IN_SCOPE, "reason": "ok"},
        {"scope_id": "a\rb", "entity_id": 1, "status": STATUS_IN_SCOPE, "reason": "ok"},
        {"scope_id": 123, "entity_id": 1, "status": STATUS_IN_SCOPE, "reason": "ok"},
        {"scope_id": "example", "entity_id": 0, "status": STATUS_IN_SCOPE, "reason": "ok"},
        {"scope_id": "example", "entity_id": -3, "status": STATUS_IN_SCOPE, "reason": "ok"},
        {"scope_id": "example", "entity_id": True, "status": STATUS_IN_SCOPE, "reason": "ok"},
        {"scope_id": "example", "entity_id": False, "status": STATUS_IN_SCOPE, "reason": "ok"},
        {"scope_id": "example", "entity_id": "1", "status": STATUS_IN_SCOPE, "reason": "ok"},
        {"scope_id": "example", "entity_id": 1, "status": "", "reason": "ok"},
        {"scope_id": "example", "entity_id": 1, "status": STATUS_UNSCREENED, "reason": "ok"},
        {"scope_id": "example", "entity_id": 1, "status": "bogus", "reason": "ok"},
        {"scope_id": "example", "entity_id": 1, "status": STATUS_IN_SCOPE, "reason": ""},
        {"scope_id": "example", "entity_id": 1, "status": STATUS_IN_SCOPE, "reason": "   "},
        {"scope_id": "example", "entity_id": 1, "status": STATUS_IN_SCOPE, "reason": "a\nb"},
        {"scope_id": "example", "entity_id": 1, "status": STATUS_IN_SCOPE, "reason": "a\rb"},
        {"scope_id": "example", "entity_id": 1, "status": STATUS_IN_SCOPE, "reason": None},
        {
            "scope_id": "example",
            "entity_id": 1,
            "status": STATUS_IN_SCOPE,
            "reason": "ok",
            "segments": "agency",
        },
        {
            "scope_id": "example",
            "entity_id": 1,
            "status": STATUS_IN_SCOPE,
            "reason": "ok",
            "segments": b"agency",
        },
        {
            "scope_id": "example",
            "entity_id": 1,
            "status": STATUS_IN_SCOPE,
            "reason": "ok",
            "segments": bytearray(b"agency"),
        },
        {
            "scope_id": "example",
            "entity_id": 1,
            "status": STATUS_IN_SCOPE,
            "reason": "ok",
            "segments": 123,
        },
        {
            "scope_id": "example",
            "entity_id": 1,
            "status": STATUS_IN_SCOPE,
            "reason": "ok",
            "segments": [""],
        },
        {
            "scope_id": "example",
            "entity_id": 1,
            "status": STATUS_IN_SCOPE,
            "reason": "ok",
            "segments": ["   "],
        },
        {
            "scope_id": "example",
            "entity_id": 1,
            "status": STATUS_IN_SCOPE,
            "reason": "ok",
            "segments": ["seg\n1"],
        },
        {
            "scope_id": "example",
            "entity_id": 1,
            "status": STATUS_IN_SCOPE,
            "reason": "ok",
            "segments": ["seg\r1"],
        },
        {
            "scope_id": "example",
            "entity_id": 1,
            "status": STATUS_IN_SCOPE,
            "reason": "ok",
            "segments": [123],
        },
    ],
)
def test_set_screen_status_validates_inputs_before_opening_db(
    engine, kwargs: dict[str, object]
) -> None:
    statements: list[str] = []
    sa.event.listen(engine, "before_cursor_execute", lambda *a: statements.append(a[2]))
    with pytest.raises(ValueError):
        set_screen_status(engine, **kwargs)  # type: ignore[arg-type]
    assert statements == []
