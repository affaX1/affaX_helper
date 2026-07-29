"""Конфигурация всех сервисов. Читается из окружения, ничего не хардкодится.

Главный урок v1: `KEYSTORE_DIR` был захардкожен абсолютным путём на машину
разработчика (`/Users/affa/Developer/...`), директория исчезла — и автоподбор
ключа начал молча падать 500-й. Здесь любой путь настраивается, а критичные
секреты валидируются на старте, чтобы сервис не поднялся с пустым мастер-ключом.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # --- Окружение ---
    env: str = Field(default="dev", description="dev | staging | prod")
    debug: bool = False

    # --- База данных ---
    database_url: str = "sqlite+aiosqlite:///var/affax.db"
    """По умолчанию SQLite — чтобы веб поднимался локально одной командой,
    без Docker и Postgres. В проде переопределяется на
    postgresql+asyncpg://... через .env (см. .env.example)."""

    # --- Очередь ---
    redis_url: str = "redis://localhost:6379/0"
    queue_backend: str = Field(
        default="auto",
        description="auto | redis | inline. auto — пробует Redis, при недоступности "
        "выполняет задачи в процессе (годится для локальной отладки, не для прода).",
    )
    max_concurrent_builds: int = Field(
        default=2,
        ge=1,
        le=16,
        description="Сколько сборок Gradle крутится одновременно. Каждая ест ~2-3 ГБ RAM.",
    )
    build_timeout_seconds: int = 1200  # 20 минут, потом kill

    # --- Пути ---
    data_dir: Path = Path("var/data")
    work_dir: Path = Path("var/work")
    output_dir: Path = Path("var/output")
    keystore_dir: Path = Path("var/keystores")

    # --- Секреты ---
    secret_key_master: str = Field(
        default="",
        description="Мастер-ключ Fernet для шифрования паролей подписи. "
        "Сгенерировать: python -c \"from cryptography.fernet import Fernet; "
        'print(Fernet.generate_key().decode())"',
    )
    jwt_secret: str = ""

    # --- Telegram ---
    telegram_bot_token: str = ""
    telegram_allowed_ids: list[int] = Field(
        default_factory=list,
        description="Whitelist. Пустой список в prod = бот не отвечает никому.",
    )
    telegram_file_limit_bytes: int = 45 * 1024 * 1024
    """Bot API режет sendDocument на 50 МБ. Берём 45 с запасом на служебные поля;
    всё, что больше, отдаётся ссылкой на Google Drive."""

    # --- Anthropic ---
    anthropic_api_key: str = ""
    ai_model_text: str = "claude-sonnet-5"
    """Тексты листинга и политики. Задача простая и объёмная — Sonnet оптимален по цене."""
    ai_model_review: str = "claude-opus-5"
    """Проверка описаний на соответствие политикам Play. Здесь цена ошибки — бан аккаунта,
    поэтому берём самую сильную модель; вызовов мало."""

    # --- Google Drive ---
    # Сервисный аккаунт НЕ работает с личным Gmail: у него нет квоты в «Мой диск»
    # (ошибка "Service Accounts do not have storage quota"). Поэтому OAuth
    # с refresh-токеном от живого аккаунта и scope drive.file (только свои файлы).
    google_client_id: str = ""
    google_client_secret: str = ""
    google_refresh_token: str = ""
    google_drive_root_folder_id: str = ""

    # --- Изоляция сборки ---
    sandbox_mode: str = Field(
        default="auto",
        description="required | auto | off. required — без Docker сборка не "
        "запускается. auto — есть Docker, значит в песочнице, иначе локально "
        "с громким предупреждением. off — всегда локально (только отладка).",
    )
    sandbox_image: str = "affax-builder:latest"
    sandbox_platform: str = "linux/amd64"
    """Flutter собирает Android-релиз только на x64-хосте. На Apple Silicon
    контейнер идёт через Rosetta."""
    sandbox_memory: str = "6g"
    sandbox_cpus: str = "2"
    sandbox_pids: int = 512

    # --- Android SDK / Flutter ---
    flutter_bin: str = "flutter"
    adb_bin: str = ""
    """Пусто = ищем в PATH, затем в стандартных местах Android SDK."""
    java_home: str = ""

    # --- Хранение ---
    work_retention_hours: int = 24
    output_retention_days: int = 7
    """Локально держим неделю; всё, что уехало в Drive, чистится сборщиком мусора.
    В v1 этого не было и накопилось 2.3 ГБ."""

    # --- Периметр ---
    trust_proxy_headers: bool = Field(
        default=False,
        description="Доверять X-Forwarded-For. Включать только если перед "
        "сервисом действительно стоит свой обратный прокси: иначе клиент "
        "подставит любой IP и обойдёт ограничение попыток входа.",
    )
    rate_limit_enabled: bool = True
    rate_limit_read_per_minute: int = 100
    rate_limit_write_per_minute: int = 20
    """Пределы из ТЗ §27.1. Пока считаются в памяти процесса; при переходе на
    несколько воркеров счётчик переезжает в Redis."""
    csrf_enabled: bool = True
    force_https: bool = True
    """§27.1: HTTPS с принудительным редиректом и HSTS. Выключается только
    для установок за собственным TLS-терминатором, который уже это делает."""

    # --- Хранилище секретов §27.1 ---
    vault_backend: str = Field(
        default="local",
        description="local | none. Настоящий Vault или облачный KMS "
        "подключается реализацией VaultProvider.",
    )
    vault_path: Path = Path("var/vault")

    @field_validator("secret_key_master")
    @classmethod
    def _master_key_required_in_prod(cls, value: str, info) -> str:
        env = (info.data or {}).get("env", "dev")
        if env == "prod" and not value:
            raise ValueError(
                "secret_key_master обязателен в prod — без него пароли подписи "
                "негде шифровать и расшифровывать"
            )
        return value

    @property
    def is_prod(self) -> bool:
        return self.env == "prod"

    def ensure_dirs(self) -> None:
        for directory in (self.data_dir, self.work_dir, self.output_dir, self.keystore_dir):
            directory.mkdir(parents=True, exist_ok=True)
        # Ключи подписи и секреты не должны читаться никем кроме владельца
        # процесса: файл с паролем подписи, доступный на чтение всем, — это
        # тот же открытый пароль
        self.keystore_dir.chmod(0o700)
        self.vault_path.mkdir(parents=True, exist_ok=True)
        self.vault_path.chmod(0o700)


@lru_cache
def get_settings() -> Settings:
    return Settings()
