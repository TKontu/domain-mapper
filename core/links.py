"""Same-host link extraction from fetched HTML (CR-06); stdlib ``html.parser`` only.

Only ``<a href>`` is read. Each href is resolved against the page's final URL; only ``http``/
``https`` links on exactly ``host`` are kept (a ``host:port`` host matches by host and port), with
fragment and query dropped, obvious non-HTML extensions skipped and duplicates removed in document
order. At most :data:`MAX_HREFS_PER_PAGE` hrefs are examined per page. With ``pdf`` the result is
the ``.pdf`` links instead, under the same rules (SO-01).

:func:`is_deferred_link` (CR-344) names the links an entity crawl fetches last, and the pages whose
chunks evidence retrieval ranks last unless :func:`names_deferred_subject` (CR-349) holds.
:func:`is_homepage_version` (CR-348) names the links an entity crawl fetches just before those; it
plays no part in retrieval.
:func:`www_counterpart` and :func:`entity_crawl_key` (CR-345) let an entity crawl treat the bare and
``www.`` names of its primary domain as one host.
:func:`extract_anchors`, :func:`fold_link_term` and :func:`matches_link_terms` (SO-05) let an entity
crawl prefer links whose path or anchor text holds a term the scope pack declares.
"""

from __future__ import annotations

import re
import unicodedata
from html.parser import HTMLParser
from urllib.parse import unquote, urljoin, urlsplit, urlunsplit

MAX_HREFS_PER_PAGE = 500
MAX_ANCHOR_TEXT = 200  # characters kept of one link's text (SO-05)
_SKIP_EXTENSIONS = frozenset(
    {
        ".pdf", ".jpg", ".jpeg", ".png", ".gif", ".svg", ".webp", ".ico", ".zip", ".gz",
        ".tar", ".rar", ".7z", ".mp3", ".mp4", ".avi", ".mov", ".doc", ".docx", ".xls",
        ".xlsx", ".ppt", ".pptx", ".css", ".js", ".xml", ".json", ".csv", ".exe", ".dmg",
    }
)  # fmt: skip

# CR-344: site-furniture pages in en, fi, sv, no, da, de, fr, es, it and nl. All entries are in
# the folded form of ``_fold`` (no accents, ``o`` for o-slash, ``ae`` for the ae ligature).
# Deliberately absent because they also name services or criteria pages: contract conditions,
# integrity, register, recruitment, "application(s)" alone, "access" words, fi "ura" and
# fr "compte"/"emploi".
_DEFERRED_WORDS = frozenset(
    (
        # consent and privacy
        "cookie cookies consent privacy gdpr rgpd dsgvo kakor samtycke samtykke suostumus "
        "integritet informasjonskapsler einwilligung confidentialite consentement privacidad "
        "consentimiento riservatezza gegevensbescherming persoonsgegevens "
        # login, account and password
        "login logon logout signin account myaccount password lostpassword "
        "kirjaudu kirjautuminen sisaankirjautuminen salasana kayttajatili "
        "inloggning innlogging konto losenord passord minside adgangskode kodeord "
        "anmelden anmeldung einloggen kundenkonto benutzerkonto passwort kennwort "
        "connexion contrasena accedi inloggen aanmelden wachtwoord "
        # careers, jobs, vacancies and job applications
        "career careers job jobs vacancy vacancies "
        "tyopaikat tyopaikkailmoitukset tyohakemus toihin rekry "
        "jobb jobba karriar spontanansokan jobbansokan platsannonser "
        "karriere stillinger jobbsoknad jobopslag ansogning "
        "stellenangebot stellenangebote stellenanzeigen stellenausschreibungen bewerbung "
        "emplois candidature candidatura empleo empleos vacantes "
        "vacature vacatures sollicitatie solliciteren"
    ).split()
)
# Whole consecutive words inside one path segment.
_DEFERRED_SLUGS = tuple(
    (
        "data-protection donnees-personnelles protection-des-donnees vie-privee "
        "proteccion-de-datos datos-personales protezione-dei-dati protezione-dati dati-personali "
        "log-in log-on sign-in oma-tili logga-in mina-sidor logg-inn logg-pa min-side log-ind "
        "se-connecter mon-compte mot-de-passe iniciar-sesion inicio-de-sesion mi-cuenta "
        "area-riservata "
        "open-positions open-application avoin-hakemus avoimet-tehtavat lediga-tjanster "
        "offene-stellen offre-d-emploi offres-d-emploi offre-emploi offres-emploi "
        "nous-rejoindre rejoignez-nous trabaja-con-nosotros trabaje-con-nosotros "
        "ofertas-de-trabajo bolsa-de-trabajo lavora-con-noi posizioni-aperte offerte-di-lavoro "
        "werken-bij"
    ).split()
)
# Starts of compound words (statement, policy, settings ...); each is long enough to name only
# cookies or privacy, so e.g. "cookiecutter" and "privacyfilm" do not match.
_DEFERRED_PREFIXES = tuple(
    (
        "cookiepol cookiesett cookieconsent cookienotice cookieerkl cookieeinst cookierichtl "
        "cookieinst cookieinnst cookiebeleid cookieverkl "
        "privacypol privacystat privacynotice privacybeleid privacyverkl "
        "evaste tietosuoja rekisteriseloste integritetspol dataskydd personuppgift "
        "personvern personoplysning persondata privatlivspol databeskyttelse "
        "datenschutz privatspha"
    ).split()
)
_WORD_BREAK = re.compile(r"[-_.]+")
_TEXT_WORD = re.compile(r"[^\W_]+")

# CR-348: path segments that name another version of the homepage. Explicit lists, because most
# two-letter words (ai, bi, pm, vr) name services or departments. Folded form of ``_fold``.
_LANGUAGE_CODES = frozenset(
    "en fi sv no nb nn da de fr es it nl pt pl cs sk sl hu ro bg hr sr bs mk sq el et lv lt is mt "
    "uk ru tr ca eu he ar zh ja ko th vi id".split()
)
_REGION_CODES = frozenset(
    "fi se no dk is ee lv lt de at ch li nl be lu fr es pt it ie uk gb pl cz sk si hu ro bg hr rs "
    "gr cy mt ua tr eu us ca mx br ar cl au nz in sg hk tw cn jp kr th vn id my za ae sa il qa "
    "pr".split()
)
# Alone these also name a service, department or customer page (IT, human resources, Nordic "el" =
# electricity, identity, "my" pages, quality assurance, public relations): ordinary links.
_AMBIGUOUS_CODES = frozenset("it hr el id my qa pr".split())
_LOCALE_ROOTS = (_LANGUAGE_CODES | _REGION_CODES) - _AMBIGUOUS_CODES
_HOMEPAGE_ALIASES = frozenset(
    "index home default homepage home-page etusivu kotisivu startsida hem hjem startside forside "
    "startseite accueil inicio portada pagina-iniziale startpagina".split()
)
_PAGE_EXTENSION = re.compile(r"\.(?:x?html?|shtml|php|aspx?|jspx?|cfm)$")


class _HrefCollector(HTMLParser):
    """The first ``cap`` hrefs and, at the same index, the text inside each anchor.

    Text is whitespace-collapsed and cut at :data:`MAX_ANCHOR_TEXT`. Nested elements count, script
    and style do not; a nested tag other than ``wbr`` ends a word. An anchor ends at its end tag or
    at the next ``a`` start tag."""

    def __init__(self, cap: int) -> None:
        super().__init__(convert_charrefs=True)
        self.cap = cap
        self.hrefs: list[str] = []
        self.texts: list[str] = []
        self._open = False  # inside the anchor of the last href
        self._code = False  # inside script or style

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._code = tag in ("script", "style")
        if tag != "a":
            self._break(tag)
            return
        self._open = False
        if len(self.hrefs) >= self.cap:
            return
        for name, value in attrs:
            if name == "href" and value is not None:
                self.hrefs.append(value)
                self.texts.append("")
                self._open = True
                return

    def handle_endtag(self, tag: str) -> None:
        self._code = False
        if tag == "a":
            self._open = False
        else:
            self._break(tag)

    def handle_data(self, data: str) -> None:
        if self._open and not self._code and len(self.texts[-1]) < MAX_ANCHOR_TEXT:
            # Whitespace at either end survives as one space: the next piece may continue a word.
            text = re.sub(r"\s+", " ", self.texts[-1] + data)
            self.texts[-1] = text.lstrip()[:MAX_ANCHOR_TEXT]

    def _break(self, tag: str) -> None:
        if tag != "wbr":
            self.handle_data(" ")


def normalise_url(url: str) -> str | None:
    """Lower-cased ``scheme://host[:port]/path``, no query or fragment; None if unusable."""
    try:
        parts = urlsplit(url.strip())
        port = parts.port
    except ValueError:
        return None
    scheme = parts.scheme.lower()
    host = (parts.hostname or "").lower()
    if scheme not in ("http", "https") or not host:
        return None
    netloc = host if port is None else f"{host}:{port}"
    return urlunsplit((scheme, netloc, parts.path or "/", "", ""))


def crawl_key(url: str) -> str | None:
    """Seen-set key for one entity crawl (CR-10): :func:`normalise_url` with the scheme set to
    ``https`` and one trailing ``/`` dropped from a non-root path; None if unusable."""
    norm = normalise_url(url)
    if norm is None:
        return None
    parts = urlsplit(norm)
    path = parts.path
    if path != "/" and path.endswith("/"):
        path = path[:-1]
    return urlunsplit(("https", parts.netloc, path, "", ""))


def www_counterpart(host: str) -> str:
    """Lower-cased ``host[:port]`` with a leading ``www.`` removed, or added if absent (CR-345).

    The name need not exist (``www.192.0.2.1``); as an accepted link host it then matches nothing.
    Production caller: ``_crawl_entity`` in ``app/cli.py``.
    """
    host = host.lower()
    return host[4:] if host.startswith("www.") else f"www.{host}"


def entity_crawl_key(url: str, primary_domain: str) -> str | None:
    """:func:`crawl_key` of ``url``, equal for both names of ``primary_domain`` (CR-345).

    A URL on the primary domain's :func:`www_counterpart` gets the key of the same URL on the
    primary domain; a port in ``primary_domain`` must match. Any other host keeps its
    :func:`crawl_key`. Production caller: ``_crawl_entity`` in ``app/cli.py``.
    """
    key = crawl_key(url)
    if key is None:
        return None
    parts = urlsplit(key)
    host, port = _host_parts(parts.netloc)
    primary_host, primary_port = _host_parts(primary_domain)
    if host != www_counterpart(primary_host) or primary_port not in (None, port):
        return key
    return urlunsplit(parts._replace(netloc=www_counterpart(parts.netloc)))


def _fold(text: str) -> str:
    """Casefolded ``text`` without accents, so one entry matches both slug spellings."""
    plain = "".join(
        c for c in unicodedata.normalize("NFKD", text.casefold()) if not unicodedata.combining(c)
    )
    return plain.replace("\u00f8", "o").replace("\u00e6", "ae")


def _has_deferred_words(words: list[str]) -> bool:
    """Whether folded consecutive ``words`` hold a listed word, compound prefix or slug."""
    if any(word in _DEFERRED_WORDS or word.startswith(_DEFERRED_PREFIXES) for word in words):
        return True
    joined = f"-{'-'.join(words)}-"
    return any(f"-{slug}-" in joined for slug in _DEFERRED_SLUGS)


def _fold_words(text: str) -> str:
    """Folded words of ``text`` joined by single spaces; soft hyphens do not end a word."""
    return " ".join(_TEXT_WORD.findall(_fold(text.replace("\u00ad", ""))))


def fold_link_term(term: str) -> str | None:
    """``term`` in the form :func:`matches_link_terms` takes; None if it is unusable (SO-05).

    A term is literal: its words (letters and digits, folded by ``_fold``) must follow each other.
    Whole words match, unless the term ends in ``*``: then its last word may be the start of a
    longer one. Unusable: no letter or digit, or a ``*`` elsewhere. Terms with equal results match
    the same links. Production callers: ``CrawlPolicy`` in ``core/scope_pack.py``;
    ``_crawl_entity`` in ``app/cli.py``.
    """
    literal = term.strip().removesuffix("*")
    words = _fold_words(literal)
    if not words or "*" in literal:
        return None
    return f" {words}" if literal != term.strip() else f" {words} "


def matches_link_terms(url: str, text: str, terms: tuple[str, ...]) -> bool:
    """Whether the path of ``url`` or its anchor ``text`` holds one of ``terms`` (SO-05).

    ``terms`` come from :func:`fold_link_term`. The path is percent-decoded; a term must lie within
    one path segment or within the text. Production caller: ``_crawl_entity`` in ``app/cli.py``.
    """
    if not terms:
        return False
    try:
        path = urlsplit(url).path
    except ValueError:
        path = ""
    parts = (*unquote(path).split("/"), text)
    words = " / ".join(_fold_words(part) for part in parts)  # "/" is in no term
    return any(term in f" {words} " for term in terms)


def names_deferred_subject(text: str) -> bool:
    """Whether free ``text`` names a subject of :func:`is_deferred_link` pages (CR-349).

    Same lists and folding, with words split on everything that is not a letter or digit; a listed
    slug matches as consecutive words. Production caller: ``core.retrieve.retrieve_evidence``.
    """
    return _has_deferred_words(_TEXT_WORD.findall(_fold(text)))


def is_deferred_link(url: str) -> bool:
    """Whether ``url`` looks like a consent/privacy, login/account or job page (CR-344).

    Reads the path only: percent-decoded, folded, split into segments on ``/`` and into words on
    ``-``, ``_`` and ``.``. True when a word is listed, starts with a listed compound prefix, or
    consecutive words of one segment form a listed slug. Known risk: a service page whose path
    contains such a word (data-protection consulting, cookie manufacturing) also matches, so a
    caller must only postpone a matching link, never drop it. Production callers: ``_crawl_entity``
    in ``app/cli.py``; ``core.keyword_search`` and ``core.vector_search`` (``furniture_last``).
    """
    try:
        path = urlsplit(url).path
    except ValueError:
        return False
    for segment in _fold(unquote(path)).split("/"):
        if _has_deferred_words([word for word in _WORD_BREAK.split(segment) if word]):
            return True
    return False


def _is_locale(segment: str) -> bool:
    """Whether a folded path segment is a listed locale: ``en``, ``se``, ``en-gb`` or ``fi_fi``."""
    if segment in _LOCALE_ROOTS:
        return True
    language, _, region = segment.replace("_", "-").partition("-")
    if language not in _LANGUAGE_CODES or region not in _REGION_CODES:
        return False
    # "it-it" is a locale; "it-hr" is as likely two departments.
    return language == region or not {language, region} <= _AMBIGUOUS_CODES


def is_homepage_version(url: str) -> bool:
    """Whether ``url`` looks like another version of the homepage (CR-348).

    Reads the path only: percent-decoded, folded, trailing slash ignored. True when the whole path
    is the root, a homepage alias (``/index.html``, ``/etusivu``), one or two locale segments
    (``/en``, ``/se``, ``/en-gb``, ``/us/en``), or those followed by one alias
    (``/en/index.html``). Any further segment (``/en/services``) makes it false.

    ``/it`` is ambiguous: Italian, or IT services. It is treated as IT services and stays an
    ordinary link, since a wrongly postponed service page costs more than one page of budget; the
    same holds for the other ``_AMBIGUOUS_CODES``, also after a locale (``/en/it``). With a region
    (``/it-it``) they are locales. A match can still be wrong, so a caller must only postpone the
    link, never drop it. Production caller: ``_crawl_entity`` in ``app/cli.py``.
    """
    try:
        path = urlsplit(url).path
    except ValueError:
        return False
    segments = [segment for segment in _fold(unquote(path)).split("/") if segment]
    if segments and _PAGE_EXTENSION.sub("", segments[-1]) in _HOMEPAGE_ALIASES:
        segments.pop()
    return len(segments) <= 2 and all(_is_locale(segment) for segment in segments)


def _host_parts(host: str) -> tuple[str, int | None]:
    """Lower-cased hostname and optional port of ``host``; an unparsable host never matches."""
    try:
        parts = urlsplit("//" + host.lower())
        return parts.hostname or "", parts.port
    except ValueError:
        return host.lower(), None


def is_on_host(url: str, host: str | tuple[str, ...]) -> bool:
    """Whether ``url`` is on ``host``: one ``host[:port]`` or a tuple of them, any may match.

    Production callers: :func:`extract_anchors`; the document redirects of ``app/cli.py``."""
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return False
    wanted = (_host_parts(h) for h in ((host,) if isinstance(host, str) else host))
    return any(parts.hostname == name and want in (None, port) for name, want in wanted)


def extract_links(
    html: str,
    *,
    base_url: str,
    host: str | tuple[str, ...],
    cap: int = MAX_HREFS_PER_PAGE,
    pdf: bool = False,
) -> list[str]:
    """Same-host page links in ``html`` resolved against ``base_url``, in document order.

    ``host`` is one ``host[:port]`` or a tuple of them; a link matching any one is kept. With
    ``pdf`` only the links whose path ends in ``.pdf`` are returned, which are never page links."""
    anchors = extract_anchors(html, base_url=base_url, host=host, cap=cap, pdf=pdf)
    return list(dict.fromkeys(url for url, _ in anchors))


def extract_anchors(
    html: str,
    *,
    base_url: str,
    host: str | tuple[str, ...],
    cap: int = MAX_HREFS_PER_PAGE,
    pdf: bool = False,
) -> list[tuple[str, str]]:
    """``(url, text)`` of each anchor behind :func:`extract_links`, repeated URLs included (SO-05).

    ``text`` is that of the anchor and its nested elements, at most :data:`MAX_ANCHOR_TEXT`
    characters. Production caller: ``_crawl_entity`` in ``app/cli.py``."""
    collector = _HrefCollector(cap)
    try:
        collector.feed(html)
        collector.close()
    except Exception:  # noqa: BLE001 - malformed markup: keep what was collected
        pass
    anchors: list[tuple[str, str]] = []
    for href, text in zip(collector.hrefs, collector.texts, strict=True):
        try:
            absolute = urljoin(base_url, href.strip())
        except ValueError:
            continue
        url = normalise_url(absolute)
        if url is None or not is_on_host(url, host):
            continue
        last = urlsplit(url).path.rsplit("/", 1)[-1].lower()
        extension = last[last.rindex(".") :] if "." in last else ""
        if extension != ".pdf" if pdf else extension in _SKIP_EXTENSIONS:
            continue
        anchors.append((url, text.strip()))
    return anchors
