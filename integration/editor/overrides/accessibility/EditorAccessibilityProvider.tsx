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

type EditorTheme = 'light' | 'dark'
type PreferenceKey = 'theme' | 'speech_enabled' | 'voice_target'

type EditorAccessibilityState = {
  theme: EditorTheme
  speechEnabled: boolean
  voiceTarget: string | null
}

type EditorAccessibilityContextValue = {
  state: EditorAccessibilityState
  busy: boolean
  recording: boolean
  transcribing: boolean
  transcriptionAvailable: boolean
  status: string
  savePreference: (key: PreferenceKey, value: string | boolean) => Promise<void>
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

function stateFromApi(value: Record<string, unknown>): EditorAccessibilityState {
  return {
    theme: value.theme === 'dark' ? 'dark' : 'light',
    speechEnabled: value.speech_enabled === true,
    voiceTarget: typeof value.voice_target === 'string' && value.voice_target
      ? value.voice_target
      : null,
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

function accessibleLabel(target: Element): string {
  const control = target.closest(
    'button, input, select, textarea, [role="button"], [data-voice-label], [data-contains-id]',
  ) || target.closest('label')?.querySelector('button, input, select, textarea')
  if (!(control instanceof HTMLElement)) return ''

  const label = control.dataset.voiceLabel
    || control.getAttribute('aria-label')
    || control.getAttribute('title')
  if (label && label.trim()) return label.trim()

  if (control instanceof HTMLSelectElement) {
    const selected = control.selectedOptions[0]?.textContent?.trim()
    if (selected) return selected
  }
  if (control instanceof HTMLInputElement && (control.type === 'text' || control.type === 'search')) {
    const text = control.value.trim() || control.placeholder.trim()
    if (text) return text
  }

  const wrappingLabel = control.closest('label')?.textContent?.trim()
  if (wrappingLabel) return wrappingLabel.replace(/\s+/g, ' ')
  return (control.textContent || '').replace(/\s+/g, ' ').trim().slice(0, 120)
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

  const readState = useCallback(async () => {
    const url = API_BASE + '/api/editor/state?user_id=' + encodeURIComponent(USER_ID)
    const response = await fetch(url)
    const data = await response.json()
    if (!response.ok || data.ok !== true) {
      throw new Error(data.error || 'HTTP ' + response.status)
    }
    return {
      state: stateFromApi(data.state || {}),
      transcriptionAvailable: data.groq_transcription_available === true,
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
    value: string | boolean,
  ) => {
    setBusy(true)
    setStatus('Записываю событие в базу знаний…')
    try {
      const response = await fetch(API_BASE + '/api/editor/event', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          user_id: USER_ID,
          interface_id: INTERFACE_ID,
          session_id: getSessionId(),
          property: key,
          new_value: value,
        }),
      })
      const data = await response.json()
      if (!response.ok || data.ok !== true) {
        throw new Error(data.error || 'HTTP ' + response.status)
      }
      setState(stateFromApi(data.state || {}))
      setStatus('Событие записано, состояние прочитано из базы знаний')
    } catch (error) {
      setStatus('Не удалось сохранить в базу знаний: ' + (error instanceof Error ? error.message : String(error)))
      throw error
    } finally {
      setBusy(false)
    }
  }, [])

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
      window.dispatchEvent(new CustomEvent('editor:voice-search', { detail: { phrase } }))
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
    if (!state.speechEnabled) {
      setStatus('Сначала включите озвучивание действий')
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
  }, [recording, state.speechEnabled, transcriptionAvailable, transcribeAudio])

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

  const onClickCapture: MouseEventHandler<HTMLDivElement> = useCallback((event) => {
    if (!state.speechEnabled || !(event.target instanceof Element)) return
    if (event.target.closest('[data-editor-a11y-controls]')) return
    const label = accessibleLabel(event.target)
    if (label) speak('Нажато: ' + label)
  }, [state.speechEnabled])

  const onThemeChange = (event: ChangeEvent<HTMLSelectElement>) => {
    void savePreference('theme', event.target.value as EditorTheme).catch(() => undefined)
  }
  const onSpeechChange = (event: ChangeEvent<HTMLInputElement>) => {
    void savePreference('speech_enabled', event.target.checked).catch(() => undefined)
  }
  const submitTextSearch = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault()
    const input = event.currentTarget.elements.namedItem('voice-target')
    if (!(input instanceof HTMLInputElement) || !input.value.trim()) return
    window.dispatchEvent(new CustomEvent('editor:voice-search', {
      detail: { phrase: 'покажи ' + input.value.trim() },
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
      >
        <section className="editor-accessibility-bar" data-editor-a11y-controls aria-label="Доступность редактора">
          <label className="editor-accessibility-bar__control">
            <span>Тема</span>
            <select value={state.theme} onChange={onThemeChange} disabled={busy || recording || transcribing}>
              <option value="light">Светлая</option>
              <option value="dark">Тёмная</option>
            </select>
          </label>
          <label className="editor-accessibility-bar__toggle">
            <input
              type="checkbox"
              checked={state.speechEnabled}
              onChange={onSpeechChange}
              disabled={busy || recording || transcribing}
            />
            <span>Озвучивать действия</span>
          </label>
          <button
            type="button"
            onClick={() => void startVoiceSearch()}
            disabled={busy || transcribing || (!state.speechEnabled && !recording)}
            title={transcriptionAvailable
              ? 'Запишите команду голосом для Groq Whisper Turbo'
              : 'Задайте GROQ_API_KEY в .env рабочей папки, чтобы включить распознавание'}
          >
            {recording ? 'Готово, распознать' : transcribing ? 'Распознаю…' : '🎙 Показать голосом'}
          </button>
          <form className="editor-accessibility-bar__search" onSubmit={submitTextSearch}>
            <input name="voice-target" aria-label="Название элемента интерфейса" placeholder="или введите название элемента" />
            <button type="submit" disabled={busy || recording || transcribing}>Найти</button>
          </form>
          <span className="editor-accessibility-bar__status" role="status" aria-live="polite">{status}</span>
        </section>
        {children}
      </div>
    </AccessibilityContext.Provider>
  )
}
