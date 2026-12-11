"""
Repère dans un message les compétences à travailler ("apprendre Rust", "un projet
en Go"), qu'elles soient enregistrées ou non, sans dépendre de l'IA.
"""
import re

from app.services.title_match import NEGATION, plain

SENTENCE_END = re.compile(r"[.;!?](?=\s|$)|\n|\bmais\b", re.IGNORECASE)  # "Node.js" reste entier
TRIGGER = re.compile(
    r"\b(?:apprendre|pratiquer|d[ée]couvrir|ma[îi]triser|r[ée]viser|progresser|m['’]am[ée]liorer|"
    r"me mettre|me former|m['’]initier|(?:coder|d[ée]velopper|programmer)(?=\s+(?:en|avec)\b)|"
    r"projet(?=\s+(?:en|avec|sur)\b)|comp[ée]tences?\s*:)",
    re.IGNORECASE,
)
LINKS = re.compile(r"^\s*(?:(?:le|la|les|du|de|à|au|aux|en|sur|avec|un peu de|un peu)\s+|l['’]|d['’])*", re.IGNORECASE)
WORD = r"[^\W_][\w+#]*(?:[.\-/][\w+#]+)*"
CAPITALIZED = r"[A-Z0-9É][\w+#]*(?:[.\-/][\w+#]+)*"
NAME = re.compile(rf"{WORD}(?: {CAPITALIZED})*")  # "Rust", "Unreal Engine"
NEXT_NAME = re.compile(rf"\s*(?:,|\bet\b|\+)\s*((?-i:{CAPITALIZED})(?: (?-i:{CAPITALIZED}))*)", re.IGNORECASE)
NOT_A_SKILL = set("""
    un une des ce cet cette ces mon ma mes quelque quelques plein nouveau nouvelle nouveaux nouvelles
    plus moins mieux beaucoup truc trucs chose choses langage techno technologie je tu il on ca cela
""".split())


def _is_name(name: str) -> bool:
    first = name.split()[0]
    if plain(first) in NOT_A_SKILL:
        return False
    # Un mot en minuscules qui finit comme un infinitif ("apprendre à cuisiner") n'en est pas un.
    return not (first.islower() and first.endswith(("er", "ir", "re")))


def _sentences(message: str):
    """Les phrases qui parlent de travailler une compétence : (phrase, déclencheur)."""
    for sentence in SENTENCE_END.split(message):
        for trigger in TRIGGER.finditer(sentence):
            before = sentence[:trigger.start()].rsplit(",", 1)[-1]
            if not NEGATION.search(plain(before)):
                yield sentence, trigger


def named_skills(message: str) -> list[str]:
    """Les noms qui suivent "apprendre", "coder en", "projet en"..."""
    found = []
    for sentence, trigger in _sentences(message):
        rest = sentence[trigger.end():]
        rest = rest[LINKS.match(rest).end():]
        match = NAME.match(rest)
        if not match or not _is_name(match.group()):
            continue
        found.append(match.group())
        position = match.end()
        while (more := NEXT_NAME.match(rest, position)) and _is_name(more.group(1)):
            found.append(more.group(1))
            position = more.end()
    return found


def requested_skills(message: str, suggested: list[str], known: list, excluded: list[str] = ()) -> tuple[list[int], list[str]]:
    """
    (identifiants des compétences enregistrées demandées, noms des autres).

    `suggested` vient de l'IA : un nom n'est retenu que s'il figure dans une phrase
    qui parle d'apprendre ou de coder. `excluded` : des titres de la bibliothèque,
    qui ne sont pas des compétences.
    """
    contexts = [f" {plain(sentence)} " for sentence, _ in _sentences(message)]
    names = named_skills(message) + [
        s.strip() for s in suggested
        if isinstance(s, str) and plain(s) and len(s) <= 60 and any(f" {plain(s)} " in c for c in contexts)
    ]
    # Une compétence enregistrée citée dans une de ces phrases compte aussi.
    names += [s.nom for s in known if plain(s.nom) and any(f" {plain(s.nom)} " in c for c in contexts)]

    # "C", "C++" et "C#" ne doivent pas se confondre : plain() effacerait la ponctuation.
    by_name = {s.nom.casefold(): s.id for s in known}
    unique = {n.casefold(): n for n in names}
    # "machine" est inutile à côté de "machine learning".
    kept = [n for key, n in unique.items() if not any(other.startswith(key + " ") for other in unique)]
    ids = [by_name[n.casefold()] for n in kept if n.casefold() in by_name]
    titles = {plain(t) for t in excluded}
    new = [n for n in kept if n.casefold() not in by_name and plain(n) not in titles]
    # plain("C++") vaut "c" : la compétence "C" ne doit pas s'ajouter à "C++".
    asked = {n.casefold() for n in named_skills(message)}
    extra = {s.id for s in known if any(a != s.nom.casefold() and plain(a) == plain(s.nom) for a in asked)
             and s.nom.casefold() not in asked}
    return [i for i in dict.fromkeys(ids) if i not in extra], new
