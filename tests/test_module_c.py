import asyncio
import unittest
import tempfile
from datetime import datetime, timezone
from dataclasses import replace

from module_a import ModuleA, ModuleAConfig, InMemoryStorage, InteractionEvent, EventType
from module_b import ModuleB, CommandBtoC
from module_c import ModuleC, MemoryRepository, SQLiteRepository, MemoryRuntime, default_model, component_by_id
from module_c.model import component_by_semantic_role, normalize_model
from module_c.model import AdaptationPolicy


def command(**changes):
    base = CommandBtoC('r1', 'ui', 'u', 'v1', 'hints_panel', 'visible', False, True, 'errors', 'R1')
    return replace(base, **changes)


class ModuleCTests(unittest.IsolatedAsyncioTestCase):
    async def test_legacy_tutor_snapshot_receives_semantic_roles(self):
        legacy = default_model()
        for component in legacy['components']:
            component.pop('semanticRole', None)

        migrated = normalize_model(legacy, 'python_tutor_model')

        self.assertEqual(component_by_semantic_role(migrated, 'assistance_region')['id'], 'hints_panel')
        self.assertEqual(component_by_semantic_role(migrated, 'history_region')['id'], 'history_content')
        self.assertTrue(all('semanticRole' not in component for component in legacy['components']))

    async def asyncSetUp(self):
        self.repo = MemoryRepository()
        self.repo.register('ui', default_model('ui'))
        self.runtime = MemoryRuntime()
        self.c = ModuleC(self.repo, self.runtime)
        self.outcomes = []
        self.c.set_application_handler(self.outcomes.append)

    async def test_default_policy_accepts_components_from_any_interface_catalog(self):
        model = {
            "id": "another_interface",
            "title": "Another interface",
            "components": [
                {"id": "generic_panel_42", "typeId": "window", "props": {"visible": False}},
            ],
            "links": [],
        }
        repo = MemoryRepository()
        repo.register("another_interface", model)
        runtime = MemoryRuntime()
        c = ModuleC(repo, runtime)
        cmd = CommandBtoC(
            "generic-1", "another_interface", "user", "v1",
            "generic_panel_42", "visible", False, True,
            "generic catalog rule", "generic-rule",
        )
        result = await c.apply(cmd)
        self.assertEqual(result.status, "applied")
        self.assertTrue(component_by_id(
            (await c.state("another_interface"))[1], "generic_panel_42"
        )["props"]["visible"])

    async def test_explicit_policy_remains_restrictive(self):
        model = {
            "id": "another_interface",
            "title": "Another interface",
            "components": [
                {"id": "generic_panel_42", "typeId": "window", "props": {"visible": False}},
            ],
            "links": [],
        }
        repo = MemoryRepository()
        repo.register("another_interface", model)
        c = ModuleC(repo, MemoryRuntime(), policy=AdaptationPolicy({"some_other_component": {"visible"}}))
        cmd = CommandBtoC(
            "generic-2", "another_interface", "user", "v1",
            "generic_panel_42", "visible", False, True,
            "generic catalog rule", "generic-rule",
        )
        result = await c.apply(cmd)
        self.assertEqual(result.failure_reason, "unsupported_property")

    async def test_apply_idempotence_and_conflict(self):
        first = await self.c.apply(command())
        second = await self.c.apply(command())
        self.assertEqual(first.status, 'applied')
        self.assertEqual(first.active_version_after, second.active_version_after)
        self.assertEqual(len(self.repo.journal), 1)
        self.assertEqual(len(self.outcomes), 1)
        self.assertEqual((await self.c.apply(command(new_value=False))).failure_reason, 'request_id_conflict')
        self.assertEqual(component_by_id(self.runtime.states['ui'], 'hints_panel')['props']['visible'], True)

    async def test_rejection_and_restore(self):
        result = await self.c.apply(command(base_version_id='obsolete'))
        self.assertEqual(result.failure_reason, 'stale_base_version')
        applied = await self.c.apply(command(request_id='r2'))
        restored = await self.c.restore('ui', 'v1', 'r3', 'u')
        self.assertEqual(restored.status, 'applied')
        self.assertNotEqual(restored.active_version_after, applied.active_version_after)
        self.assertFalse(component_by_id((await self.repo.current('ui'))[1], 'hints_panel')['props']['visible'])

    async def test_runtime_failure_blocks_when_compensation_fails(self):
        class Broken:
            async def activate(self, interface_id, model):
                raise RuntimeError('unavailable')
        c = ModuleC(self.repo, Broken())
        result = await c.apply(command())
        self.assertEqual(result.status, 'failed')
        self.assertTrue(result.recovery_required)
        self.assertEqual((await c.apply(command(request_id='r2'))).failure_reason, 'recovery_required')
        self.assertEqual((await self.repo.current('ui'))[0], 'v1')

    async def test_sqlite_persists_version_and_idempotence(self):
        with tempfile.TemporaryDirectory() as directory:
            path = directory + '/versions.sqlite3'
            repo = SQLiteRepository(path)
            repo.register('ui', default_model('ui'))
            result = await ModuleC(repo, MemoryRuntime()).apply(command())
            repo.db.close()
            reopened = SQLiteRepository(path)
            self.assertEqual((await reopened.current('ui'))[0], result.active_version_after)
            self.assertEqual((await ModuleC(reopened, MemoryRuntime()).apply(command())).active_version_after, result.active_version_after)
            self.assertEqual(len(reopened.journal), 1)
            reopened.db.close()

    async def test_sessions_have_isolated_models(self):
        version = await self.c.active_version('ui', 'alice', 's1')
        result = await self.c.apply(command(base_version_id=version, user_id='alice', session_id='s1'))
        self.assertEqual(result.status, 'applied')
        self.assertTrue(component_by_id((await self.c.state('ui', 'alice', 's1'))[1], 'hints_panel')['props']['visible'])
        self.assertFalse(component_by_id((await self.c.state('ui', 'bob', 's2'))[1], 'hints_panel')['props']['visible'])
        self.assertFalse(component_by_id((await self.c.state('ui', 'alice', 's3'))[1], 'hints_panel')['props']['visible'])

    async def test_help_collapses_history_and_user_can_reopen(self):
        cfg = ModuleAConfig(COLD_START_THRESHOLD=2, PERIODIC_SNAPSHOT_MS=0)
        a = ModuleA(InMemoryStorage(cfg), cfg)
        b = ModuleB()
        demo_repo = MemoryRepository()
        demo_repo.register('python_tutor_model', default_model())
        demo_c = ModuleC(demo_repo, MemoryRuntime())
        b.set_version_provider(demo_c.active_version)
        b.set_command_handler(demo_c.apply)
        demo_c.set_application_handler(a.handle_application_result)
        a.set_package_handler(b.handle_package)
        def event(id, kind, element):
            return InteractionEvent(id=id, user_id='u', interface_id='python_tutor_model', session_id='s',
                event_type=kind, timestamp=datetime.now(timezone.utc).isoformat(), element_id=element)
        for i in range(3):
            await a.handle_event(event(str(i), EventType.HELP_REQUEST, 'hints_panel'))
        self.assertFalse(component_by_id((await demo_c.state('python_tutor_model', 'u', 's'))[1], 'history_content')['props']['visible'])
        await a.handle_event(event('open', EventType.BLOCK_OPEN, 'history_content'))
        self.assertTrue(component_by_id((await demo_c.state('python_tutor_model', 'u', 's'))[1], 'history_content')['props']['visible'])
        a.dispose()

    async def test_manual_mode_blocks_automatic_adaptation_per_session(self):
        cfg = ModuleAConfig(COLD_START_THRESHOLD=2, PERIODIC_SNAPSHOT_MS=0)
        a = ModuleA(InMemoryStorage(cfg), cfg)
        b = ModuleB()
        b.set_version_provider(self.c.active_version)
        b.set_command_handler(self.c.apply)
        self.c.set_application_handler(a.handle_application_result)
        a.set_package_handler(b.handle_package)
        def event(id, kind, **values):
            return InteractionEvent(id=id, user_id='u', interface_id='ui', session_id='s',
                event_type=kind, timestamp=datetime.now(timezone.utc).isoformat(), **values)
        await a.handle_event(event('manual', EventType.MANUAL_OVERRIDE, property='adaptation_mode', new_value='manual'))
        for i in range(2):
            await a.handle_event(event(str(i), EventType.ERROR, element_id='code_editor', error_code='syntax'))
        self.assertFalse(component_by_id((await self.c.state('ui', 'u', 's'))[1], 'hints_panel')['props']['visible'])
        await a.handle_event(event('auto', EventType.MANUAL_OVERRIDE, property='adaptation_mode', new_value='automatic'))
        await a.handle_event(event('3', EventType.ERROR, element_id='code_editor', error_code='syntax'))
        self.assertTrue(component_by_id((await self.c.state('ui', 'u', 's'))[1], 'hints_panel')['props']['visible'])
        a.dispose()

    async def test_history_content_visibility_preserves_other_components(self):
        cmd = command(target_element_id='history_content', property='visible', old_value=True, new_value=False)
        before = (await self.c.state('ui'))[1]
        self.assertEqual((await self.c.apply(cmd)).status, 'applied')
        after = (await self.c.state('ui'))[1]
        self.assertFalse(component_by_id(after, 'history_content')['props']['visible'])
        self.assertEqual(component_by_id(before, 'code_editor'), component_by_id(after, 'code_editor'))
        self.assertEqual(before['links'], after['links'])

    async def test_outcome_delivery_retries_without_applying_twice(self):
        attempts = []
        async def handler(result):
            attempts.append(result.event_id)
            if len(attempts) == 1:
                raise RuntimeError('temporary failure')
        self.c.set_application_handler(handler)
        result = await self.c.apply(command())
        self.assertEqual(result.status, 'applied')
        await self.c.retry_notifications()
        self.assertEqual(attempts, ['r1', 'r1'])
        self.assertEqual(len(self.repo.journal), 1)
        self.assertTrue((await self.repo.result('r1'))['delivered'])

    async def test_interrupted_operation_blocks_context_until_restore(self):
        with tempfile.TemporaryDirectory() as directory:
            path = directory + '/versions.sqlite3'
            repo = SQLiteRepository(path)
            repo.register('ui', default_model('ui'))
            await repo.prepare('crash', 'ui', {'version_before': 'v1'})
            repo.db.close()
            reopened = SQLiteRepository(path)
            c = ModuleC(reopened, MemoryRuntime())
            self.assertEqual((await c.apply(command())).failure_reason, 'recovery_required')
            self.assertEqual((await c.restore('ui', 'v1', 'restore1', 'u')).status, 'applied')
            reopened.db.close()
            reopened = SQLiteRepository(path)
            self.assertFalse(await reopened.blocked('ui'))
            reopened.db.close()

    async def test_two_errors_show_then_hide_until_session_ends(self):
        cfg = ModuleAConfig(COLD_START_THRESHOLD=2, PERIODIC_SNAPSHOT_MS=0)
        a = ModuleA(InMemoryStorage(cfg), cfg)
        b = ModuleB()
        demo_repo = MemoryRepository()
        demo_repo.register('python_tutor_model', default_model())
        demo_c = ModuleC(demo_repo, MemoryRuntime())
        b.set_version_provider(demo_c.active_version)
        b.set_command_handler(demo_c.apply)
        demo_c.set_application_handler(a.handle_application_result)
        a.set_package_handler(b.handle_package)
        def event(id, kind, session='s'):
            return InteractionEvent(id=id, user_id='u', interface_id='python_tutor_model', session_id=session,
                event_type=kind, timestamp=datetime.now(timezone.utc).isoformat(),
                element_id='code_editor' if kind == EventType.ERROR else 'hints_panel',
                error_code='syntax' if kind == EventType.ERROR else None)
        await a.handle_event(event('1', EventType.ERROR))
        await a.handle_event(event('2', EventType.ERROR))
        self.assertTrue(component_by_id((await demo_c.state('python_tutor_model', 'u', 's'))[1], 'hints_panel')['props']['visible'])
        await a.handle_event(event('3', EventType.HINT_HIDE))
        self.assertFalse(component_by_id((await demo_c.state('python_tutor_model', 'u', 's'))[1], 'hints_panel')['props']['visible'])
        await a.handle_event(event('4', EventType.ERROR))
        self.assertFalse(component_by_id((await demo_c.state('python_tutor_model', 'u', 's'))[1], 'hints_panel')['props']['visible'])
        self.assertEqual(len((await a.get_user_model('u')).adaptation_history), 2)
        await a.handle_event(event('5', EventType.ERROR, 'next'))
        await a.handle_event(event('6', EventType.ERROR, 'next'))
        self.assertTrue(component_by_id((await demo_c.state('python_tutor_model', 'u', 'next'))[1], 'hints_panel')['props']['visible'])
        a.dispose()


class SemanticRoleCommandTests(unittest.IsolatedAsyncioTestCase):
    async def test_demo_selection_changes_login_primary_action_color(self):
        interface_id = 'ex_login'
        model = {
            'id': interface_id,
            'title': 'Login',
            'components': [
                {'id': 'ex_login_cmp_10', 'typeId': 'button',
                 'semanticRole': 'primary_action',
                 'props': {'background_color': '#2f6fed'}},
            ],
            'links': [],
        }
        repo = MemoryRepository()
        repo.register(interface_id, model)
        c = ModuleC(repo, MemoryRuntime())
        cfg = ModuleAConfig(COLD_START_THRESHOLD=10, PERIODIC_SNAPSHOT_MS=0)
        a = ModuleA(InMemoryStorage(cfg), cfg)
        b = ModuleB(rules=[{
            'id': 'R_demo_login_primary_action',
            'priority': 0,
            'trigger': {'kind': 'event_pattern', 'event_type': 'ui_interaction',
                        'interface_id': interface_id, 'element_id': 'ex_login_cmp_10',
                        'action_id': 'select_component', 'threshold': 1},
            'action': {'target_element_id': '$semantic_role:primary_action',
                       'property': 'background_color', 'old_value': '#2f6fed',
                       'new_value': '#16a34a'},
        }])
        b.set_version_provider(c.active_version)
        b.set_command_handler(c.apply)
        c.set_application_handler(a.handle_application_result)
        a.set_package_handler(b.handle_package)
        event = InteractionEvent(
            id='demo-select-1', user_id='student_demo', interface_id=interface_id,
            session_id='demo-session', event_type=EventType.UI_INTERACTION,
            timestamp=datetime.now(timezone.utc).isoformat(),
            element_id='ex_login_cmp_10', action_id='select_component',
        )
        try:
            await a.handle_event(event)
            _, state = await c.state(interface_id, 'student_demo', 'demo-session')
            self.assertEqual(
                component_by_id(state, 'ex_login_cmp_10')['props']['background_color'],
                '#16a34a',
            )
        finally:
            a.dispose()

    async def test_arbitrary_interface_adapts_end_to_end_by_semantic_role(self):
        interface_id = "calendar_variant_42"
        model = {
            "id": interface_id,
            "title": "Arbitrary calendar",
            "components": [
                {"id": "node_731", "typeId": "window", "semanticRole": "content_region",
                 "props": {"visible": False}},
            ],
            "links": [],
        }
        repo = MemoryRepository()
        repo.register(interface_id, model)
        runtime = MemoryRuntime()
        c = ModuleC(repo, runtime)
        cfg = ModuleAConfig(COLD_START_THRESHOLD=10, PERIODIC_SNAPSHOT_MS=0)
        a = ModuleA(InMemoryStorage(cfg), cfg)
        b = ModuleB(rules=[{
            "id": "R_show_content_region",
            "priority": 1,
            "trigger": {
                "kind": "event_pattern",
                "event_type": "block_open",
                "threshold": 1,
            },
            "action": {
                "target_element_id": "$semantic_role:content_region",
                "property": "visible",
                "old_value": False,
                "new_value": True,
            },
        }])
        b.set_version_provider(c.active_version)
        b.set_command_handler(c.apply)
        c.set_application_handler(a.handle_application_result)
        a.set_package_handler(b.handle_package)
        event = InteractionEvent(
            id="event-1",
            user_id="user-1",
            interface_id=interface_id,
            session_id="session-1",
            event_type=EventType.BLOCK_OPEN,
            timestamp=datetime.now(timezone.utc).isoformat(),
            element_id="runtime_generated_node",
        )
        try:
            await a.handle_event(event)
            _, state = await c.state(interface_id, "user-1", "session-1")
            self.assertTrue(component_by_id(state, "node_731")["props"]["visible"])
        finally:
            a.dispose()

    async def test_module_c_resolves_semantic_role_before_applying(self):
        model = {
            "id": "ui",
            "title": "Semantic UI",
            "components": [
                {"id": "component_917", "typeId": "window", "semanticRole": "content_region",
                 "props": {"visible": False}},
            ],
            "links": [],
        }
        repo = MemoryRepository()
        repo.register("ui", model)
        runtime = MemoryRuntime()
        c = ModuleC(repo, runtime)
        version, _ = await c.state("ui")
        cmd = CommandBtoC(
            "semantic-role-request", "ui", "user", version, "", "visible",
            False, True, "semantic role test", "R_semantic_role",
            target_semantic_role="content_region",
        )
        result = await c.apply(cmd)
        self.assertEqual(result.status, "applied")
        self.assertEqual(cmd.target_element_id, "")
        retry = await c.apply(cmd)
        self.assertEqual(retry.status, "applied")
        _, state = await c.state("ui")
        self.assertTrue(component_by_id(state, "component_917")["props"]["visible"])

    async def test_module_c_rejects_ambiguous_semantic_role(self):
        model = {
            "id": "ui",
            "title": "Ambiguous UI",
            "components": [
                {"id": "component_1", "typeId": "window", "semanticRole": "content_region",
                 "props": {"visible": False}},
                {"id": "component_2", "typeId": "window", "semanticRole": "content_region",
                 "props": {"visible": False}},
            ],
            "links": [],
        }
        repo = MemoryRepository()
        repo.register("ui", model)
        c = ModuleC(repo, MemoryRuntime())
        version, _ = await c.state("ui")
        cmd = CommandBtoC(
            "ambiguous-semantic-role", "ui", "user", version, "", "visible",
            False, True, "semantic role test", "R_semantic_role",
            target_semantic_role="content_region",
        )
        result = await c.apply(cmd)
        self.assertEqual(result.status, "rejected")
        self.assertEqual(result.failure_reason, "ambiguous_semantic_role")


class SemanticRoleModelTests(unittest.TestCase):
    def test_component_is_resolved_by_semantic_role_not_component_id(self):
        model = {
            "id": "arbitrary_interface",
            "title": "Arbitrary",
            "components": [
                {"id": "cmp_987", "typeId": "button", "semanticRole": "primary_action", "props": {"visible": True}},
                {"id": "cmp_654", "typeId": "window", "semanticRole": "content_region", "props": {"visible": True}},
            ],
            "links": [],
        }
        self.assertEqual(
            component_by_semantic_role(model, "primary_action")["id"],
            "cmp_987",
        )
        self.assertIsNone(component_by_semantic_role(model, "missing_role"))

    def test_ambiguous_semantic_role_is_rejected(self):
        model = {
            "id": "arbitrary_interface",
            "title": "Arbitrary",
            "components": [
                {"id": "cmp_1", "typeId": "button", "semanticRole": "primary_action", "props": {"visible": True}},
                {"id": "cmp_2", "typeId": "button", "semanticRole": "primary_action", "props": {"visible": True}},
            ],
            "links": [],
        }
        with self.assertRaisesRegex(ValueError, "ambiguous_semantic_role"):
            component_by_semantic_role(model, "primary_action")


if __name__ == '__main__':
    unittest.main()
