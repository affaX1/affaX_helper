"""Случайные данные для DN сертификата подписи.

Зачем. DN виден каждому, кто скачает APK и выполнит
`apksigner verify --print-certs`. Если все приложения подписаны одной
организацией, они связываются между собой одним запросом. Пустое поле в
настройках означает «сгенерировать случайно на каждый ключ» — тогда
приложения по сертификату не связываются.

Важное свойство генератора: город, регион и страна берутся одним набором.
Сочетание вроде «L=Tokyo, C=BR» выглядит подделкой сильнее, чем любая
осмысленная пара, и привлекает внимание вместо того, чтобы его избегать.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass

# Город, регион, страна — согласованными тройками
LOCALES: tuple[tuple[str, str, str], ...] = (
    ("Tashkent", "Tashkent", "UZ"),
    ("Samarkand", "Samarkand", "UZ"),
    ("Almaty", "Almaty", "KZ"),
    ("Astana", "Astana", "KZ"),
    ("Istanbul", "Istanbul", "TR"),
    ("Ankara", "Ankara", "TR"),
    ("Warsaw", "Mazowieckie", "PL"),
    ("Krakow", "Malopolskie", "PL"),
    ("Vilnius", "Vilnius", "LT"),
    ("Riga", "Riga", "LV"),
    ("Tallinn", "Harju", "EE"),
    ("Prague", "Praha", "CZ"),
    ("Bucharest", "Bucuresti", "RO"),
    ("Sofia", "Sofia", "BG"),
    ("Belgrade", "Belgrade", "RS"),
    ("Tbilisi", "Tbilisi", "GE"),
    ("Yerevan", "Yerevan", "AM"),
    ("Baku", "Baku", "AZ"),
    ("Dubai", "Dubai", "AE"),
    ("Singapore", "Singapore", "SG"),
)

# Из этих кусков собирается название компании. Не словарные слова — чтобы
# не наткнуться на существующий бренд.
_COMPANY_STEMS: tuple[str, ...] = (
    "Nexo", "Vireo", "Alto", "Corvia", "Lumen", "Orbis", "Sylva", "Vanta",
    "Kestra", "Nimbus", "Aster", "Zephyr", "Calyx", "Dorado", "Ferro",
    "Halcy", "Ionis", "Juniper", "Kyra", "Lyra", "Meridian", "Novara",
    "Onyx", "Pallas", "Quill", "Rivos", "Solara", "Tessel", "Umbra", "Verda",
)

_COMPANY_SUFFIXES: tuple[str, ...] = (
    "Labs", "Studio", "Systems", "Digital", "Software", "Tech",
    "Works", "Group", "Media", "Interactive", "Apps", "Solutions",
)

_ORG_UNITS: tuple[str, ...] = (
    "Mobile", "Apps", "Development", "Engineering", "Product",
    "Studio", "Digital", "Platform", "R&D", "IT",
)


@dataclass(frozen=True)
class Identity:
    """Составляющие DN, кроме CN — он всегда равен названию приложения."""

    organization: str
    org_unit: str
    city: str
    state: str
    country: str


def random_identity() -> Identity:
    """Сгенерировать случайные, но правдоподобные и согласованные данные.

    secrets, а не random: сертификат подписи — не то место, где стоит
    полагаться на предсказуемый генератор.
    """
    city, state, country = secrets.choice(LOCALES)
    organization = f"{secrets.choice(_COMPANY_STEMS)} {secrets.choice(_COMPANY_SUFFIXES)}"

    return Identity(
        organization=organization,
        org_unit=secrets.choice(_ORG_UNITS),
        city=city,
        state=state,
        country=country,
    )


def escape_dn_value(value: str) -> str:
    """Экранировать спецсимволы DN.

    Незаэкранированная запятая разорвёт DN на лишние поля, и keytool выдаст
    невнятную ошибку про неизвестный атрибут.
    """
    out = value.strip()
    for char in ("\\", ",", "+", '"', "<", ">", ";", "="):
        out = out.replace(char, f"\\{char}")
    return out


def build_dname(common_name: str, identity: Identity) -> str:
    cn = escape_dn_value(common_name) or "App"
    return (
        f"CN={cn}, "
        f"OU={escape_dn_value(identity.org_unit)}, "
        f"O={escape_dn_value(identity.organization)}, "
        f"L={escape_dn_value(identity.city)}, "
        f"ST={escape_dn_value(identity.state)}, "
        f"C={identity.country.upper()}"
    )
