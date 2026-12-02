# Просмотр журнала событий в SC-Web

SC-Web работает как дополнительный Docker-сервис и читает ту же SC-memory, куда React-редактор записывает графы событий. Клики и изменения не отправляются в SC-Web отдельным HTTP-запросом: браузер редактора записывает событие напрямую в БЗ по SC WebSocket, а SC-Web показывает этот граф.

## Развёртывание

Нужны Git, Docker Desktop с Linux containers и Docker Compose v2 с поддержкой `additional_contexts`.

В корне репозитория выполните команды для своей системы.

### Windows PowerShell

```powershell
.\scripts\bootstrap_containers.ps1
docker compose --profile observability build
docker compose run --rm knowledge-base build
docker compose --profile observability up -d
```

### Linux или macOS

```bash
bash scripts/bootstrap_containers.sh
docker compose --profile observability build
docker compose run --rm knowledge-base build
docker compose --profile observability up -d
```

Bootstrap добавляет в компактную БЗ штатную команду SC-Web для просмотра семантического окружения, её SC-агент и стартовый узел журнала событий. Он также применяет исправление выдачи списка языков SC-Web. Профиль `observability` нужен и при сборке, и при запуске: без него Compose поднимет редактор, адаптационный API и БЗ, но не SC-Web.

После запуска доступны:

- редактор: http://localhost:5173;
- адаптационный API: http://localhost:8765;
- SC-Web: http://localhost:8002.

Если стек уже работает без SC-Web, запустите только его:

```powershell
docker compose --profile observability up -d sc-web
```

## Что открывать

Откройте http://localhost:8002/. Стартовый узел `concept_interaction_event` показывает журнал событий в SC-представлении. Обновите страницу после действия в редакторе, чтобы увидеть новую запись. В журнале отображаются узлы событий и связи между ними; это данные из SC-memory, а не JSON-ответ `/api/events`.

Чтобы открыть отдельную запись, возьмите её SC-идентификатор из журнала. Он имеет вид `ui_event_<UUID>`, где дефисы UUID заменяются подчёркиваниями. Например:

```text
http://localhost:8002/?sys_id=ui_event_<UUID_с_подчёркиваниями>
```

Замените шаблон на ID существующего события из журнала.

В отдельном узле можно посмотреть записанные для события данные, если они присутствуют:

- пользователь, интерфейс, сессия и время;
- тип события и `action_id`;
- стабильный ID, подпись, тип и область элемента интерфейса;
- изменённое свойство и старое/новое значение;
- порядковый номер и связи `nrel_event_previous` / `nrel_event_next`;
- статус обработки: ожидание, обработка, завершено или ошибка;
- цель голосовой команды, код ошибки и длительность — для событий, где эти поля применимы.

`ui_adaptation_event_trigger_queue` — именно очередь необработанных событий. Когда агент завершает обработку, он удаляет событие из очереди, но сам узел события и его место в сессионной цепочке остаются в БЗ. Поэтому для просмотра истории используйте стартовый журнал `concept_interaction_event`, а не только очередь.

Для быстрой проверки недавних событий доступны:

```powershell
Invoke-RestMethod 'http://localhost:8765/api/events?user_id=student_demo_replay&limit=20'
```

Этот endpoint возвращает JSON для диагностики и получения ID. Чтобы открыть запись в SC-Web, преобразуйте дефисы её `id` в подчёркивания и подставьте в `sys_id` после `ui_event_`.

## Проверка и устранение проблем

```powershell
docker compose --profile observability ps
docker compose --profile observability logs --tail=80 sc-web
Invoke-WebRequest 'http://localhost:8002/' -UseBasicParsing
Invoke-WebRequest 'http://localhost:8002/api/languages/' -UseBasicParsing
```

Главная страница и `/api/languages/` должны отвечать `200`. Если страница пуста после обновления SC-схем, проверьте, что bootstrap копировал файлы в `upstream/ostis-example-app/knowledge-base/demo_sources/sc_web`, затем пересоберите образ и БЗ. Команда сборки БЗ использует очистку перед построением и удаляет накопленные записи из SC-memory; сохраните нужные данные до пересборки.
