"""Tests for language detection per chunk (CH-05). All sentences are invented."""

from __future__ import annotations

import subprocess
import sys
import unicodedata

import pytest

from core.language import detect_language

SENTENCES = {
    "ca": "Aquest llibre és molt vell, però els nens encara el llegeixen amb la mestra quan plou.",
    "cs": "Tato kniha je velmi stará, ale děti ji stále čtou, protože se jim líbí, když prší.",
    "da": "Bogen er meget gammel, men børnene læser den stadig, og de bliver glade af noget nyt. "
    "Hvad sker der efter skole?",
    "de": "Das Buch ist sehr alt, aber die Kinder lesen es noch immer, wenn es regnet und sie "
    "nicht im Garten sind.",
    "en": "The book is very old, but the children still read it when they are at home with us.",
    "es": "El libro es muy viejo, pero los niños lo leen con la maestra cuando llueve en el "
    "pueblo y también por la noche.",
    "et": "See raamat on väga vana, kuid lapsed loevad seda ikka, kui nad on kodus ja ei saa "
    "välja minna, sest sajab.",
    "fi": "Kirja on hyvin vanha, mutta lapset lukevat sitä yhä, kun he ovat kotona ja ulkona sataa.",
    "fr": "Le livre est très vieux, mais les enfants le lisent encore avec leur tante quand il "
    "pleut dans le village.",
    "hr": "Knjiga je vrlo stara, ali djeca je još uvijek čitaju kada su kod kuće, jer što bi drugo "
    "radila kao djeca.",
    "hu": "A könyv nagyon régi, de a gyerekek még mindig olvassák, ha esik az eső, és nem mennek "
    "ki, mert hideg van.",
    "it": "Il libro è molto vecchio, ma i bambini lo leggono ancora con la zia quando piove nel "
    "villaggio e non possono uscire.",
    "nl": "Het boek is erg oud, maar de kinderen lezen het nog steeds als zij niet naar buiten "
    "kunnen, en dat is ook goed.",
    "no": "Boken er veldig gammel, men barna leser den fortsatt, og de blir glade av noe nytt. "
    "Hva skjer etter skolen nå?",
    "pl": "Ta książka jest bardzo stara, ale dzieci nadal ją czytają, gdy są w domu, ponieważ "
    "się im podoba i nie tylko.",
    "pt": "O livro é muito velho, mas as crianças ainda o leem com a tia quando chove na aldeia "
    "e não podem sair.",
    "ro": "Cartea este foarte veche, dar copiii o citesc încă atunci când sunt acasă și nu pot "
    "ieși din cauza ploii, pentru că le place.",
    "sk": "Táto kniha je veľmi stará, ale deti ju stále čítajú, pretože sa im páči, keď prší a sú "
    "doma, alebo aj keď neprší.",
    "sl": "Knjiga je zelo stara, vendar jo otroci še vedno berejo, ker jim je všeč, ko so doma in "
    "tudi kadar dežuje.",
    "sv": "Boken är mycket gammal, men barnen läser den fortfarande, och de blir glada av något "
    "nytt. Vad händer efter skolan nu?",
}


@pytest.mark.parametrize("code", sorted(SENTENCES))
def test_one_sentence_per_language(code: str) -> None:
    assert detect_language(SENTENCES[code]) == code


@pytest.mark.parametrize("code", sorted(SENTENCES))
def test_case_and_unicode_form_do_not_matter(code: str) -> None:
    text = SENTENCES[code]
    assert detect_language(text.upper()) == code
    assert detect_language(unicodedata.normalize("NFD", text)) == code


@pytest.mark.parametrize(
    "text",
    [
        "",
        "  \n\t ",
        "2024 12 31 100 % 3.5 - 7",
        "The garden",
        "Home | Products | Contact | Login",
        "Anna Berg\nPeter Holm\nMaria Rossi\nJan de Vries\nLuis Costa",
        "Книга очень старая, но дети её читают.",
    ],
)
def test_undecided_text_is_none(text: str) -> None:
    assert detect_language(text) is None


@pytest.mark.parametrize(
    ("first", "second"), [("en", "de"), ("en", "fi"), ("fr", "nl"), ("es", "pl"), ("sv", "en")]
)
def test_evenly_mixed_text_is_none(first: str, second: str) -> None:
    assert detect_language(f"{SENTENCES[first]}\n{SENTENCES[second]}") is None


def test_a_few_foreign_words_do_not_hide_the_language() -> None:
    text = " ".join([SENTENCES["en"]] * 3) + " Der Titel ist kurz."
    assert detect_language(text) == "en"


def test_words_shared_by_close_languages_do_not_decide() -> None:
    # Danish and Norwegian share every function word here.
    assert detect_language("Katten er i haven, og den sover under et bord med en hund.") is None


@pytest.mark.parametrize(
    "address",
    [
        "https://example.test/the/and/of/with/this/that",
        "www.example.test/the/and/of/with/this/that",
        "example.test/the/and/of/with/this/that",
        "the.and.of.with.this.that@example.test",
        "[Garden](/the/and/of/with/this/that)",
        "the-and-of-with-this-that.example.test",
    ],
)
def test_addresses_do_not_count(address: str) -> None:
    assert detect_language(" ".join([address] * 3)) is None
    assert detect_language(f"{SENTENCES['fi']} {address} {address}") == "fi"


@pytest.mark.parametrize("first", ["core.language", "core.chunk_store", "core.keyword_search"])
def test_modules_import_in_any_order(first: str) -> None:
    # keyword_search imports chunk_store, which imports language, which uses tokenize.
    code = f"import {first}; from core.language import detect_language; detect_language('a')"
    subprocess.run([sys.executable, "-c", code], check=True)
