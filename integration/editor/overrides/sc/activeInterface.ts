import {
  ScAddr,
  ScClient,
  ScConstruction,
  ScTemplate,
  ScType,
} from 'ts-sc-client'
import { connectSc } from './connection'
import { toIdtf } from './idtf'

const CURRENT_INTERFACE_SET = 'concept_current_ostis_ui_model'

async function resolveNode(
  client: ScClient,
  id: string,
): Promise<ScAddr | undefined> {
  const map = await client.resolveKeynodes([{ id, type: new ScType() }])
  return map[id]
}

/** Suspends automatic translation while this model is being replaced. */
export async function deactivateInterface(
  modelId: string,
  client?: ScClient,
): Promise<void> {
  const sc = client ?? (await connectSc())
  const currentSet = await resolveNode(sc, CURRENT_INTERFACE_SET)
  if (!currentSet?.isValid()) {
    return
  }

  const iface = await resolveNode(sc, toIdtf(modelId))
  if (!iface?.isValid()) {
    return
  }

  const memberships = new ScTemplate()
  memberships.triple(currentSet, [ScType.VarPermPosArc, '_membership'], iface)
  const rows = await sc.searchByTemplate(memberships)
  const arcs = rows.map((row) => row.get('_membership'))
  if (arcs.length > 0) {
    await sc.eraseElements(arcs)
  }
}

/**
 * Marks a model as the only active interface for server-side translation.
 * The keynode is optional so that editing remains usable without the preview module.
 */
export async function setActiveInterface(
  modelId: string,
  client?: ScClient,
): Promise<void> {
  const sc = client ?? (await connectSc())
  const currentSet = await resolveNode(sc, CURRENT_INTERFACE_SET)
  if (!currentSet?.isValid()) {
    return
  }

  const iface = await resolveNode(sc, toIdtf(modelId))
  if (!iface?.isValid()) {
    throw new Error('error.ifaceMissingAfterSave')
  }

  const memberships = new ScTemplate()
  memberships.triple(
    currentSet,
    [ScType.VarPermPosArc, '_membership'],
    '_active_interface',
  )
  const rows = await sc.searchByTemplate(memberships)
  const staleArcs = rows
    .filter((row) => row.get('_active_interface').value !== iface.value)
    .map((row) => row.get('_membership'))
  if (staleArcs.length > 0) {
    await sc.eraseElements(staleArcs)
  }

  const alreadyActive = rows.some(
    (row) => row.get('_active_interface').value === iface.value,
  )
  if (alreadyActive) {
    return
  }

  const construction = new ScConstruction()
  construction.generateConnector(
    ScType.ConstPermPosArc,
    currentSet,
    iface,
    'membership',
  )
  await sc.generateElements(construction)
}
