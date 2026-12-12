"""
Repère dans un message les choses à faire ("je dois emballer les cadeaux"), pour
leur réserver un créneau. Les rendez-vous à heure fixe sont lus par l'IA.
"""
import re

from app.services import skill_match
from app.services.assembly import WEEKDAY_NAMES

DEFAULT_MINUTES = 60
TRIGGER = re.compile(
    r"\b(?:(?P<que>(?:il )?faut que (?:je |j['’]))|je dois|il faut|faut|je vais devoir|"
    r"je ne dois pas oublier d(?:e |['’])|(?:n['’]oublie|ne pas oublier|pas oublier) (?:pas )?d(?:e |['’])|"
    r"penser [àa]|pense [àa])\s*(?:(?:absolument|aussi|encore|vraiment|également)\s+)*",
    re.IGNORECASE,
)
# La tâche s'arrête à la fin de la phrase, ou quand on passe à autre chose.
END = re.compile(r"[.;!?,\n]|\s(?:et|mais|puis)\s+(?=(?:je|j['’]|il)\b)", re.IGNORECASE)
DURATION = re.compile(
    r"\s*(?:\bpendant\s+|\()\s*(\d+)\s*(h|heures?|min|minutes?)\s*(\d{2})?\s*\)?", re.IGNORECASE,
)
CLOCK = re.compile(r"\b\d{1,2}\s*(?:h(?:\d{2})?\b|:\d{2}|heures?\b)", re.IGNORECASE)
DAY = "|".join(WEEKDAY_NAMES)
DEADLINE = re.compile(rf"\b(?:avant|d['’]ici)\s+(?:(?:le|ce)\s+)?({DAY}|week-?end)\b", re.IGNORECASE)
EARLY = re.compile(r"\bd[ée]but de (?:la )?semaine\b", re.IGNORECASE)
# La phrase suivante précise parfois la tâche : "à faire avant le week-end".
FOLLOW_UP = re.compile(
    r"^\W*(?:(?:c['’]est )?[àa] faire|avant|d['’]ici|"
    r"(?:j['’](?:aimerais|voudrais)|je (?:veux|voudrais|pr[ée]f[èe]re|dois)|il faut)(?: \w+ment)? le faire)\b",
    re.IGNORECASE,
)
SENTENCE_END = re.compile(r"[.;!?\n]")
BACK_REFERENCE = re.compile(r"^(?:le|la|les) faire\b", re.IGNORECASE)
WHEN = re.compile(
    rf"\s*\b(?:(?:ce |le )?(?P<jour>{DAY}|week-?end)(?: prochain)?"
    r"(?:\s+(?P<moment1>matin|apr[èe]s-midi|soir))?|(?:ce|le|dans l['’])\s*(?P<moment2>matin|apr[èe]s-midi|soir))\b",
    re.IGNORECASE,
)
# Ce qui relève des loisirs, du projet ou des sorties est traité ailleurs.
OTHER_ACTIVITY = re.compile(
    r"\b(jouer|regarder|mater|coder|d[ée]velopper|programmer|mus[ée]e|expo(?:sition)?|balade|concert)\b",
    re.IGNORECASE,
)
INFINITIVE = re.compile(r"^(?:me |m['’]|le |la |les |l['’]|y |en |lui )?\w+(?:er|ir|re)\b", re.IGNORECASE)


def _moment(word: str | None) -> str | None:
    if not word:
        return None
    word = word.lower()
    return "matin" if word == "matin" else "soir" if word == "soir" else "apres_midi"


def _timing(text: str) -> tuple[str | None, str | None, str | None, str]:
    """(jour, moment, échéance, texte sans le jour ni le moment)."""
    if deadline := DEADLINE.search(text):
        limit = deadline.group(1).lower()
        return None, None, "samedi" if limit.startswith("week") else limit, text
    if EARLY.search(text):
        return None, None, "jeudi", text  # du lundi au mercredi
    if not (when := WHEN.search(text)):
        return None, None, None, text
    day = (when.group("jour") or "").lower() or None
    if day and day.startswith("week"):
        day = "samedi"
    moment = _moment(when.group("moment1") or when.group("moment2"))
    return day, moment, None, text[:when.start()] + text[when.end():]


def requested_tasks(message: str, is_leisure=lambda text: False) -> list[dict]:
    """
    [{"nom", "duree", "jour", "moment", "avant"}] ; jour, moment et avant valent
    None s'ils ne sont pas dits. `is_leisure` écarte par exemple un titre de la
    bibliothèque ("je dois finir Outer Wilds").
    """
    tasks = []
    for trigger in TRIGGER.finditer(message):
        rest = message[trigger.end():]
        end = END.search(rest)
        text = rest[:end.start() if end else len(rest)].strip()

        duration = DEFAULT_MINUTES
        if found := DURATION.search(text):
            amount, unit, extra = found.groups()
            duration = int(amount) * 60 + int(extra or 0) if unit.lower().startswith("h") else int(amount)
            text = text[:found.start()] + text[found.end():]
        if CLOCK.search(text):
            continue  # un rendez-vous
        if not trigger.group("que") and not INFINITIVE.match(text):
            continue  # "il faut du temps"
        if BACK_REFERENCE.match(text):
            continue  # "je dois le faire avant..." précise la tâche d'avant
        if OTHER_ACTIVITY.search(text) or skill_match.TRIGGER.search(text) or is_leisure(text):
            continue

        day, moment, deadline, text = _timing(text)
        if end and not (day or moment or deadline):
            following = SENTENCE_END.split(rest[end.end():].lstrip(" .;!?,\n"))[0]
            if FOLLOW_UP.match(following):
                day, moment, deadline, _ = _timing(following)
        name = re.sub(r"\s*\bcette semaine\b", "", text, flags=re.IGNORECASE).strip(" :-")
        if not name:
            continue
        tasks.append({
            "nom": (name[0].upper() + name[1:])[:200],
            "duree": min(max(duration, 15), 8 * 60),
            "jour": day,
            "moment": moment,
            "avant": deadline,
        })
    return tasks
