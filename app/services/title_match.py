"""
Repère dans un message les titres de la bibliothèque, sans passer par l'IA.

Un titre est reconnu s'il est cité en entier ("Outer Wilds"), ou par un mot qui
n'appartient qu'à lui ("Lain" pour "Serial Experiments Lain"). Un mot isolé n'est
retenu que s'il porte une majuscule en cours de phrase ou suit un verbe comme
"regarder" ou "jouer à", pour ne pas prendre un mot courant pour un titre.

Une saga citée sans titre précis ("Pokémon Ranger 2") est signalée à part : voir
`series_mentioned`.
"""
import re
import unicodedata
from collections import Counter

# Ce qui sépare deux idées : une négation ne vaut que dans la sienne.
CLAUSE_END = re.compile(r"[.,;!?\n]+|\bmais\b", re.IGNORECASE)
NEGATION = re.compile(r"\b(pas|sans|jamais|aucune?|ni)\b|\bne?\b.*\bplus\b")
TRIGGERS = {"regarder", "regarde", "voir", "revoir", "mater", "jouer", "joue", "rejouer",
            "finir", "terminer", "continuer", "reprendre", "commencer", "avancer", "lancer"}
LINKING_WORDS = {"a", "au", "aux", "sur", "dans", "le", "la", "les", "l", "un", "une", "de", "du", "d", "mon", "ma"}
MIN_LENGTH = 4


def plain(text: str) -> str:
    """Minuscules, sans accents ni ponctuation."""
    ascii_text = unicodedata.normalize("NFKD", text.casefold()).encode("ascii", "ignore").decode()
    return " ".join(re.findall(r"[a-z0-9]+", ascii_text))


def _name(title: str) -> str:
    """Le titre tel qu'on le dit : sans l'année ni les précisions entre parenthèses."""
    return plain(re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", title))


def _pointed_words(clause: str, starts_sentence: bool) -> set[str]:
    """Les mots de la phrase qui ressemblent à un titre : majuscule, ou après un verbe."""
    found = set()
    tokens = re.findall(r"\w+", clause)
    for i, token in enumerate(tokens):
        if token[0].isupper() and not (i == 0 and starts_sentence):
            found.add(plain(token))
        if plain(token) in TRIGGERS:
            following = [plain(t) for t in tokens[i + 1:i + 4]]
            while following and following[0] in LINKING_WORDS:
                following.pop(0)
            found.update(following[:1])
    return found


def series_mentioned(message: str, items: list, title=lambda item: item.titre) -> list[tuple[str, list]]:
    """
    Les sagas citées (hors phrases négatives) : (nom, ses titres), pour celles qui
    en comptent plusieurs. La saga est ce qui précède " - " ou ":" dans un titre.
    """
    series: dict[str, tuple[str, list]] = {}
    for item in items:
        prefix, *subtitle = re.split(r"\s+[-–—]\s+|\s*:\s+", title(item), maxsplit=1)
        key = _name(prefix)
        # Un seul mot ("Pokemon") couvrirait des titres sans rapport.
        if subtitle and len(key.split()) >= 2:
            series.setdefault(key, (prefix.strip(), []))[1].append(item)
    clauses = [
        f" {text} " for text in map(plain, CLAUSE_END.split(message)) if text and not NEGATION.search(f" {text} ")
    ]
    return [
        (label, members) for key, (label, members) in series.items()
        if len(members) > 1 and any(f" {key} " in clause for clause in clauses)
    ]


def mentioned(message: str, items: list, title=lambda item: item.titre) -> list:
    """Les éléments de `items` cités dans le message (hors phrases négatives)."""
    names = [_name(title(item)) for item in items]
    # Dans combien de titres différents apparaît chaque mot
    frequency = Counter(word for name in set(names) for word in set(name.split()))

    found: dict[int, str] = {}  # indice de l'élément -> texte reconnu
    starts_sentence = True
    position = 0
    separators = [*CLAUSE_END.finditer(message), None]
    for separator in separators:
        clause = message[position:separator.start() if separator else len(message)]
        text = f" {plain(clause)} "
        if text.strip() and not NEGATION.search(text):
            pointed = _pointed_words(clause, starts_sentence)
            for i, name in enumerate(names):
                if len(name) >= MIN_LENGTH and f" {name} " in text:
                    found[i] = name
                    continue
                for word in name.split():
                    if len(word) >= MIN_LENGTH and not word.isdigit() and frequency[word] == 1 and word in pointed:
                        found[i] = word
        if separator:
            starts_sentence = bool(re.search(r"[.!?\n]", separator.group()))
            position = separator.end()

    # "Portal 2" ne doit pas aussi désigner "Portal".
    return [
        items[i] for i, text in found.items()
        if not any(text != other and f" {text} " in f" {other} " for other in found.values())
    ]
