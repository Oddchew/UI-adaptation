# Быстрый показ адаптации

Сценарий рассчитан на интерфейс `ex_login` и не требует `GROQ_API_KEY`.
Авторизация демонстрационная: пароль и логин не проверяются и не передаются в SC.

## Подготовка

Из корня репозитория (пересборка БЗ сбрасывает накопленное состояние; сохраните важные данные заранее):

```bash
git pull --ff-only
docker compose stop editor adaptation knowledge-base
bash scripts/bootstrap_containers.sh
docker compose build knowledge-base
docker compose run --rm knowledge-base build
docker compose up -d
curl -s http://127.0.0.1:8765/api/health
```

В health ожидаются `ok`, `sc`, `sc_c`, `sc_agent`, `use_sc_b` и `use_sc_c` со значением `true`.

## Показ

1. Откройте http://localhost:5173, выберите «Вход в систему» (`ex_login`) и откройте HTML-предпросмотр из БЗ. Кнопка входа синяя; подсказка скрыта.
2. Нажмите «Войти» непосредственно в HTML. Записываются `ui_interaction / auth_submit` и имитированная ошибка `error / demo_invalid_credentials`. Дождитесь окончания обработки: первое правило окрашивает кнопку в зелёный, но подсказка ещё скрыта.
3. В той же вкладке снова нажмите «Войти». После двух ошибок правило `R_hint_after_2_errors` показывает компонент `ex_login_cmp_13` по роли `assistance_region`, меняя `visible` с false на true.
4. Нажмите на появившуюся подсказку. Событие `hint_hide` запускает `R_user_hide_event_target`, который скрывает её. 
5. Ещё раз нажмите «Войти» в той же вкладке: подсказка не должна появиться повторно в этом сеансе.

Не сохраняйте старый снимок модели в редакторе между шагами. Изменения наблюдайте в HTML и SC. Для повторного показа восстановите начальные значения цвета и видимости в актуальной модели и начните новый сеанс.

## Диагностика

```bash
docker compose logs -f adaptation 2>&1 | grep --line-buffered -E '\[debug\]\[B\]|\[debug\]\[C\]|writer_done|Error|Traceback'
curl -s 'http://localhost:8765/api/ui-state?interface_id=ex_login' | python3 -m json.tool
curl -s 'http://localhost:8765/api/events?user_id=student_demo_replay&limit=30' | python3 -m json.tool
```

В SC проверяйте `ex_login_cmp_10.props.background_color` и `ex_login_cmp_13.props.visible`.
