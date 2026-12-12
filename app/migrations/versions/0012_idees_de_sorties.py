"""idées de sorties"""
from alembic import op
import sqlalchemy as sa


revision = '0012'
down_revision = '0011'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('outing_ideas',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('planning_id', sa.Integer(), nullable=True),
        sa.Column('source_id', sa.String(length=50), nullable=False),
        sa.Column('nom', sa.String(length=200), nullable=False),
        sa.Column('pourquoi', sa.Text(), nullable=True),
        sa.Column('evenement', sa.Text(), nullable=False),
        sa.Column('statut', sa.String(length=20), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(['planning_id'], ['generated_plannings.id'], ondelete='SET NULL'),
        sa.PrimaryKeyConstraint('id'),
    )
    with op.batch_alter_table('outing_ideas', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_outing_ideas_id'), ['id'], unique=False)


def downgrade() -> None:
    with op.batch_alter_table('outing_ideas', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_outing_ideas_id'))
    op.drop_table('outing_ideas')
