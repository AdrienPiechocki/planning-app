"""
Tes dépôts GitHub, pour proposer des améliorations à tes projets.

GitHub ne reçoit que ton nom d'utilisateur et le nom des dépôts consultés (et le
jeton, s'il est configuré) ; leur contenu n'est transmis qu'à Ollama.
"""
import re

import httpx
from sqlalchemy.orm import Session

from app import models
from app.config import settings

API_URL = "https://api.github.com"
KEY = "github_compte"
README_LENGTH = 2500  # de quoi comprendre le projet, sans noyer un petit modèle


class GitHubError(Exception):
    """GitHub est injoignable ou répond une erreur."""


def clean_user(text: str) -> str:
    """Le nom d'utilisateur, saisi seul ou dans l'adresse du profil ; "" s'il est invalide."""
    name = re.sub(r"^(https?://)?(www\.)?github\.com/|^@", "", text.strip()).split("/")[0]
    return name if re.fullmatch(r"[A-Za-z0-9-]{1,39}", name) else ""


def get_user(db: Session) -> str:
    setting = db.get(models.Setting, KEY)
    return setting.valeur if setting else ""


def save_user(db: Session, text: str) -> None:
    db.merge(models.Setting(cle=KEY, valeur=clean_user(text)))
    db.commit()


def _get(path: str, params: dict | None = None, raw: bool = False):
    headers = {"Accept": f"application/vnd.github.{'raw+json' if raw else 'json'}", "User-Agent": "planning-app"}
    if settings.github_token:
        headers["Authorization"] = f"Bearer {settings.github_token}"
    try:
        response = httpx.get(f"{API_URL}{path}", params=params, headers=headers, timeout=20)
        response.raise_for_status()
        return response.text if raw else response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise GitHubError(f"GitHub indisponible : {exc}") from exc


def _optional(path: str, params: dict | None = None, raw: bool = False):
    """Un README ou des issues absents n'empêchent pas de proposer une amélioration."""
    try:
        return _get(path, params, raw)
    except GitHubError:
        return "" if raw else []


def list_repos(user: str) -> list[dict]:
    """
    Tes dépôts, les derniers modifiés d'abord, sans les forks ni les archives.
    Avec un jeton, les dépôts privés en font partie.
    """
    params = {"sort": "pushed", "per_page": 100}
    if settings.github_token:
        data = _get("/user/repos", {**params, "affiliation": "owner"})
    else:
        data = _get(f"/users/{user}/repos", params)
    return [
        {
            "nom": r["name"], "chemin": r["full_name"], "url": r["html_url"],
            "description": r.get("description") or "", "langage": r.get("language") or "",
        }
        for r in data
        if not (r.get("fork") or r.get("archived")) and r["owner"]["login"].lower() == user.lower()
    ]


def details(repo: dict) -> dict:
    """Le dépôt avec son README, ses fichiers et ses issues ouvertes."""
    base = f"/repos/{repo['chemin']}"
    issues = _optional(f"{base}/issues", {"state": "open", "per_page": 15})
    return {
        **repo,
        "readme": _optional(f"{base}/readme", raw=True)[:README_LENGTH],
        "fichiers": [f["name"] for f in _optional(f"{base}/contents")][:40],
        # L'API range les pull requests parmi les issues.
        "issues": [i["title"] for i in issues if "pull_request" not in i][:10],
    }
