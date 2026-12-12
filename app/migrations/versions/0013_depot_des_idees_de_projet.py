"""dépôt GitHub des idées de projet"""
from alembic import op
import sqlalchemy as sa


revision = '0013'
down_revision = '0012'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('project_ideas', schema=None) as batch_op:
        batch_op.add_column(sa.Column('url', sa.String(length=1000), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('project_ideas', schema=None) as batch_op:
        batch_op.drop_column('url')
