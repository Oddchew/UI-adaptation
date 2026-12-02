import { useCallback, useEffect, useRef, useState } from 'react'
import { useEditorSession } from '../model/useEditorSession'
import { useEditorAccessibility } from '../accessibility/EditorAccessibilityProvider'
import { firstVoiceLabel } from '../accessibility/voiceLabels'
import { labelOfType } from '../model/catalog'
import type { UiComponent } from '../model/types'
import { ChatPanel } from './ChatPanel'
import { ContainsTreePanel } from './ContainsTreePanel'
import { DiffPanel } from './DiffPanel'
import { LibraryPanel } from './LibraryPanel'
import { PropertiesPanel } from './PropertiesPanel'
import { Toolbar } from './Toolbar'
import { WorkArea } from './WorkArea'
import { HtmlPreviewControl } from './HtmlPreviewControl'
import { setActiveInterface } from '../sc/activeInterface'
import { dispatchEditorTelemetry, type VoiceTarget } from '../sc/interactionEvents'
import './editor.css'

const EDITOR_INTERFACE_ID = 'ostis_ui_editor'

function isTypingTarget(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) {
    return false
  }
  const tag = target.tagName
  if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') {
    return true
  }
  return target.isContentEditable
}

function voiceTargetKey(target: VoiceTarget): string {
  return [target.interface_id, target.target_id, target.scope, target.label].join('\u001f')
}

function normalizeVoiceText(value: string): string {
  return value
    .toLocaleLowerCase('ru-RU')
    .replace(/ё/g, 'е')
    .replace(/[.,!?;:"'«»()]/g, ' ')
    .replace(/\s+/g, ' ')
    .trim()
}

function componentSearchTerms(phrase: string): string[] {
  const ignored = new Set([
    'покажи', 'покажите', 'найди', 'найдите', 'открой', 'откройте',
    'мне', 'пожалуйста', 'элемент', 'компонент', 'кнопку', 'кнопка',
    'кнопки', 'панель', 'интерфейс', 'холсте', 'холст', 'рабочую',
    'рабочая', 'рабочей', 'область', 'главном', 'экране', 'основном', 'окне', 'слева',
    'левой', 'боковой', 'дереве', 'списке', 'структуре', 'в', 'на',
    'по', 'из', 'для', 'модель', 'редакторе', 'компоненты', 'компонентов',
    'типовые', 'типовых', 'библиотека', 'библиотеке', 'каталог', 'каталоге',
    'вложение', 'вложения', 'чат', 'чата', 'ассистент', 'справа', 'правая',
    'доступности', 'верхней',
  ])
  return normalizeVoiceText(phrase)
    .split(' ')
    .filter((token) => token.length > 1 && !ignored.has(token))
}

function findVoiceComponent(phrase: string, components: UiComponent[]): UiComponent | null {
  const terms = componentSearchTerms(phrase)
  if (terms.length === 0) return null
  const query = terms.join(' ')
  let best: UiComponent | null = null
  let bestScore = 0

  for (const component of components) {
    const name = normalizeVoiceText(component.props.name || '')
    const text = normalizeVoiceText(component.props.text_value || '')
    const type = normalizeVoiceText(labelOfType(component.typeId))
    const searchable = normalizeVoiceText([name, text, type].join(' '))
    let score = 0
    if (name === query || text === query) score += 100
    if (name.includes(query) || text.includes(query)) score += 60
    for (const term of terms) {
      if (searchable.split(' ').some((candidate) =>
        candidate.includes(term) || (Math.min(candidate.length, term.length) >= 4 &&
          candidate.slice(0, Math.min(5, candidate.length, term.length)) ===
          term.slice(0, Math.min(5, candidate.length, term.length))))) {
        score += 10
      }
    }
    if (score > bestScore) {
      best = component
      bestScore = score
    }
  }
  return bestScore >= 10 ? best : null
}

function findChromeTarget(phrase: string): { id: string; label: string } | null {
  const text = normalizeVoiceText(phrase)
  const targets = [
    { id: 'editor_region_attachments', label: 'Панель вложений', words: ['вложение', 'вложения', 'панель вложений', 'дерево вложений', 'структура вложений'] },
    { id: 'editor_region_chat', label: 'Чат', words: ['чат', 'окно чата', 'панель чата', 'правая панель', 'панель справа', 'ассистент'] },
    { id: 'editor_region_workspace', label: 'Рабочая область', words: ['рабочая область', 'рабочую область', 'холст', 'главный экран', 'основное окно'] },
    { id: 'editor_region_accessibility_toolbar', label: 'Панель доступности', words: ['панель доступности', 'верхняя панель', 'кнопки доступности'] },
  ]
  for (const target of targets) {
    if (target.words.some((word) => text.includes(normalizeVoiceText(word)))) {
      return { id: target.id, label: target.label }
    }
  }
  return null
}

function requestedSpeechMode(phrase: string): boolean | null {
  const text = normalizeVoiceText(phrase)
  const mode = '(?:озвучк\\w*|озвучиван\\w*|режим для слабовидящ\\w*)'
  if (new RegExp(`(?:включи|включить|активируй|активировать)\\s+.*${mode}`).test(text)) {
    return true
  }
  if (new RegExp(`(?:выключи|выключить|отключи|отключить)\\s+.*${mode}`).test(text)) {
    return false
  }
  return null
}

function highlightElement(element: HTMLElement): void {
  element.classList.add('editor-voice-highlight')
  window.setTimeout(() => element.classList.remove('editor-voice-highlight'), 2400)
}

export function EditorShell() {
  const session = useEditorSession()
  const accessibility = useEditorAccessibility()
  const appliedVoiceTargetRef = useRef('')
  const [toolbarDialogOpen, setToolbarDialogOpen] = useState(false)
  const {
    undo,
    redo,
    deleteSelected,
    nudgeSelected,
    copySelected,
    cutSelected,
    pasteFromClipboard,
    duplicateSelected,
    selectAll,
    clearSelection,
    save,
    canSave,
    canExportCurrent,
    exportInterfaces,
    hasActiveInterface,
    scBusy,
  } = session
  const bodyLocked = scBusy || toolbarDialogOpen

  useEffect(() => {
    const root = document.querySelector<HTMLElement>('.editor-accessibility-root')
    if (root) root.dataset.adaptationInterfaceId = session.activeInterfaceId || ''
    if (session.scConnected && session.activeInterfaceId) {
      void setActiveInterface(session.activeInterfaceId).catch((error: unknown) => {
        console.error('Could not mark the selected SC UI model as active', error)
      })
    }
    return () => {
      if (root?.dataset.adaptationInterfaceId === session.activeInterfaceId) {
        delete root.dataset.adaptationInterfaceId
      }
    }
  }, [session.activeInterfaceId, session.scConnected])

  useEffect(() => {
    const byId = new Map(session.model.components.map((component) => [component.id, component]))
    const syncVoiceLabels = () => {
      document.querySelectorAll<HTMLElement>('.canvas-item-wrap[data-id], [data-contains-id]').forEach((element) => {
        const id = element.dataset.containsId || element.dataset.id
        const component = id ? byId.get(id) : undefined
        if (!component) return
        element.dataset.voiceLabel = firstVoiceLabel(
          component.props.name,
          component.props.text_value,
          labelOfType(component.typeId),
        )
        element.dataset.voiceType = labelOfType(component.typeId)
      })
      document.querySelectorAll<HTMLOptionElement>('select.prop-target-select option[value]').forEach((option) => {
        const component = byId.get(option.value)
        if (!component) return
        option.dataset.voiceLabel = firstVoiceLabel(
          component.props.name,
          component.props.text_value,
          labelOfType(component.typeId),
        )
        option.dataset.voiceType = labelOfType(component.typeId)
      })
    }

    syncVoiceLabels()
    const root = document.querySelector('.editor-accessibility-root') || document.body
    const observer = new MutationObserver(syncVoiceLabels)
    observer.observe(root, { childList: true, subtree: true })
    return () => observer.disconnect()
  }, [session.model.components])

  const applyVoiceTarget = useCallback((target: VoiceTarget, announce = true) => {
    document.querySelectorAll<HTMLElement>('.editor-voice-highlight').forEach((element) => {
      element.classList.remove('editor-voice-highlight')
    })

    if (target.scope === 'chrome') {
      const selectors: Record<string, string> = {
        editor_region_workspace: '.editor-col--canvas',
        editor_region_attachments: '.left-panel--structure',
        editor_region_chat: '.editor-stack-panel--chat',
        editor_region_accessibility_toolbar: '.editor-accessibility-bar',
      }
      const element = document.querySelector<HTMLElement>(selectors[target.target_id] || '')
      if (!element) {
        accessibility.setStatus('Эта область сейчас не отображается')
        return
      }
      if (target.target_id === 'editor_region_chat'
        || target.target_id === 'editor_region_attachments') {
        ensurePanelOpen(element)
      }
      element.scrollIntoView({ behavior: 'smooth', block: 'nearest', inline: 'nearest' })
      highlightElement(element)
      accessibility.setStatus('Показана область: ' + target.label)
      if (announce) accessibility.announce('Показана область: ' + target.label)
      return
    }

    if (target.interface_id !== session.activeInterfaceId) {
      accessibility.setStatus('Цель относится к другому интерфейсу редактора')
      return
    }
    const component = session.model.components.find((item) => item.id === target.target_id)
    if (!component) {
      accessibility.setStatus('Элемент больше не найден в текущей модели')
      return
    }

    if (target.scope === 'tree') {
      const structure = document.querySelector<HTMLElement>('.left-panel--structure')
      ensurePanelOpen(structure)
    }
    const revealTarget = (framesLeft: number) => window.requestAnimationFrame(() => {
      const selector = target.scope === 'tree' ? '[data-contains-id]' : '.canvas-item-wrap[data-id]'
      const element = Array.from(document.querySelectorAll<HTMLElement>(selector))
        .find((item) => item.dataset[target.scope === 'tree' ? 'containsId' : 'id'] === component.id)
      if (element) {
        element.scrollIntoView({ behavior: 'smooth', block: 'center', inline: 'center' })
        highlightElement(element)
      } else if (target.scope === 'tree' && framesLeft === 0) {
        const canvasItem = Array.from(document.querySelectorAll<HTMLElement>('.canvas-item-wrap[data-id]'))
          .find((item) => item.dataset.id === component.id)
        canvasItem?.scrollIntoView({ behavior: 'smooth', block: 'center', inline: 'center' })
        if (canvasItem) highlightElement(canvasItem)
      }
      if (!element && framesLeft > 0) {
        revealTarget(framesLeft - 1)
      }
    })
    revealTarget(8)

    const label = component.props.name || component.props.text_value || labelOfType(component.typeId)
    accessibility.setStatus('Найден элемент: ' + label)
    if (announce) accessibility.announce('Найден элемент: ' + label)
  }, [
    accessibility.announce,
    accessibility.setStatus,
    session.activeInterfaceId,
    session.model.components,
  ])

  useEffect(() => {
    const target = accessibility.state.voiceTarget
    if (!target) {
      appliedVoiceTargetRef.current = ''
      return
    }
    const key = voiceTargetKey(target)
    if (key === appliedVoiceTargetRef.current) return
    if (target.scope !== 'chrome' && target.interface_id !== session.activeInterfaceId) return
    appliedVoiceTargetRef.current = key
    applyVoiceTarget(target, false)
  }, [
    accessibility.state.voiceTarget,
    accessibility.setStatus,
    applyVoiceTarget,
    session.activeInterfaceId,
  ])

  useEffect(() => {
    const onVoiceSearch = (event: Event) => {
      const detail = (event as CustomEvent<{
        phrase?: string
        source?: 'voice' | 'text'
      }>).detail
      const phrase = detail?.phrase?.trim()
      if (!phrase) return
      const speechMode = requestedSpeechMode(phrase)
      if (speechMode !== null) {
        void accessibility.savePreference('speech_enabled', speechMode, detail.source || 'voice', phrase)
          .catch(() => undefined)
        return
      }
      if (!session.activeInterfaceId) {
        accessibility.setStatus('Сначала выберите интерфейс в редакторе')
        return
      }

      const component = findVoiceComponent(phrase, session.model.components)
      const chromeTarget = componentSearchTerms(phrase).length > 0 && component
        ? null
        : findChromeTarget(phrase)
      const chrome = component ? null : chromeTarget
      if (!component && !chrome) {
        accessibility.setStatus('Не нашёл такой элемент. Уточните его имя или панель.')
        accessibility.announce('Не нашёл такой элемент')
        return
      }

      const target: VoiceTarget = component
        ? {
            interface_id: session.activeInterfaceId,
            target_id: component.id,
            scope: /дерев|списк|структур|слева|боков/i.test(normalizeVoiceText(phrase)) ? 'tree' : 'canvas',
            label: (component.props.name || component.props.text_value || labelOfType(component.typeId)).slice(0, 200),
          }
        : {
            interface_id: EDITOR_INTERFACE_ID,
            target_id: chrome!.id,
            scope: 'chrome',
            label: chrome!.label,
          }
      const targetKey = voiceTargetKey(target)
      void accessibility.savePreference('voice_target', target, detail.source || 'voice', phrase)
        .then(() => {
          appliedVoiceTargetRef.current = targetKey
          applyVoiceTarget(target)
        })
        .catch(() => undefined)
    }
    window.addEventListener('editor:voice-search', onVoiceSearch)
    return () => window.removeEventListener('editor:voice-search', onVoiceSearch)
  }, [
    accessibility.announce,
    accessibility.savePreference,
    accessibility.setStatus,
    applyVoiceTarget,
    session.activeInterfaceId,
    session.model.components,
  ])

  useEffect(() => {
    function onKeyDown(e: KeyboardEvent) {
      if (isTypingTarget(e.target)) {
        return
      }
      if (!hasActiveInterface || bodyLocked) {
        return
      }

      const mod = e.ctrlKey || e.metaKey

      if (mod && e.shiftKey && e.code === 'KeyS') {
        e.preventDefault()
        if (canExportCurrent) {
          void exportInterfaces('current', 'scs')
        }
        return
      }

      if (mod && e.code === 'KeyZ' && e.shiftKey) {
        e.preventDefault()
        redo()
        return
      }

      if (mod && e.code === 'KeyY') {
        e.preventDefault()
        redo()
        return
      }

      if (mod && e.code === 'KeyZ') {
        e.preventDefault()
        undo()
        return
      }

      if (mod && e.code === 'KeyS') {
        e.preventDefault()
        if (canSave) {
          void save()
        }
        return
      }

      if (mod && e.code === 'KeyA') {
        e.preventDefault()
        selectAll()
        return
      }

      if (mod && e.code === 'KeyD') {
        e.preventDefault()
        duplicateSelected()
        return
      }

      if (mod && e.code === 'KeyX') {
        e.preventDefault()
        cutSelected()
        return
      }

      if (mod && e.code === 'KeyC') {
        e.preventDefault()
        copySelected()
        return
      }

      if (mod && e.code === 'KeyV') {
        e.preventDefault()
        pasteFromClipboard()
        return
      }

      if (e.key === 'Escape') {
        e.preventDefault()
        clearSelection()
        return
      }

      if (e.key === 'Delete') {
        e.preventDefault()
        deleteSelected()
        return
      }

      if (
        e.key === 'ArrowLeft' ||
        e.key === 'ArrowRight' ||
        e.key === 'ArrowUp' ||
        e.key === 'ArrowDown'
      ) {
        e.preventDefault()
        if (e.key === 'ArrowLeft') nudgeSelected(-1, 0)
        if (e.key === 'ArrowRight') nudgeSelected(1, 0)
        if (e.key === 'ArrowUp') nudgeSelected(0, -1)
        if (e.key === 'ArrowDown') nudgeSelected(0, 1)
      }
    }

    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [
    hasActiveInterface,
    bodyLocked,
    undo,
    redo,
    deleteSelected,
    nudgeSelected,
    copySelected,
    cutSelected,
    pasteFromClipboard,
    duplicateSelected,
    selectAll,
    clearSelection,
    save,
    canSave,
    canExportCurrent,
    exportInterfaces,
  ])

  return (
    <div className="editor">
      <Toolbar
        interfaces={session.interfaces}
        activeInterfaceId={session.activeInterfaceId}
        activeInterfaceTitle={session.model.title}
        canUndo={session.canUndo}
        canRedo={session.canRedo}
        canSave={session.canSave}
        canCreate={session.canCreate}
        canRename={session.canRename}
        canDuplicate={session.canDuplicate}
        canDelete={session.canDelete}
        canExport={session.canExport}
        canExportCurrent={session.canExportCurrent}
        canExportAll={session.canExportAll}
        canSelect={session.canSelect}
        canCopy={session.canCopy}
        canPaste={session.canPaste}
        htmlTranslatorAvailable={false}
        canPreview={false}
        scConnected={session.scConnected}
        scBusy={session.scBusy}
        scMessage={session.scMessage}
        onSelectInterface={(id) => {
          void session.selectInterface(id)
        }}
        onCreate={(title) => {
          void session.createNew(title)
        }}
        onRename={(title) => {
          void session.renameCurrent(title)
        }}
        onDuplicate={(title) => {
          void session.duplicateCurrent(title)
        }}
        onDelete={() => {
          void session.removeCurrent()
        }}
        onExport={(scope, format) => {
          void session.exportInterfaces(scope, format)
        }}
        onSave={() => {
          void session.save()
        }}
        onCopy={session.copySelected}
        onPaste={session.pasteFromClipboard}
        onUndo={session.undo}
        onRedo={session.redo}
        onPreview={() => undefined}
        onReconnect={() => {
          void session.reconnect()
        }}
        onDialogOpenChange={setToolbarDialogOpen}
      />
      <HtmlPreviewControl
        modelId={session.activeInterfaceId}
        scConnected={session.scConnected}
        scBusy={session.scBusy}
        hasActiveInterface={hasActiveInterface}
        hasUnsavedChanges={session.canSave}
      />
      {hasActiveInterface ? (
        <div
          className={[
            'editor-body',
            session.selected ? 'editor-body--with-props' : '',
            toolbarDialogOpen ? 'editor-body--locked' : '',
            scBusy ? 'editor-body--busy' : '',
          ]
            .filter(Boolean)
            .join(' ')}
        >
          <aside className="editor-col editor-col--left">
            <LibraryPanel onPlaceType={session.placeType} />
            <ContainsTreePanel
              components={session.model.components}
              links={session.model.links}
              selectedIds={session.selectedIds}
              onSelect={(id) => session.select(id)}
            />
          </aside>
          <WorkArea
            components={session.model.components}
            links={session.model.links}
            selectedIds={session.selectedIds}
            revealId={session.revealId}
            onRevealDone={session.clearReveal}
            onSelect={session.select}
            onSelectMany={session.selectMany}
            onGeometryStart={session.pushCheckpoint}
            onGeometryLive={(id, patch) => session.patchPropsLive(id, patch)}
            onMoveLiveMany={(items) =>
              session.patchPropsLiveMany(
                items.map((item) => ({
                  id: item.id,
                  patch: { x: item.x, y: item.y },
                })),
              )
            }
            onGeometryCommit={(changes) => {
              for (const change of changes) {
                const component = session.model.components.find((item) => item.id === change.componentId)
                dispatchEditorTelemetry({
                  eventType: 'ui_interaction',
                  actionId: change.actionId,
                  elementId: change.componentId,
                  elementNodeId: change.componentId,
                  elementLabel: component
                    ? component.props.name || component.props.text_value || labelOfType(component.typeId)
                    : undefined,
                  elementType: component ? labelOfType(component.typeId) : undefined,
                  region: 'Рабочая область',
                  property: 'geometry',
                  oldValue: JSON.stringify(change.oldValue),
                  newValue: JSON.stringify(change.newValue),
                  durationMs: change.durationMs,
                  message: change.actionId === 'move_component'
                    ? 'Компонент перемещён'
                    : 'Размер компонента изменён',
                })
              }
            }}
          />
          {session.selectedIds.length > 0 ? (
            <PropertiesPanel
              selection={session.model.components.filter((component) =>
                session.selectedIds.includes(component.id),
              )}
              components={session.model.components}
              links={session.model.links}
              onPatch={(ids, patch) => {
                for (const id of ids) {
                  session.patchProps(id, patch)
                }
              }}
              onSemanticRoleChange={session.patchSemanticRole}
              onDelete={session.deleteSelected}
              onMoveLayer={session.moveSelectedLayer}
              canMoveUp={session.canMoveUp}
              canMoveDown={session.canMoveDown}
              onLinkTo={session.linkTo}
              onDropLink={session.dropLink}
            />
          ) : null}
          <aside className="editor-col editor-col--side">
            <DiffPanel
              changes={session.changes}
              onSelect={(id) => session.select(id)}
              onRevert={session.revertModelChange}
            />
            <ChatPanel />
          </aside>
        </div>
      ) : (
        <div className="editor-empty">
          <p>Выберите существующий интерфейс или создайте новый</p>
        </div>
      )}
    </div>
  )
}

function ensurePanelOpen(panel: HTMLElement | null | undefined): void {
  if (
    !panel?.classList.contains('left-panel--collapsed') &&
    !panel?.classList.contains('editor-stack-panel--collapsed')
  ) return
  panel.querySelector<HTMLButtonElement>('.panel-head--toggle')?.click()
}
