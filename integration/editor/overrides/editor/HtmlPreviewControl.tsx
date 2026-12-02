import { useCallback, useEffect, useRef, useState } from 'react'
import {
  isHtmlTranslatorAvailable,
  openHtmlPreview,
  readInterfaceRevision,
  showHtmlPreviewError,
  translateInterfaceToHtml,
  watchInterfaceHtml,
} from '../sc/previewHtml'
import { setActiveInterface } from '../sc/activeInterface'
import './htmlPreview.css'

type HtmlPreviewControlProps = {
  modelId: string
  scConnected: boolean
  scBusy: boolean
  hasActiveInterface: boolean
  hasUnsavedChanges: boolean
}

export function HtmlPreviewControl({
  modelId,
  scConnected,
  scBusy,
  hasActiveInterface,
  hasUnsavedChanges,
}: HtmlPreviewControlProps) {
  const [translatorAvailable, setTranslatorAvailable] = useState(false)
  const [checkingTranslator, setCheckingTranslator] = useState(false)
  const [previewBusy, setPreviewBusy] = useState(false)
  const [status, setStatus] = useState('')
  const previewWindow = useRef<Window | null>(null)
  const stopWatching = useRef<(() => Promise<void>) | null>(null)
  const activeModel = useRef(modelId)

  useEffect(() => {
    let current = true
    if (!scConnected) {
      setTranslatorAvailable(false)
      setCheckingTranslator(false)
      setStatus('Нет подключения к базе знаний')
      return () => {
        current = false
      }
    }

    setCheckingTranslator(true)
    void isHtmlTranslatorAvailable()
      .then((available) => {
        if (!current) return
        setTranslatorAvailable(available)
        setStatus(available ? '' : 'HTML-транслятор не загружен в базе знаний')
      })
      .catch(() => {
        if (!current) return
        setTranslatorAvailable(false)
        setStatus('Не удалось проверить HTML-транслятор в базе знаний')
      })
      .finally(() => {
        if (current) setCheckingTranslator(false)
      })

    return () => {
      current = false
    }
  }, [scConnected])

  const clearWatch = useCallback(() => {
    const unsubscribe = stopWatching.current
    stopWatching.current = null
    if (unsubscribe) void unsubscribe().catch(() => undefined)
  }, [])

  useEffect(() => {
    if (activeModel.current !== modelId) {
      activeModel.current = modelId
      clearWatch()
      const target = previewWindow.current
      if (target && !target.closed) target.close()
      previewWindow.current = null
      setStatus('')
    }
  }, [clearWatch, modelId])

  useEffect(
    () => () => {
      clearWatch()
      const target = previewWindow.current
      if (target && !target.closed) target.close()
      previewWindow.current = null
    },
    [clearWatch],
  )

  const openPreview = useCallback(async () => {
    if (!modelId || !translatorAvailable || previewBusy) return
    if (hasUnsavedChanges) {
      setStatus('Сначала сохраните изменения редактора')
      return
    }

    let target = previewWindow.current
    if (!target || target.closed) {
      target = window.open('about:blank', '_blank')
      if (!target) {
        setStatus('Разрешите всплывающие окна для предпросмотра')
        return
      }
      previewWindow.current = target
      target.document.open()
      target.document.write(
        '<!doctype html><html><head><meta charset="utf-8"><title>Предпросмотр из БЗ</title></head><body><p>Получаю HTML-представление из базы знаний…</p></body></html>',
      )
      target.document.close()
    }

    clearWatch()
    setPreviewBusy(true)
    setStatus('Запускаю HTML-трансляцию из базы знаний…')
    try {
      const initialVersion = await readInterfaceRevision(modelId)
      const html = await translateInterfaceToHtml(modelId)
      openHtmlPreview(html, target)
      await setActiveInterface(modelId)
      stopWatching.current = await watchInterfaceHtml(modelId, (updatedHtml) => {
        const currentTarget = previewWindow.current
        if (currentTarget && !currentTarget.closed) {
          openHtmlPreview(updatedHtml, currentTarget)
        }
      }, undefined, initialVersion)
      setStatus('Предпросмотр читает актуальное представление из базы знаний')
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error)
      if (!target.closed) {
        showHtmlPreviewError('Предпросмотр из базы знаний недоступен', message, target)
      }
      setStatus(`Ошибка предпросмотра: ${message}`)
    } finally {
      setPreviewBusy(false)
    }
  }, [clearWatch, hasUnsavedChanges, modelId, previewBusy, translatorAvailable])

  const disabled =
    !hasActiveInterface ||
    !scConnected ||
    scBusy ||
    checkingTranslator ||
    !translatorAvailable ||
    hasUnsavedChanges ||
    previewBusy
  const visibleStatus = hasUnsavedChanges
    ? 'Сохраните изменения перед предпросмотром'
    : !hasActiveInterface
      ? 'Выберите SC-интерфейс'
      : checkingTranslator
        ? 'Проверяю HTML-транслятор в БЗ…'
        : status

  return (
    <div className="editor-html-preview-controls">
      <button
        type="button"
        className="editor-html-preview-controls__button"
        onClick={() => void openPreview()}
        disabled={disabled}
        title={
          hasUnsavedChanges
            ? 'Сначала сохраните изменения редактора'
            : 'Сгенерировать и открыть HTML из базы знаний'
        }
      >
        {previewBusy ? 'Генерирую HTML…' : 'Предпросмотр HTML из БЗ'}
      </button>
      <span className="editor-html-preview-controls__status" role="status" aria-live="polite">
        {visibleStatus}
      </span>
    </div>
  )
}
