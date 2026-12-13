"""Cookie and consent notices in several languages, for the screen sampler (SCREEN-713).

:func:`core.page_boilerplate.is_page_boilerplate` knows only a short English banner that holds its
own buttons in the same paragraph. A consent tool writes more than that: an introduction without a
button, each button as its own paragraph, and a list of every stored cookie that runs over many
chunks, in the language of the site. :func:`is_site_notice` flags these shapes of one paragraph:

* **Introduction**: the site says that cookies are used ("we use cookies", in several languages),
  and the paragraph touches at least :data:`MIN_INTRO_THEMES` themes of such notices (consent,
  settings, advertising, traffic, partners, ...), with a cookie word at least once per
  :data:`MAX_WORDS_PER_MENTION` words, so a long text that names cookies in passing is kept.
* **Category text**: it speaks of "these cookies", with the same share of cookie words and at least
  :data:`MIN_CATEGORY_THEMES` themes.
* **Placeholder**: it holds an unrendered text slot of a consent tool (``[#SOME_NAME#]``) and has
  at most :data:`MAX_PLACEHOLDER_WORDS` words.
* **List**: at least :data:`MIN_LIST_MARKS` cookie or browser-storage marks, at least one per
  :data:`MAX_WORDS_PER_LIST_MARK` words, and at least :data:`MIN_LIST_THEMES` themes.

The words are about notices only; they name no scope, provider or site. Chunking starts a new
chunk at the first notice of a page, so a change here can move chunk boundaries, but no text is
dropped by it there. Pure, O(len(text)).

Residuals: languages outside the word lists, single buttons and headings ("Show details") and the
cut-off ends of a list are kept; the sampler counts each of them once. A text that itself explains
cookie notices can be flagged.

Production callers: ``_is_skipped`` in :mod:`core.screen_store`, ``_word_sections`` in
:mod:`core.chunking`.
"""

from __future__ import annotations

import re
from typing import Final

MIN_INTRO_THEMES: Final = 3
MIN_CATEGORY_THEMES: Final = 2
MAX_WORDS_PER_MENTION: Final = 80
MAX_PLACEHOLDER_WORDS: Final = 20
MIN_LIST_MARKS: Final = 3
MAX_WORDS_PER_LIST_MARK: Final = 25
MIN_LIST_THEMES: Final = 2

_COOKIE: Final = (
    r"(?:cookie|eväste|\bkak(?:a|an|or|orna)\b|informasjonskaps|küpsis|sīkdat|slapuk|ciastecz)"
)
_USE: Final = (
    r"\b(?:us(?:e[sd]?|ing)|käyt(?:ämme|tää|etään|ämällä)|använd\w*|bruk(?:er|t)|brug(?:er|t)"
    r"|verwende[nt]|nutz(?:en|t)|setz(?:en|t)|utilis(?:e|ons|ent)|utiliz(?:a|amos|an|ziamo|za)"
    r"|usa(?:mos)?|gebrui(?:k|kt|ken)|kasuta(?:me|b)|używ(?:a|amy)|stosujemy)\b"
)
_COOKIE_WORD = re.compile(_COOKIE, re.IGNORECASE)
_LIST_MARK = re.compile(
    _COOKIE + r"|local storage|session storage|indexeddb|html-lagring|pixel tracker", re.IGNORECASE
)
_THESE_COOKIES = re.compile(
    r"\b(?:these|this|nämä|näiden|näitä|tätä|dessa|denna|disse|denne|diese[rs]?|ces|estas"
    rf"|questi|deze)\s+{_COOKIE}",
    re.IGNORECASE,
)
_PLACEHOLDER = re.compile(r"\[#[A-Z0-9_]+#\]")
# Up to three words may stand between the verb and the cookie word, in either order.
_COOKIES_USED = re.compile(
    rf"{_USE}(?:\s+\S+){{0,3}}?\s+\S*{_COOKIE}|{_COOKIE}\S*(?:\s+\S+){{0,3}}?\s+{_USE}",
    re.IGNORECASE,
)
_THEMES: Final = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        # consent and the buttons
        r"consent|suostumu|samty[ck]|einwillig|consentement|consentimiento|consenso|toestemming"
        r"|nõusolek|zgod[ayę]",
        r"\baccept|\breject|\bdecline|hyväksy|hylkää|kieltäy|godkänn|avvisa|neka\b|ablehn|akzept"
        r"|refuser|rechazar|rifiut|weiger|\bavvis|\bafvis",
        r"preference|setting|customi[sz]e|asetuks|valintoj|mieltymy|inställning|innstilling"
        r"|indstilling|einstellung|paramètre|préférence|configura|preferenz|instelling",
        # what the cookies are for
        r"personali[sz]|räätälöi|anpassa|personalis|tilpass|personnalis|personaliz|personaliseer",
        r"\bads?\b|advert|mainos|mainon|annons|annonse|reklam|anzeigen|werbung|publicit|pubblicit"
        r"|advertentie",
        r"social media|sosiaalisen median|sociala medie|sosiale medie|sociale medi|soziale medien"
        r"|réseaux sociaux|redes sociales",
        r"\btraffic|kävijä|\btrafik|zugriffe|\btrafic|tráfico|traffico|verkeer|statisti|tilasto",
        r"partner|kumppan|third.part|kolman\w+ osapuol|tredjepart|drittanbiet|\btiers\b",
        r"\bbrows(?:er|ing)|selai(?:n|me|mi)|webbläsar|nettleser|navigateur|navegador",
        r"privacy|tietosuoj|integritetspolicy|personvern|datenschutz|confidentialité|privacidad",
        # kinds and properties of a stored item
        r"necessary|essential|välttämät|nödvändig|nødvendig|notwendig|erforderlich|nécessaire"
        r"|necesari|necessari|noodzakelijk",
        r"duration|expir|enimmäiskesto|voimassaolo|lagringstid|speicherdauer|\bdurée|duración"
        r"|durata|bewaartermijn",
        r"local storage|session storage|indexeddb|http.(?:cookie|eväste)|pixel",
    )
)
_WORD = re.compile(r"\S+")


def is_site_notice(text: str) -> bool:
    """Return whether one paragraph is a cookie or consent notice (see the module docs)."""
    words = sum(1 for _ in _WORD.finditer(text))
    if words <= MAX_PLACEHOLDER_WORDS and _PLACEHOLDER.search(text):
        return True
    marks = sum(1 for _ in _LIST_MARK.finditer(text))
    if not marks:
        return False
    themes = sum(1 for theme in _THEMES if theme.search(text))
    if (
        marks >= MIN_LIST_MARKS
        and words <= marks * MAX_WORDS_PER_LIST_MARK
        and themes >= MIN_LIST_THEMES
    ):
        return True
    mentions = sum(1 for _ in _COOKIE_WORD.finditer(text))
    if words > mentions * MAX_WORDS_PER_MENTION:
        return False
    if themes >= MIN_INTRO_THEMES and _COOKIES_USED.search(text):
        return True
    return themes >= MIN_CATEGORY_THEMES and _THESE_COOKIES.search(text) is not None
