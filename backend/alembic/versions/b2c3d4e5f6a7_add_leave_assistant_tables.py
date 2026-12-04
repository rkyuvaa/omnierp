"""add leave assistant and regularization tables

Revision ID: b2c3d4e5f6a7
Revises: a1b2c3d4e5f6
Create Date: 2026-12-04 14:25:00.000000

"""
from typing import Sequence, Union
from alembic import op
import sqlalchemy as sa


revision: str = "b2c3d4e5f6a7"
down_revision: Union[str, None] = "a1b2c3d4e5f6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "hr_leave_policy_documents",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("version", sa.String(length=50), nullable=False),
        sa.Column("effective_date", sa.Date(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=True),
        sa.Column("source_filename", sa.String(length=255), nullable=True),
        sa.Column("raw_content", sa.Text(), nullable=False),
        sa.Column("created_by_user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=True),
    )
    op.create_index("ix_hr_leave_policy_documents_is_active", "hr_leave_policy_documents", ["is_active"])

    op.create_table(
        "hr_leave_policy_chunks",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("policy_id", sa.Integer(), sa.ForeignKey("hr_leave_policy_documents.id", ondelete="CASCADE")),
        sa.Column("section_ref", sa.String(length=100), nullable=False),
        sa.Column("heading", sa.String(length=255), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("chunk_index", sa.Integer(), nullable=True),
    )
    op.create_index("ix_hr_leave_policy_chunks_policy_id", "hr_leave_policy_chunks", ["policy_id"])

    op.create_table(
        "hr_leave_assistant_sessions",
        sa.Column("id", sa.String(length=64), primary_key=True),
        sa.Column("employee_id", sa.Integer(), sa.ForeignKey("hr_employees.id"), nullable=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("session_type", sa.String(length=30), nullable=True),
        sa.Column("title", sa.String(length=200), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=True),
    )
    op.create_index("ix_hr_leave_assistant_sessions_employee_id", "hr_leave_assistant_sessions", ["employee_id"])
    op.create_index("ix_hr_leave_assistant_sessions_user_id", "hr_leave_assistant_sessions", ["user_id"])

    op.create_table(
        "hr_leave_assistant_messages",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("session_id", sa.String(length=64), sa.ForeignKey("hr_leave_assistant_sessions.id", ondelete="CASCADE")),
        sa.Column("role", sa.String(length=20), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("structured_payload", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=True),
    )
    op.create_index("ix_hr_leave_assistant_messages_session_id", "hr_leave_assistant_messages", ["session_id"])

    op.create_table(
        "hr_leave_assistant_audits",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("session_id", sa.String(length=64), nullable=True),
        sa.Column("employee_id", sa.Integer(), sa.ForeignKey("hr_employees.id"), nullable=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("action_type", sa.String(length=40), nullable=False),
        sa.Column("request_payload", sa.JSON(), nullable=True),
        sa.Column("preview_result", sa.JSON(), nullable=True),
        sa.Column("policy_version", sa.String(length=50), nullable=True),
        sa.Column("policy_sections", sa.JSON(), nullable=True),
        sa.Column("advice_shown", sa.Text(), nullable=True),
        sa.Column("confirmation_status", sa.String(length=30), nullable=True),
        sa.Column("leave_request_id", sa.Integer(), sa.ForeignKey("hr_leave_requests.id"), nullable=True),
        sa.Column("onduty_request_id", sa.Integer(), sa.ForeignKey("hr_onduty_requests.id"), nullable=True),
        sa.Column("idempotency_key", sa.String(length=64), nullable=True, unique=True),
        sa.Column("error_detail", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=True),
    )
    op.create_index("ix_hr_leave_assistant_audits_session_id", "hr_leave_assistant_audits", ["session_id"])
    op.create_index("ix_hr_leave_assistant_audits_employee_id", "hr_leave_assistant_audits", ["employee_id"])
    op.create_index("ix_hr_leave_assistant_audits_action_type", "hr_leave_assistant_audits", ["action_type"])
    op.create_index("ix_hr_leave_assistant_audits_idempotency_key", "hr_leave_assistant_audits", ["idempotency_key"], unique=True)

    op.create_table(
        "hr_regularization_nudges",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("employee_id", sa.Integer(), sa.ForeignKey("hr_employees.id"), nullable=False),
        sa.Column("period_key", sa.String(length=32), nullable=False),
        sa.Column("absent_dates", sa.JSON(), nullable=True),
        sa.Column("suggested_balances", sa.JSON(), nullable=True),
        sa.Column("status", sa.String(length=30), nullable=True),
        sa.Column("session_id", sa.String(length=64), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=True),
        sa.Column("resolved_at", sa.DateTime(), nullable=True),
    )
    op.create_index("ix_hr_regularization_nudges_employee_id", "hr_regularization_nudges", ["employee_id"])
    op.create_index("ix_hr_regularization_nudges_period_key", "hr_regularization_nudges", ["period_key"])
    op.create_index("ix_hr_regularization_nudges_status", "hr_regularization_nudges", ["status"])


def downgrade() -> None:
    op.drop_table("hr_regularization_nudges")
    op.drop_table("hr_leave_assistant_audits")
    op.drop_table("hr_leave_assistant_messages")
    op.drop_table("hr_leave_assistant_sessions")
    op.drop_table("hr_leave_policy_chunks")
    op.drop_table("hr_leave_policy_documents")
