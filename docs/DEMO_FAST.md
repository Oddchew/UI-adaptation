# Быстрый показ адаптации

Сценарий рассчитан на интерфейс `ex_login` и не требует `GROQ_API_KEY`.

## Подготовка

Из корня репозитория:

```bash
git pull --ff-only
docker compose stop editor adaptation knowledge-base
bash scripts/bootstrap_containers.sh
docker compose run --rm knowledge-base build
docker compose up -d --force-recreate knowledge-base adaptation editor
curl -s http://127.0.0.1:8765/api/health
```

В health ожидаются `ok`, `sc`, `sc_c`, `sc_agent`, `use_sc_b` и `use_sc_c` со значением `true`. Если `docker compose run ... build` сообщает об отсутствующем образе, сначала выполните `docker compose build knowledge-base`.

## Показ

1. Откройте http://localhost:5173 и выберите интерфейс «Вход в систему» (`ex_login`).
2. Нажмите «Предпросмотр HTML из БЗ», чтобы открыть сгенерированный интерфейс. Кнопка «Войти» сначала синяя.
3. В HTML-предпросмотре нажмите «Войти». Событие `ui_interaction / auth_submit` записывается в SC и меняет цвет кнопки на зелёный.
4. Нажмите «Как гость». Событие `ui_interaction / auth_guest` возвращает кнопке «Войти» синий цвет. Цикл можно повторять в той же сессии.
5. Подождите несколько секунд после каждого нажатия, пока HTML-предпросмотр обновится из БЗ.

Правило `R_demo_login_primary_action` выбирает цель по роли `primary_action` и меняет `background_color` в SC-модели с `#2f6fed` на `#16a34a`. Правило `R_demo_login_guest_reset` возвращает `#2f6fed` по нажатию гостевой кнопки. Если редактор показывает старый локальный снимок, повторно выберите интерфейс; актуальное состояние можно проверить через `/api/ui-state?interface_id=ex_login`.

Демонстрационный Compose загружает правила SC при запуске `adaptation` и не перечитывает их после каждого клика. После изменения SC-правил перезапустите `adaptation`.

Если цвет не изменился, проверьте событие и логи:

```bash
curl -s 'http://127.0.0.1:8765/api/events?user_id=student_demo_replay&limit=10'
docker compose logs --tail=80 adaptation
```
