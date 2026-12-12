"""durées maximales par jour"""
from alembic import op
import sqlalchemy as sa


revision = '0014'
down_revision = '0013'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('weekly_inputs', schema=None) as batch_op:
        batch_op.add_column(sa.Column('limites', sa.Text(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('weekly_inputs', schema=None) as batch_op:
        batch_op.drop_column('limites')
