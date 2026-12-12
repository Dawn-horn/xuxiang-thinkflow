"""Offline regressions for project ownership, paused terminal input and user commands."""

import asyncio
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from prompt_toolkit.application import create_app_session
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput
from rich.console import Console

from src import renderer
from src.agent_loop import _command_hash
from src.cli import (build_slash_completer, current_permission_mode, handle_slash_command,
                     interactive_loop_v2, main, select_session)
from src.interactive_controller import InteractiveController
from src.parser import Command
from src.runtime import create_agent
from src.session import SessionStore
from src.task_plan import validate_plan
from src.tui import run_tui


async def wait_for(predicate):
    async with asyncio.timeout(5):
        while not predicate():
            await asyncio.sleep(.01)


class CLIErgonomicsTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='tf-cli-ux-'))).resolve()
        self.a, self.b = self.root / 'work A', self.root / 'work B'
        self.a.mkdir()
        self.b.mkdir()
        self.enterContext(patch.dict(os.environ, {'THINKFLOW_HOME': str(self.root / 'home'),
                                                   'THINKFLOW_PORTABLE_ROOT': ''}))
        self.output = io.StringIO()
        self.enterContext(patch.object(renderer, 'console', Console(file=self.output, width=200,
                                                                   theme=renderer.THEME)))

    def make_agent(self, store, *, autosave=True):
        agent = create_agent({'context': {'enabled': False}, 'memory': {'facts': True},
                              'api_key': 'fixture', 'model': 'fixture', 'base_url': 'https://offline.invalid'},
                             '', cwd=str(store.cwd), session_store=store if autosave else None)
        self.addAsyncCleanup(agent.close)
        calls = []

        async def turn():
            calls.append(agent.messages[-1]['content'])
            if calls[-1] == 'hold':
                await asyncio.Future()
            return False

        agent._run_one_turn = turn
        return agent, calls

    def cli(self, *args):
        env = {k: v for k, v in os.environ.items()
               if not k.startswith(('THINKFLOW_', 'ANTHROPIC_', 'OPENAI_'))}
        env['THINKFLOW_HOME'] = str(self.root / 'home')
        return subprocess.run([sys.executable, '-B', '-X', 'utf8', str(Path(__file__).resolve().parents[1] / 'run.py'),
                               *args], cwd=self.b, env=env, capture_output=True, text=True, encoding='utf8', timeout=15)

    async def test_cross_project_resume_preserves_originals_and_copy_is_independent(self):
        a, b = SessionStore(cwd=self.a), SessionStore(cwd=self.b)
        source, _ = self.make_agent(a)
        dest, _ = self.make_agent(b)
        await source.run('A demo')
        await dest.run('B demo')
        a.cli_pending = ['A only']
        a.save({**source.to_snapshot(), 'read_baselines': {'here': 'old'},
                'pending_memory_decisions': ['pending']})
        a_path, b_path = a.path, b.path
        originals = {p: p.read_bytes() for p in (a_path, b_path, *a_path.parent.glob('history/*.json'))}
        self.assertEqual(b.discover(), [b_path])
        self.assertIn(a_path, a.discover())
        self.assertTrue(all(p.is_relative_to(a_path.parent) for p in a.discover()))
        handle_slash_command(f'/resume {a_path}', dest, b)
        self.assertIn(str(self.a), self.output.getvalue())
        self.assertIn(str(self.b), self.output.getvalue())
        self.assertEqual(b.path, b_path)
        self.assertEqual(dest.messages[0]['content'], 'B demo')
        self.assertFalse(select_session(dest, next(a_path.parent.glob('history/*.json')), b))
        handle_slash_command(f'/resume --copy {a_path}', dest, b)
        self.assertNotIn(b.path, (a_path, b_path))
        self.assertNotEqual(dest.session_id, source.session_id)
        self.assertEqual(b.cli_pending, [])
        self.assertNotIn('pending_memory_decisions', b.load())
        self.assertFalse(b.load().get('read_baselines'))
        self.assertEqual(Path(dest.executor.cwd).resolve(), self.b)
        self.assertEqual(Path(dest.memory.cwd).resolve(), self.b)
        await dest.run('B continued')
        self.assertEqual([item['text'] for item in b.load()['conversation']['requests']], ['A demo', 'B continued'])
        self.assertEqual({p: p.read_bytes() for p in originals}, originals)
        self.assertIn(b.path, SessionStore(cwd=self.b).discover())
        self.assertNotIn(b.path, a.discover())
        reopened = SessionStore(str(b.path), cwd=self.b)
        agent, calls = self.make_agent(reopened)
        self.assertTrue(select_session(agent, b.path, reopened))
        self.assertIn('B continued', str(agent.messages))
        self.assertFalse(calls)

    def test_explicit_startup_session_cannot_overwrite_foreign_project(self):
        foreign = SessionStore(str(self.root / 'external.json'), cwd=self.a)
        foreign.save({'session_id': 'a', 'messages': [{'role': 'user', 'content': 'A demo'}]})
        original = foreign.path.read_bytes()
        for flags in (('--resume',), ()):
            result = self.cli('--session', str(foreign.path), '--model', 'fixture', '--api-key', 'fixture',
                              '--base-url', 'https://offline.invalid', '--prompt-file', 'never-read.txt', *flags)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('当前工作区', result.stdout)
            self.assertNotIn('Traceback', result.stderr)
            self.assertEqual(foreign.path.read_bytes(), original)

    async def test_custom_session_directory_excludes_unrelated_files_and_desktop_snapshots(self):
        store = SessionStore(str(self.b / 'mine.json'), cwd=self.b)
        agent, _ = self.make_agent(store)
        await agent.run('mine')
        source = store.path
        desktop = self.b / 'desktop.json'
        desktop.write_text(json.dumps({**agent.to_snapshot(), 'desktop': {
            'cwd': str(self.b), 'input_commands': [{'prompt': 'queued on desktop'}]}}), encoding='utf8')
        bad = {'package.json': {'name': 'demo', 'version': '1.0.0'}, 'config.json': {'model': 'test'},
               'chat.json': {'messages': [{'role': 'user', 'content': 'not a ThinkFlow session'}]},
               'invalid.json': [], 'settings.json': {'messages': [], 'version': 1}}
        for name, data in bad.items():
            (self.b / name).write_text(json.dumps(data), encoding='utf8')
        originals = {p: p.read_bytes() for p in (desktop, *(self.b / name for name in bad))}
        self.assertEqual(store.discover(cli_only=True), [source])
        for target in originals:
            handle_slash_command(f'/resume {target.name}', agent, store)
            self.assertEqual(store.path, source)
            handle_slash_command('/save', agent, store)
            if target != desktop:
                handle_slash_command(f'/resume --copy {target.name}', agent, store)
                self.assertEqual(store.path, source)
                self.assertFalse(target.with_suffix('.index').exists())
            with self.assertRaises(ValueError):
                SessionStore(str(target), cwd=self.b).save(agent.to_snapshot())
        self.assertIn('桌面恢复', self.output.getvalue())
        handle_slash_command('/resume --copy desktop.json', agent, store)
        self.assertNotIn(store.path, (source, desktop))
        self.assertNotIn('desktop', store.load())
        self.assertIn('mine', str(agent.messages))
        self.assertNotIn('queued on desktop', str(store.load()))
        self.assertEqual({p: p.read_bytes() for p in originals}, originals)

    def test_startup_existing_custom_path_checked_before_first_run(self):
        for name, payload in [('package.json', {'name': 'project'}),
                              ('desktop.json', {'version': 1, 'messages': [], 'desktop': {'cwd': str(self.b)}})]:
            file = self.b / name
            file.write_text(json.dumps(payload), encoding='utf8')
            original = file.read_bytes()
            args = ['thinkflow', '--cwd', str(self.b), '--session', str(file), '--model', 'fixture',
                    '--base-url', 'https://offline.invalid', '--api-key', 'fixture', '--prompt', 'no request']
            with patch.object(sys, 'argv', args), patch('src.cli.create_agent') as make:
                with self.assertRaises(SystemExit) as stop:
                    main()
                self.assertEqual(stop.exception.code, 1)
                make.assert_not_called()
            self.assertEqual(file.read_bytes(), original)
            if name == 'package.json':
                self.assertFalse(file.with_suffix('.index').exists())

    async def test_replaced_target_and_unrelated_history_file_untouched(self):
        store = SessionStore(str(self.b / 'mine.json'), cwd=self.b)
        agent, _ = self.make_agent(store)
        await agent.run('first')
        other = self.b / 'history' / 'user-settings.json'
        other.write_text('{"enabled":true}', encoding='utf8')
        store._save_history_snapshot({**agent.to_snapshot(), 'session_id': 'next'}, keep=1)
        self.assertEqual(other.read_text(encoding='utf8'), '{"enabled":true}')
        self.assertFalse(other.with_suffix('.index').exists())
        store.path.write_text('{"name":"replacement"}', encoding='utf8')
        index = store.path.with_suffix('.index').read_bytes()
        handle_slash_command('/save', agent, store)
        self.assertIn('未保存会话', self.output.getvalue())
        self.assertEqual(store.path.read_text(encoding='utf8'), '{"name":"replacement"}')
        self.assertEqual(store.path.with_suffix('.index').read_bytes(), index)

    async def test_copy_drops_receipts_replay_outputs_and_preserves_cursor(self):
        source_store, dest_store = SessionStore(cwd=self.a), SessionStore(cwd=self.b)
        source, _ = self.make_agent(source_store)
        dest, _ = self.make_agent(dest_store)
        await source.run('copy this conversation')
        command = Command('1', 'write', path='effect.txt', content='local result')
        self.assertTrue((await source._execute_command(command)).success)
        source.messages.extend([{'role': 'assistant', 'content': 'See receipt:1', 'tool_calls': [{'id': 'native'}]},
                                {'role': 'tool', 'tool_call_id': 'native', 'content': 'private result'}])
        source.outputs.put_text('only A')
        source_store.save(source.to_snapshot())
        self.assertTrue(select_session(dest, source_store.path, dest_store, copy=True))
        self.assertFalse((self.b / 'effect.txt').exists())
        self.assertIn('See receipt:1', str(dest.messages))
        self.assertNotIn('native', str(dest.messages))
        self.assertNotIn('private result', str(dest.messages))
        self.assertFalse(dest.context.records)
        self.assertFalse(dest.outputs.entries)
        self.assertFalse(dest_store.output_dir.exists())
        self.assertEqual(dest.context.start_stamp, 2)
        self.assertIsNone(dest._prior_receipt(command, _command_hash(command)))
        step = dict(id='work', title='effect', status='completed', acceptance='proof', evidence=['receipt:1'])
        plan = {'explanation': '', 'steps': [step]}
        with self.assertRaisesRegex(ValueError, '无效'):
            validate_plan(plan, records=dest.context.records)
        self.assertTrue((await dest._execute_command(command)).success)
        self.assertEqual((self.b / 'effect.txt').read_text(), 'local result')
        self.assertEqual(dest.context.records[0].evidence_ref, 'receipt:2')
        with self.assertRaisesRegex(ValueError, '无效'):
            validate_plan(plan, records=dest.context.records)
        step['evidence'] = ['receipt:2']
        self.assertEqual(validate_plan(plan, records=dest.context.records)['steps'][0]['evidence'], ['1'])

    async def test_reply_and_exit_before_runner_starts_preserves_both_inputs(self):
        store = SessionStore(cwd=self.b)
        agent, calls = self.make_agent(store)
        store.cli_pending = ['old']
        store.save(agent.to_snapshot())
        agent.stopped_reason = 'awaiting_input'
        controller = InteractiveController(agent, store, True, lambda: None)
        controller.submit('answer')
        await controller.close()
        self.assertEqual(store.load()['cli_pending'], ['answer', 'old'])
        self.assertFalse(calls)

    def test_fresh_launch_keeps_previous_paused_session_discoverable(self):
        original = SessionStore(cwd=self.b)
        original.cli_pending = ['not yet sent']
        original.save({'session_id': 'a', 'messages': [{'role': 'user', 'content': 'previous'}]})
        original_bytes = original.path.read_bytes()
        new_paths = []

        async def new_run(agent, prompt, store, autosave):
            new_paths.append(store.path)
            self.assertFalse(store.cli_pending)
            agent.messages.append({'role': 'user', 'content': prompt})
            store.save(agent.to_snapshot())

        args = ['thinkflow', '--cwd', str(self.b), '--model', 'fixture', '--api-key', 'fixture',
                '--base-url', 'https://offline.invalid', '--no-context', '--prompt', 'fresh task']
        with patch.object(sys, 'argv', args), patch('src.cli.single_run', new_run):
            main()
        self.assertEqual(original.path.read_bytes(), original_bytes)
        self.assertEqual(original.load()['cli_pending'], ['not yet sent'])
        self.assertNotEqual(original.path, new_paths[0])
        self.assertCountEqual(original.discover(), [original.path, new_paths[0]])

    async def test_legacy_default_project_and_portable_move(self):
        a, b = SessionStore(cwd=self.a), SessionStore(cwd=self.b)
        a.path.parent.mkdir(parents=True)
        a.path.write_text(json.dumps({'version': 1, 'context': {}, 'executed_ids': [],
                                      'messages': [{'role': 'user', 'content': 'before'}]}), encoding='utf8')
        self.assertEqual(a.discover(), [a.path])
        self.assertEqual(b.discover(), [])
        agent, _ = self.make_agent(b)
        self.assertFalse(select_session(agent, a.path, b))
        with patch.dict(os.environ, {'THINKFLOW_PORTABLE_ROOT': str(self.a),
                                     'THINKFLOW_HOME': str(self.a / 'home')}):
            old = SessionStore(cwd=self.a)
            old.save({'messages': [{'role': 'user', 'content': 'portable'}]})
        moved = self.root / 'moved'
        self.a.rename(moved)
        with patch.dict(os.environ, {'THINKFLOW_PORTABLE_ROOT': str(moved),
                                     'THINKFLOW_HOME': str(moved / 'home')}):
            new = SessionStore(cwd=moved)
            self.assertEqual(new.discover(), [new.path])
            self.assertEqual(new.load(require_workspace=True)['messages'][0]['content'], 'portable')

    async def test_both_composers_resume_paused_in_order_without_automatic_calls(self):
        for full_screen, path in ((False, self.a), (True, self.b)):
            with self.subTest(tui=full_screen):
                pending = ['  multi\n  line  ', 'last']
                for restart in (False, True):
                    store = SessionStore(cwd=path)
                    agent, calls = self.make_agent(store)
                    with (create_pipe_input() as terminal,
                          create_app_session(input=terminal, output=DummyOutput()),
                          patch.object(renderer, 'render_info', wraps=renderer.render_info) as info):
                        runner = (run_tui(agent, store=store, autosave=True, handle_slash=handle_slash_command,
                                          current_permission_mode=current_permission_mode,
                                          completer=build_slash_completer(agent, store))
                                  if full_screen else interactive_loop_v2(agent, store))
                        app = asyncio.create_task(runner)
                        try:
                            if not restart:
                                terminal.send_text('hold\r')
                                await wait_for(lambda: calls == ['hold'])
                                terminal.send_text(f'\x1b[200~{pending[0]}\x1b[201~\rlast\r')
                                await wait_for(lambda: store.cli_pending == pending)
                                terminal.send_text('/cancel\r')
                                await wait_for(lambda: agent.stopped_reason == 'cancelled')
                            else:
                                terminal.send_text('/resume 1\r/queue\r')
                                await wait_for(lambda: any('队列已暂停' == c.args[0] for c in info.call_args_list))
                                self.assertFalse(calls)
                                self.assertEqual(store.cli_pending, pending)
                                terminal.send_text('/queue resume\r')
                                await wait_for(lambda: calls == pending)
                            terminal.send_text('/exit\r')
                            await asyncio.wait_for(app, 5)
                        finally:
                            if not app.done():
                                app.cancel()
                                await asyncio.gather(app, return_exceptions=True)
                    data = store.load()
                    self.assertEqual(data.get('cli_pending', []), [] if restart else pending)
                    self.assertEqual([r['text'] for r in data['conversation']['requests']],
                                     ['hold', *pending] if restart else ['hold'])

    async def test_paused_queue_edits_and_no_autosave_exit_warning(self):
        for autosave, path in ((True, self.a), (False, self.b)):
            store = SessionStore(cwd=path)
            agent, calls = self.make_agent(store, autosave=autosave)
            controller = InteractiveController(agent, store, autosave, lambda: None)
            controller.submit('hold')
            await wait_for(lambda: calls == ['hold'])
            controller.submit('remove')
            controller.submit('untouched')
            controller.cancel()
            await wait_for(lambda: not controller.running)
            controller.handle_command('/queue', 'remove 1')
            controller.handle_command('/queue', 'edit 1  keep\n  indent  ')
            await controller.close()
            if autosave:
                self.assertEqual(store.load()['cli_pending'], [' keep\n  indent  '])
                new = SessionStore(cwd=path)
                recovered, calls = self.make_agent(new)
                self.assertTrue(select_session(recovered, new.path, new, replay=False))
                reopened = InteractiveController(recovered, new, True, lambda: None)
                self.assertTrue(reopened.paused)
                self.assertFalse(calls)
                self.assertEqual([m.text for m in reopened.pending], [' keep\n  indent  '])
                reopened.handle_command('/queue', 'remove 1')
                self.assertNotIn('cli_pending', new.load())
                await reopened.close()
            else:
                self.assertFalse(store.path.exists())
                self.assertIn('未自动保存 1 条待发消息', self.output.getvalue())

    async def test_restore_record_and_backup(self):
        agent, _ = self.make_agent(SessionStore(cwd=self.a))
        handle_slash_command('/memory fact test record', agent)
        item, = agent.memory.catalog()
        handle_slash_command(f"/memory archive {item['ref']}@{item['revision']}", agent)
        item, = agent.memory.catalog()
        self.assertEqual(item['status'], 'archived')
        handle_slash_command(f"/memory restore {item['ref']}@{item['revision']}", agent)
        self.assertNotEqual(agent.memory.catalog()[0]['status'], 'archived')
        project = self.a / '.thinkflow' / 'memory' / 'MEMORY.md'
        project.parent.mkdir(parents=True, exist_ok=True)
        project.write_text('before', encoding='utf8')
        handle_slash_command('/memory backup local.json', agent)
        project.unlink()
        handle_slash_command('/memory restore local.json', agent)
        self.assertEqual(project.read_text(encoding='utf8'), 'before')

    def test_doctor_reports_invalid_setting_and_options_without_traceback(self):
        self.assertEqual(self.cli('--init-config').returncode, 0)
        for bad, expected in [('memory.enabled=off', ['memory.enabled', 'off', 'true', 'false']),
                              ('memory.cache_layout=bad', ['memory.cache_layout', 'bad', 'prefix', 'tail'])]:
            result = self.cli('--doctor', '--config', 'config.json', '--set', bad)
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn('Traceback', result.stderr)
            for text in expected:
                self.assertIn(text, result.stdout)
        self.assertEqual(self.cli('--doctor', '--config', 'config.json', '--set', 'memory.enabled=false').returncode, 0)
