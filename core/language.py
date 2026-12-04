"""Language of a piece of text from its function words (CH-05, ARCHITECTURE.md §4 stage 5).

:func:`detect_language` returns an ISO 639-1 code, or ``None`` when the text does not decide it
(short text, menus, names, digits, mixed text, a language without a list). ``None`` is preferred
to a wrong code. Deterministic and offline; work is linear in the length of the text.

Method (the one measured in docs/runs/IX-07.md, with a pairwise rule for shared words):

* Each language has a list of function words. Web and mail addresses are removed first.
* Two languages are compared only on words that are on exactly one of their two lists, so a word
  they share counts for neither, but still counts against a third language.
* A language wins if, against **every** other language, it has at least :data:`MIN_HITS` such
  words and the other has at most one, or fewer than a third (:data:`MIXED_RATIO`) as many.

A word that is common in two languages must be on both lists, also when it is rare in one of them;
otherwise it counts as evidence against the language that lacks it.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from typing import Final

MIN_HITS: Final = 3
MIXED_RATIO: Final = 3

_WORDS: Final[dict[str, str]] = {
    "ca": "el la els les un una uns unes de del dels al als a en amb per i o que qui com quan on "
    "si no és són era ser està estan ha han hi ho es se s seu seva seus seves nostre nostra "
    "nostres aquest aquesta aquests aquestes això més molt també però perquè sense sobre entre "
    "fins des tot tots tota totes cada ens us li ja pot poden",
    "cs": "a i o u v ve z ze k ke s se na do od po pro při před za nad pod mezi bez je jsou byl "
    "byla bylo byly být bude budou jsem jsme není nejsou že aby jako jak když kde kdo co který "
    "která které kteří nebo ale ani také však protože proto si to ten ta tato tento toto tyto "
    "jeho její jejich náš naše vás vám nás nám jen již už ještě velmi může mohou má mají ji jim",
    "da": "og i at det den de en et er var som på til af for med har havde ikke om fra ved vi du "
    "jeg han hun man kan skal vil kunne skulle ville blev bliver blive været være eller men også "
    "når hvis hvor hvad hvem hvordan hvilke sig sin sit sine os vores jer jeres dig din dit dine "
    "mig min dem deres denne dette disse efter før under over mellem uden gennem mod hos alle "
    "alt så nu her der noget nogle nogen meget mere kun end være bare selv ud op ind",
    "de": "der die das den dem des ein eine einer eines einem einen und oder aber ist sind war "
    "waren sein wird werden wurde wurden hat haben kann können nicht kein keine mit für auf von "
    "vom zu zum zur im in an am als auch bei beim nach aus wie wenn dass weil durch über unter "
    "vor zwischen ohne um bis sich es er sie wir ihr ihre ihren ihrer uns unser unsere unserer "
    "unseren sie ich du man noch nur sehr mehr so diese dieser dieses diesem diesen alle was wer "
    "wo hier da",
    "en": "the a an and or but of to in on at by for with from into as is are was were be been "
    "being am has have had do does did can could will would shall should may might must not no "
    "if than then that this these those it its he she they them their his her him we our us you "
    "your i my me who whom whose which what when where why how all any each more most some such "
    "there here about over under between through during after before while because also only so "
    "up out",
    "es": "el la los las lo un una unos unas de del al a en con por para y e o u que quien como "
    "cuando donde si no es son era fue ser está están ha han hay se su sus nuestro nuestra "
    "nuestros nuestras este esta estos estas esto ese esa eso más muy también pero porque sin "
    "sobre entre hasta desde todo todos toda todas cada nos le les ya puede pueden cual qué cómo "
    "tu te mi me yo usted ustedes",
    "et": "ja on ei ning või et kui see seda selle sellest need nende neid oli olid olema ole "
    "olla oleme ka kuid aga mis mida mille kes kelle kus kuidas siis siin seal nii nagu oma meie "
    "teie tema nad ta ma me te sa meil teil mina sina veel ainult väga kõik kõige kõigi iga "
    "juures kohta järgi pärast enne kuni läbi üle alla vahel koos ilma eest vastu jaoks saab "
    "saa võib võivad tuleb sest mitte ikka",
    "fi": "ja on ei tai sekä että ovat oli olivat olla ole olemme olet kun jos joka jotka jonka "
    "joiden jossa jota mutta vaan vain myös niin kuin kuten mukaan kanssa ennen jälkeen aikana "
    "ilman kautta se sen sitä siitä siinä ne niiden niitä tämä tämän tätä nämä näiden tässä me "
    "meidän te teidän sinun minun he heidän hän hänen voi voit voidaan voivat eivät emme et en "
    "kaikki mitä mikä miten missä kuka vielä jo hyvin sinä minä yhä koska eli",
    "fr": "le la les l un une des du de d au aux à en dans par pour sur avec sans sous entre vers "
    "chez et ou mais donc car ni que qu qui quoi dont où quand comme si ne pas plus est sont "
    "était être été sera ont a avons avez peut peuvent ce cet cette ces c il elle ils elles on "
    "nous vous je tu se s son sa ses leur leurs notre nos votre vos mon ma mes y très aussi tout "
    "tous toute toutes même lors depuis",
    "hr": "a i u o s sa se na do od po za iz k ka pri pred nad pod između bez je su bio bila bilo "
    "bili biti će ću ćemo sam smo ste nije nisu da kao kako kada kad gdje tko što koji koja koje "
    "kojih kojem ili ali ni niti također jer to taj ta te ovaj ova ovo ove njegov njihov naš "
    "naša naše vaš vaša vas vam nas nam samo već još vrlo može mogu ima imaju li ne bi",
    "hu": "a az és is hogy nem ne egy ez ezek azok ezt azt van vannak volt voltak lesz lehet "
    "vagy de ha mert mint meg már még csak sem ki mi ti ő ők én te mely amely amelyek aki akik "
    "ami amit ahol amikor hogyan mit milyen minden más több nagyon után előtt alatt között "
    "által szerint számára miatt nélkül felett mellett ön önök mindig itt ott így úgy kell",
    "it": "il lo la i gli le l un uno una di del dello della dei degli delle d a al allo alla ai "
    "agli alle all da dal dalla dai dalle dall in nel nella nei nelle nell con su sul sulla sui "
    "sulle sull per tra fra e ed o ma che chi cui come quando dove se non è sono era essere "
    "stato ha hanno si suo sua suoi sue nostro nostra nostri nostre vostro questo questa questi "
    "queste più molto anche perché senza ogni tutto tutti tutte ci vi ne può possono noi voi io "
    "tu mi ti",
    "nl": "de het een en of maar van in op te aan met voor door bij uit naar om over onder tot "
    "als dan dat die deze dit is zijn was waren wordt worden werd heeft hebben had kan kunnen "
    "zal zullen niet geen ook nog wel er hier daar waar wat wie hoe wanneer welke ik je jij jouw "
    "u uw hij zij ze wij we ons onze hun hen haar zich meer alle alles zeer veel tussen zonder "
    "na tegen sinds omdat zoals al so",
    "no": "og i at det den de en et ei er var som på til av for med har hadde ikke om fra ved vi "
    "du jeg han hun man kan skal vil kunne skulle ville ble blir bli blitt vært være eller men "
    "også når hvis hvor hva hvem hvordan hvilke seg sin sitt sine oss vår vårt våre dere deres "
    "deg din ditt dine meg min dem denne dette disse etter før under over mellom uten gjennom "
    "mot hos alle alt så nå her der noe noen mye mer kun enn bare selv ut opp inn veldig",
    "pl": "a i o u w we z ze k ku się na do od po dla przy przed za nad pod między bez jest są "
    "był była było były być będzie będą nie że aby żeby jako jak gdy kiedy gdzie kto co który "
    "która które których którzy lub albo ale ani oraz także też jednak ponieważ to ten ta tego "
    "tej te tych tym jego jej ich ją nasz nasza nasze nas nam was tylko już jeszcze bardzo może "
    "mogą ma mają przez czy",
    "pt": "o a os as um uma uns umas de do da dos das ao à aos às em no na nos nas num numa com "
    "por pelo pela pelos pelas para e ou que quem como quando onde se não é são era foi ser está "
    "estão há tem têm seu sua seus suas nosso nossa nossos nossas este esta estes estas isto "
    "esse essa isso mais muito também mas porque sem sobre entre até desde todo todos toda todas "
    "cada lhe já pode podem qual você vocês tu te me eu ainda",
    "ro": "și în la de din cu pe pentru prin fără între până după sub peste un o unei unui al a "
    "ai ale cel cea cei cele este sunt era fi fost va vor au am ați are nu că să ca care ce cine "
    "cum când unde dacă sau dar iar ori mai foarte decât acest această aceste acești acesta "
    "aceasta lor lui ei său sa noi voi ne vă se îi le nostru noastră noastre toate toți orice "
    "fiecare poate pot doar încă",
    "sk": "a i o u v vo z zo k ku s so sa na do od po pre pri pred za nad pod medzi bez je sú bol "
    "bola bolo boli byť bude budú som sme nie že aby ako keď kde kto čo ktorý ktorá ktoré ktorí "
    "alebo ale ani tiež však pretože preto si to ten tá táto tento toto tieto jeho jej ich náš "
    "naše vás vám nás nám len už ešte veľmi môže môžu má majú ju im aj",
    "sl": "a in o v s z se k h na do od po za iz pri pred nad pod med brez je so bil bila bilo "
    "bili biti bo bodo sem smo ste ni niso da kot kako ko kadar kjer kdo kaj ki kateri katera "
    "katere ali pa ter tudi vendar ker zato to ta te tega ti njegov njihov naš naša naše vaš vas "
    "vam nas nam samo že še zelo lahko ima imajo jo jih jim bi ne",
    "sv": "och i att det den de en ett är var som på till av för med har hade inte om från vid vi "
    "du jag han hon man kan ska skall vill kunde skulle ville blev blir bli blivit varit vara "
    "eller men också när hur vad vem vilka sig sin sitt sina oss vår vårt våra er era dig din "
    "ditt dina mig min dem deras denna detta dessa efter före under över mellan utan genom mot "
    "hos alla allt så nu här där något några någon mycket mer bara än själv ut upp in",
}

LANGUAGES: Final[tuple[str, ...]] = tuple(sorted(_WORDS))


def _listed_in() -> dict[str, frozenset[str]]:
    """Each listed word with the codes of the languages that list it."""
    codes: dict[str, set[str]] = {}
    for code, words in _WORDS.items():
        for word in words.casefold().split():
            codes.setdefault(word, set()).add(code)
    return {word: frozenset(found) for word, found in codes.items()}


_LISTED_IN: Final = _listed_in()

# Markdown link targets, URLs, mail addresses, and bare host names with their path. Each
# alternative can start only where the one before it ended or after a break, so the search stays
# linear on long unbroken text.
_ADDRESS: Final = re.compile(
    r"\]\([^()]*\)"
    r"|https?://\S+"
    r"|(?<!\S)[^\s@]+@\S+"
    r"|(?<![\w.-])[\w-]+(?:\.[\w-]+)*\.[a-z]{2,}(?![\w-])(?:/\S*)?"
)


def detect_language(text: str) -> str | None:
    """Return the ISO 639-1 code of ``text``, or ``None`` when it does not decide one."""
    # Imported here: keyword_search imports chunk_store, which imports this module.
    from core.keyword_search import tokenize

    plain = _ADDRESS.sub(" ", unicodedata.normalize("NFC", text))
    # Words grouped by the set of languages that list them: the size of the comparison below
    # depends on the lists, not on the text.
    hits: Counter[frozenset[str]] = Counter(
        _LISTED_IN[word] for word in tokenize(plain) if word in _LISTED_IN
    )
    if hits.total() < MIN_HITS:
        return None
    for code in LANGUAGES:
        if all(_beats(hits, code, other) for other in LANGUAGES if other != code):
            return code
    return None


def _beats(hits: Counter[frozenset[str]], code: str, other: str) -> bool:
    """True if the words listed for only one of the two languages decide for ``code``."""
    own = rival = 0
    for codes, count in hits.items():
        if code in codes:
            own += count if other not in codes else 0
        elif other in codes:
            rival += count
    return own >= MIN_HITS and (rival <= 1 or rival * MIXED_RATIO < own)
