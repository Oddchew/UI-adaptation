"""Adapt configured native HTML actions into the existing SC event queue."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from uuid import uuid4

from module_a import EventType, InteractionEvent

logger = logging.getLogger(__name__)


async def watch_native_actions(routes, enqueue, poll_interval=0.2):
    """Observe explicitly mapped action IDs because native actions carry no source UI."""
    from sc_client.client import get_link_content, resolve_keynodes, search_by_template
    from sc_client.constants import sc_type
    from sc_client.models import ScIdtfResolveParams, ScTemplate

    def snapshot():
        identifiers = ('action_initiated', *routes)
        addresses = resolve_keynodes(*(ScIdtfResolveParams(idtf=i, type=None) for i in identifiers))
        if not addresses or not addresses[0].is_valid():
            return {}
        initiated = addresses[0]
        result = {}
        for action_id, action_class in zip(routes, addresses[1:]):
            if not action_class.is_valid():
                continue
            template = ScTemplate()
            template.triple(action_class, sc_type.VAR_PERM_POS_ARC, sc_type.VAR_NODE >> '_action')
            template.triple(initiated, sc_type.VAR_PERM_POS_ARC, '_action')
            for row in search_by_template(template):
                result[row.get('_action').value] = action_id
        return result

    def text_argument(address):
        from sc_client.models import ScAddr
        role = resolve_keynodes(ScIdtfResolveParams(idtf='rrel_1', type=None))[0]
        if not role.is_valid():
            return None
        template = ScTemplate()
        template.quintuple(ScAddr(address), sc_type.VAR_PERM_POS_ARC,
                           sc_type.VAR_NODE_LINK >> '_input', sc_type.VAR_PERM_POS_ARC, role)
        rows = search_by_template(template)
        if len(rows) == 1:
            contents = get_link_content(rows[0].get('_input'))
            if contents and isinstance(contents[0].data, str):
                return contents[0].data.strip().casefold()
        return None

    # Native actions provide no browser session. Keep an ordered SC event chain
    # per demo interface for the lifetime of this observer.
    sessions: dict[str, tuple[str, str | None, int]] = {}

    def new_session(interface_id):
        return f'native_preview_{interface_id}_{uuid4().hex}', None, 0

    # Ignore actions already present when this observer starts.
    seen = None
    while True:
        try:
            actions = await asyncio.to_thread(snapshot)
            if seen is None:
                seen = set(actions)
            else:
                for address in sorted(actions.keys() - seen):
                    action_id = actions[address]
                    configured = routes[action_id]
                    route = (configured if isinstance(configured, dict) else
                             dict(zip(('interface_id', 'element_id'), configured)))
                    command = None
                    if commands := route.get('text_commands'):
                        command = await asyncio.to_thread(text_argument, address)
                        if command not in commands:
                            seen.add(address)
                            continue
                    interface_id = route['interface_id']
                    if interface_id not in sessions:
                        sessions[interface_id] = new_session(interface_id)
                    session_id, previous_id, index = sessions[interface_id]
                    event_id = f'{session_id}_{address}'
                    await enqueue(InteractionEvent(
                        id=event_id,
                        user_id='student_demo_replay',
                        interface_id=interface_id,
                        session_id=session_id,
                        event_type=EventType(route.get('event_type', EventType.UI_INTERACTION)),
                        timestamp=datetime.now(timezone.utc).isoformat(),
                        element_id=route['element_id'],
                        error_code=route.get('error_code'),
                        previous_event_id=previous_id,
                        sequence_index=index + 1,
                        element_type='button',
                        region='generated_html',
                        action_id=action_id,
                        property='text_command' if command else None,
                        new_value=command,
                    ))
                    sessions[interface_id] = (
                        new_session(interface_id) if route.get('reset_session')
                        else (session_id, event_id, index + 1)
                    )
                    seen.add(address)
                seen.intersection_update(actions)
        except Exception:
            logger.exception('Could not read native UI actions from SC-memory')
            await asyncio.sleep(0.5)
            continue
        await asyncio.sleep(poll_interval)
