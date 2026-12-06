"""apply on Greenhouse's embeddable form, not the company's careers page

Revision ID: c3f8a2e6d4b1
Revises: a1c9e4b7d2f3
Create Date: 2026-12-06 16:00:00
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = 'c3f8a2e6d4b1'
down_revision: str | None = 'a1c9e4b7d2f3'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

EMBED = "https://job-boards.greenhouse.io/embed/job_app?for={board}&token={job_id}"


def upgrade() -> None:
    bind = op.get_bind()
    jobs = sa.table('jobs', sa.column('id', sa.Uuid()), sa.column('source_key', sa.String()),
                    sa.column('external_id', sa.String()), sa.column('apply_url', sa.Text()))
    rows = bind.execute(sa.select(jobs.c.id, jobs.c.external_id).where(jobs.c.source_key == 'greenhouse')).all()
    for job_id, external_id in rows:
        board, _, gh_id = (external_id or "").partition(":")
        if board and gh_id:
            bind.execute(jobs.update().where(jobs.c.id == job_id)
                         .values(apply_url=EMBED.format(board=board, job_id=gh_id)))


def downgrade() -> None:
    # The old links (company careers pages) are restored by the next job search.
    pass
