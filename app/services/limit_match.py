"""
Repère dans un message les durées maximales par jour ("Lain, mais pas plus d'une
heure par jour"), sans passer par l'IA.
"""
import re

from app.services import title_match

_NUMBERS = {"un": 1, "une": 1, "deux": 2, "trois": 3, "quatre": 4, "cinq": 5, "six": 6}
_NUMBER = r"(?:\d+|" + "|".join(_NUMBERS) + r")"
_AMOUNT = (
    rf"(?P<quantite>(?:une |1 )?demi[- ]heure|{_NUMBER}\s*(?:h\s*\d{{2}}\b|h\b|heures?(?: et demie)?|"
    r"minutes?\b|min\b|[ée]pisodes?))"
)
_DAILY = r"(?:par jour|par soir(?:[ée]e)?|chaque jour|chaque soir|/\s*jour)"
_MAXIMUM = r"(?:max(?:imum)?|au maximum|au plus)"
_OF = r"(?:\s+(?:de |d['’])(?:jeux?(?: vid[ée]os?)?|films?|s[ée]ries?|projet|code|dev)\b)?"
LIMIT = re.compile(
    rf"(?:\b(?:pas plus (?:de |d['’])|{_MAXIMUM} |limit[ée]e?s? [àa] |pas au[- ]del[àa] (?:de |d['’])))"
    rf"{_AMOUNT}{_OF}(?:\s+{_MAXIMUM})?\s*{_DAILY}|"
    rf"{_AMOUNT.replace('quantite', 'quantite2')}{_OF}\s+{_MAXIMUM}\s*{_DAILY}",
    re.IGNORECASE,
)
_SENTENCE_END = re.compile(r"[.;!?\n]+")
_SEGMENT_END = re.compile(r",|\bet\b|\bpuis\b", re.IGNORECASE)
_CATEGORIES = {
    "jeu": re.compile(r"\b(jeux?|jouer|joue)\b", re.IGNORECASE),
    "film_serie": re.compile(r"\b(films?|s[ée]ries?|regarder|[ée]pisodes?)\b", re.IGNORECASE),
    "projet_dev": re.compile(r"\b(projet|coder|code|d[ée]velopper|programmer|dev)\b", re.IGNORECASE),
}


def without_limits(message: str) -> str:
    """
    Le message sans ses limites : leur "pas plus" passerait pour un refus du
    titre cité à côté.
    """
    return LIMIT.sub(" ", message)


def _quantity(text: str) -> dict:
    """{"minutes": n} ou {"episodes": n}."""
    text = text.lower()
    if "demi-heure" in text or "demi heure" in text:
        return {"minutes": 30}
    first = re.match(rf"({_NUMBER})\s*(.*)", text)
    number = _NUMBERS.get(first.group(1)) or int(first.group(1))
    unit = first.group(2)
    if "pisode" in unit:
        return {"episodes": number}
    if unit.startswith("min"):
        return {"minutes": number}
    extra = re.search(r"\d{2}", unit)
    return {"minutes": number * 60 + (30 if "demie" in unit else int(extra.group()) if extra else 0)}


def _targets(text: str, items: list) -> list[dict]:
    """Les titres cités dans ce bout de phrase, sinon le type d'activité."""
    titles = title_match.mentioned(text, items)
    if titles:
        return [{"media_id": item.id} for item in titles]
    return [{"activite": name} for name, words in _CATEGORIES.items() if words.search(text)][-1:]


def requested_limits(message: str, items: list) -> list[dict]:
    """
    [{"media_id" ou "activite", "minutes" ou "episodes"}]. La limite porte sur ce
    qui la précède dans la phrase, sinon dans la phrase d'avant.
    """
    limits, previous = [], ""
    for sentence in _SENTENCE_END.split(message):
        for found in LIMIT.finditer(sentence):
            quantity = _quantity(found.group("quantite") or found.group("quantite2"))
            before = without_limits(sentence[:found.start()])
            # "une heure de jeu par jour max" : le type peut être dans la limite même
            # "d'un épisode" ne désigne pas un type : ce qui est nommé avant l'emporte
            inside = found.group().replace(found.group("quantite") or found.group("quantite2"), " ")
            segments = [inside, *reversed(_SEGMENT_END.split(before)), previous]
            targets = next(filter(None, (_targets(s, items) for s in segments)), [])
            limits += [{**target, **quantity} for target in targets]
        if sentence.strip():
            previous = without_limits(sentence)
    return limits
