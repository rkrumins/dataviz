"""merge the AI assistant line and the main head; Playground members may use the assistant

20261121_1000_ai_assistant was pushed on claude/ai-natural-language-graph-eaa8pu off
20261119_1500_merge_view_members, the parent main's 20261120_1000_playground took too, and
environments deployed from the branch may have run it. Kept with its parent, so its
alembic_version names a revision main has; this joins that line with main's.

It also grants ``workspace:ai:use`` to the Playground member role, as it is granted to every
built-in role that reads data sources. The AI migration can't: on a database that runs it before
20261120_1000_playground, the role doesn't exist yet.

Revision ID: 20261212_1000_merge_ai
Revises: 20261210_1000_gv_import_notices, 20261121_1000_ai_assistant
Create Date: 2026-12-12 10:00:00+00:00

"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = '20261212_1000_merge_ai'
down_revision: Union[str, None] = ('20261210_1000_gv_import_notices', '20261121_1000_ai_assistant')
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


_ROLE_PERMISSIONS: list[tuple[str, str]] = [("workspace_playground_member", "workspace:ai:use")]


def upgrade() -> None:
    conn = op.get_bind()
    for role_name, perm_id in _ROLE_PERMISSIONS:
        conn.execute(
            sa.text(
                """
                INSERT INTO role_permissions (role_name, permission_id)
                VALUES (:role_name, :permission_id)
                ON CONFLICT (role_name, permission_id) DO NOTHING
                """
            ),
            {"role_name": role_name, "permission_id": perm_id},
        )


def downgrade() -> None:
    conn = op.get_bind()
    for role_name, perm_id in _ROLE_PERMISSIONS:
        conn.execute(
            sa.text("DELETE FROM role_permissions WHERE role_name = :role AND permission_id = :perm"),
            {"role": role_name, "perm": perm_id},
        )
