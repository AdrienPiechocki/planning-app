from alembic import context

from app import models  # noqa: F401  (enregistre les tables dans Base.metadata)
from app.database import Base, engine


def _run(connection):
    context.configure(connection=connection, target_metadata=Base.metadata, render_as_batch=True)
    with context.begin_transaction():
        context.run_migrations()


# Connexion fournie par app/migrate.py ; sinon (ligne de commande) on en ouvre une.
connection = context.config.attributes.get("connection")
if connection is not None:
    _run(connection)
else:
    with engine.connect() as new_connection:
        _run(new_connection)
