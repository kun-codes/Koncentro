"""add app_platform to blocklist_apps table

Revision ID: b2d64f0a9c31
Revises: 8341f3fe59da
Create Date: 2026-12-14 18:15:50.123456

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = 'b2d64f0a9c31'
down_revision: Union[str, None] = '8341f3fe59da'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # its fine to delete the entries as app blocking is not released yet
    blocklist_apps = sa.table("blocklist_apps")
    op.execute(blocklist_apps.delete())
    with op.batch_alter_table('blocklist_apps', schema=None) as batch_op:
        batch_op.add_column(
            sa.Column('app_platform', sa.Enum('LINUX', 'WINDOWS', 'MACOS', name='platformtype'), nullable=False)
        )


def downgrade() -> None:
    with op.batch_alter_table('blocklist_apps', schema=None) as batch_op:
        batch_op.drop_column('app_platform')
