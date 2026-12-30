import io
import json
import os
import sqlite3
import subprocess
import tempfile
import unittest
import uuid
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path
from unittest.mock import patch

import gate


SESSION = str(uuid.UUID(int=1))


class GateTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        root_patch = patch.object(gate, 'ROOT', self.root)
        root_patch.start()
        self.addCleanup(root_patch.stop)
        runner = patch('gate.subprocess.run')
        self.run_cli = runner.start()
        self.addCleanup(runner.stop)
        self.run_cli.return_value = subprocess.CompletedProcess([], 0, json.dumps({
            'result': '葉が増えました。', 'session_id': SESSION,
            'usage': {'input_tokens': 12, 'output_tokens': 5,
                      'cache_read_input_tokens': 7, 'cache_creation_input_tokens': 3}
        }), '')
        self.db = gate.connect(':memory:')
        self.addCleanup(self.db.close)
        self.output = io.StringIO()
        for redirect in (redirect_stdout, redirect_stderr):
            context = redirect(self.output)
            context.__enter__()
            self.addCleanup(context.__exit__, None, None, None)

    def test_demo_does_not_send_or_save(self):
        self.assertEqual(gate.main(['--demo']), 0)
        text = self.output.getvalue()
        self.assertEqual(text.count('通過しました'), 20)
        self.assertEqual(text.count(gate.DENIED), 1)
        self.assertIn('新しい分だけ', text)
        self.run_cli.assert_not_called()
        self.assertEqual(list(self.root.iterdir()), [])

    def test_twenty_first_never_reaches_cli(self):
        for i in range(20):
            self.assertEqual(gate.request(self.db, '見守り役', '同じ依頼', send=True), 0)
        self.assertEqual(gate.request(self.db, '整理役', '同じ依頼', send=True), 1)
        self.assertEqual(self.run_cli.call_count, 20)
        self.assertIn('--resume', self.output.getvalue())
        self.assertEqual(self.db.execute('SELECT agent, status FROM calls ORDER BY id DESC LIMIT 1').fetchone(), ('整理役', '拒否'))

    def test_exactly_four_hundred_characters(self):
        prefix = '葉' * 400
        for i in range(20):
            gate.reserve(self.db, '見守り役', prefix + str(i))
        self.assertFalse(gate.reserve(self.db, '見守り役', prefix + '別の内容')[1])
        self.assertTrue(gate.reserve(self.db, '見守り役', '葉' * 399 + '花')[1])
        self.assertTrue(gate.reserve(self.db, '見守り役', '葉' * 399)[1])

    def test_sliding_window_and_refusals(self):
        for i in range(20):
            gate.reserve(self.db, '見守り役', '確認', clock=lambda: 1000 + i)
        self.assertFalse(gate.reserve(self.db, '見守り役', '確認', clock=lambda: 1599.9)[1])
        self.assertTrue(gate.reserve(self.db, '見守り役', '確認', clock=lambda: 1600)[1])
        self.assertFalse(gate.reserve(self.db, '見守り役', '確認', clock=lambda: 1600.1)[1])
        self.assertTrue(gate.reserve(self.db, '見守り役', '確認', clock=lambda: 1601)[1])

    def test_exception_requires_written_reason(self):
        for i in range(20):
            gate.reserve(self.db, '見守り役', '確認')
        with self.assertRaisesRegex(ValueError, '理由'):
            gate.request(self.db, '見守り役', '確認', send=True, reason='  ')
        self.run_cli.assert_not_called()
        self.assertEqual(gate.request(self.db, '見守り役', '確認', send=True, reason='別の畑のため'), 0)
        self.run_cli.assert_called_once()
        self.assertEqual(self.db.execute('SELECT exception FROM calls ORDER BY id DESC LIMIT 1').fetchone()[0], 1)
        self.assertNotIn('別の畑のため', '\n'.join(self.db.iterdump()))

    def test_practice_persists_but_does_not_affect_real_calls(self):
        args = ['--agent', '見守り役', '記録を確認']
        for i in range(20):
            self.assertEqual(gate.main(args), 0)
        self.assertEqual(gate.main(args), 1)
        self.run_cli.assert_not_called()
        self.assertEqual(gate.main(['--send'] + args), 0)
        self.assertEqual(gate.main(['--send', '--log']), 0)
        self.run_cli.assert_called_once()
        self.assertIn('入力12', self.output.getvalue())
        self.assertIn('出力5', self.output.getvalue())
        self.assertIn('キャッシュ読込7', self.output.getvalue())
        self.assertIn('キャッシュ作成3', self.output.getvalue())

    def test_resume_only_sends_new_text(self):
        self.assertEqual(gate.request(self.db, '整理役', '新しい葉が一枚', send=True, resume=SESSION), 0)
        args, kwargs = self.run_cli.call_args
        self.assertEqual(args[0], ['claude', '-p', '--output-format', 'json', '--resume', SESSION])
        self.assertEqual(kwargs['input'], '新しい葉が一枚')
        self.assertIn(SESSION, self.output.getvalue())
        self.assertNotIn('新しい葉が一枚', '\n'.join(self.db.iterdump()))

    def test_invalid_inputs_do_not_send(self):
        for args in (['--agent', '見守り役', '   '], ['--agent', '', '確認'],
                     ['--agent', '見守り役', '--resume', '番号なし', '確認'],
                     ['--agent', '見守り役', '--reason', ' ', '確認'],
                     ['--demo'], ['--log', '確認'], []):
            with self.subTest(args=args):
                self.assertEqual(gate.main(['--send'] + args), 2)
        self.run_cli.assert_not_called()

    def test_secret_is_not_printed_or_recorded(self):
        marker = 'テスト用の非公開文字列'
        self.run_cli.return_value = subprocess.CompletedProcess([], 0, json.dumps({
            'result': marker, 'session_id': SESSION
        }), marker)
        with patch.dict(os.environ, {'ANTHROPIC_API_KEY': marker}):
            gate.request(self.db, marker, '栽培記録を整理', send=True)
            gate.show_log(self.db)
        self.assertNotIn(marker, self.output.getvalue())
        self.assertNotIn(marker, '\n'.join(self.db.iterdump()))
        self.assertNotIn(marker, str(self.run_cli.call_args))
        self.assertIn('不明', self.output.getvalue())

    def test_missing_command_does_not_use_a_slot(self):
        self.run_cli.side_effect = FileNotFoundError()
        self.assertEqual(gate.request(self.db, '整理役', '確認', send=True), 2)
        self.assertIn('claude --version', self.output.getvalue())
        self.assertEqual(self.db.execute('SELECT allowed FROM calls').fetchone()[0], 0)

    def test_failed_and_unreadable_responses(self):
        for code, stdout in ((1, '{"is_error":true}'), (0, '壊れた応答')):
            self.run_cli.return_value = subprocess.CompletedProcess([], code, stdout, '非公開のエラー詳細')
            self.assertEqual(gate.request(self.db, '整理役', '確認', send=True), 2)
        self.assertNotIn('非公開のエラー詳細', self.output.getvalue())
        self.assertEqual(self.db.execute('SELECT SUM(allowed) FROM calls').fetchone()[0], 2)

    def test_storage_failure_does_not_send(self):
        with patch('gate.connect', side_effect=sqlite3.OperationalError()):
            self.assertEqual(gate.main(['--send', '--agent', '整理役', '確認']), 2)
        self.run_cli.assert_not_called()
        self.assertIn('書き込み権限', self.output.getvalue())


if __name__ == '__main__':
    unittest.main()
