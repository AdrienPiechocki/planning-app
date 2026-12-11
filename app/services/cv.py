"""
Extraction des compétences d'un CV par l'IA locale.

Le CV n'est ni enregistré ni envoyé ailleurs qu'à Ollama.
"""
import io
import json

from pypdf import PdfReader

from app.services import ai

MAX_CHARS = 12_000  # de quoi tenir dans la fenêtre de contexte
LEVELS = ["débutant", "intermédiaire", "avancé"]
SCHEMA = {
    "type": "object",
    "properties": {
        "competences": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"nom": {"type": "string"}, "niveau": {"type": "string", "enum": LEVELS}},
                "required": ["nom", "niveau"],
            },
        },
    },
    "required": ["competences"],
}
SYSTEM_PROMPT = """Tu extrais d'un CV les compétences techniques utiles pour choisir des projets de \
développement personnels : langages, frameworks, outils, bases de données, domaines techniques.
Ignore les qualités personnelles, les langues parlées, les loisirs et les coordonnées.
Un nom court par compétence (ex: "Python", "Docker"), sans doublon, et uniquement ce qui figure dans le CV.
Estime le niveau d'après l'expérience décrite : "débutant", "intermédiaire" ou "avancé".
Réponds avec un objet JSON {"competences": [{"nom": ..., "niveau": ...}]}."""


class CVError(Exception):
    """Le fichier ne contient pas de texte exploitable."""


def extract_text(filename: str, content: bytes) -> str:
    if filename.lower().endswith(".pdf"):
        try:
            text = "\n".join(page.extract_text() or "" for page in PdfReader(io.BytesIO(content)).pages)
        except Exception as exc:  # pypdf lève des erreurs très variées sur un fichier abîmé
            raise CVError("Ce PDF est illisible.") from exc
    elif filename.lower().endswith((".txt", ".md")):
        text = content.decode("utf-8", errors="replace")
    else:
        raise CVError("Format non pris en charge : envoie un PDF, un .txt ou un .md.")
    if not text.strip():
        raise CVError("Aucun texte trouvé (un CV scanné en image ne peut pas être lu).")
    return text[:MAX_CHARS]


def extract_skills(text: str) -> list[dict]:
    """Lève `ai.OllamaError` si l'IA ne répond pas correctement."""
    raw = ai.call_ollama(SYSTEM_PROMPT, f"CV :\n{text}", SCHEMA)
    try:
        items = json.loads(raw)["competences"]
        skills = {}
        for item in items:
            name = str(item["nom"]).strip()[:150]
            if name:
                level = item.get("niveau") if item.get("niveau") in LEVELS else None
                skills.setdefault(name.casefold(), {"nom": name, "niveau": level})
    except (json.JSONDecodeError, KeyError, TypeError, AttributeError) as exc:
        raise ai.OllamaError("Réponse de l'IA inexploitable.") from exc
    return list(skills.values())
