# HTML-переводчик OSTIS

`ostis-ui/translators/HTMLTranslatorModule` берётся из overlay в архиве `Код курсовой OSTIS.zip` и применяется к закреплённому checkout `Glentas/ostis-ui` (`cff70b12aeed6db6ecf46e50f34adfa61a942518`). Репозиторий не хранит отдельную копию всего `ostis-ui`: здесь лежат только файлы overlay, а `scripts/bootstrap_containers.*` накладывает их перед сборкой.

Сборка запускается в Dockerfile БЗ. Образ сначала собирает `ostis-example-app`, затем компилирует `libostis-ui-html-translator.so` из named build context `upstream/ostis-ui-build-context` и кладёт библиотеку в `/example-app/build/Release/extensions`. Каталог уже указан в `EXTENSIONS_PATH` сервиса `knowledge-base`, поэтому SC-machine загружает модуль при старте.

`HTMLTranslatorAgent` обрабатывает `action_translate_sc_to_html` и сохраняет ссылку с HTML через `nrel_html_representation`. `AutoRepresentationAgent` следит за моделью, отмеченной `concept_current_ostis_ui_model`, и запускает повторную генерацию после изменений SC-модели. Editor overlay назначает выбранную модель активной при предпросмотре, запускает первичную трансляцию и подписывается на новые HTML-представления.

Module C меняет свойства SC-модели через `ExclusiveScWriter`. В Compose `MODULE_C_USE_HTML_TRANSLATOR=1`, поэтому C не отправляет браузерные команды и не ждёт подтверждение от редактора. HTML-предпросмотр открыт отдельно от React-редактора; после записи в БЗ SC-агент генерирует его заново. Повторный клик по «Предпросмотр HTML из БЗ» также запускает трансляцию вручную.

Переводчик создаёт HTML из поддерживаемых SC-классов и их атрибутов. Изменения модели, для которых браузер не умеет обновить узел локально, становятся видны после полной трансляции. Редакторская canvas остаётся средством редактирования SC-модели; отрендеренный HTML показывается в отдельной вкладке.
