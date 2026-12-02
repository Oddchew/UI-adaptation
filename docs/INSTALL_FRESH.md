# Установка демонстрации на новом компьютере

Для показа используйте отмеченную коллегой версию `demo-v1-working` (`8f504ba`). Более поздние изменения в ветке добавляют сценарий подсказки после ошибок; его пока нужно проверить отдельно. В отмеченной версии демонстрируется изменение цвета кнопки через SC-модель.

## Требования

- Linux с работающим Docker Engine, Docker Compose v2 и Buildx;
- Git и доступ к GitHub и Docker Hub;
- свободные порты `5173`, `8090`, `8765`;
- место для сборки Docker-образов и базы знаний.

Python и Node.js на компьютере устанавливать отдельно не требуется: они входят в контейнеры. `GROQ_API_KEY` для показа не нужен.

## Установка

Выполните команды в терминале:

```bash
mkdir -p ~/ui-adaptation-demo
cd ~/ui-adaptation-demo
git clone --branch demo-v1-working https://github.com/Oddchew/UI-adaptation.git
cd UI-adaptation
git rev-parse --short HEAD
bash scripts/bootstrap_containers.sh
docker compose build
docker compose run --rm knowledge-base build
docker compose up -d
docker compose ps
curl -s http://127.0.0.1:8765/api/health
```

`git rev-parse` должен вывести `8f504ba`. Bootstrap создаёт `~/ui-adaptation-demo/.env` из шаблона, если его ещё нет. По умолчанию в нём включены модули A/B/C и SC, а ключ Groq пустой. После `docker compose up` дождитесь готовности сервисов; в ответе `/api/health` должны быть `ok`, `sc`, `sc_c`, `sc_agent`, `use_sc_b`, `use_sc_c` со значением `true`.

## Показ адаптации

1. Откройте http://localhost:5173.
2. Выберите интерфейс «Вход в систему» (`ex_login`) и нажмите «Предпросмотр HTML из БЗ».
3. **В открывшейся HTML-вкладке** нажмите синюю кнопку «Войти». Событие `ui_interaction / auth_submit` записывается в SC; правило выбирает кнопку по семантической роли `primary_action` и меняет её цвет на зелёный.
4. Подождите несколько секунд. Если вкладка ещё синяя, нажмите «Предпросмотр HTML из БЗ» в редакторе для обновления. Проверить состояние SC можно командой:

```bash
curl -s 'http://127.0.0.1:8765/api/ui-state?interface_id=ex_login' | python3 -m json.tool
```

Ищите `ex_login_cmp_10` и `background_color: "#16a34a"`. Редактор может показывать старый локальный снимок до повторного открытия интерфейса; ориентируйтесь на HTML-предпросмотр и состояние SC.

## Если запуск не удался

```bash
docker compose ps
docker compose logs --tail=100 knowledge-base adaptation editor
```

После изменения файлов SC базу знаний нужно пересобрать. На новой машине команды выше уже делают это. Для полного сброса демонстрационных данных потребуется отдельное удаление Docker volumes; перед показом не выполняйте `docker compose down -v`, если хотите сохранить текущее состояние.
