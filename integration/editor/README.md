# Overlay для `ostis-ui-editor`

Эта папка — единый источник интеграционных изменений редактора в репозитории UI-adaptation Main.

- `overrides/App.tsx` добавляет accessibility provider вокруг редактора.
- `overrides/accessibility/` содержит переключение темы, озвучивание действий и запись аудио для Groq Whisper.
- `overrides/editor/EditorShell.tsx` принимает распознанную команду, находит компонент в SC-модели и подсвечивает его на холсте или в дереве.

Установка выполняется скриптом [`apply_editor_overlay.ps1`](../../scripts/apply_editor_overlay.ps1). Он копирует только эти файлы в соседний checkout `ostis-ui-editor` и откажется перезаписывать файлы overlay с локальными изменениями без `-Force`.

Компоненты и свойства интерфейса остаются в OSTIS editor/SC; эта папка содержит только код интеграции и оформления.
