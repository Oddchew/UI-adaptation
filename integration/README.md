# Интеграция UI Editor с UI-adaptation Main

Этот каталог содержит серверный мост между React-редактором, модулями A/B/C и sc-memory. Исходники overlay редактора тоже хранятся здесь, чтобы интеграция версионировалась вместе с основным репозиторием.

## Структура

- `server.py` — HTTP API для редактора, существующего runtime и модулей A/B/C.
- `static/` — legacy demo UI и страница журнала событий из sc-memory (`/events`).
- `editor/overrides/` — файлы overlay для `ostis-ui-editor`.
- `../scripts/apply_editor_overlay.ps1` — установка overlay в соседний checkout редактора. Скрипт проверяет незакоммиченные изменения перед копированием.

## Запуск на Windows

### Полный локальный запуск в Docker

Для воспроизводимого демо нужны Git, Docker Desktop с Linux containers и Compose. Из корня `UI-adaptation` выполните:

```powershell
.\scripts\bootstrap_containers.ps1
docker compose build
docker compose run --rm knowledge-base build
docker compose up -d
```

Bootstrap клонирует в игнорируемую папку `upstream/` закреплённые версии `ostis-example-app` и `ostis-ui-editor`, подключает SC-схемы из этого репозитория и устанавливает overlay редактора. Он создаёт общий `..\.env` из `.env.example`, только если файла ещё нет, и не перезаписывает существующий `.env`. Полная IMS в демо не загружается: в сборку включены базовые схемы UI, схемы адаптации и две SC-модели Python Tutor.

Compose поднимает три сервиса:

| Сервис | Адрес | Назначение |
|---|---|---|
| React-редактор | http://localhost:5173 | Интерфейс коллеги с настройками темы, озвучиванием и голосовым поиском |
| sc-machine / БЗ | `ws://localhost:8090/ws_json` | SC-память и модели UI; браузер редактора подключается к ней напрямую |
| Адаптационный API | http://localhost:8765 | Модули A/B/C и SC-журнал событий; просмотр журнала: http://localhost:8765/events |

Чтобы посмотреть граф БЗ в sc-web, запустите дополнительный сервис:

```powershell
docker compose --profile observability up -d sc-web
```

Он доступен на http://localhost:8002. Данные sc-machine и SQLite-версии Module C хранятся в Docker volumes. После изменения SC-файлов остановите сервисы, повторно выполните bootstrap (он перенесёт обновлённые модели в `upstream/`), пересоберите БЗ и поднимите контейнеры:

```powershell
docker compose stop editor adaptation knowledge-base
.\scripts\bootstrap_containers.ps1
docker compose run --rm knowledge-base build
docker compose up -d
```

После запуска можно проверить готовность адаптационного контура и прочитать состояние настроек:

```powershell
docker compose ps
Invoke-RestMethod http://localhost:8765/api/health
Invoke-RestMethod 'http://localhost:8765/api/editor/state?user_id=student_demo_replay'
```

В ответе health ожидаются `ok`, `sc` и `sc_c` со значением `true`; после выбора темы поле `source` в состоянии должно быть `sc-memory`.

Для Whisper через Groq добавьте `GROQ_API_KEY` в общий `..\.env` и пересоздайте адаптационный сервис:

```powershell
docker compose up -d --force-recreate adaptation
```

Без ключа редактор и остальные функции запускаются, но распознавание речи вернёт `503` до добавления ключа.

### Что сейчас можно проверить

- Выбрать тему в редакторе и проверить, что предпочтение записалось через Module A в SC и читается обратно из SC.
- Включить «Режим для слабовидящих» и нажимать элементы редактора: фронтенд озвучивает название кнопки, выбранного компонента или пункта списка.
- Найти компонент голосом или текстом; голосовое распознавание требует Groq API key.
- Проверить состояние пользователя на `http://localhost:8765/api/editor/state?user_id=student_demo_replay` и события на `http://localhost:8765/api/events?user_id=student_demo_replay&interface_id=ostis_ui_editor`.

Каждая настройка темы/доступности и каждый клик по управляющему элементу отправляются в API адаптационного сервиса. Сервис записывает событие в SC-граф с отношениями пользователя, интерфейса, типа события, метки компонента, области, действия и времени. Python SC Trigger Agent читает очередь из БЗ, передаёт события в Module A, после обработки вызывает существующий путь A → B → C и отмечает узел как `processed`. Ручная тема/доступность подтверждается чтением состояния пользователя из SC; интерфейс применяет только полученное значение.

Для проверки кликов откройте http://localhost:8765/events и задайте интерфейс `ostis_ui_editor`. Откройте также sc-web, чтобы просматривать SC-граф. Автоматические правила Module B пока остаются в текущем rule engine/JSON; этот шаг переносит события и очередь-триггер в БЗ, но не переносит весь набор правил в SC.

Первичная сборка образа OSTIS и базы может занять несколько минут. Если порты `5173`, `8090`, `8765` или `8002` заняты, остановите конфликтующие локальные процессы либо измените публикацию портов в `docker-compose.yml`.

### Ручной запуск без Docker

Нужен запущенный `sc-server` на `127.0.0.1:8090`. Из корня `UI-adaptation` выполните:

```powershell
if (-not (Test-Path ..\.env)) { Copy-Item .env.example ..\.env }
notepad ..\.env
python -m pip install -e ".[sc]"
python -X utf8 integration/server.py
```

Файл `..\.env` — общий файл рабочей папки на уровень выше репозитория. В нём задаются параметры подключения к SC и `GROQ_API_KEY`. Репозиторий хранит только `.env.example`; секретный `.env` не добавляется в Git. Переменные, заданные в текущем shell, имеют приоритет. Путь можно переопределить через `UI_ADAPTATION_ENV_FILE`.

В другом PowerShell установите overlay и запустите React-редактор:

```powershell
.\scripts\apply_editor_overlay.ps1
Set-Location ..\ostis-ui-editor\client
npm run dev
```

Если редактор лежит в другом месте, передайте его путь параметром `-EditorRepository`. Для намеренной замены изменённых файлов добавьте `-Force` после предварительной проверки diff.

Откройте `http://localhost:5173`. Сервер адаптации слушает `http://127.0.0.1:8765`. Для голосового поиска включите «Режим для слабовидящих», разрешите микрофон и нажмите «Показать голосом»; запись останавливается кнопкой «Готово, распознать» или автоматически через 12 секунд.

## Переменные окружения

Шаблон `.env.example` включает SC-режим для модулей A и C и пустое поле ключа Groq. Основные параметры:

| Переменная | По умолчанию | Назначение |
|---|---|---|
| `MODULE_A_PORT` | `8765` | HTTP-порт адаптационного сервера |
| `MODULE_A_USE_SC` | `1` в шаблоне | Запись модели пользователя и событий через HybridStorage в sc-memory |
| `MODULE_C_USE_SC` | `1` в шаблоне | Применение изменений интерфейса через SC runtime |
| `SC_WS_URL` | `ws://127.0.0.1:8090/ws_json` | WebSocket sc-server |
| `GROQ_API_KEY` | пусто | Ключ Groq для Whisper Large V3 Turbo; остаётся на сервере |
| `UI_ADAPTATION_ENV_FILE` | `..\\.env` | Путь к общему env-файлу; необязательное переопределение |

После добавления ключа в env-файл перезапустите `integration/server.py` и обновите вкладку редактора.

## API редактора

| Метод | Путь | Назначение |
|---|---|---|
| `GET` | `/api/health` | Состояние адаптации, SC и доступности Groq |
| `GET` | `/api/editor/state?user_id=student_demo_replay` | Тема и настройки доступности, прочитанные из SC |
| `POST` | `/api/editor/event` | Запись темы, озвучивания и цели голосового поиска через Module A в SC |
| `POST` | `/api/editor/interaction` | Запись клика/выбора в SC-граф и обработка через SC Trigger Agent |
| `POST` | `/api/editor/transcribe` | Серверная транскрибация аудио через Groq Whisper Turbo |
| `GET` | `/api/events?user_id=student_demo_replay` | Чтение журнала событий из sc-memory |
| `GET` | `/events` | Табличный просмотр журнала событий SC |
| `POST` | `/api/event` | Общие события взаимодействия интерфейса |
| `GET` | `/api/ui-state?interface_id=...` | Снимок интерфейса и результата Module C |

Настройки темы и доступности сохраняются как события `manual_override`; тема дополнительно отражается в модели пользователя Module A. `/api/editor/state` и журнал читают SC-хранилище напрямую, поэтому для них SC-режим должен быть включён и `sc-server` должен быть доступен.

У голосовой транскрибации ограничение тела запроса — 28 MiB, аудио — 20 MiB. Без `GROQ_API_KEY` endpoint возвращает `503` с сообщением о конфигурации. API ключ не передаётся в React-клиент.

Дополнительные контракты модулей описаны в [документации репозитория](../README.md), [Module A](../module_a/README.md), [Module B](../module_b/README.md) и [Module C](../module_c/README.md). Подробности универсального renderer и событий SC вынесены в [runtime документацию](../docs/editor_runtime.md).
