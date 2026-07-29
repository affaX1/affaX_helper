"""Глобальные настройки установки."""

from __future__ import annotations

from sqlalchemy import Boolean, ForeignKey, Integer, String, false
from sqlalchemy.orm import Mapped, mapped_column

from packages.db.models.base import Base, TimestampMixin


class AppSettings(Base, TimestampMixin):
    """Глобальные значения по умолчанию. Ровно одна строка, id = 1.

    Всё это раньше было захардкожено в коде и дублировалось в каждой форме.
    Отдельно стоит выделить поля DN: они попадают в сертификат подписи и
    видны любому, кто скачает APK и выполнит `apksigner verify --print-certs`.
    """

    __tablename__ = "app_settings"

    id: Mapped[int] = mapped_column(primary_key=True, default=1)

    # --- Сборка ---
    icon_bg_color: Mapped[str] = mapped_column(String(7), default="#F3FAF0")
    icon_scale_percent: Mapped[int] = mapped_column(Integer, default=70)
    default_version_name: Mapped[str] = mapped_column(String(32), default="1.0.0")
    default_category: Mapped[str | None] = mapped_column(String(64))

    # --- Ключи подписи ---
    keystore_alias: Mapped[str] = mapped_column(String(64), default="upload")
    keystore_validity_days: Mapped[int] = mapped_column(Integer, default=10_950)
    keystore_password_length: Mapped[int] = mapped_column(Integer, default=8)

    # Пустая строка означает «генерировать случайно на каждый ключ»: DN виден
    # каждому, кто скачает APK, и одинаковый DN связывает все приложения между
    # собой. По умолчанию пусто — то есть случайно.
    dn_organization: Mapped[str] = mapped_column(String(120), default="")
    dn_org_unit: Mapped[str] = mapped_column(String(120), default="")
    dn_city: Mapped[str] = mapped_column(String(120), default="")
    dn_state: Mapped[str] = mapped_column(String(120), default="")
    dn_country: Mapped[str] = mapped_column(String(2), default="")

    # --- Хранение ---
    output_retention_days: Mapped[int] = mapped_column(Integer, default=7)
    work_retention_hours: Mapped[int] = mapped_column(Integer, default=24)

    # --- Безопасность входа (§5.3) ---
    # Значения по умолчанию взяты из ТЗ. Вынесены в настройки, потому что ТЗ
    # прямо разрешает их настраивать, а зашитые в код числа меняются только
    # релизом.
    login_code_ttl_minutes: Mapped[int] = mapped_column(
        Integer, default=5, server_default="5"
    )
    login_max_attempts: Mapped[int] = mapped_column(Integer, default=5, server_default="5")
    login_lockout_minutes: Mapped[int] = mapped_column(Integer, default=15, server_default="15")
    session_idle_minutes: Mapped[int] = mapped_column(Integer, default=30, server_default="30")
    session_max_hours: Mapped[int] = mapped_column(Integer, default=12, server_default="12")
    reauth_valid_minutes: Mapped[int] = mapped_column(Integer, default=5, server_default="5")
    """Сколько действует повторная аутентификация перед чувствительным
    действием. Пять минут — чтобы одно подтверждение покрывало серию
    скачиваний, но не весь рабочий день."""

    # --- Интерфейс ---
    theme: Mapped[str] = mapped_column(String(10), default="auto")
    density: Mapped[str] = mapped_column(String(16), default="normal")

    # --- Что показывать в форме нового проекта ---
    # Всё перечисленное ниже имеет значение по умолчанию прямо в этой таблице,
    # поэтому в форме оно по умолчанию скрыто: поле, которое повторяет
    # настройку, только удлиняет форму и заставляет решать то, что уже решено.
    # Скрытое поле никуда не девается — оно раскрывается кнопкой
    # «Дополнительно», так что разовое отклонение от настроек всегда возможно.
    # server_default повторяет то, что делает миграция 0002: строка настроек
    # уже существует, и без него ALTER TABLE оставил бы в ней NULL.
    show_key_field: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    show_version_field: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    show_icon_fields: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    show_category_field: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    show_keystore_fields: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=false()
    )

    updated_by_id: Mapped[int | None] = mapped_column(ForeignKey("app_user.id", ondelete="SET NULL"))


