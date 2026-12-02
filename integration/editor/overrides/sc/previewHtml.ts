import {
  ScAddr,
  ScClient,
  ScConstruction,
  ScEventSubscriptionParams,
  ScEventType,
  ScTemplate,
  ScType,
} from 'ts-sc-client'
import { connectSc } from './connection'
import { toIdtf } from './idtf'

const ACTION_CLASS = 'action_translate_sc_to_html'
const NREL_HTML = 'nrel_html_representation'
const PREVIEW_TIMEOUT_MS = 30_000
const ACTION_POLL_MS = 50

type PreviewKeynodes = {
  action: ScAddr
  actionClass: ScAddr
  actionInitiated: ScAddr
  finished: ScAddr
  finishedOk: ScAddr
  finishedFail: ScAddr
  finishedError: ScAddr
  rrel1: ScAddr
  nrelHtml: ScAddr
}

type ActionOutcome = 'ok' | 'fail' | 'error'

async function findKeynode(
  client: ScClient,
  id: string,
): Promise<ScAddr | null> {
  const map = await client.resolveKeynodes([
    { id, type: new ScType() },
  ])
  const addr = map[id]
  return addr?.isValid() ? addr : null
}

async function isMemberOf(
  client: ScClient,
  classNode: ScAddr,
  element: ScAddr,
): Promise<boolean> {
  const templ = new ScTemplate()
  templ.triple(classNode, ScType.VarPermPosArc, element)
  const rows = await client.searchByTemplate(templ)
  return rows.length > 0
}

export function waitActionOutcome(
  client: ScClient,
  action: ScAddr,
  states: Pick<
    PreviewKeynodes,
    'finished' | 'finishedOk' | 'finishedFail' | 'finishedError'
  >,
  timeoutMs: number,
): Promise<ActionOutcome> {
  return new Promise((resolve, reject) => {
    let settled = false
    let checking = false
    let checkAgain = false
    let eventId: number | null = null

    const finish = (result?: ActionOutcome, err?: Error) => {
      if (settled) {
        return
      }
      settled = true
      clearTimeout(timeout)
      clearInterval(poll)
      if (eventId != null) {
        void client
          .destroyElementaryEventSubscriptions(eventId)
          .catch(() => undefined)
      }
      if (err) {
        reject(err)
      } else {
        resolve(result ?? 'error')
      }
    }

    const check = async () => {
      if (settled) {
        return
      }
      if (checking) {
        checkAgain = true
        return
      }
      checking = true
      try {
        // Finish() writes the concrete state before action_finished. Checking
        // all states also covers agents that finish with an exception.
        if (await isMemberOf(client, states.finishedOk, action)) {
          finish('ok')
        } else if (await isMemberOf(client, states.finishedFail, action)) {
          finish('fail')
        } else if (await isMemberOf(client, states.finishedError, action)) {
          finish('error')
        } else if (await isMemberOf(client, states.finished, action)) {
          finish('error')
        }
      } catch (err) {
        finish(
          undefined,
          err instanceof Error ? err : new Error('error.agentWaitFailed'),
        )
      } finally {
        checking = false
        if (checkAgain && !settled) {
          checkAgain = false
          void check()
        }
      }
    }

    const timeout = setTimeout(() => {
      finish(undefined, new Error('error.agentWaitTimeout'))
    }, timeoutMs)
    const poll = setInterval(() => void check(), ACTION_POLL_MS)

    void (async () => {
      try {
        await check()
        if (settled) {
          return
        }
        const [sub] = await client.createElementaryEventSubscriptions([
          new ScEventSubscriptionParams(
            action,
            ScEventType.AfterGenerateIncomingArc,
            () => void check(),
          ),
        ])
        if (settled) {
          await client.destroyElementaryEventSubscriptions(sub.id)
          return
        }
        eventId = sub.id
        await check()
      } catch (err) {
        finish(
          undefined,
          err instanceof Error ? err : new Error('error.agentWaitFailed'),
        )
      }
    })()
  })
}

async function requireKeynode(client: ScClient, id: string): Promise<ScAddr> {
  const addr = await findKeynode(client, id)
  if (!addr) {
    throw new Error(`error.keyMissing|${id}`)
  }
  return addr
}

async function resolvePreviewKeynodes(
  client: ScClient,
): Promise<PreviewKeynodes> {
  return {
    action: await requireKeynode(client, 'action'),
    actionClass: await requireKeynode(client, ACTION_CLASS),
    actionInitiated: await requireKeynode(client, 'action_initiated'),
    finished: await requireKeynode(client, 'action_finished'),
    finishedOk: await requireKeynode(
      client,
      'action_finished_successfully',
    ),
    finishedFail: await requireKeynode(
      client,
      'action_finished_unsuccessfully',
    ),
    finishedError: await requireKeynode(client, 'action_finished_with_error'),
    rrel1: await requireKeynode(client, 'rrel_1'),
    nrelHtml: await requireKeynode(client, NREL_HTML),
  }
}

export async function isHtmlTranslatorAvailable(
  client?: ScClient,
): Promise<boolean> {
  try {
    const sc = client ?? (await connectSc())
    // Availability is a read-only schema check. A real translation requires the
    // interface as rrel_1, so creating an argument-less probe action here would
    // make the correctly working HTMLTranslatorAgent reject the probe.
    const kn = await resolvePreviewKeynodes(sc)
    const [actionType] = await sc.getElementsTypes([kn.actionClass])
    return Boolean(actionType?.isNode() && actionType.isClass())
  } catch {
    return false
  }
}

async function resolveInterfaceNode(
  client: ScClient,
  modelId: string,
): Promise<ScAddr> {
  const idtf = toIdtf(modelId)
  const iface = await findKeynode(client, idtf)
  if (!iface) {
    throw new Error('error.ifaceMissingAfterSave')
  }
  return iface
}

async function readLinkString(client: ScClient, link: ScAddr): Promise<string> {
  const contents = await client.getLinkContents([link])
  const data = contents[0]?.data
  return data == null ? '' : String(data)
}

async function readHtmlFromInterface(
  client: ScClient,
  iface: ScAddr,
  nrelHtml: ScAddr,
): Promise<string | null> {
  const templ = new ScTemplate()
  templ.quintuple(
    iface,
    ScType.VarCommonArc,
    [ScType.VarNodeLink, '_html'],
    ScType.VarPermPosArc,
    nrelHtml,
  )
  const rows = await client.searchByTemplate(templ)
  for (let i = rows.length - 1; i >= 0; i -= 1) {
    const html = await readLinkString(client, rows[i].get('_html'))
    if (html.trim()) {
      return html
    }
  }
  return null
}

async function initiateTranslateAction(
  client: ScClient,
  iface: ScAddr,
  kn: PreviewKeynodes,
): Promise<void> {
  const build = new ScConstruction()
  build.generateNode(ScType.ConstNode, 'action')
  build.generateConnector(ScType.ConstPermPosArc, kn.action, 'action')
  build.generateConnector(ScType.ConstPermPosArc, kn.actionClass, 'action')
  build.generateConnector(ScType.ConstPermPosArc, 'action', iface, 'arg_arc')
  build.generateConnector(ScType.ConstPermPosArc, kn.rrel1, 'arg_arc')

  const created = await client.generateElements(build)
  const action = created[build.getIndex('action')]
  if (!action?.isValid()) {
    throw new Error('error.translateActionCreate')
  }

  const initiate = new ScConstruction()
  initiate.generateConnector(
    ScType.ConstPermPosArc,
    kn.actionInitiated,
    action,
  )
  await client.generateElements(initiate)

  // The waiter checks the current state before and after subscribing, so an
  // agent that finishes during initiation cannot be missed.
  const outcome = await waitActionOutcome(client, action, kn, PREVIEW_TIMEOUT_MS)
  if (outcome === 'fail') {
    throw new Error('error.translateAgentFailed')
  }
  if (outcome === 'error') {
    throw new Error('error.translateAgentError')
  }
}

export async function translateInterfaceToHtml(
  modelId: string,
  client?: ScClient,
): Promise<string> {
  const sc = client ?? (await connectSc())
  const kn = await resolvePreviewKeynodes(sc)
  const iface = await resolveInterfaceNode(sc, modelId)
  await initiateTranslateAction(sc, iface, kn)

  const html = await readHtmlFromInterface(sc, iface, kn.nrelHtml)
  if (!html) {
    throw new Error('error.htmlMissing')
  }
  return html
}

export async function readInterfaceHtml(
  modelId: string,
  client?: ScClient,
): Promise<string> {
  const sc = client ?? (await connectSc())
  const nrelHtml = await requireKeynode(sc, NREL_HTML)
  const iface = await resolveInterfaceNode(sc, modelId)
  const html = await readHtmlFromInterface(sc, iface, nrelHtml)
  if (!html) {
    throw new Error('error.htmlMissing')
  }
  return html
}

export async function watchInterfaceHtml(
  modelId: string,
  onHtml: (html: string) => void,
  client?: ScClient,
): Promise<() => Promise<void>> {
  const sc = client ?? (await connectSc())
  const iface = await resolveInterfaceNode(sc, modelId)
  let disposed = false
  let refreshing = false
  let refreshAgain = false
  let timer: ReturnType<typeof setTimeout> | null = null
  let lastHtml: string | null = null
  let lastModel: string | null = null
  let modelChecking = false

  const refresh = async () => {
    if (disposed || refreshing) {
      refreshAgain = true
      return
    }
    refreshing = true
    try {
      const html = await readInterfaceHtml(modelId, sc)
      if (!disposed && html !== lastHtml) {
        lastHtml = html
        onHtml(html)
      }
    } catch (err) {
      console.error('Failed to refresh HTML preview', err)
    } finally {
      refreshing = false
      if (refreshAgain && !disposed) {
        refreshAgain = false
        await refresh()
      }
    }
  }

  const [subscription] = await sc.createElementaryEventSubscriptions([
    new ScEventSubscriptionParams(
      iface,
      ScEventType.AfterGenerateOutgoingArc,
      () => {
        if (disposed) {
          return
        }
        if (timer) {
          clearTimeout(timer)
        }
        timer = setTimeout(() => {
          timer = null
          void refresh()
        }, 150)
      },
    ),
  ])

  // Read once after subscribing so that a translation which finished between
  // the initial preview request and subscription setup cannot be missed.
  void refresh()
  // The translator updates a stable SC-link in place; outgoing-arc events
  // alone cannot observe content changes. Poll the current representation
  // as a fallback and reload the preview only when the HTML actually changes.
  const poll = setInterval(() => {
    if (!disposed && !refreshing) void refresh()
  }, 1000)

  // The adaptation runtime changes SC property links. Some KB builds do not
  // automatically run the HTML translator for those edits, leaving the live
  // representation stale even though the authoritative model has changed.
  const syncModel = async () => {
    if (disposed || modelChecking) return
    modelChecking = true
    try {
      const response = await fetch(
        `http://localhost:8765/api/ui-state?interface_id=${encodeURIComponent(modelId)}`,
        { cache: 'no-store' },
      )
      if (!response.ok) throw new Error(`UI state request failed: ${response.status}`)
      const state = await response.json() as { model: unknown }
      const model = JSON.stringify(state.model)
      if (model !== lastModel) {
        const html = await translateInterfaceToHtml(modelId, sc)
        if (!disposed) {
          lastModel = model
          if (html !== lastHtml) {
            lastHtml = html
            onHtml(html)
          }
        }
      }
    } catch (err) {
      console.error('Failed to synchronize HTML preview with UI model', err)
    } finally {
      modelChecking = false
    }
  }
  void syncModel()
  const modelPoll = setInterval(() => void syncModel(), 2000)

  return async () => {
    disposed = true
    clearInterval(poll)
    clearInterval(modelPoll)
    if (timer) {
      clearTimeout(timer)
      timer = null
    }
    await sc.destroyElementaryEventSubscriptions(subscription.id)
  }
}

export function openHtmlPreview(html: string, target: Window): void {
  const url = URL.createObjectURL(
    new Blob([html], { type: 'text/html;charset=utf-8' }),
  )
  target.location.href = url
  window.setTimeout(() => URL.revokeObjectURL(url), 60_000)
}

export function showHtmlPreviewError(
  title: string,
  message: string,
  target: Window,
): void {
  // Keep the existing tab and replace the indefinite pending message with the
  // actual failure. DOM textContent is used so model/agent text is not markup.
  target.document.open()
  target.document.write(
    '<!doctype html><html><head><meta charset="utf-8"><title></title></head>' +
      '<body><main><h1></h1><pre></pre></main></body></html>',
  )
  target.document.close()
  target.document.title = title
  const heading = target.document.querySelector('h1')
  const details = target.document.querySelector('pre')
  if (heading) {
    heading.textContent = title
  }
  if (details) {
    details.textContent = message
  }
}
