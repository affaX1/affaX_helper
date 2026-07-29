"""Applications §14–§16, Publishing §17, Expenses §20.

DDL записан явно — основание то же, что в 0006. Дополнительно к таблицам
добавляются поля §15.2 в `job` и §15.4 в `artifact`: расширять существующие
таблицы, а не заводить параллельные, — иначе действующий конвейер сборки
писал бы в одну, а отчёты читали другую.

Revision ID: 0009
Revises: 0008
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from packages.db.migrations.helpers import (
    add_column_if_missing,
    create_index_if_missing,
    has_column,
    has_index,
    has_table,
)

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels = None
depends_on = None

TABLES = (
    "application",
    "application_version",
    "application_localization",
    "application_declaration",
    "application_store_asset",
    "signing_key",
    "build_check",
    "expense",
    "publishing_case",
    "publishing_check",
    "publishing_event",
    "policy_issue",
)

JOB_COLUMNS = (
    ("application_id", sa.Integer()),
    ("application_version_id", sa.Integer()),
    ("signing_key_id", sa.Integer()),
    ("initiator_id", sa.Integer()),
    ("queue_name", sa.String(64)),
    ("exit_code", sa.Integer()),
    ("config_json", sa.JSON()),
    ("retry_of_job_id", sa.Integer()),
)

ARTIFACT_COLUMNS = (
    ("mime_type", sa.String(120)),
    ("is_signed", sa.Boolean()),
    ("signing_certificate_fingerprint", sa.String(128)),
)


def upgrade() -> None:
    if not has_table("application"):
        op.create_table(
            "application",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("internal_name", sa.String(200), nullable=False),
            sa.Column("store_title", sa.String(50), nullable=True),
            sa.Column("project_key", sa.String(64), nullable=True),
            sa.Column(
                "project_id",
                sa.Integer(),
                sa.ForeignKey("project.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("package_name", sa.String(200), nullable=False),
            sa.Column("category", sa.String(64), nullable=True),
            sa.Column("subcategory", sa.String(64), nullable=True),
            sa.Column(
                "target_audience",
                sa.Enum("children", "teens", "adults", "mixed", name="targetaudience"),
                nullable=True,
            ),
            sa.Column("content_rating", sa.String(32), nullable=True),
            sa.Column("has_ads", sa.Boolean(), nullable=False),
            sa.Column("has_in_app_purchases", sa.Boolean(), nullable=False),
            sa.Column("has_user_accounts", sa.Boolean(), nullable=False),
            sa.Column("collects_personal_data", sa.Boolean(), nullable=False),
            sa.Column("privacy_policy_url", sa.String(300), nullable=True),
            sa.Column("terms_url", sa.String(300), nullable=True),
            sa.Column(
                "data_safety_status",
                sa.Enum("not_started", "draft", "completed", "needs_update", name="datasafetystatus"),
                nullable=False,
            ),
            sa.Column(
                "developer_account_id",
                sa.Integer(),
                sa.ForeignKey("developer_account.id", ondelete="RESTRICT"),
                nullable=True,
            ),
            sa.Column(
                "company_id",
                sa.Integer(),
                sa.ForeignKey("company.id", ondelete="RESTRICT"),
                nullable=True,
            ),
            sa.Column(
                "responsible_developer_id",
                sa.Integer(),
                sa.ForeignKey("app_user.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column(
                "current_version_id",
                sa.Integer(),
                sa.ForeignKey("application_version.id", ondelete="SET NULL", use_alter=True),
                nullable=True,
            ),
            sa.Column(
                "status",
                sa.Enum(
                    "idea", "requirements", "development", "qa", "store_assets",
                    "compliance_review", "ready_for_build", "ready_for_publish", "in_review",
                    "published", "rejected", "suspended", "archived",
                    name="applicationstatus",
                ),
                nullable=False,
            ),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.UniqueConstraint("package_name", name="uq_application_package"),
        )
    create_index_if_missing("ix_application_status", "application", ["status"])
    create_index_if_missing(
        "ix_application_account_status",
        "application",
        ["developer_account_id", "status"],
    )
    create_index_if_missing("ix_application_project_key", "application", ["project_key"])
    create_index_if_missing("ix_application_developer_account_id", "application", ["developer_account_id"])
    create_index_if_missing("ix_application_company_id", "application", ["company_id"])
    create_index_if_missing("ix_application_internal_name", "application", ["internal_name"])
    create_index_if_missing("ix_application_project_id", "application", ["project_id"])
    create_index_if_missing("ix_application_package_name", "application", ["package_name"])
    create_index_if_missing(
        "ix_application_responsible_developer_id",
        "application",
        ["responsible_developer_id"],
    )

    if not has_table("application_version"):
        op.create_table(
            "application_version",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "application_id",
                sa.Integer(),
                sa.ForeignKey("application.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("version_name", sa.String(32), nullable=False),
            sa.Column("version_code", sa.Integer(), nullable=False),
            sa.Column("changelog", sa.Text(), nullable=True),
            sa.Column(
                "source_artifact_id",
                sa.Integer(),
                sa.ForeignKey("artifact.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("commit_hash", sa.String(40), nullable=True),
            sa.Column("flutter_version", sa.String(32), nullable=True),
            sa.Column("dart_version", sa.String(32), nullable=True),
            sa.Column("agp_version", sa.String(32), nullable=True),
            sa.Column("target_sdk", sa.Integer(), nullable=True),
            sa.Column("min_sdk", sa.Integer(), nullable=True),
            sa.Column("permissions", sa.JSON(), nullable=False),
            sa.Column(
                "qa_status",
                sa.Enum("not_tested", "in_progress", "passed", "failed", name="qastatus"),
                nullable=False,
            ),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.UniqueConstraint("application_id", "version_code", name="uq_version_code"),
        )
    create_index_if_missing("ix_version_app_name", "application_version", ["application_id", "version_name"])
    create_index_if_missing(
        "ix_application_version_application_id",
        "application_version",
        ["application_id"],
    )

    if not has_table("application_localization"):
        op.create_table(
            "application_localization",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "application_id",
                sa.Integer(),
                sa.ForeignKey("application.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("locale", sa.String(10), nullable=False),
            sa.Column("title", sa.String(30), nullable=False),
            sa.Column("short_description", sa.String(80), nullable=False),
            sa.Column("full_description", sa.String(4000), nullable=False),
            sa.Column("release_notes", sa.String(500), nullable=True),
            sa.Column("privacy_policy_url", sa.String(300), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.UniqueConstraint("application_id", "locale", name="uq_localization_locale"),
        )
    create_index_if_missing(
        "ix_application_localization_application_id",
        "application_localization",
        ["application_id"],
    )

    if not has_table("application_declaration"):
        op.create_table(
            "application_declaration",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "application_id",
                sa.Integer(),
                sa.ForeignKey("application.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "kind",
                sa.Enum(
                    "app_access", "ads", "content_rating", "target_audience", "data_safety",
                    "news", "health", "finance", "families_policy", "permissions",
                    "account_deletion", "testing_requirements",
                    name="declarationkind",
                ),
                nullable=False,
            ),
            sa.Column(
                "state",
                sa.Enum("not_applicable", "pending", "completed", name="declarationstate"),
                nullable=False,
            ),
            sa.Column("payload", sa.JSON(), nullable=False),
            sa.Column("note", sa.Text(), nullable=True),
            sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column(
                "completed_by_id",
                sa.Integer(),
                sa.ForeignKey("app_user.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.UniqueConstraint("application_id", "kind", name="uq_declaration_kind"),
        )
    create_index_if_missing(
        "ix_application_declaration_application_id",
        "application_declaration",
        ["application_id"],
    )

    if not has_table("application_store_asset"):
        op.create_table(
            "application_store_asset",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "application_id",
                sa.Integer(),
                sa.ForeignKey("application.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "kind",
                sa.Enum(
                    "icon", "feature_graphic", "phone_screenshot", "tablet_screenshot",
                    "tv_banner", "promo_video",
                    name="storeassetkind",
                ),
                nullable=False,
            ),
            sa.Column("locale", sa.String(10), nullable=True),
            sa.Column("position", sa.Integer(), nullable=False),
            sa.Column(
                "artifact_id",
                sa.Integer(),
                sa.ForeignKey("artifact.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("url", sa.String(400), nullable=True),
            sa.Column("width", sa.Integer(), nullable=True),
            sa.Column("height", sa.Integer(), nullable=True),
            sa.Column("note", sa.Text(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        )
    create_index_if_missing(
        "ix_application_store_asset_application_id",
        "application_store_asset",
        ["application_id"],
    )

    if not has_table("signing_key"):
        op.create_table(
            "signing_key",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("package_name", sa.String(200), nullable=False),
            sa.Column(
                "application_id",
                sa.Integer(),
                sa.ForeignKey("application.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column(
                "keystore_id",
                sa.Integer(),
                sa.ForeignKey("keystore.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column(
                "company_id",
                sa.Integer(),
                sa.ForeignKey("company.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("alias", sa.String(64), nullable=False),
            sa.Column("created_on", sa.Date(), nullable=True),
            sa.Column("valid_until", sa.Date(), nullable=True),
            sa.Column("sha1_fingerprint", sa.String(64), nullable=True),
            sa.Column("sha256_fingerprint", sa.String(128), nullable=True),
            sa.Column("source", sa.Enum("generated", "imported", name="signingkeysource"), nullable=False),
            sa.Column(
                "status",
                sa.Enum("active", "rotated", "compromised", "lost", name="signingkeystatus"),
                nullable=False,
            ),
            sa.Column("vault_ref", sa.String(200), nullable=True),
            sa.Column(
                "replaced_by_id",
                sa.Integer(),
                sa.ForeignKey("signing_key.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("note", sa.Text(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        )
    create_index_if_missing("ix_signing_key_sha256_fingerprint", "signing_key", ["sha256_fingerprint"])
    create_index_if_missing("ix_signing_key_keystore_id", "signing_key", ["keystore_id"])
    create_index_if_missing("ix_signing_key_package_name", "signing_key", ["package_name"])
    create_index_if_missing("ix_signing_key_package_status", "signing_key", ["package_name", "status"])
    create_index_if_missing("ix_signing_key_sha1_fingerprint", "signing_key", ["sha1_fingerprint"])
    create_index_if_missing("ix_signing_key_application_id", "signing_key", ["application_id"])
    create_index_if_missing("ix_signing_key_status", "signing_key", ["status"])

    if not has_table("build_check"):
        op.create_table(
            "build_check",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("job_id", sa.Integer(), sa.ForeignKey("job.id", ondelete="CASCADE"), nullable=False),
            sa.Column("code", sa.String(64), nullable=False),
            sa.Column(
                "status",
                sa.Enum("passed", "failed", "skipped", name="buildcheckstatus"),
                nullable=False,
            ),
            sa.Column("expected", sa.String(200), nullable=True),
            sa.Column("actual", sa.String(200), nullable=True),
            sa.Column("message", sa.Text(), nullable=False),
            sa.Column("ran_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        )
    create_index_if_missing("ix_build_check_job_code", "build_check", ["job_id", "code"])
    create_index_if_missing("ix_build_check_job_id", "build_check", ["job_id"])

    if not has_table("expense"):
        op.create_table(
            "expense",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("amount_minor", sa.BigInteger(), nullable=False),
            sa.Column("currency", sa.String(3), nullable=False),
            sa.Column("spent_on", sa.Date(), nullable=False),
            sa.Column("category", sa.String(32), nullable=False),
            sa.Column(
                "company_id",
                sa.Integer(),
                sa.ForeignKey("company.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column(
                "developer_account_id",
                sa.Integer(),
                sa.ForeignKey("developer_account.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column(
                "application_id",
                sa.Integer(),
                sa.ForeignKey("application.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("vendor", sa.String(200), nullable=True),
            sa.Column(
                "payment_method_id",
                sa.Integer(),
                sa.ForeignKey("payment_method.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column(
                "receipt_document_id",
                sa.Integer(),
                sa.ForeignKey("document.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("note", sa.Text(), nullable=True),
            sa.Column(
                "created_by_id",
                sa.Integer(),
                sa.ForeignKey("app_user.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        )
    create_index_if_missing("ix_expense_category", "expense", ["category"])
    create_index_if_missing("ix_expense_application_id", "expense", ["application_id"])
    create_index_if_missing("ix_expense_spent_on", "expense", ["spent_on"])
    create_index_if_missing("ix_expense_developer_account_id", "expense", ["developer_account_id"])
    create_index_if_missing("ix_expense_company_id", "expense", ["company_id"])

    if not has_table("publishing_case"):
        op.create_table(
            "publishing_case",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "developer_account_id",
                sa.Integer(),
                sa.ForeignKey("developer_account.id", ondelete="RESTRICT"),
                nullable=False,
            ),
            sa.Column(
                "application_id",
                sa.Integer(),
                sa.ForeignKey("application.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "application_version_id",
                sa.Integer(),
                sa.ForeignKey("application_version.id", ondelete="RESTRICT"),
                nullable=False,
            ),
            sa.Column(
                "build_artifact_id",
                sa.Integer(),
                sa.ForeignKey("artifact.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column(
                "signing_key_id",
                sa.Integer(),
                sa.ForeignKey("signing_key.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column(
                "track",
                sa.Enum("internal_testing", "closed_testing", "open_testing", "production", name="track"),
                nullable=False,
            ),
            sa.Column("countries", sa.JSON(), nullable=False),
            sa.Column("staged_rollout_percent", sa.Integer(), nullable=True),
            sa.Column(
                "prepared_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.func.now(),
            ),
            sa.Column("uploaded_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("responded_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column(
                "responsible_id",
                sa.Integer(),
                sa.ForeignKey("app_user.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column(
                "status",
                sa.Enum(
                    "draft", "assets_pending", "declarations_pending", "compliance_check",
                    "ready", "uploading", "submitted", "in_review", "changes_requested",
                    "rejected", "approved", "published", "halted", "removed",
                    name="publishingstatus",
                ),
                nullable=False,
            ),
            sa.Column(
                "outcome",
                sa.Enum(
                    "pending", "approved", "rejected", "changes_requested", "withdrawn",
                    name="publishingoutcome",
                ),
                nullable=False,
            ),
            sa.Column("google_message", sa.Text(), nullable=True),
            sa.Column(
                "policy_category",
                sa.Enum(
                    "permissions", "data_safety", "privacy_policy", "deceptive_behavior",
                    "intellectual_property", "restricted_content", "families", "monetization",
                    "device_and_network_abuse", "spam_and_metadata", "other",
                    name="policycategory",
                ),
                nullable=True,
            ),
            sa.Column("console_url", sa.String(400), nullable=True),
            sa.Column("comment", sa.Text(), nullable=True),
            sa.Column("checklist_snapshot", sa.JSON(), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.UniqueConstraint(
                "developer_account_id",
                "application_version_id",
                "track",
                name="uq_publishing_version_track",
            ),
        )
    create_index_if_missing(
        "ix_publishing_case_application_version_id",
        "publishing_case",
        ["application_version_id"],
    )
    create_index_if_missing("ix_publishing_app_status", "publishing_case", ["application_id", "status"])
    create_index_if_missing("ix_publishing_case_outcome", "publishing_case", ["outcome"])
    create_index_if_missing("ix_publishing_case_responsible_id", "publishing_case", ["responsible_id"])
    create_index_if_missing("ix_publishing_case_application_id", "publishing_case", ["application_id"])
    create_index_if_missing("ix_publishing_case_track", "publishing_case", ["track"])
    create_index_if_missing(
        "ix_publishing_outcome_category",
        "publishing_case",
        ["outcome", "policy_category"],
    )
    create_index_if_missing("ix_publishing_case_status", "publishing_case", ["status"])
    create_index_if_missing(
        "ix_publishing_case_developer_account_id",
        "publishing_case",
        ["developer_account_id"],
    )

    if not has_table("publishing_check"):
        op.create_table(
            "publishing_check",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "case_id",
                sa.Integer(),
                sa.ForeignKey("publishing_case.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("code", sa.String(64), nullable=False),
            sa.Column("level", sa.String(16), nullable=False),
            sa.Column("verdict", sa.String(20), nullable=False),
            sa.Column("message", sa.Text(), nullable=False),
            sa.Column("field", sa.String(64), nullable=True),
            sa.Column("ran_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        )
    create_index_if_missing("ix_publishing_check_case_id", "publishing_check", ["case_id"])

    if not has_table("publishing_event"):
        op.create_table(
            "publishing_event",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "case_id",
                sa.Integer(),
                sa.ForeignKey("publishing_case.id", ondelete="CASCADE"),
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
    create_index_if_missing("ix_publishing_event_ts", "publishing_event", ["ts"])
    create_index_if_missing("ix_publishing_event_case_id", "publishing_event", ["case_id"])

    if not has_table("policy_issue"):
        op.create_table(
            "policy_issue",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "case_id",
                sa.Integer(),
                sa.ForeignKey("publishing_case.id", ondelete="CASCADE"),
                nullable=True,
            ),
            sa.Column(
                "application_id",
                sa.Integer(),
                sa.ForeignKey("application.id", ondelete="CASCADE"),
                nullable=True,
            ),
            sa.Column(
                "category",
                sa.Enum(
                    "permissions", "data_safety", "privacy_policy", "deceptive_behavior",
                    "intellectual_property", "restricted_content", "families", "monetization",
                    "device_and_network_abuse", "spam_and_metadata", "other",
                    name="policycategory",
                ),
                nullable=False,
            ),
            sa.Column(
                "status",
                sa.Enum("open", "fixed", "disputed", "accepted", name="policyissuestatus"),
                nullable=False,
            ),
            sa.Column("summary", sa.String(300), nullable=False),
            sa.Column("details", sa.Text(), nullable=True),
            sa.Column("resolution", sa.Text(), nullable=True),
            sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column(
                "responsible_id",
                sa.Integer(),
                sa.ForeignKey("app_user.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        )
    create_index_if_missing("ix_policy_issue_category", "policy_issue", ["category"])
    create_index_if_missing("ix_policy_issue_application_id", "policy_issue", ["application_id"])
    create_index_if_missing("ix_policy_issue_case_id", "policy_issue", ["case_id"])
    create_index_if_missing("ix_policy_issue_status", "policy_issue", ["status"])

    # Внешние ключи на новых колонках job не создаются отдельно: SQLite не
    # умеет ALTER TABLE ADD CONSTRAINT, а на Postgres связь обеспечивается
    # моделью и проверяется приложением. Целостность здесь мягкая осознанно —
    # задача переживает удаление приложения и остаётся в истории сборок
    for name, column_type in JOB_COLUMNS:
        add_column_if_missing("job", sa.Column(name, column_type, nullable=True))
    create_index_if_missing("ix_job_application_id", "job", ["application_id"])
    create_index_if_missing(
        "ix_job_application_version_id", "job", ["application_version_id"]
    )

    for name, column_type in ARTIFACT_COLUMNS:
        add_column_if_missing("artifact", sa.Column(name, column_type, nullable=True))


def downgrade() -> None:
    # batch_alter_table, а не op.drop_column: SQLite не умеет DROP COLUMN у
    # колонки, участвующей в определении внешнего ключа, и обычный вызов
    # оставляет таблицу с ссылкой на несуществующую колонку. Batch-режим
    # пересоздаёт таблицу целиком и такой проблемы не имеет
    with op.batch_alter_table("artifact") as batch:
        for name, _ in ARTIFACT_COLUMNS:
            if has_column("artifact", name):
                batch.drop_column(name)

    # Индексы снимаются до колонок: batch-режим пересоздаёт таблицу вместе с
    # отражёнными индексами, и индекс по уже удалённой колонке ломает
    # пересоздание
    for index_name in ("ix_job_application_id", "ix_job_application_version_id"):
        if has_index("job", index_name):
            op.drop_index(index_name, table_name="job")

    with op.batch_alter_table("job") as batch:
        for name, _ in JOB_COLUMNS:
            if has_column("job", name):
                batch.drop_column(name)

    for name in reversed(TABLES):
        if has_table(name):
            op.drop_table(name)
