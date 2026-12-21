"""Adiciona coluna cpf em retiradas

Revision ID: 5b59a54006f7
Revises: d64dc3810018
Create Date: 2026-12-21 16:20:02.465606

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '5b59a54006f7'
down_revision: Union[str, Sequence[str], None] = 'd64dc3810018'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    pass


def downgrade() -> None:
    """Downgrade schema."""
    pass
