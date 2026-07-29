"""Реестр §8–§11 и хранилище документов §19.

Создаёт таблицы компаний, людей, ролей представителей, телефонов, платёжных
методов и документов. Ничего существующего не меняет: этап Э1 только добавляет.

DDL записан явно, а не собран из `Base.metadata`. Это принципиально: ревизия
0001 построена из живых моделей, и поэтому она меняется задним числом при
каждой правке модели. Здесь так делать нельзя — миграция должна означать одно
и то же и через год. Проверки `has_table` нужны по той же причине, по которой
они нужны в 0002–0005: на чистой базе 0001 уже создала всю сегодняшнюю схему
(см. packages/db/migrations/helpers).

Revision ID: 0006
Revises: 0005
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

from packages.db.migrations.helpers import create_index_if_missing, has_table

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels = None
depends_on = None

TABLES = (
    # Порядок важен для внешних ключей: ссылающаяся таблица создаётся после
    # той, на которую ссылается. Обратный порядок — для отката.
    "company",
    "company_address",
    "person",
    "person_address",
    "person_company_role",
    "phone",
    "phone_assignment",
    "payment_method",
    "payment",
    "document",
    "document_version",
    "document_link",
    "document_access_log",
)


def upgrade() -> None:
    if not has_table("company"):
        op.create_table(
            "company",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("legal_name", sa.String(300), nullable=False),
            sa.Column("legal_name_key", sa.String(300), nullable=False),
            sa.Column("trading_name", sa.String(300), nullable=True),
            sa.Column(
                "entity_type",
                sa.Enum(
                    "sole_proprietor", "llc", "joint_stock", "partnership", "nonprofit", "other",
                    name="entitytype",
                ),
                nullable=False,
            ),
            sa.Column("country", sa.String(2), nullable=False),
            sa.Column("registration_number", sa.String(64), nullable=False),
            sa.Column("tax_number", sa.String(64), nullable=True),
            sa.Column("duns", sa.String(9), nullable=True),
            sa.Column("incorporation_date", sa.Date(), nullable=True),
            sa.Column("website", sa.String(300), nullable=True),
            sa.Column("corporate_email", sa.String(255), nullable=True),
            sa.Column(
                "corporate_phone_id",
                sa.Integer(),
                sa.ForeignKey("phone.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column(
                "status",
                sa.Enum(
                    "draft", "data_collection", "ready_for_review", "verified_internally", "active",
                    "suspended", "closed",
                    name="companystatus",
                ),
                nullable=False,
            ),
            sa.Column("description", sa.Text(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.UniqueConstraint("country", "registration_number", name="uq_company_registration"),
        )
    create_index_if_missing("ix_company_country", "company", ["country"])
    create_index_if_missing("ix_company_legal_name", "company", ["legal_name"])
    create_index_if_missing("ix_company_duns", "company", ["duns"])
    create_index_if_missing("ix_company_status_country", "company", ["status", "country"])
    create_index_if_missing("ix_company_name_key", "company", ["country", "legal_name_key"])
    create_index_if_missing("ix_company_legal_name_key", "company", ["legal_name_key"])
    create_index_if_missing("ix_company_status", "company", ["status"])

    if not has_table("company_address"):
        op.create_table(
            "company_address",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "company_id",
                sa.Integer(),
                sa.ForeignKey("company.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "kind",
                sa.Enum("registered", "operating", "billing", "residential", "postal", name="addresskind"),
                nullable=False,
            ),
            sa.Column("country", sa.String(2), nullable=False),
            sa.Column("region", sa.String(120), nullable=True),
            sa.Column("city", sa.String(120), nullable=False),
            sa.Column("postal_code", sa.String(20), nullable=True),
            sa.Column("street", sa.String(200), nullable=False),
            sa.Column("building", sa.String(50), nullable=True),
            sa.Column("unit", sa.String(50), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.UniqueConstraint("company_id", "kind", name="uq_company_address_kind"),
        )
    create_index_if_missing("ix_company_address_company_id", "company_address", ["company_id"])

    if not has_table("person"):
        op.create_table(
            "person",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("first_name", sa.String(120), nullable=False),
            sa.Column("last_name", sa.String(120), nullable=False),
            sa.Column("middle_names", sa.String(200), nullable=True),
            sa.Column("birth_date", sa.Date(), nullable=True),
            sa.Column("citizenship", sa.String(2), nullable=True),
            sa.Column("residence_country", sa.String(2), nullable=True),
            sa.Column("email", sa.String(255), nullable=True),
            sa.Column(
                "phone_id",
                sa.Integer(),
                sa.ForeignKey("phone.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("telegram", sa.String(64), nullable=True),
            sa.Column("position", sa.String(120), nullable=True),
            sa.Column("note", sa.Text(), nullable=True),
            sa.Column(
                "legal_basis",
                sa.Enum("contract", "consent", "legitimate_interest", "legal_obligation", name="legalbasis"),
                nullable=False,
            ),
            sa.Column("legal_basis_note", sa.Text(), nullable=True),
            sa.Column(
                "consent_status",
                sa.Enum("not_required", "pending", "granted", "withdrawn", name="consentstatus"),
                nullable=False,
            ),
            sa.Column("consent_date", sa.DateTime(timezone=True), nullable=True),
            sa.Column("consent_withdrawn_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column(
                "status",
                sa.Enum("draft", "active", "inactive", "archived", name="recordstatus"),
                nullable=False,
            ),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        )
    create_index_if_missing("ix_person_status", "person", ["status"])
    create_index_if_missing("ix_person_name", "person", ["last_name", "first_name"])
    create_index_if_missing("ix_person_last_name", "person", ["last_name"])
    create_index_if_missing("ix_person_email", "person", ["email"])

    if not has_table("person_address"):
        op.create_table(
            "person_address",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "person_id",
                sa.Integer(),
                sa.ForeignKey("person.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "kind",
                sa.Enum("registered", "operating", "billing", "residential", "postal", name="addresskind"),
                nullable=False,
            ),
            sa.Column("country", sa.String(2), nullable=False),
            sa.Column("region", sa.String(120), nullable=True),
            sa.Column("city", sa.String(120), nullable=False),
            sa.Column("postal_code", sa.String(20), nullable=True),
            sa.Column("street", sa.String(200), nullable=False),
            sa.Column("building", sa.String(50), nullable=True),
            sa.Column("unit", sa.String(50), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.UniqueConstraint("person_id", "kind", name="uq_person_address_kind"),
        )
    create_index_if_missing("ix_person_address_person_id", "person_address", ["person_id"])

    if not has_table("person_company_role"):
        op.create_table(
            "person_company_role",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "person_id",
                sa.Integer(),
                sa.ForeignKey("person.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "company_id",
                sa.Integer(),
                sa.ForeignKey("company.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "role",
                sa.Enum(
                    "owner", "director", "authorized_representative", "employee",
                    "technical_administrator", "billing_contact", "legal_contact",
                    name="companyrole",
                ),
                nullable=False,
            ),
            sa.Column("valid_from", sa.Date(), nullable=False),
            sa.Column("valid_until", sa.Date(), nullable=True),
            sa.Column("authority_basis", sa.String(300), nullable=True),
            sa.Column(
                "document_id",
                sa.Integer(),
                sa.ForeignKey("document.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column(
                "check_status",
                sa.Enum("pending", "confirmed", "rejected", "expired", name="checkstatus"),
                nullable=False,
            ),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.UniqueConstraint(
                "person_id", "company_id", "role", "valid_from", name="uq_person_company_role"
            ),
        )
    create_index_if_missing("ix_role_company_status", "person_company_role", ["company_id", "check_status"])
    create_index_if_missing("ix_person_company_role_person_id", "person_company_role", ["person_id"])
    create_index_if_missing("ix_person_company_role_company_id", "person_company_role", ["company_id"])

    if not has_table("phone"):
        op.create_table(
            "phone",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column("number_e164", sa.String(20), nullable=False),
            sa.Column("country", sa.String(2), nullable=False),
            sa.Column("carrier", sa.String(120), nullable=True),
            sa.Column("type", sa.Enum("sim", "esim", "corporate_voip", name="phonetype"), nullable=False),
            sa.Column("purpose", sa.String(200), nullable=True),
            sa.Column("owner_kind", sa.Enum("person", "company", name="ownerkind"), nullable=True),
            sa.Column(
                "owner_person_id",
                sa.Integer(),
                sa.ForeignKey("person.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column(
                "owner_company_id",
                sa.Integer(),
                sa.ForeignKey("company.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("activated_at", sa.Date(), nullable=True),
            sa.Column(
                "status",
                sa.Enum(
                    "available", "assigned", "active", "verification_pending", "verified",
                    "access_lost", "inactive", "retired",
                    name="phonestatus",
                ),
                nullable=False,
            ),
            sa.Column("access_confirmed_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("note", sa.Text(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        )
    create_index_if_missing("ix_phone_number_e164", "phone", ["number_e164"], unique=True)
    create_index_if_missing("ix_phone_status", "phone", ["status"])

    if not has_table("phone_assignment"):
        op.create_table(
            "phone_assignment",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "phone_id",
                sa.Integer(),
                sa.ForeignKey("phone.id", ondelete="CASCADE"),
                nullable=False,
            ),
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
            sa.Column("purpose", sa.String(200), nullable=True),
            sa.Column(
                "assigned_at",
                sa.DateTime(timezone=True),
                nullable=False,
                server_default=sa.func.now(),
            ),
            sa.Column("released_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("confirmation_succeeded", sa.Boolean(), nullable=True),
            sa.Column("confirmed_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("note", sa.Text(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        )
    create_index_if_missing("ix_phone_assignment_phone_id", "phone_assignment", ["phone_id"])

    if not has_table("payment_method"):
        op.create_table(
            "payment_method",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "type",
                sa.Enum("card", "bank_account", "payment_service", "other", name="paymentmethodtype"),
                nullable=False,
            ),
            sa.Column("card_network", sa.String(32), nullable=True),
            sa.Column("bank", sa.String(200), nullable=True),
            sa.Column("issuing_country", sa.String(2), nullable=True),
            sa.Column("currency", sa.String(3), nullable=True),
            sa.Column("holder_name", sa.String(200), nullable=False),
            sa.Column("owner_kind", sa.Enum("person", "company", name="ownerkind"), nullable=False),
            sa.Column(
                "owner_person_id",
                sa.Integer(),
                sa.ForeignKey("person.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column(
                "owner_company_id",
                sa.Integer(),
                sa.ForeignKey("company.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("last4", sa.String(4), nullable=True),
            sa.Column("provider_token_ref", sa.String(200), nullable=True),
            sa.Column("billing_address_country", sa.String(2), nullable=True),
            sa.Column("billing_address_city", sa.String(120), nullable=True),
            sa.Column("billing_address_postal_code", sa.String(20), nullable=True),
            sa.Column("billing_address_street", sa.String(200), nullable=True),
            sa.Column("added_at", sa.Date(), nullable=True),
            sa.Column(
                "status",
                sa.Enum("active", "expired", "blocked", "removed", name="paymentmethodstatus"),
                nullable=False,
            ),
            sa.Column("note", sa.Text(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        )
    create_index_if_missing("ix_payment_method_status", "payment_method", ["status"])

    if not has_table("payment"):
        op.create_table(
            "payment",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "payment_method_id",
                sa.Integer(),
                sa.ForeignKey("payment_method.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("developer_account_id", sa.Integer(), nullable=True),
            sa.Column("amount_minor", sa.Integer(), nullable=False),
            sa.Column("currency", sa.String(3), nullable=False),
            sa.Column("paid_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column(
                "kind",
                sa.Enum(
                    "registration_fee", "subscription", "refund", "chargeback", "other",
                    name="paymentkind",
                ),
                nullable=False,
            ),
            sa.Column(
                "status",
                sa.Enum("pending", "completed", "failed", "refunded", name="paymentstatus"),
                nullable=False,
            ),
            sa.Column("external_transaction_id", sa.String(200), nullable=True),
            sa.Column(
                "receipt_document_id",
                sa.Integer(),
                sa.ForeignKey("document.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("note", sa.Text(), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.UniqueConstraint("external_transaction_id", name="uq_payment_external_id"),
        )
    create_index_if_missing("ix_payment_status", "payment", ["status"])
    create_index_if_missing("ix_payment_developer_account_id", "payment", ["developer_account_id"])
    create_index_if_missing("ix_payment_payment_method_id", "payment", ["payment_method_id"])

    if not has_table("document"):
        op.create_table(
            "document",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "type",
                sa.Enum(
                    "certificate_of_incorporation", "registry_extract", "articles",
                    "proof_of_address", "tax_document", "duns_confirmation",
                    "representative_authorization", "passport", "id_card", "driver_license",
                    "residence_permit", "payment_receipt", "bank_statement", "screenshot",
                    "correspondence", "other",
                    name="documenttype",
                ),
                nullable=False,
            ),
            sa.Column("title", sa.String(300), nullable=True),
            sa.Column("issuing_country", sa.String(2), nullable=True),
            sa.Column("number_masked", sa.String(64), nullable=True),
            sa.Column("name_in_document", sa.String(300), nullable=True),
            sa.Column("birth_date_in_document", sa.Date(), nullable=True),
            sa.Column("issued_at", sa.Date(), nullable=True),
            sa.Column("expires_at", sa.Date(), nullable=True),
            sa.Column(
                "status",
                sa.Enum(
                    "uploaded", "checking", "verified", "rejected", "expired", "superseded",
                    name="documentstatus",
                ),
                nullable=False,
            ),
            sa.Column("check_note", sa.Text(), nullable=True),
            sa.Column("retention_until", sa.Date(), nullable=True),
            sa.Column(
                "current_version_id",
                sa.Integer(),
                sa.ForeignKey("document_version.id", ondelete="SET NULL"),
                use_alter=True,
                nullable=True,
            ),
            sa.Column(
                "uploaded_by_id",
                sa.Integer(),
                sa.ForeignKey("app_user.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        )
    create_index_if_missing("ix_document_expires_at", "document", ["expires_at"])
    create_index_if_missing("ix_document_status", "document", ["status"])
    create_index_if_missing("ix_document_type", "document", ["type"])

    if not has_table("document_version"):
        op.create_table(
            "document_version",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "document_id",
                sa.Integer(),
                sa.ForeignKey("document.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column("version", sa.Integer(), nullable=False),
            sa.Column("filename", sa.String(255), nullable=False),
            sa.Column("size_bytes", sa.BigInteger(), nullable=False),
            sa.Column("sha256", sa.String(64), nullable=False),
            sa.Column("mime_type", sa.String(120), nullable=False),
            sa.Column("declared_mime_type", sa.String(120), nullable=True),
            sa.Column("storage_path", sa.String(500), nullable=False),
            sa.Column("is_encrypted", sa.Boolean(), nullable=False),
            sa.Column(
                "scan_status",
                sa.Enum("pending", "clean", "infected", "failed", name="scanstatus"),
                nullable=False,
            ),
            sa.Column("scan_note", sa.String(300), nullable=True),
            sa.Column(
                "uploaded_by_id",
                sa.Integer(),
                sa.ForeignKey("app_user.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.UniqueConstraint("document_id", "version", name="uq_document_version"),
        )
    create_index_if_missing("ix_document_version_sha256", "document_version", ["sha256"])
    create_index_if_missing("ix_document_version_document_id", "document_version", ["document_id"])

    if not has_table("document_link"):
        op.create_table(
            "document_link",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "document_id",
                sa.Integer(),
                sa.ForeignKey("document.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "entity_type",
                sa.Enum(
                    "company", "person", "person_company_role", "developer_account",
                    "verification_case", "payment", "publishing_case",
                    name="linkedentity",
                ),
                nullable=False,
            ),
            sa.Column("entity_id", sa.Integer(), nullable=False),
            sa.Column("note", sa.String(300), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.UniqueConstraint("document_id", "entity_type", "entity_id", name="uq_document_link"),
        )
    create_index_if_missing("ix_document_link_entity", "document_link", ["entity_type", "entity_id"])
    create_index_if_missing("ix_document_link_document_id", "document_link", ["document_id"])

    if not has_table("document_access_log"):
        op.create_table(
            "document_access_log",
            sa.Column("id", sa.Integer(), primary_key=True),
            sa.Column(
                "document_id",
                sa.Integer(),
                sa.ForeignKey("document.id", ondelete="CASCADE"),
                nullable=False,
            ),
            sa.Column(
                "document_version_id",
                sa.Integer(),
                sa.ForeignKey("document_version.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column(
                "user_id",
                sa.Integer(),
                sa.ForeignKey("app_user.id", ondelete="SET NULL"),
                nullable=True,
            ),
            sa.Column(
                "action",
                sa.Enum("view_metadata", "view", "download", "link_issued", name="accessaction"),
                nullable=False,
            ),
            sa.Column("ip", sa.String(64), nullable=True),
            sa.Column("user_agent", sa.String(256), nullable=True),
            sa.Column("correlation_id", sa.String(36), nullable=True),
            sa.Column("meta", sa.JSON(), nullable=False),
            sa.Column("ts", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        )
    create_index_if_missing("ix_document_access_log_ts", "document_access_log", ["ts"])
    create_index_if_missing("ix_document_access_log_document_id", "document_access_log", ["document_id"])
    create_index_if_missing("ix_document_access_doc_ts", "document_access_log", ["document_id", "ts"])


def downgrade() -> None:
    for name in reversed(TABLES):
        if has_table(name):
            op.drop_table(name)
