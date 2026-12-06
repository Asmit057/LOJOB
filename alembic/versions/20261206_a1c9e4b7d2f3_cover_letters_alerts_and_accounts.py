"""cover letters, job alerts (email/WhatsApp) and account basics

Revision ID: a1c9e4b7d2f3
Revises: 17347f9437a7
Create Date: 2026-12-06 10:00:00
"""
import uuid
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = 'a1c9e4b7d2f3'
down_revision: str | None = '17347f9437a7'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


WORKDAY_SEEDS = [
    ("NVIDIA", "nvidia.wd5/NVIDIAExternalCareerSite"), ("Salesforce", "salesforce.wd12/External_Career_Site"),
    ("Cisco", "cisco.wd5/Cisco_Careers"), ("Intel", "intel.wd1/External"), ("Adobe", "adobe.wd5/external_experienced"),
    ("Mastercard", "mastercard.wd1/CorporateCareers"), ("HP", "hp.wd5/ExternalCareerSite"), ("PayPal", "paypal.wd1/jobs"),
]


def upgrade() -> None:
    op.add_column('users', sa.Column('email_verified_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('users', sa.Column('terms_accepted_at', sa.DateTime(timezone=True), nullable=True))
    op.add_column('users', sa.Column('token_version', sa.Integer(), server_default='0', nullable=False))

    op.add_column('job_matches', sa.Column('cover_letter', sa.Text(), nullable=True))
    op.add_column('job_matches', sa.Column('cover_letter_method', sa.String(length=40), nullable=True))
    op.add_column('job_matches', sa.Column('cover_letter_hash', sa.String(length=64), nullable=True))
    op.add_column('job_matches', sa.Column('alerted_at', sa.DateTime(timezone=True), nullable=True))

    op.add_column('user_job_settings', sa.Column('cover_letter_enabled', sa.Boolean(), server_default=sa.true(),
                                                 nullable=False))
    op.add_column('user_job_settings', sa.Column('smart_answers_enabled', sa.Boolean(), server_default=sa.true(),
                                                 nullable=False))

    op.create_table(
        'whatsapp_integrations',
        sa.Column('user_id', sa.Uuid(), nullable=False),
        sa.Column('phone', sa.Text(), nullable=False),
        sa.Column('api_key', sa.Text(), nullable=False),
        sa.Column('enabled', sa.Boolean(), nullable=False),
        sa.Column('last_sent_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('last_error', sa.String(length=500), nullable=True),
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.ForeignKeyConstraint(['user_id'], ['users.id'], name=op.f('fk_whatsapp_integrations_user_id_users'),
                                ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id', name=op.f('pk_whatsapp_integrations')),
    )
    op.create_index(op.f('ix_whatsapp_integrations_user_id'), 'whatsapp_integrations', ['user_id'], unique=True)

    # Existing accounts also get the new Workday starter companies (new accounts get them at sign-up).
    bind = op.get_bind()
    companies = sa.table('tracked_companies', sa.column('id', sa.Uuid()), sa.column('user_id', sa.Uuid()),
                         sa.column('name', sa.String()), sa.column('ats_type', sa.String()),
                         sa.column('board_token', sa.String()), sa.column('enabled', sa.Boolean()),
                         sa.column('is_seeded', sa.Boolean()), sa.column('status', sa.String()))
    existing = {(r.user_id, r.board_token) for r in bind.execute(sa.text(
        "SELECT user_id, board_token FROM tracked_companies WHERE ats_type = 'workday'"))}
    rows = [{"id": uuid.uuid4(), "user_id": uid, "name": name, "ats_type": "workday", "board_token": token,
             "enabled": True, "is_seeded": True, "status": "UNCHECKED"}
            for (uid,) in bind.execute(sa.text("SELECT id FROM users"))
            for name, token in WORKDAY_SEEDS if (uid, token) not in existing]
    if rows:
        op.bulk_insert(companies, rows)


def downgrade() -> None:
    op.execute("DELETE FROM tracked_companies WHERE ats_type = 'workday' AND is_seeded")
    op.drop_index(op.f('ix_whatsapp_integrations_user_id'), table_name='whatsapp_integrations')
    op.drop_table('whatsapp_integrations')
    op.drop_column('user_job_settings', 'smart_answers_enabled')
    op.drop_column('user_job_settings', 'cover_letter_enabled')
    op.drop_column('job_matches', 'alerted_at')
    op.drop_column('job_matches', 'cover_letter_hash')
    op.drop_column('job_matches', 'cover_letter_method')
    op.drop_column('job_matches', 'cover_letter')
    op.drop_column('users', 'token_version')
    op.drop_column('users', 'terms_accepted_at')
    op.drop_column('users', 'email_verified_at')
