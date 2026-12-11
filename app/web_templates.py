import re
from pathlib import Path

from fastapi.templating import Jinja2Templates
from markupsafe import Markup, escape

templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))


URL = re.compile(r"(https?://[^\s<>\"]+)")


def short_links(text: str) -> Markup:
    """Remplace chaque adresse d'un texte par un lien « Ouvrir ↗ » (le reste est échappé)."""
    parts = URL.split(text or "")
    link = Markup('<a href="{}" target="_blank" rel="noopener" title="{}">Ouvrir ↗</a>')
    return Markup("").join(link.format(part, part) if i % 2 else escape(part) for i, part in enumerate(parts))


templates.env.filters["short_links"] = short_links
