import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ChangeEvent,
  type FormEvent,
  type MouseEventHandler,
  type ReactNode,
} from 'react'
import './accessibility.css'
import { cleanVoiceLabel, firstVoiceLabel, sameVoiceLabel } from './voiceLabels'
import {
  EDITOR_TELEMETRY_EVENT,
  readAccessibilityPreferences,
  type EditorTelemetryEvent,
  writeInteractionEvent,
  type VoiceTarget,
} from '../sc/interactionEvents'

type EditorTheme = 'light' | 'dark'
type PreferenceKey = 'theme' | 'speech_enabled' | 'voice_target'
type PreferenceSource = 'control' | 'voice' | 'text'

type EditorAccessibilityState = {
  theme: EditorTheme
  speechEnabled: boolean
  voiceTarget: VoiceTarget | null
}

type EditorAccessibilityContextValue = {
  state: EditorAccessibilityState
  busy: boolean
  recording: boolean
  transcribing: boolean
  transcriptionAvailable: boolean
  status: string
  savePreference: (
    key: PreferenceKey,
    value: string | boolean | VoiceTarget,
    source?: PreferenceSource,
    commandText?: string,
  ) => Promise<void>
  announce: (text: string) => void
  setStatus: (text: string) => void
  startVoiceSearch: () => Promise<void>
}

const API_BASE = 'http://localhost:8765'
const USER_ID = 'student_demo_replay'
const INTERFACE_ID = 'ostis_ui_editor'
const SESSION_KEY = 'ostis-ui-editor-adaptation-session'
const MAX_RECORDING_MS = 12000

const DEFAULT_STATE: EditorAccessibilityState = {
  theme: 'light',
  speechEnabled: false,
  voiceTarget: null,
}

const AccessibilityContext = createContext<EditorAccessibilityContextValue | null>(null)

function getSessionId(): string {
  try {
    const existing = sessionStorage.getItem(SESSION_KEY)
    if (existing) return existing
    const created = crypto.randomUUID()
    sessionStorage.setItem(SESSION_KEY, created)
    return created
  } catch {
    return 'editor-session-' + Date.now()
  }
}

function speak(text: string): void {
  if (!('speechSynthesis' in window)) return
  window.speechSynthesis.cancel()
  const utterance = new SpeechSynthesisUtterance(text)
  utterance.lang = 'ru-RU'
  utterance.rate = 1
  window.speechSynthesis.speak(utterance)
}

type InteractionDescription = {
  actionId: 'click_control' | 'select_component' | 'select_library_type' | 'select_option' | 'toggle_library_group' | 'search_query_changed'
  label: string
  announcement: string
  elementId?: string
  elementNodeId?: string
  elementType?: string
  region: string
  property?: string
  newValue?: string
}

function visibleControlText(control: HTMLElement): string {
  const clone = control.cloneNode(true) as HTMLElement
  clone.querySelectorAll(
    '[aria-hidden="true"], [role="img"], svg, [data-icon], .tree-twist, .panel-head__mark, .prop-id, .canvas-handle',
  )
    .forEach((element) => element.remove())
  return cleanVoiceLabel(clone.textContent || '')
}

function regionFor(element: Element): string {
  if (element.closest('.left-panel--structure')) return 'Панель вложений'
  if (element.closest('.left-panel--library')) return 'Библиотека компонентов'
  if (element.closest('.editor-col--side')) return 'Боковая панель свойств'
  if (element.closest('.work-area')) return 'Рабочая область'
  if (element.closest('.editor-toolbar')) return 'Панель инструментов'
  return 'Интерфейс редактора'
}

function describeClick(target: Element): InteractionDescription | null {
  const component = target.closest<HTMLElement>('.canvas-item-wrap[data-id], [data-contains-id]')
  if (component) {
    const type = cleanVoiceLabel(component.dataset.voiceType || '')
    const label = firstVoiceLabel(
      component.dataset.voiceLabel,
      component.querySelector('.tree-row__text, .canvas-item__title, .canvas-item__badge')?.textContent,
      type,
    )
    if (label) {
      return {
        actionId: 'select_component',
        label,
        announcement: type && !sameVoiceLabel(label, type)
          ? `Выбран компонент: ${label}, тип ${type}`
          : `Выбран компонент: ${label}`,
        elementId: component.dataset.containsId || component.dataset.id,
        elementNodeId: component.dataset.containsId || component.dataset.id,
        elementType: type || undefined,
        region: regionFor(component),
      }
    }
  }

  const control = target.closest<HTMLElement>('button, [role="button"], [data-editor-action]')
  if (!control || control.closest('[data-editor-a11y-controls]')) return null
  if (control instanceof HTMLButtonElement && control.disabled) return null

  const libraryRow = control.closest('.left-panel--library .tree-row')
  if (libraryRow) {
    const label = firstVoiceLabel(
      control.querySelector('.tree-row__text')?.textContent,
      visibleControlText(control),
      control.getAttribute('aria-label'),
      control.title,
    )
    if (!label) return null
    const item = control.closest('.tree-item')
    if (item?.querySelector(':scope > .tree-list')) {
      return {
        actionId: 'toggle_library_group',
        label,
        announcement: `Переключён раздел библиотеки: ${label}`,
        region: regionFor(control),
      }
    }
    return {
      actionId: 'select_library_type',
      label,
      announcement: `Выбран тип компонента: ${label}`,
      elementType: label,
      region: regionFor(control),
    }
  }

  let label = firstVoiceLabel(
    control.dataset.voiceLabel,
    control.querySelector('.panel-head__label-row, .panel-head__label, .tree-row__text')?.textContent,
    visibleControlText(control),
    control.getAttribute('aria-label'),
    control.title,
  )
  if (!label && /^[\s×✕✖✗✘☓⨯❌xX]+$/u.test(control.textContent || '')) {
    const attached = cleanVoiceLabel(control.parentElement?.querySelector('.prop-link-text')?.textContent || '')
    if (attached) label = `Удалить вложение ${attached}`
  }
  if (!label) return null
  return {
    actionId: 'click_control',
    label,
    announcement: `Нажато: ${label}`,
    elementId: control.dataset.actionId,
    elementType: control.dataset.actionType,
    region: regionFor(control),
  }
}

function describeSelection(target: EventTarget | null): InteractionDescription | null {
  if (!(target instanceof HTMLSelectElement) || target.closest('[data-editor-a11y-controls]')) return null
  const option = target.selectedOptions[0]
  if (!option || option.disabled || !option.value) return null
  const type = cleanVoiceLabel(option.dataset.voiceType || target.dataset.voiceType || '')
  const label = firstVoiceLabel(option.dataset.voiceLabel, option.textContent, type)
  if (!label) return null
  const ownerLabel = cleanVoiceLabel(target.closest('label')?.querySelector('span')?.textContent || '')
  const attachment = ownerLabel.toLowerCase().includes('влож')
  const labelAndType = type && !sameVoiceLabel(label, type) ? `${label}, тип ${type}` : label
  return {
    actionId: 'select_option',
    label,
    announcement: attachment
      ? `Выбрано вложение: ${labelAndType}`
      : `Выбрано: ${labelAndType}`,
    elementId: option.value,
    elementType: type || undefined,
    region: regionFor(target),
  }
}

function describeSearchInput(target: EventTarget | null): InteractionDescription | null {
  if (!(target instanceof HTMLInputElement)) return null
  const isComponentSearch = target.id === 'editor_component_library_search'
  const isVoiceTargetSearch = target.id === 'editor_voice_target_search'
  if (!isComponentSearch && !isVoiceTargetSearch) return null
  return {
    actionId: 'search_query_changed',
    label: isComponentSearch ? 'Поиск типового компонента' : 'Поиск элемента интерфейса',
    announcement: '',
    elementId: target.id,
    elementNodeId: target.id,
    elementType: 'search',
    region: isComponentSearch ? 'Библиотека компонентов' : 'Панель доступности',
    property: 'query',
    newValue: target.value,
  }
}

function describeOptionMouseDown(target: EventTarget | null): InteractionDescription | null {
  if (!(target instanceof HTMLOptionElement)) return null
  const select = target.closest('select.prop-target-select')
  if (!select || target.disabled || !target.value) return null
  const type = cleanVoiceLabel(target.dataset.voiceType || '')
  const label = firstVoiceLabel(target.dataset.voiceLabel, target.textContent, type)
  if (!label) return null
  const ownerLabel = cleanVoiceLabel(select.closest('label')?.querySelector('span')?.textContent || '')
  const labelAndType = type && !sameVoiceLabel(label, type) ? `${label}, тип ${type}` : label
  return {
    actionId: 'select_option',
    label,
    announcement: ownerLabel.toLowerCase().includes('влож')
      ? `Выбрано вложение: ${labelAndType}`
      : `Выбрано: ${labelAndType}`,
    elementId: target.value,
    elementType: type || undefined,
    region: regionFor(select),
  }
}

function sendInteraction(description: InteractionDescription): void {
  const activeInterfaceId = document.querySelector<HTMLElement>(
    '.editor-accessibility-root',
  )?.dataset.adaptationInterfaceId
  void writeInteractionEvent({
    id: crypto.randomUUID(),
    userId: USER_ID,
    interfaceId: activeInterfaceId || INTERFACE_ID,
    sessionId: getSessionId(),
    timestamp: new Date().toISOString(),
    eventType: 'ui_interaction',
    actionId: description.actionId,
    elementId: description.elementId,
    elementNodeId: description.elementNodeId,
    elementLabel: description.label,
    elementType: description.elementType,
    region: description.region,
    message: description.announcement || undefined,
    property: description.property,
    newValue: description.newValue,
  }).catch((error: unknown) => {
    window.dispatchEvent(new CustomEvent('editor:adaptation-event-error', {
      detail: { message: error instanceof Error ? error.message : String(error) },
    }))
  })
}

function audioFilename(mimeType: string): string {
  const normalized = mimeType.toLowerCase()
  if (normalized.includes('ogg')) return 'voice-command.ogg'
  if (normalized.includes('mp4') || normalized.includes('m4a')) return 'voice-command.m4a'
  if (normalized.includes('wav')) return 'voice-command.wav'
  return 'voice-command.webm'
}

export function useEditorAccessibility(): EditorAccessibilityContextValue {
  const value = useContext(AccessibilityContext)
  if (!value) {
    throw new Error('useEditorAccessibility must be used inside EditorAccessibilityProvider')
  }
  return value
}

export function EditorAccessibilityProvider({ children }: { children: ReactNode }) {
  const [state, setState] = useState(DEFAULT_STATE)
  const [busy, setBusy] = useState(true)
  const [recording, setRecording] = useState(false)
  const [transcribing, setTranscribing] = useState(false)
  const [transcriptionAvailable, setTranscriptionAvailable] = useState(false)
  const [status, setStatus] = useState('Загружаю настройки из базы знаний…')
  const recorderRef = useRef<MediaRecorder | null>(null)
  const streamRef = useRef<MediaStream | null>(null)
  const chunksRef = useRef<Blob[]>([])
  const recordTimeoutRef = useRef<number | null>(null)
  const lastInteractionRef = useRef({ key: '', at: 0 })

  useEffect(() => {
    const onEventError = (event: Event) => {
      const detail = (event as CustomEvent<{ message?: string }>).detail
      setStatus('Действие не записалось в базу знаний: ' + (detail?.message || 'ошибка соединения'))
    }
    window.addEventListener('editor:adaptation-event-error', onEventError)
    return () => window.removeEventListener('editor:adaptation-event-error', onEventError)
  }, [])

  useEffect(() => {
    const onTelemetry = (event: Event) => {
      const detail = (event as CustomEvent<EditorTelemetryEvent>).detail
      if (!detail?.actionId) return
      const interfaceId = detail.interfaceId || document.querySelector<HTMLElement>(
        '.editor-accessibility-root',
      )?.dataset.adaptationInterfaceId || INTERFACE_ID
      void writeInteractionEvent({
        ...detail,
        id: crypto.randomUUID(),
        userId: USER_ID,
        interfaceId,
        sessionId: getSessionId(),
        timestamp: new Date().toISOString(),
      }).catch((error: unknown) => {
        window.dispatchEvent(new CustomEvent('editor:adaptation-event-error', {
          detail: { message: error instanceof Error ? error.message : String(error) },
        }))
      })
    }
    window.addEventListener(EDITOR_TELEMETRY_EVENT, onTelemetry)
    return () => window.removeEventListener(EDITOR_TELEMETRY_EVENT, onTelemetry)
  }, [])

  const readState = useCallback(async () => {
    const [preferences, healthResponse] = await Promise.all([
      readAccessibilityPreferences(USER_ID),
      fetch(API_BASE + '/api/health'),
    ])
    const health = await healthResponse.json()
    if (!healthResponse.ok || health.ok !== true) {
      throw new Error(health.error || 'HTTP ' + healthResponse.status)
    }
    return {
      state: {
        theme: preferences.theme,
        speechEnabled: preferences.speech_enabled,
        voiceTarget: preferences.voice_target,
      } satisfies EditorAccessibilityState,
      transcriptionAvailable: health.groq_transcription_available === true,
    }
  }, [])

  useEffect(() => {
    let active = true
    readState()
      .then((loaded) => {
        if (!active) return
        setState(loaded.state)
        setTranscriptionAvailable(loaded.transcriptionAvailable)
        setStatus(loaded.transcriptionAvailable
          ? 'Настройки загружены из базы знаний'
          : 'Настройки загружены; задайте GROQ_API_KEY в .env рабочей папки для голоса')
      })
      .catch((error: unknown) => {
        if (!active) return
        setStatus('База знаний недоступна: ' + (error instanceof Error ? error.message : String(error)))
      })
      .finally(() => {
        if (active) setBusy(false)
      })
    return () => {
      active = false
    }
  }, [readState])

  const savePreference = useCallback(async (
    key: PreferenceKey,
    value: string | boolean | VoiceTarget,
    source: PreferenceSource = 'control',
    commandText?: string,
  ) => {
    setBusy(true)
    try {
      const previous = key === 'theme'
        ? state.theme
        : key === 'speech_enabled'
          ? state.speechEnabled
          : state.voiceTarget || ''
      const targetRequest = key === 'voice_target'
      const sourceControlId = source === 'voice'
        ? 'editor_voice_show_button'
        : source === 'text'
          ? 'editor_voice_target_search'
          : targetRequest
            ? 'editor_voice_target_submit'
            : key === 'theme' ? 'editor_a11y_theme_toggle' : 'editor_a11y_speech_toggle'
      const event = {
        id: crypto.randomUUID(),
        userId: USER_ID,
        interfaceId: INTERFACE_ID,
        sessionId: getSessionId(),
        timestamp: new Date().toISOString(),
        eventType: targetRequest ? 'ui_interaction' : 'manual_override',
        actionId: targetRequest
          ? 'show_target'
          : source === 'voice' ? 'voice_set_' + key
            : source === 'text' ? 'text_set_' + key : 'editor_set_' + key,
        elementId: sourceControlId,
        elementNodeId: sourceControlId,
        elementLabel: source === 'voice'
          ? 'Показать голосом'
          : source === 'text'
            ? 'Поиск элемента интерфейса'
            : targetRequest
              ? 'Кнопка поиска элемента'
              : key === 'theme' ? 'Переключатель темы' : 'Переключатель озвучивания',
        elementType: source === 'text' ? 'input' : 'button',
        region: 'editor_region_accessibility_toolbar',
        message: commandText,
        ...(!targetRequest ? { property: key } : {}),
        ...(targetRequest
          ? { target: value as VoiceTarget }
          : {
              oldValue: previous as string | boolean,
              newValue: value as string | boolean,
            }),
      } as const
      await writeInteractionEvent(event)
      setState((current) => key === 'theme'
        ? { ...current, theme: value as EditorTheme }
        : key === 'speech_enabled'
          ? { ...current, speechEnabled: value as boolean }
          : { ...current, voiceTarget: value as VoiceTarget })
      setStatus(targetRequest
        ? 'Display request stored in the SC knowledge base'
        : 'Preference event stored in the SC knowledge base')
    } catch (error) {
      setStatus('Could not write preference to the knowledge base: ' + (error instanceof Error ? error.message : String(error)))
      throw error
    } finally {
      setBusy(false)
    }
  }, [state])
  const transcribeAudio = useCallback(async (blob: Blob) => {
    if (!transcriptionAvailable) {
      setStatus('Для распознавания задайте GROQ_API_KEY в .env рабочей папки и перезапустите adaptation')
      return
    }
    if (blob.size === 0) {
      setStatus('Не записан звук. Повторите запись и говорите ближе к микрофону.')
      return
    }

    setTranscribing(true)
    setStatus('Отправляю запись в Groq Whisper Turbo…')
    try {
      const bytes = new Uint8Array(await blob.arrayBuffer())
      let binary = ''
      const chunkSize = 0x8000
      for (let offset = 0; offset < bytes.length; offset += chunkSize) {
        binary += String.fromCharCode(...bytes.subarray(offset, offset + chunkSize))
      }
      const response = await fetch(API_BASE + '/api/editor/transcribe', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          audio_base64: btoa(binary),
          mime_type: blob.type || 'audio/webm',
          filename: audioFilename(blob.type || 'audio/webm'),
        }),
      })
      const data = await response.json()
      if (!response.ok || data.ok !== true) {
        throw new Error(data.error || 'HTTP ' + response.status)
      }
      const phrase = typeof data.text === 'string' ? data.text.trim() : ''
      if (!phrase) {
        setStatus('Whisper не распознал речь. Попробуйте сказать команду ещё раз.')
        return
      }
      setStatus('Распознано Whisper: «' + phrase + '»')
      window.dispatchEvent(new CustomEvent('editor:voice-search', {
        detail: { phrase, source: 'voice' },
      }))
    } catch (error) {
      setStatus('Ошибка распознавания: ' + (error instanceof Error ? error.message : String(error)))
    } finally {
      setTranscribing(false)
    }
  }, [transcriptionAvailable])

  const startVoiceSearch = useCallback(async () => {
    if (recording) {
      const recorder = recorderRef.current
      if (recorder && recorder.state !== 'inactive') {
        setStatus('Останавливаю запись и распознаю команду…')
        recorder.stop()
      }
      return
    }
    if (!transcriptionAvailable) {
      setStatus('Добавьте GROQ_API_KEY в .env рабочей папки и перезапустите adaptation')
      return
    }
    if (!navigator.mediaDevices?.getUserMedia || typeof MediaRecorder === 'undefined') {
      setStatus('Запись микрофона не поддерживается. Введите название элемента в поле поиска.')
      return
    }

    let stream: MediaStream | null = null
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: true })
      streamRef.current = stream
      chunksRef.current = []
      const mimeType = [
        'audio/webm;codecs=opus',
        'audio/webm',
        'audio/ogg;codecs=opus',
        'audio/mp4',
      ].find((candidate) => MediaRecorder.isTypeSupported(candidate))
      const recorder = new MediaRecorder(stream, mimeType ? { mimeType } : undefined)
      recorderRef.current = recorder
      recorder.ondataavailable = (event) => {
        if (event.data.size > 0) chunksRef.current.push(event.data)
      }
      recorder.onerror = () => {
        setStatus('Не удалось записать звук с микрофона')
        stream?.getTracks().forEach((track) => track.stop())
        streamRef.current = null
        recorderRef.current = null
        setRecording(false)
      }
      recorder.onstop = () => {
        if (recordTimeoutRef.current !== null) {
          window.clearTimeout(recordTimeoutRef.current)
          recordTimeoutRef.current = null
        }
        stream?.getTracks().forEach((track) => track.stop())
        streamRef.current = null
        recorderRef.current = null
        setRecording(false)
        const blob = new Blob(chunksRef.current, { type: recorder.mimeType || 'audio/webm' })
        chunksRef.current = []
        void transcribeAudio(blob)
      }
      recorder.start(250)
      setRecording(true)
      setStatus('Говорите команду и нажмите «Готово»; запись остановится автоматически через 12 секунд')
      recordTimeoutRef.current = window.setTimeout(() => {
        if (recorder.state !== 'inactive') {
          setStatus('Время записи вышло, распознаю команду…')
          recorder.stop()
        }
      }, MAX_RECORDING_MS)
    } catch (error) {
      stream?.getTracks().forEach((track) => track.stop())
      streamRef.current = null
      recorderRef.current = null
      setRecording(false)
      setStatus('Нет доступа к микрофону: ' + (error instanceof Error ? error.message : String(error)))
    }
  }, [recording, transcriptionAvailable, transcribeAudio])

  useEffect(() => () => {
    if (recordTimeoutRef.current !== null) window.clearTimeout(recordTimeoutRef.current)
    if (recorderRef.current) {
      recorderRef.current.onstop = null
      if (recorderRef.current.state !== 'inactive') recorderRef.current.stop()
    }
    streamRef.current?.getTracks().forEach((track) => track.stop())
    if ('speechSynthesis' in window) window.speechSynthesis.cancel()
  }, [])

  const announce = useCallback((text: string) => {
    if (state.speechEnabled) speak(text)
  }, [state.speechEnabled])

  const reportInteraction = useCallback((description: InteractionDescription, announce = true) => {
    const key = [description.actionId, description.elementId || '', description.label, description.newValue || ''].join('|')
    const now = Date.now()
    if (lastInteractionRef.current.key === key && now - lastInteractionRef.current.at < 400) return
    lastInteractionRef.current = { key, at: now }
    sendInteraction(description)
    if (announce && state.speechEnabled && description.announcement) speak(description.announcement)
  }, [state.speechEnabled])

  const onClickCapture: MouseEventHandler<HTMLDivElement> = useCallback((event) => {
    if (!(event.target instanceof Element)) return
    const description = describeClick(event.target)
    if (description) reportInteraction(description)
  }, [reportInteraction])

  const onMouseDownCapture: MouseEventHandler<HTMLDivElement> = useCallback((event) => {
    const description = describeOptionMouseDown(event.target)
    if (description) reportInteraction(description)
  }, [reportInteraction])

  const onChangeCapture = useCallback((event: ChangeEvent<HTMLDivElement>) => {
    const description = describeSearchInput(event.target) || describeSelection(event.target)
    if (description) reportInteraction(description, description.actionId !== 'search_query_changed')
  }, [reportInteraction])

  const submitTextSearch = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    const input = event.currentTarget.elements.namedItem('voice-target')
    if (!(input instanceof HTMLInputElement) || !input.value.trim()) return
    window.dispatchEvent(new CustomEvent('editor:voice-search', {
      detail: { phrase: 'покажи ' + input.value.trim(), source: 'text' },
    }))
    input.value = ''
  }

  const value = useMemo<EditorAccessibilityContextValue>(() => ({
    state,
    busy,
    recording,
    transcribing,
    transcriptionAvailable,
    status,
    savePreference,
    announce,
    setStatus,
    startVoiceSearch,
  }), [
    state,
    busy,
    recording,
    transcribing,
    transcriptionAvailable,
    status,
    savePreference,
    announce,
    startVoiceSearch,
  ])

  return (
    <AccessibilityContext.Provider value={value}>
      <div
        className="editor-accessibility-root"
        data-editor-theme={state.theme}
        onClickCapture={onClickCapture}
        onMouseDownCapture={onMouseDownCapture}
        onChangeCapture={onChangeCapture}
      >
        <section className="editor-accessibility-bar" data-editor-a11y-controls aria-label="Доступность редактора">
          <button
            id="editor_a11y_theme_toggle"
            type="button"
            aria-pressed={state.theme === 'dark'}
            onClick={() => void savePreference('theme', state.theme === 'dark' ? 'light' : 'dark').catch(() => undefined)}
            disabled={busy || recording || transcribing}
          >
            {state.theme === 'dark' ? 'Тёмная тема включена' : 'Включить тёмную тему'}
          </button>
          <button
            id="editor_a11y_speech_toggle"
            type="button"
            aria-pressed={state.speechEnabled}
            onClick={() => void savePreference('speech_enabled', !state.speechEnabled).catch(() => undefined)}
            disabled={busy || recording || transcribing}
          >
            {state.speechEnabled ? 'Режим для слабовидящих включён' : 'Режим для слабовидящих'}
          </button>
          <button
            id="editor_voice_show_button"
            type="button"
            onClick={() => void startVoiceSearch()}
            disabled={busy || transcribing}
            title={transcriptionAvailable
              ? 'Запишите команду голосом для Groq Whisper Turbo'
              : 'Задайте GROQ_API_KEY в .env рабочей папки, чтобы включить распознавание'}
          >
            {recording ? 'Готово, распознать' : transcribing ? 'Распознаю…' : '🎙 Показать голосом'}
          </button>
          <form className="editor-accessibility-bar__search" onSubmit={submitTextSearch}>
            <input id="editor_voice_target_search" name="voice-target" aria-label="Название элемента интерфейса" placeholder="или введите название элемента" />
            <button id="editor_voice_target_submit" type="submit" disabled={busy || recording || transcribing}>Найти</button>
          </form>
          <span className="editor-accessibility-bar__status" role="status" aria-live="polite">{status}</span>
        </section>
        {children}
      </div>
    </AccessibilityContext.Provider>
  )
}
