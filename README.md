# Flutter Android Builder Admin

Локальная веб-админка для сборки Android APK/AAB из Flutter ZIP-проекта.

## Что делает

- принимает `project.zip`, название приложения, package name, версию и PNG-логотип;
- принимает структуру скриншотов вручную;
- переключает язык интерфейса: русский, английский, испанский, португальский и французский;
- автоматически выбирает `.jks` из `/Users/affa/Developer/affax_apps/_keysotes/keystores` и берет `alias/storepass/keypass` из `keystore_info.csv`;
- распаковывает проект в отдельную рабочую папку;
- меняет Android app name, `applicationId`, `namespace`, release signing config и launcher icon;
- запускает `flutter clean`, `flutter pub get`, `flutter build apk --release`, `flutter build appbundle --release`;
- сохраняет APK/AAB в `output/<job_id>/artifacts/`, а лог и config в `output/<job_id>/`.
- опционально ставит APK на подключенное Android-устройство/emulator и делает автоскриншоты через `adb`.

## Запуск

Первый раз установи зависимости:

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
```

Потом проект запускается одним файлом:

```bash
python3 run.py
```

Открой:

```text
http://127.0.0.1:8010
```

Если нужен другой порт:

```bash
PORT=8011 python3 run.py
```

На компьютере должны быть установлены Flutter SDK, Android SDK, JDK и Android build tools.

## Affa Project

Нижний блок с контактами и донатом настраивается через переменные окружения:

```bash
AFFA_CONTACT_LABEL="Telegram" AFFA_CONTACT_URL="https://t.me/your_name" \
AFFA_DONATE_LABEL="Donate" AFFA_DONATE_URL="https://example.com/donate" \
python3 run.py
```

## Структура кода

- `app/main.py` — точка входа FastAPI и совместимые re-export для старых импортов.
- `app/routes.py` — HTTP endpoints и создание задач.
- `app/builds.py` — полный pipeline сборки Flutter APK/AAB.
- `app/android_project.py`, `app/icons.py`, `app/screenshots.py` — правка Android-проекта, launcher icons и автоскриншоты через ADB.
- `app/config.py`, `app/models.py`, `app/jobs.py`, `app/commands.py`, `app/storage.py`, `app/keystores.py` — конфиг, модели, состояние задач и низкоуровневые утилиты.

## Важно

- Поддерживается Flutter Android-проект со стандартной папкой `android/app`.
- ZIP может содержать проект в корне или внутри одной верхней папки.
- Имя ZIP должно содержать ключ проекта, например `affax_apps14.zip`, чтобы выбрать `affax_apps14.jks`.
- APK/AAB доступны на странице задачи и в `output/<job_id>/artifacts/`.
- Логи сборки доступны на странице задачи и в `output/<job_id>/build.log`.
- Telegram и Google Drive не входят в текущую версию.

## Автоскриншоты

Для скриншотов подключи Android-устройство или запусти emulator, затем проверь:

```bash
adb devices
```

В форме включи `Делать автоскриншоты после сборки`. После сборки backend:

1. установит `app-release.apk`;
2. запустит приложение по package name;
3. сделает `00_home.png`;
4. прочитает UI-дерево через `adb shell uiautomator dump`;
5. будет нажимать найденные clickable-элементы приложения и сохранять PNG после каждого шага.

Результат будет в `output/<job_id>/screenshots/` и архиве `output/<job_id>/screenshots.zip`.

Ограничение: если Flutter-приложение не отдает семантику Android UIAutomator, crawler сделает главный экран, но может не найти кнопки. Для таких проектов следующим этапом лучше добавить Flutter integration tests с явными сценариями.
