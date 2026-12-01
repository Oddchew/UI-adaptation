import {
  ScAddr,
  ScClient,
  ScTemplate,
  ScType,
} from 'ts-sc-client'
import { connectSc } from './connection'
import { escapeScsContent, toIdtf } from './idtf'

export type InteractionEventInput = {
  id: string
  userId: string
  interfaceId: string
  sessionId?: string
  elementNodeId?: string
  timestamp: string
  eventType: 'ui_interaction' | 'manual_override' | 'successful_action' | 'error'
  actionId?: string
  elementId?: string
  elementLabel?: string
  elementType?: string
  region?: string
  message?: string
  property?: string
  oldValue?: string | boolean | number | null
  newValue?: string | boolean | number | null
  errorCode?: string
  durationMs?: number
  target?: VoiceTarget
}

export type EditorTelemetryEvent = Omit<
  InteractionEventInput,
  'id' | 'userId' | 'interfaceId' | 'sessionId' | 'timestamp'
> & { interfaceId?: string }

export const EDITOR_TELEMETRY_EVENT = 'editor:adaptation-telemetry'

/** Forward semantic editor outcomes to the accessibility provider for SC persistence. */
export function dispatchEditorTelemetry(event: EditorTelemetryEvent): void {
  window.dispatchEvent(new CustomEvent<EditorTelemetryEvent>(EDITOR_TELEMETRY_EVENT, {
    detail: event,
  }))
}

export type VoiceTarget = {
  interface_id: string
  target_id: string
  scope: 'canvas' | 'tree' | 'chrome'
  label: string
}

export type AccessibilityPreferences = {
  theme: 'light' | 'dark'
  speech_enabled: boolean
  voice_target: VoiceTarget | null
}

const DEFAULT_PREFERENCES: AccessibilityPreferences = {
  theme: 'light',
  speech_enabled: false,
  voice_target: null,
}

function valueText(value: string | boolean | number): string {
  return String(value)
}

type EventChainState = { lastEventId: string; sequenceIndex: number }

const chainWrites = new Map<string, Promise<void>>()

function chainStorageKey(event: InteractionEventInput): string {
  return `ostis-ui-event-chain:${event.userId}:${event.interfaceId}:${event.sessionId || 'default'}`
}

function readChainState(event: InteractionEventInput): EventChainState {
  try {
    const raw = sessionStorage.getItem(chainStorageKey(event))
    if (!raw) return { lastEventId: '', sequenceIndex: 0 }
    const parsed = JSON.parse(raw) as Partial<EventChainState>
    return {
      lastEventId: typeof parsed.lastEventId === 'string' ? parsed.lastEventId : '',
      sequenceIndex: Number.isSafeInteger(parsed.sequenceIndex) && Number(parsed.sequenceIndex) >= 0
        ? Number(parsed.sequenceIndex)
        : 0,
    }
  } catch {
    return { lastEventId: '', sequenceIndex: 0 }
  }
}

function saveChainState(event: InteractionEventInput, state: EventChainState): void {
  try {
    sessionStorage.setItem(chainStorageKey(event), JSON.stringify(state))
  } catch {
    // The in-memory queue still orders writes for this page if storage is unavailable.
  }
}

function eventGraph(
  event: InteractionEventInput,
  chain: EventChainState,
  resolvedInterfaceNode: boolean,
  resolvedElementNode: boolean,
  resolvedTargetInterfaceNode: boolean,
  resolvedTargetElementNode: boolean,
): string {
  const node = toIdtf(`ui_event_${event.id}`)
  const sessionNode = toIdtf(`ui_event_session_${event.sessionId || 'default'}`)
  const eventClass = event.eventType === 'manual_override'
    ? 'concept_manual_override_event'
    : event.eventType === 'successful_action'
      ? 'concept_successful_action_event'
      : event.eventType === 'error'
        ? 'concept_error_event'
        : 'concept_ui_interaction_event'
  const lines = [
    `${node} <- concept_interaction_event;;`,
    `${node} <- ${eventClass};;`,
    `${sessionNode} <- concept_ui_event_session;;`,
    `${node} => nrel_event_session_node: ${sessionNode};;`,
    `${sessionNode} => nrel_session_has_event: ${node};;`,
    `${node} => nrel_event_sequence_index: [${chain.sequenceIndex + 1}];;`,
    `${node} => nrel_event_processing_status: concept_event_processing_status_pending;;`,
    `ui_adaptation_event_trigger_queue => nrel_queue_pending_event: ${node};;`,
  ]
  if (chain.lastEventId) {
    const previousNode = toIdtf(`ui_event_${chain.lastEventId}`)
    lines.push(
      `${node} => nrel_event_previous: ${previousNode};;`,
      `${previousNode} => nrel_event_next: ${node};;`,
    )
  }
  if (resolvedInterfaceNode) {
    lines.push(`${node} => nrel_event_interface_node: ${toIdtf(event.interfaceId)};;`)
  }
  if (resolvedElementNode && event.elementNodeId) {
    lines.push(`${node} => nrel_event_element_node: ${toIdtf(event.elementNodeId)};;`)
  }
  if (event.target && resolvedTargetInterfaceNode) {
    lines.push(
      `${node} => nrel_event_target_interface_node: ${toIdtf(event.target.interface_id)};;`,
    )
  }
  if (event.target && resolvedTargetElementNode) {
    lines.push(
      `${node} => nrel_event_target_element_node: ${toIdtf(event.target.target_id)};;`,
    )
  }
  const fields: Array<[string, string | boolean | number | null | undefined]> = [
    ['nrel_event_id', event.id],
    ['nrel_event_schema_version', 1],
    ['nrel_event_user', event.userId],
    ['nrel_event_interface', event.interfaceId],
    ['nrel_event_type', event.eventType],
    ['nrel_event_timestamp', event.timestamp],
    ['nrel_event_session', event.sessionId],
    ['nrel_event_element', event.elementId],
    ['nrel_event_label', event.elementLabel],
    ['nrel_event_element_type', event.elementType],
    ['nrel_event_region', event.region],
    ['nrel_action_id', event.actionId],
    ['nrel_event_message', event.message],
    ['nrel_changed_property', event.property],
    ['nrel_old_value', event.oldValue],
    ['nrel_new_value', event.newValue],
    ['nrel_error_code', event.errorCode],
    ['nrel_duration_ms', event.durationMs],
  ]
  if (event.target) {
    fields.push(
      ['nrel_event_target_interface', event.target.interface_id],
      ['nrel_event_target_element', event.target.target_id],
      ['nrel_event_target_scope', event.target.scope],
      ['nrel_event_target_label', event.target.label],
    )
  }

  for (const [relation, value] of fields) {
    if (value == null) continue
    lines.push(`${node} => ${relation}: [${escapeScsContent(valueText(value))}];;`)
  }
  return `${lines.join('\n')}\n`
}

/** Write a typed event graph and mark it pending for the adaptation worker. */
export async function writeInteractionEvent(
  event: InteractionEventInput,
  client?: ScClient,
): Promise<void> {
  const key = chainStorageKey(event)
  const previous = chainWrites.get(key) ?? Promise.resolve()
  const write = previous.then(async () => {
    const sc = client ?? await connectSc()
    let state = readChainState(event)
    if (state.lastEventId) {
      const previousNodeId = toIdtf(`ui_event_${state.lastEventId}`)
      const previousNode = await sc.resolveKeynodes([
        { id: previousNodeId, type: new ScType() },
      ])
      if (!previousNode[previousNodeId]?.isValid()) {
        state = { lastEventId: '', sequenceIndex: 0 }
      }
    }
    const interfaceNodeId = toIdtf(event.interfaceId)
    const elementNodeId = event.elementNodeId ? toIdtf(event.elementNodeId) : ''
    const targetInterfaceNodeId = event.target ? toIdtf(event.target.interface_id) : ''
    const targetElementNodeId = event.target ? toIdtf(event.target.target_id) : ''
    const componentIds = [...new Set([
      interfaceNodeId,
      ...(elementNodeId ? [elementNodeId] : []),
      ...(targetInterfaceNodeId ? [targetInterfaceNodeId] : []),
      ...(targetElementNodeId ? [targetElementNodeId] : []),
    ])]
    const resolvedComponents = await sc.resolveKeynodes(
      componentIds.map((id) => ({ id, type: new ScType() })),
    )
    const result = await sc.generateElementsBySCs([
      eventGraph(
        event,
        state,
        Boolean(resolvedComponents[interfaceNodeId]?.isValid()),
        Boolean(elementNodeId && resolvedComponents[elementNodeId]?.isValid()),
        Boolean(targetInterfaceNodeId && resolvedComponents[targetInterfaceNodeId]?.isValid()),
        Boolean(targetElementNodeId && resolvedComponents[targetElementNodeId]?.isValid()),
      ),
    ])
    if (!result[0]) {
      throw new Error('Не удалось записать SC-граф события в базу знаний')
    }
    saveChainState(event, {
      lastEventId: event.id,
      sequenceIndex: state.sequenceIndex + 1,
    })
  })
  chainWrites.set(key, write.catch(() => undefined))
  return write
}

async function readString(
  client: ScClient,
  link: ScAddr,
): Promise<string> {
  const contents = await client.getLinkContents([link])
  const value = contents[0]?.data
  return value == null ? '' : String(value)
}

/** Load the latest editor preferences from manual-override event graphs. */
export async function readAccessibilityPreferences(
  userId: string,
  client?: ScClient,
): Promise<AccessibilityPreferences> {
  const sc = client ?? await connectSc()
  const ids = [
    'concept_manual_override_event',
    'nrel_event_user',
    'nrel_event_interface',
    'nrel_event_timestamp',
    'nrel_changed_property',
    'nrel_new_value',
    'nrel_event_target_interface',
    'nrel_event_target_element',
    'nrel_event_target_scope',
    'nrel_event_target_label',
  ]
  const keynodes = await sc.resolveKeynodes(
    ids.map((id) => ({ id, type: new ScType() })),
  )
  if (ids.some((id) => !keynodes[id]?.isValid())) {
    throw new Error('В БЗ отсутствует SC-схема событий интерфейса')
  }

  const query = new ScTemplate()
  query.triple(
    keynodes.concept_manual_override_event,
    ScType.VarPermPosArc,
    [ScType.VarNode, '_event'],
  )
  query.quintuple(
    '_event', ScType.VarCommonArc, [ScType.VarNodeLink, '_user'],
    ScType.VarPermPosArc, keynodes.nrel_event_user,
  )
  query.quintuple(
    '_event', ScType.VarCommonArc, [ScType.VarNodeLink, '_interface'],
    ScType.VarPermPosArc, keynodes.nrel_event_interface,
  )
  query.quintuple(
    '_event', ScType.VarCommonArc, [ScType.VarNodeLink, '_timestamp'],
    ScType.VarPermPosArc, keynodes.nrel_event_timestamp,
  )
  query.quintuple(
    '_event', ScType.VarCommonArc, [ScType.VarNodeLink, '_property'],
    ScType.VarPermPosArc, keynodes.nrel_changed_property,
  )
  query.quintuple(
    '_event', ScType.VarCommonArc, [ScType.VarNodeLink, '_value'],
    ScType.VarPermPosArc, keynodes.nrel_new_value,
  )

  const rows = await sc.searchByTemplate(query)
  const latest = new Map<string, { timestamp: string; value: string }>()
  for (const row of rows) {
    const [user, interfaceId, timestamp, property, value] = await Promise.all([
      readString(sc, row.get('_user')),
      readString(sc, row.get('_interface')),
      readString(sc, row.get('_timestamp')),
      readString(sc, row.get('_property')),
      readString(sc, row.get('_value')),
    ])
    if (user !== userId || interfaceId !== 'ostis_ui_editor') continue
    if (!['theme', 'speech_enabled'].includes(property)) continue
    const current = latest.get(property)
    if (!current || timestamp >= current.timestamp) {
      latest.set(property, { timestamp, value })
    }
  }

  const preferences: AccessibilityPreferences = { ...DEFAULT_PREFERENCES }
  const theme = latest.get('theme')?.value
  if (theme === 'light' || theme === 'dark') preferences.theme = theme
  preferences.speech_enabled = latest.get('speech_enabled')?.value === 'true'

  const targetQuery = new ScTemplate()
  targetQuery.triple(
    keynodes.concept_manual_override_event,
    ScType.VarPermPosArc,
    [ScType.VarNode, '_event'],
  )
  targetQuery.quintuple(
    '_event', ScType.VarCommonArc, [ScType.VarNodeLink, '_user'],
    ScType.VarPermPosArc, keynodes.nrel_event_user,
  )
  targetQuery.quintuple(
    '_event', ScType.VarCommonArc, [ScType.VarNodeLink, '_interface'],
    ScType.VarPermPosArc, keynodes.nrel_event_interface,
  )
  targetQuery.quintuple(
    '_event', ScType.VarCommonArc, [ScType.VarNodeLink, '_timestamp'],
    ScType.VarPermPosArc, keynodes.nrel_event_timestamp,
  )
  targetQuery.quintuple(
    '_event', ScType.VarCommonArc, [ScType.VarNodeLink, '_property'],
    ScType.VarPermPosArc, keynodes.nrel_changed_property,
  )
  targetQuery.quintuple(
    '_event', ScType.VarCommonArc, [ScType.VarNodeLink, '_target_interface'],
    ScType.VarPermPosArc, keynodes.nrel_event_target_interface,
  )
  targetQuery.quintuple(
    '_event', ScType.VarCommonArc, [ScType.VarNodeLink, '_target_element'],
    ScType.VarPermPosArc, keynodes.nrel_event_target_element,
  )
  targetQuery.quintuple(
    '_event', ScType.VarCommonArc, [ScType.VarNodeLink, '_target_scope'],
    ScType.VarPermPosArc, keynodes.nrel_event_target_scope,
  )
  targetQuery.quintuple(
    '_event', ScType.VarCommonArc, [ScType.VarNodeLink, '_target_label'],
    ScType.VarPermPosArc, keynodes.nrel_event_target_label,
  )
  const targetRows = await sc.searchByTemplate(targetQuery)
  let latestTarget: { timestamp: string; target: VoiceTarget } | null = null
  for (const row of targetRows) {
    const [user, interfaceId, timestamp, property, targetInterface, targetId, scope, label] = await Promise.all([
      readString(sc, row.get('_user')),
      readString(sc, row.get('_interface')),
      readString(sc, row.get('_timestamp')),
      readString(sc, row.get('_property')),
      readString(sc, row.get('_target_interface')),
      readString(sc, row.get('_target_element')),
      readString(sc, row.get('_target_scope')),
      readString(sc, row.get('_target_label')),
    ])
    if (user !== userId || interfaceId !== 'ostis_ui_editor' || property !== 'voice_target') continue
    if (!['canvas', 'tree', 'chrome'].includes(scope) || !targetId || !targetInterface) continue
    if (!latestTarget || timestamp >= latestTarget.timestamp) {
      latestTarget = {
        timestamp,
        target: {
          interface_id: targetInterface,
          target_id: targetId,
          scope: scope as VoiceTarget['scope'],
          label,
        },
      }
    }
  }
  preferences.voice_target = latestTarget?.target ?? null
  return preferences
}
