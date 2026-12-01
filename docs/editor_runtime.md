# Runtime SC ???????????

?????????????? ?????? ?????????????? renderer ? ????????? ??????? ??? SC-???????. ?????????? ??????? ??????? ? ?????????? ????????? ????????? ? [integration README](../integration/README.md).

## Универсальный SC UI runtime

При `MODULE_C_USE_SC=1` сервер не регистрирует демонстрационную модель `python_tutor_model`.
Интерфейс загружается лениво из SC по его `interface_id` при первом запросе:

```bash
MODULE_C_USE_SC=1 \
MODULE_C_ALLOW_SHARED_SESSION_MODEL=1 \
PYTHONPATH=. python3 integration/server.py
```

Откройте интерфейс, передав его идентификатор из `nrel_ui_id`:

```
http://127.0.0.1:8765/?interface_id=<interface_id>
```

Редактор записывает поддержанные события напрямую в SC-memory через WebSocket. В SC-режиме `POST /api/event` отключён; Module B читает графы правил из БЗ. `GET /api/ui-state` остаётся диагностическим read-only снимком и не участвует в пути адаптации.

В SC-режиме правила задаются SC-графами по схеме [`sc/adaptation_rules.scs`](../sc/adaptation_rules.scs). Module B перечитывает их из БЗ перед обработкой каждого пакета A. Демонстрационные Python-правила используются только локальными сценариями без обязательной SC.


### Поддержка компонентов в браузерном runtime

Runtime строит DOM по `components` и связям `contains`, без привязки к Python Lab:
- `text`, `divider`, `spacer`, `window`, `scroll`, `menu`, `menu_bar`, `list`;
- `button`, `menu_item`, `text_field`, `text_area`, `slider`, `select`;
- `image` и `sound`.

Для `image`/`sound` поле `text_value` трактуется как URL или относительный путь, если оно начинается с `http://`, `https://`, `/`, `./` или `../`. Если в нём находится SC ID ресурса, runtime показывает нейтральную заглушку с этим ID: разрешение SC ID в файл требует отдельного resource resolver и здесь не имитируется.

Для `select` варианты могут быть дочерними `menu_item` или `text` через `contains`. При выборе отправляется `successful_action` с `action_id`; выбранное значение и значения связанных через `input_target` полей передаются в `new_value` события.

Связи `input_target` читаются от action-компонента к полям ввода. При нажатии на `button`/`menu_item` текущие значения связанных полей передаются в событии как `property: "input_values"` и `new_value: {component_id: value}`. Связи `output_target` сохраняются в DOM как `data-output-targets`; выполнение прикладного действия и запись его результата в целевые компоненты пока остаются ответственностью отдельного action handler.

### События интерактивных SC-компонентов

Универсальный renderer отправляет события без изменения SC-модели содержимого:

- `focus` / `blur` — фокус и потеря фокуса текстовым полем, областью, ползунком или списком выбора.
- `successful_action` с `property: "input_value"` — изменение значения поля, области, ползунка или списка выбора; `new_value` содержит новое значение.
- `successful_action` с `property: "action_context"` — нажатие кнопки/пункта меню, связанного с `input_target` и/или `output_target`.

Для действия с входными/выходными связями `new_value` имеет структуру:

```json
{
  "input_values": {"component_id": "current value"},
  "output_target_ids": ["component_id"]
}
```

Для изменения связанного элемента `new_value` содержит его `value`, текущие `input_values` и `output_target_ids`.
Эти данные фиксируют контекст взаимодействия для Module A; сами по себе они не меняют `text_value`, `action_id` или другие свойства SC-модели.

## Путь через HTML-переводчик и БЗ

В Compose задан `MODULE_C_USE_HTML_TRANSLATOR=1`. В этом режиме `ScModelRuntime` изменяет SC-link целевого свойства и не отправляет browser-команду. Перед обработкой команды сервис перечитывает модель из SC и синхронизирует локальный снимок/номер версии; если за время обработки редактор сохранил другую версию, устаревшая команда отклоняется.

Редактор выбирает активную модель через `concept_current_ostis_ui_model`, запускает `action_translate_sc_to_html` и читает HTML из `nrel_html_representation`. Загруженный `HTMLTranslatorModule` включает `AutoRepresentationAgent`: он наблюдает за SC-изменениями активной модели, после debounce снова вызывает переводчик, а вкладка предпросмотра перечитывает новое HTML-представление. Для ручной полной генерации нажмите «Предпросмотр HTML из БЗ» ещё раз.

Этот предпросмотр — сгенерированный HTML из БЗ в отдельной вкладке. Он не является React-canvas редактора: редактор продолжает менять SC-модель, а Module C — свойства этой же модели. Для локального demo с `MODULE_C_USE_HTML_TRANSLATOR=0` сохраняется старый `BrowserRuntime`.
### Декларативные действия через output_target

Кнопка/пункт меню с `action_id` отправляет `successful_action`. Module A передаёт такой пакет в Module B сразу, не ожидая накопления статистики. Для правила можно задать `trigger.action_id`, а в `action.target_element_id` использовать `$output_target`:

```json
{
  "id": "save_calendar_rule",
  "trigger": {
    "kind": "success_count",
    "threshold": 1,
    "action_id": "save_calendar"
  },
  "action": {
    "target_element_id": "$output_target",
    "property": "visible",
    "old_value": false,
    "new_value": true
  }
}
```

`$output_target` разрешается только при наличии ровно одной `nrel_ui_output_target` связи у компонента, отправившего действие. При отсутствии связи или нескольких выходных целях правило не срабатывает. После разрешения цели команда проходит обычные проверки Module C: наличие компонента/свойства, whitelist, старое значение и версия модели. Если включён browser runtime, C ждёт его подтверждения; в KB-only режиме C фиксирует SC-link и передаёт регенерацию HTML SC-агенту. Изменение `text_value` и `action_id` по-прежнему запрещено.
