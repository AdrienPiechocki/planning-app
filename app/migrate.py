"""
Mise à jour du schéma de la base au démarrage, avec Alembic.

Les bases créées avant l'arrivée d'Alembic (tables présentes, pas de table
`alembic_version`) sont marquées comme étant à la révision initiale, puis
mises à jour normalement : les données sont conservées.
"""
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import inspect
from sqlalchemy.engine import Engine

INITIAL_REVISION = "0001"


def run_migrations(engine: Engine, revision: str = "head") -> None:
    config = Config()
    config.set_main_option("script_location", str(Path(__file__).parent / "migrations"))
    with engine.begin() as connection:
        config.attributes["connection"] = connection
        tables = set(inspect(connection).get_table_names())
        if "weekly_inputs" in tables and "alembic_version" not in tables:
            command.stamp(config, INITIAL_REVISION)
        command.upgrade(config, revision)
