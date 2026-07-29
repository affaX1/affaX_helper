"""Verification Cases §13, уведомления §23, ключи идемпотентности §25.1.

DDL записан явно, а не собран из `Base.metadata` — см. основание в 0006.
Проверки `has_table` нужны из-за устройства ревизии 0001
(packages/db/migrations/helpers).

Revision ID: 0008
Revises: 0007
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from packages.db.migrations.helpers import create_index_if_missing, has_table

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels = None
depends_on = None

TABLES = (
    "verification_case",
    "verification_check",
    "verification_snapshot",
    "verification_event",
    "idempotency_key",
    "notification",
)


def upgrade() -> None:
    if not has_table("verification_case"):
        op.create_table(
            "verification_case",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "account_id",
                sa.Integer(),
                sa.ForeignKey("developer_account.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("attempt_number", sa.Integer(), nullable=False),
            sa.Column(
                "verification_type",
                sa.Enum(
                    "identity", "business", "address", "payments_profile", "phone", "duns",
                    "combined", "other",
                    name="verificationtype",
                ),
                nullable=False,
            ),
            sa.Column("request_reason", sa.Text(), nullable=True),
            sa.Column("started_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("responded_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column(
                "person_id",
                sa.Integer(),
                sa.ForeignKey("person.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column(
                "company_id",
                sa.Integer(),
                sa.ForeignKey("company.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column(
                "phone_id",
                sa.Integer(),
                sa.ForeignKey("phone.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column(
                "payment_method_id",
                sa.Integer(),
                sa.ForeignKey("payment_method.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column(
                "status",
                sa.Enum(
                    "draft", "checks_failed", "ready", "submitted", "responded", "cancelled",
                    name="verificationstatus",
                ),
                nullable=False,
            ),
            sa.Column(
                "outcome",
                sa.Enum(
                    "pending", "approved", "rejected", "more_info_requested", "no_response",
                    "cancelled",
                    name="verificationoutcome",
                ),
                nullable=False,
            ),
            sa.Column("google_response_text", sa.Text(), nullable=True),
            sa.Column(
                "rejection_reason",
                sa.Enum(
                    "identity_data_mismatch", "company_data_mismatch", "address_mismatch",
                    "invalid_or_expired_document", "unreadable_document", "incomplete_document",
                    "representative_authority_not_confirmed", "payments_profile_mismatch",
                    "duns_mismatch", "duplicate_or_inconsistent_information",
                    "policy_or_high_risk_review", "unknown_other",
                    name="rejectionreason",
                ),
                nullable=True,
            ),
            sa.Column("internal_analysis", sa.Text(), nullable=True),
            sa.Column("recommended_next_action", sa.Text(), nullable=True),
            sa.Column(
                "responsible_id",
                sa.Integer(),
                sa.ForeignKey("app_user.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("manual_confirmations", sa.JSON(), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.UniqueConstraint("account_id", "attempt_number", name="uq_verification_attempt"),
        )
    create_index_if_missing("ix_verification_case_account_id", "verification_case", ["account_id"])
    create_index_if_missing("ix_verification_case_status", "verification_case", ["status"])
    create_index_if_missing("ix_verification_account_status", "verification_case", ["account_id", "status"])
    create_index_if_missing(
        "ix_verification_outcome_reason",
        "verification_case",
        ["outcome", "rejection_reason"],
    )
    create_index_if_missing(
        "ix_verification_case_rejection_reason",
        "verification_case",
        ["rejection_reason"],
    )
    create_index_if_missing("ix_verification_case_outcome", "verification_case", ["outcome"])

    if not has_table("verification_check"):
        op.create_table(
            "verification_check",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "case_id",
                sa.Integer(),
                sa.ForeignKey("verification_case.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("code", sa.String(64), nullable=False),
            sa.Column("level", sa.String(16), nullable=False),
            sa.Column("verdict", sa.String(20), nullable=False),
            sa.Column("message", sa.Text(), nullable=False),
            sa.Column("field", sa.String(64), nullable=True),
            sa.Column("ran_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        )
    create_index_if_missing("ix_verification_check_case_id", "verification_check", ["case_id"])

    if not has_table("verification_snapshot"):
        op.create_table(
            "verification_snapshot",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "case_id",
                sa.Integer(),
                sa.ForeignKey("verification_case.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("payload", sa.JSON(), nullable=False),
            sa.Column("payload_sha256", sa.String(64), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column(
                "created_by_id",
                sa.Integer(),
                sa.ForeignKey("app_user.id", ondelete="SET NULL"),
                nullable=True,
            ),
        )
    create_index_if_missing(
        "ix_verification_snapshot_case_id",
        "verification_snapshot",
        ["case_id"],
        unique=True,
    )

    if not has_table("verification_event"):
        op.create_table(
            "verification_event",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "case_id",
                sa.Integer(),
                sa.ForeignKey("verification_case.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("event_type", sa.String(64), nullable=False),
            sa.Column("payload", sa.JSON(), nullable=False),
            sa.Column(
                "actor_id",
                sa.Integer(),
                sa.ForeignKey("app_user.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("correlation_id", sa.String(36), nullable=True),
            sa.Column("ts", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        )
    create_index_if_missing("ix_verification_event_ts", "verification_event", ["ts"])
    create_index_if_missing("ix_verification_event_case_id", "verification_event", ["case_id"])

    if not has_table("idempotency_key"):
        op.create_table(
            "idempotency_key",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("key", sa.String(128), nullable=False),
            sa.Column("endpoint", sa.String(200), nullable=False),
            sa.Column(
                "user_id",
                sa.Integer(),
                sa.ForeignKey("app_user.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("request_fingerprint", sa.String(64), nullable=False),
            sa.Column("response_status", sa.Integer(), nullable=False),
            sa.Column("response_body", sa.JSON(), nullable=False),
            sa.Column("completed", sa.Boolean(), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.UniqueConstraint("key", "endpoint", name="uq_idempotency_key_endpoint"),
        )
    create_index_if_missing("ix_idempotency_key_created_at", "idempotency_key", ["created_at"])

    if not has_table("notification"):
        op.create_table(
            "notification",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "kind",
                sa.Enum(
                    "document_expiring", "verification_waiting_too_long", "verification_result",
                    "build_finished", "build_failed", "publishing_submitted",
                    "publishing_rejected", "critical_mismatch", "new_login",
                    "sensitive_document_access",
                    name="notificationkind",
                ),
                nullable=False,
            ),
            sa.Column(
                "channel",
                sa.Enum("telegram", "in_app", "email", name="notificationchannel"),
                nullable=False,
            ),
            sa.Column(
                "status",
                sa.Enum("pending", "sent", "failed", "skipped", name="notificationstatus"),
                nullable=False,
            ),
            sa.Column(
                "recipient_user_id",
                sa.Integer(),
                sa.ForeignKey("app_user.id", ondelete="CASCADE"),
                nullable=True,
            ),
            sa.Column("title", sa.String(200), nullable=False),
            sa.Column("body", sa.Text(), nullable=False),
            sa.Column("entity_type", sa.String(64), nullable=True),
            sa.Column("entity_id", sa.Integer(), nullable=True),
            sa.Column("payload", sa.JSON(), nullable=False),
            sa.Column("attempts", sa.Integer(), nullable=False),
            sa.Column("last_error", sa.String(300), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("read_at", sa.DateTime(timezone=True), nullable=True),
        )
    create_index_if_missing("ix_notification_status_created", "notification", ["status", "created_at"])
    create_index_if_missing("ix_notification_created_at", "notification", ["created_at"])
    create_index_if_missing("ix_notification_status", "notification", ["status"])


def downgrade() -> None:
    for name in reversed(TABLES):
        if has_table(name):
            op.drop_table(name)
