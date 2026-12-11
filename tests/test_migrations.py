"""Les migrations produisent le schéma des modèles et conservent les données existantes."""
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import create_engine, text

from app.database import Base
from app.migrate import run_migrations


def test_fresh_database_matches_models(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path}/neuve.db")
    run_migrations(engine)
    run_migrations(engine)  # un second démarrage ne change rien

    with engine.connect() as connection:
        assert compare_metadata(MigrationContext.configure(connection), Base.metadata) == []


def test_database_created_before_alembic_is_upgraded(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path}/ancienne.db")
    run_migrations(engine, "0001")
    with engine.begin() as connection:
        connection.execute(text("DROP TABLE alembic_version"))
        connection.execute(text("INSERT INTO weekly_inputs (semaine_du) VALUES ('2027-01-04')"))

    run_migrations(engine)

    with engine.connect() as connection:
        assert connection.execute(text("SELECT inclure_weekend FROM weekly_inputs")).scalar_one() == 0
        assert compare_metadata(MigrationContext.configure(connection), Base.metadata) == []
