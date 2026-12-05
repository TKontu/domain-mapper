"""Unit tests for the same-host link extractor (CR-06); ``example.com``/``.invalid`` only (D-003)."""

from __future__ import annotations

from typing import Any

import pytest

from core.links import (
    MAX_ANCHOR_TEXT,
    MAX_HREFS_PER_PAGE,
    crawl_key,
    entity_crawl_key,
    extract_anchors,
    fold_link_term,
    is_deferred_link,
    is_homepage_version,
    matches_link_terms,
    names_deferred_subject,
    normalise_url,
    www_counterpart,
)

HOST = "alpha.example.com"
BASE = "https://alpha.example.com/dir/page"


def extract_links(html: str, **kwargs: Any) -> list[str]:
    """Distinct URLs of :func:`extract_anchors`, in document order."""
    return list(dict.fromkeys(url for url, _ in extract_anchors(html, **kwargs)))


def links(body: str, base: str = BASE) -> list[str]:
    return extract_links(f"<html><body>{body}</body></html>", base_url=base, host=HOST)


def test_relative_absolute_and_protocol_relative_hrefs() -> None:
    body = (
        '<a href="rel">r</a><a href="/abs">a</a>'
        '<a href="https://alpha.example.com/full">f</a><a href="//alpha.example.com/proto">p</a>'
        '<a href="http://alpha.example.com/plain">h</a>'
    )
    assert links(body) == [
        "https://alpha.example.com/dir/rel",
        "https://alpha.example.com/abs",
        "https://alpha.example.com/full",
        "https://alpha.example.com/proto",
        "http://alpha.example.com/plain",
    ]


def test_resolves_against_final_url_after_redirect() -> None:
    assert links('<a href="next">n</a>', base="https://alpha.example.com/moved/here") == [
        "https://alpha.example.com/moved/next"
    ]


def test_off_host_subdomain_and_non_http_dropped() -> None:
    body = (
        '<a href="https://other.invalid/x">o</a><a href="https://www.alpha.example.com/y">s</a>'
        '<a href="mailto:a@example.com">m</a><a href="javascript:void(0)">j</a>'
        '<a href="ftp://alpha.example.com/f">f</a><a href="tel:123">t</a>'
    )
    assert links(body) == []


def test_fragment_query_and_duplicates_collapse() -> None:
    body = '<a href="/x">1</a><a href="/x#y">2</a><a href="/x?q=1">3</a><a href="/z">4</a>'
    assert links(body) == ["https://alpha.example.com/x", "https://alpha.example.com/z"]


def test_non_html_extensions_skipped() -> None:
    body = "".join(f'<a href="/f{ext}">f</a>' for ext in (".pdf", ".JPG", ".png", ".zip"))
    assert links(body + '<a href="/page.html">p</a>') == ["https://alpha.example.com/page.html"]


def test_malformed_hrefs_ignored() -> None:
    body = (
        '<a href="http://[bad">b</a><a href="https://alpha.example.com:99999/p">p</a>'
        '<a>none</a><a href>empty</a><a href="/ok">ok</a><link href="/css-link">'
    )
    assert links(body) == ["https://alpha.example.com/ok"]


def test_href_cap() -> None:
    body = "".join(f'<a href="/p{i}">x</a>' for i in range(MAX_HREFS_PER_PAGE + 10))
    assert len(links(body)) == MAX_HREFS_PER_PAGE


def test_host_with_port_matches_by_host_and_port() -> None:
    body = (
        '<a href="/a">a</a><a href="http://127.0.0.1:8080/b">b</a>'
        '<a href="http://127.0.0.1:8081/c">c</a><a href="https://other.invalid/d">d</a>'
    )
    assert extract_links(
        f"<html><body>{body}</body></html>",
        base_url="http://127.0.0.1:8080/",
        host="127.0.0.1:8080",
    ) == ["http://127.0.0.1:8080/a", "http://127.0.0.1:8080/b"]


def test_normalise_url() -> None:
    assert normalise_url("HTTPS://Alpha.Example.com") == "https://alpha.example.com/"
    assert normalise_url("https://alpha.example.com/x?a#b") == "https://alpha.example.com/x"
    assert normalise_url("mailto:x@example.com") is None


def test_crawl_key_folds_scheme_and_one_trailing_slash() -> None:
    for url in ("http://example.com/a", "https://example.com/a/", "HTTPS://Example.com/a"):
        assert crawl_key(url) == "https://example.com/a"
    assert crawl_key("http://example.com") == "https://example.com/"
    assert crawl_key("https://example.com/") == "https://example.com/"
    assert crawl_key("ftp://example.com/a") is None
    assert crawl_key("not a url") is None


# --- CR-345: the bare and www names of an entity's primary domain are one host ---


def test_crawl_key_keeps_the_two_names_apart() -> None:
    assert crawl_key("https://www.example.com/a") == "https://www.example.com/a"
    assert crawl_key("https://example.com/a") == "https://example.com/a"


def test_www_counterpart_adds_or_removes_one_www_label() -> None:
    assert www_counterpart("Example.com") == "www.example.com"
    assert www_counterpart("WWW.example.com") == "example.com"
    assert www_counterpart("example.com:8080") == "www.example.com:8080"
    assert www_counterpart("www.example.com:8080") == "example.com:8080"
    assert www_counterpart("wwwexample.com") == "www.wwwexample.com"


@pytest.mark.parametrize("primary", ["example.com", "www.example.com", "Example.com"])
def test_entity_crawl_key_is_equal_for_both_names(primary: str) -> None:
    bare = entity_crawl_key("https://example.com/a", primary)
    assert bare is not None
    assert entity_crawl_key("http://WWW.example.com/a/", primary) == bare
    assert entity_crawl_key("https://www.example.com/b", primary) != bare


@pytest.mark.parametrize(
    "url",
    [
        "https://shop.example.com/a",
        "https://www.shop.example.com/a",
        "https://wwwexample.com/a",
        "https://www.example.com.invalid/a",
        "https://www.other.invalid/a",
    ],
)
def test_entity_crawl_key_of_another_host_is_its_crawl_key(url: str) -> None:
    assert entity_crawl_key(url, "example.com") == crawl_key(url)


def test_entity_crawl_key_respects_the_port() -> None:
    primary = "example.com:8080"
    assert entity_crawl_key("http://www.example.com:8080/a", primary) == entity_crawl_key(
        "http://example.com:8080/a", primary
    )
    for url in ("http://www.example.com:8081/a", "http://www.example.com/a"):
        assert entity_crawl_key(url, primary) == crawl_key(url)


@pytest.mark.parametrize("primary", ["192.0.2.1", "[2001:db8::1]", "[2001:db8::1]:80", "localhost"])
def test_hosts_without_a_real_counterpart_do_not_raise(primary: str) -> None:
    url = f"http://{primary}/a"
    assert entity_crawl_key(url, primary) == crawl_key(url)
    hosts = (primary, www_counterpart(primary))
    page = '<a href="https://other.invalid/x">x</a>'
    assert extract_links(page, base_url=url, host=hosts) == []


def test_entity_crawl_key_of_an_unusable_url_is_none() -> None:
    assert entity_crawl_key("ftp://example.com/a", "example.com") is None


# --- CR-344: links fetched last ---

DEFERRED = {
    "en": "cookies cookie-settings privacy privacy-policy privacypolicy.html data-protection "
    "login wp-login.php sign-in log_in my-account account forgot-password careers jobs/123 "
    "vacancies job-application open-application",
    "fi": "evasteet evasteasetukset ev%C3%A4steet tietosuoja tietosuojaseloste rekisteriseloste "
    "kirjaudu kirjautuminen oma-tili salasana avoimet-tyopaikat ty%C3%B6paikat avoin-hakemus",
    "sv": "kakor integritetspolicy dataskyddspolicy personuppgiftspolicy logga-in inloggning "
    "mitt-konto l%C3%B6senord lediga-jobb lediga-tjanster karri%C3%A4r spontanansokan",
    "no": "informasjonskapsler personvern personvernerkl%C3%A6ring logg-inn innlogging passord "
    "min-side ledige-stillinger karriere jobbs%C3%B8knad",
    "da": "cookiepolitik privatlivspolitik persondatapolitik databeskyttelse log-ind "
    "adgangskode min-konto ledige-stillinger jobopslag ans%C3%B8gning",
    "de": "cookie-richtlinie datenschutz Datenschutzerkl%C3%A4rung datenschutzerklaerung "
    "anmelden kundenkonto passwort karriere stellenangebote offene-stellen bewerbung",
    "fr": "politique-de-confidentialit%C3%A9 donnees-personnelles protection-des-donnees "
    "vie-privee connexion mon-compte mot-de-passe offres-d-emploi nous-rejoindre candidature",
    "es": "politica-de-privacidad proteccion-de-datos iniciar-sesion mi-cuenta "
    "contrase%C3%B1a empleo trabaja-con-nosotros vacantes",
    "it": "informativa-privacy protezione-dei-dati riservatezza accedi area-riservata "
    "lavora-con-noi posizioni-aperte candidature",
    "nl": "cookiebeleid privacyverklaring privacybeleid gegevensbescherming inloggen "
    "wachtwoord mijn-account vacatures werken-bij solliciteren",
}

NOT_DEFERRED = {
    "terms": "terms terms-and-conditions toimitusehdot allmanna-villkor agb cgv "
    "condiciones-generales condizioni-generali algemene-voorwaarden vilkar",
    "quality": "quality laatu kvalitet qualitat qualite calidad qualita kwaliteit integrity",
    "certification": "certification certificates sertifikaatit certifikat zertifikate",
    "about": "about about-us yritys om-oss om-os ueber-uns a-propos sobre-nosotros chi-siamo "
    "over-ons team",
    "contact": "contact contact-us yhteystiedot kontakt contacto contatti",
    "imprint": "imprint impressum mentions-legales aviso-legal colofon",
    "news": "news uutiset nyheter nyheder aktuelles actualites noticias notizie nieuws "
    "compte-rendu",
    "case": "case cases case-studies asiakastarinat",
    "reference": "references referenssit referenser referenzen",
    "service": "services palvelut tjanster tjenester ydelser leistungen servicios servizi diensten",
    "near miss": "accounting accountancy kontor kontorsmaterial kontakt jobbing cookiecutter "
    "cookware privacyfilm data-sheets fire-protection data/protection applications "
    "application-engineering tyopaikkaruokailu kirjanpito kirjasto tilitoimisto ura stellen "
    "stellwerk personal personnel private-label registration register integration "
    "mode-d-emploi control-de-acceso logistics blogin signing password123x open careersx",
}


def _cases(table: dict[str, str]) -> list[str]:
    return [path for paths in table.values() for path in paths.split()]


@pytest.mark.parametrize("path", _cases(DEFERRED))
def test_deferred_link(path: str) -> None:
    assert is_deferred_link(f"https://example.com/{path}")
    assert is_deferred_link(f"https://example.com/xx/{path.upper()}/")


@pytest.mark.parametrize("path", _cases(NOT_DEFERRED))
def test_not_deferred_link(path: str) -> None:
    assert not is_deferred_link(f"https://example.com/{path}")
    assert not is_deferred_link(f"https://example.com/xx/{path}/")


def test_deferred_link_reads_the_path_only() -> None:
    assert not is_deferred_link("https://login.example.com/")
    assert not is_deferred_link("https://careers.example.com/a?next=/login#privacy")
    assert not is_deferred_link("http://[bad/login")


def test_service_phrase_with_a_deferred_word_is_deferred_by_design() -> None:
    """Documented risk: such a page is fetched last, never dropped."""
    assert is_deferred_link("https://example.com/services/data-protection-consulting")
    assert is_deferred_link("https://example.com/cookie-manufacturing")


# CR-349: the same lists read in free text
@pytest.mark.parametrize(
    "text",
    [
        "Is a privacy policy published?",
        "GDPR",
        "cookies, consent",
        "Is there a data protection officer?",
        "Onko tietosuojaseloste julkaistu?",
        "Protection des donn\u00e9es",
        "offre d'emploi",
        "customer log-in",
    ],
)
def test_text_names_a_deferred_subject(text: str) -> None:
    assert names_deferred_subject(text)


@pytest.mark.parametrize(
    "text",
    ["", "?!", "Are general terms published?", "fire protection of data centres", "accounting"],
)
def test_text_names_no_deferred_subject(text: str) -> None:
    assert not names_deferred_subject(text)


# --- CR-348: other versions of the homepage ---

HOMEPAGE_VERSIONS = {
    "root": "/ //",
    "alias": "/index /home /default /homepage /home-page /index.html /INDEX.HTM /index.php "
    "/Default.aspx /home.asp /index.jsp /index.shtml",
    "alias words": "/etusivu /kotisivu /startsida /hem /hjem /startside /forside /startseite "
    "/accueil /inicio /portada /pagina-iniziale /startpagina /etusivu.html",
    "language": "/en /fi /sv /no /nb /da /de /fr /es /nl /EN /%65n",
    "country": "/se /dk /uk /us /gb /at /ch",
    "language and region": "/en-gb /fi_fi /en-US /pt-br /it-it /hr-hr /it-ch /en-it /id-id",
    "two locales": "/us/en /ch/de /en/gb /en-gb/en",
    "locale and alias": "/en/index.html /us/en/home /fi/etusivu /en-gb/default.aspx",
}

NOT_HOMEPAGE_VERSIONS = {
    "two letters, a service or department": "/ai /qa /hr /pr /it /el /id /my /ar-vr /bi /ml /pm "
    "/xx /it/index.html /en/it /en/hr /en/ai /fi/el /it/en /it-hr /hr-it /it-ai /ai-en",
    "further segment": "/en/services /en-gb/services /us/en/services /en/index.html/services "
    "/home/services /index.php/services /index.html/en /en/us/en /services/en /services/index.html",
    "longer word": "/english /home-care /homecare /home-automation /indexing /index-funds "
    "/default-settings /hemtjanst /en-services /services /about /contact /news",
    "not a page extension": "/index.services /home.care /en.services /.html",
}


@pytest.mark.parametrize("path", _cases(HOMEPAGE_VERSIONS))
def test_homepage_version(path: str) -> None:
    url = f"https://example.com{path}"
    assert is_homepage_version(url)
    assert is_homepage_version(f"{url}/")
    assert not is_deferred_link(url)  # CR-349: never ranked down as evidence


@pytest.mark.parametrize("path", _cases(NOT_HOMEPAGE_VERSIONS))
def test_not_homepage_version(path: str) -> None:
    assert not is_homepage_version(f"https://example.com{path}")
    assert not is_homepage_version(f"https://example.com{path}/")


def test_homepage_version_reads_the_path_only() -> None:
    assert is_homepage_version("https://example.com")
    assert is_homepage_version("https://example.com/en?next=/services#services")
    assert not is_homepage_version("https://en.example.com/services?lang=/en#/en")
    assert not is_homepage_version("http://[bad/en")


def test_pdf_links_are_a_separate_result_in_document_order() -> None:
    html = (
        '<a href="/b.pdf">b</a><a href="/page">p</a><a href="a.PDF#page=2">a</a>'
        '<a href="/b.pdf?v=2">b</a><a href="https://other.invalid/c.pdf">c</a><a href="/d.zip">d</a>'
    )
    assert extract_links(html, base_url=BASE, host=HOST) == ["https://alpha.example.com/page"]
    assert extract_links(html, base_url=BASE, host=HOST, pdf=True) == [
        "https://alpha.example.com/b.pdf",
        "https://alpha.example.com/dir/a.PDF",
    ]


# --- SO-05: anchor text and link terms ---


def anchors_of(body: str) -> list[tuple[str, str]]:
    return extract_anchors(f"<html><body>{body}</body></html>", base_url=BASE, host=HOST)


def test_anchor_text_includes_nested_elements_and_skips_code() -> None:
    body = (
        'before <a href="/a"> Our\n <span>price</span><b>list</b><style>.x{}</style>'
        "<script>var y</script> now</a> after"
        '<a href="/b"><img src="x.png"></a><a href="/c">wo<wbr>rd &amp; co'
        '<a name="n">named</a> tail <a href="/a">again</a>'
    )
    assert anchors_of(body) == [
        ("https://alpha.example.com/a", "Our price list now"),
        ("https://alpha.example.com/b", ""),
        ("https://alpha.example.com/c", "word & co"),
        ("https://alpha.example.com/a", "again"),
    ]


def test_anchor_text_is_bounded_per_link() -> None:
    ((_, text),) = anchors_of(f'<a href="/a">{"word " * 5000}<b>{"x" * 5000}</b></a>')
    assert len(text) <= MAX_ANCHOR_TEXT
    ((_, text),) = anchors_of(f'<a href="/a">{" " * 5000}<b>{" " * 5000}late</b></a>')
    assert text == "late"


def test_text_after_the_last_counted_anchor_is_not_added_to_it() -> None:
    html = '<a href="/a">one</a><a href="/b">two<a href="/c">three</a>'
    got = extract_anchors(html, base_url=BASE, host=HOST, cap=2)
    assert [text for _, text in got] == ["one", "two"]


def test_extract_links_is_the_distinct_urls_of_the_anchors() -> None:
    body = '<a href="/a">1</a><a href="/b">2</a><a href="/a#x">3</a><a href="/c.pdf">4</a>'
    assert links(body) == list(dict.fromkeys(url for url, _ in anchors_of(body)))


@pytest.mark.parametrize(
    ("term", "path", "text", "expected"),
    [
        ("price", "/price", "", True),
        ("price", "/our_price.html", "", True),
        ("price", "/prices", "", False),  # whole word
        ("price*", "/prices", "", True),  # word start
        ("price*", "/x", "reprice", False),
        ("price list", "/price-list", "", True),
        ("price-list", "/x", "The Price  List", True),
        ("price list", "/price/list", "", False),  # one path segment
        ("price list", "/price", "list", False),  # never across path and text
        ("price li*", "/x", "price lists", True),
        ("list", "/x", "price\u00adlist", False),  # a soft hyphen does not end a word
        ("pricelist", "/x", "price\u00adlist", True),
        ("Größe", "/groesse", "GROSSE", True),
        ("a.c", "/abc", "", False),  # literal, not a regular expression
        ("price", "/x?price=1", "", False),
    ],
)
def test_matches_link_terms(term: str, path: str, text: str, expected: bool) -> None:
    folded = fold_link_term(term)
    assert folded is not None
    assert matches_link_terms(f"https://alpha.example.com{path}", text, (folded,)) is expected


def test_no_terms_match_nothing_and_the_host_is_not_read() -> None:
    assert not matches_link_terms("https://alpha.example.com/price", "price", ())
    assert not matches_link_terms("https://alpha.example.com/x", "", (" alpha ",))


@pytest.mark.parametrize("term", ["", "  ", "*", "--", "a*b", "**"])
def test_unusable_link_terms(term: str) -> None:
    assert fold_link_term(term) is None
