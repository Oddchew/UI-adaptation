# Интеграция UI Editor с UI-adaptation Main

Этот каталог содержит серверный мост между React-редактором, модулями A/B/C и sc-memory. Исходники overlay редактора тоже хранятся здесь, чтобы интеграция версионировалась вместе с основным репозиторием.

## Структура

- `server.py` — HTTP API для редактора, существующего runtime и модулей A/B/C.
- `static/` — legacy demo UI и страница журнала событий из sc-memory (`/events`).
- `editor/overrides/` — файлы overlay для `ostis-ui-editor`.
- `../scripts/apply_editor_overlay.ps1` — установка overlay в соседний checkout редактора. Скрипт проверяет незакоммиченные изменения перед копированием.

## Запуск на Windows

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

Откройте `http://localhost:5173`. Сервер адаптации слушает `http://127.0.0.1:8765`. Для голосового поиска включите «Озвучивать действия», разрешите микрофон и нажмите «Показать голосом»; запись останавливается кнопкой «Готово, распознать» или автоматически через 12 секунд.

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
| `POST` | `/api/editor/transcribe` | Серверная транскрибация аудио через Groq Whisper Turbo |
| `GET` | `/api/events?user_id=student_demo_replay` | Чтение журнала событий из sc-memory |
| `GET` | `/events` | Табличный просмотр журнала событий SC |
| `POST` | `/api/event` | Общие события взаимодействия интерфейса |
| `GET` | `/api/ui-state?interface_id=...` | Снимок интерфейса и результата Module C |

Настройки темы и доступности сохраняются как события `manual_override`; тема дополнительно отражается в модели пользователя Module A. `/api/editor/state` и журнал читают SC-хранилище напрямую, поэтому для них SC-режим должен быть включён и `sc-server` должен быть доступен.

У голосовой транскрибации ограничение тела запроса — 28 MiB, аудио — 20 MiB. Без `GROQ_API_KEY` endpoint возвращает `503` с сообщением о конфигурации. API ключ не передаётся в React-клиент.

Дополнительные контракты модулей описаны в [документации репозитория](../README.md), [Module A](../module_a/README.md), [Module B](../module_b/README.md) и [Module C](../module_c/README.md). Подробности универсального renderer и событий SC вынесены в [runtime документацию](../docs/editor_runtime.md).
