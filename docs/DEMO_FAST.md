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
3. В React-редакторе щёлкните по кнопке «Войти» на рабочей области. Это записывает `ui_interaction / select_component` в SC.
4. Подождите несколько секунд и проверьте вкладку HTML-предпросмотра. Кнопка должна стать зелёной. При необходимости нажмите «Предпросмотр HTML из БЗ» ещё раз для принудительного обновления.

Правило `R_demo_login_primary_action` выбирает цель по роли `primary_action` и меняет `background_color` в SC-модели с `#2f6fed` на `#16a34a`. После этого редактор может показать старый локальный снимок до повторного выбора интерфейса; результат виден в HTML-предпросмотре и SC. Для повторного показа восстановите синий цвет в панели свойств, сохраните интерфейс и перезагрузите вкладку редактора (новая сессия).

Если цвет не изменился, проверьте событие и логи:

```bash
curl -s 'http://127.0.0.1:8765/api/events?user_id=student_demo_replay&limit=10'
docker compose logs --tail=80 adaptation
```
