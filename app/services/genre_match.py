"""
Repère dans un message un genre de jeu demandé ("un platformer 3D"), d'après les
genres de la bibliothèque (importés de Ludodex), sans passer par l'IA.
"""
import re

from app.services.title_match import CLAUSE_END, NEGATION, plain

# Le genre n'est cherché que dans une phrase qui parle de jouer.
GAMING = re.compile(r"\b(jouer|joue|rejouer|jeu|jeux)\b")
# Ce qu'on dit en français -> le mot employé par les boutiques
FRENCH = {
    "plateforme": "platformer", "plateformes": "platformer", "plateformer": "platformer",
    "horreur": "horror", "aventure": "adventure", "reflexion": "puzzle", "strategie": "strategy",
    "tir": "shooter", "course": "racing", "combat": "fighting", "coop": "co op",
    "cooperatif": "co op", "enquete": "mystery", "gestion": "management", "infiltration": "stealth",
}
# Trop vagues pour désigner une envie
IGNORED = {"singleplayer", "multiplayer", "free to play", "indie"}


def split_genres(genres: str | None) -> list[str]:
    return [g.strip() for g in (genres or "").split(",") if g.strip()]


def requested_genres(message: str, games: list) -> list[str]:
    """
    Les genres demandés, parmi ceux des jeux de la bibliothèque. L'ordre des mots
    est libre ("platformer 3D" = "3D Platformer"), et le plus précis l'emporte :
    "3D Platformer" rend inutiles "Platformer" et "3D".
    """
    vocabulary = {}  # mots du genre -> nom affiché
    for game in games:
        for genre in split_genres(game.genres):
            words = frozenset(plain(genre).split())
            if words and plain(genre) not in IGNORED:
                vocabulary.setdefault(words, genre)

    found: set[frozenset] = set()
    for clause in CLAUSE_END.split(message):
        text = plain(clause or "")
        if not GAMING.search(text) or NEGATION.search(text):
            continue
        said = set(text.split())
        said |= {w for word in said if word in FRENCH for w in FRENCH[word].split()}
        found |= {words for words in vocabulary if words <= said}
    return sorted(vocabulary[words] for words in found if not any(words < other for other in found))


def games_matching(games: list, genres: list[str]) -> list:
    """Les jeux qui ont tous les genres demandés."""
    wanted = {plain(g) for g in genres}
    return [g for g in games if wanted <= {plain(x) for x in split_genres(g.genres)}]
