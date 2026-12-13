"""
Configuration centralisée de l'application.
Toutes les valeurs sensibles/variables (URLs, identifiants) sont lues
depuis des variables d'environnement (.env) et jamais codées en dur.
"""
from pydantic_settings import BaseSettings
from pydantic import Field


class Settings(BaseSettings):
    # Base de données
    database_url: str = "sqlite:///./planning.db"

    # Noms et adresses acceptés dans l'URL ("planning-relais" : test d'état du dashboard)
    allowed_hosts: str = "planning.adrien-dev.fr,planning-relais,planning-app,100.89.199.95,localhost,127.0.0.1"

    # Nextcloud (sync Calendar)
    nextcloud_url: str = Field(default="", description="URL de base de ton Nextcloud, ex: https://cloud.example.com")
    nextcloud_username: str = Field(default="", description="Nom d'utilisateur Nextcloud")
    nextcloud_app_password: str = Field(default="", description="Mot de passe d'application Nextcloud (pas ton mdp principal)")
    nextcloud_calendar_name: str = Field(default="planning", description="Nom de l'agenda cible sur Nextcloud")

    # Ollama (utilisé plus tard pour la génération)
    ollama_base_url: str = "http://localhost:11434"
    ollama_model: str = "gemma3n"
    # Modèle qui rédige (projets, séances, sorties) ; vide = le même que ci-dessus
    ollama_writer_model: str = ""
    ollama_timeout_seconds: int = 600  # un gros modèle sur CPU peut être très lent

    # Jeton GitHub facultatif, pour que les améliorations portent aussi sur les dépôts privés
    github_token: str = ""

    # Base de Ludodex, pour l'import en un clic quand l'app tourne sur la même machine
    ludodex_db_path: str = "~/.local/share/ludodex/games.db"
    # Relit cette base à chaque changement, sans import à la main
    ludodex_sync: bool = True

    # Plage horaire à remplir et pauses fixes à respecter (recherche/dev/loisir)
    day_start_time: str = "10:00"
    day_end_time: str = "22:30"
    # Pauses (repas, coupures) : "début-fin", ou un début seul de la durée ci-dessous
    pause_times: str = "12:30-13:30,16:00-16:30,20:00-21:00"
    pause_duration_minutes: int = 30

    class Config:
        env_file = ".env"
        env_file_encoding = "utf-8"


settings = Settings()
