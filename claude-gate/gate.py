import argparse
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import time
import uuid
from datetime import datetime
from pathlib import Path


LIMIT = 20
WINDOW = 600
ROOT = Path(__file__).resolve().parent
DENIED = ('直近10分間に同じ書き出しの頼みごとが20回ありました。\n'
          '一つの会話を続けて、新しい分だけ送ってください。')
STORAGE_ERROR = '記録を開けません。フォルダーの書き込み権限と空き容量を確認してください。'


class JapaneseParser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, '命令の書き方を確認してください。使い方は python3 gate.py --help で表示できます。\n')


def arguments(argv):
    parser = JapaneseParser(add_help=False, allow_abbrev=False)
    parser.add_argument('--help', '-h', action='store_true')
    parser.add_argument('--demo', action='store_true')
    parser.add_argument('--send', action='store_true')
    parser.add_argument('--log', action='store_true')
    parser.add_argument('--agent')
    parser.add_argument('--reason')
    parser.add_argument('--resume')
    parser.add_argument('prompt', nargs='?')
    return parser.parse_args(argv)


HELP = '''使い方
  python3 gate.py --demo
  python3 gate.py --agent 役名 [--send] [--resume 会話番号] [--reason 理由] '頼みごと'
  python3 gate.py [--send] --log

  --demo    送らずに21回試す
  --agent   呼び出すAIの役名を指定する
  --send    実際に送る。記録を見るときは実際の記録を選ぶ
  --resume  指定した会話の続きから頼む
  --reason  上限を超えて通す理由を書く
  --log     記録を表示する
  --help    使い方を表示する'''


def redact(value):
    for name in ('ANTHROPIC_API_KEY', 'ANTHROPIC_AUTH_TOKEN', 'CLAUDE_CODE_OAUTH_TOKEN'):
        secret = os.environ.get(name)
        if secret:
            value = value.replace(secret, '［非表示］')
    return value


def connect(path):
    db = sqlite3.connect(str(path), timeout=10, isolation_level=None)
    db.execute('''CREATE TABLE IF NOT EXISTS calls (
        id INTEGER PRIMARY KEY, stamp REAL NOT NULL, agent TEXT NOT NULL,
        prefix TEXT NOT NULL, allowed INTEGER NOT NULL, exception INTEGER NOT NULL,
        status TEXT NOT NULL, incoming INTEGER, outgoing INTEGER,
        cache_read INTEGER, cache_write INTEGER)''')
    db.execute('CREATE INDEX IF NOT EXISTS recent ON calls(prefix, stamp)')
    return db


def reserve(db, agent, prompt, reason=None, clock=time.time):
    if not agent.strip() or not agent.isprintable():
        raise ValueError('AIの役名を一行で入力してください。')
    if not prompt.strip():
        raise ValueError('空白以外の文字で頼みごとを入力してください。')
    if reason is not None and not reason.strip():
        raise ValueError('上限を超えて通す理由を書くか、--reason を外してください。')
    prefix = hashlib.sha256(prompt[:400].encode('utf-8')).hexdigest()
    db.execute('BEGIN IMMEDIATE')
    try:
        now = clock()
        count = db.execute('''SELECT COUNT(*) FROM calls
            WHERE prefix = ? AND allowed = 1 AND stamp > ? AND stamp <= ?''',
            (prefix, now - WINDOW, now)).fetchone()[0]
        exception = count >= LIMIT and reason is not None
        allowed = count < LIMIT or exception
        status = '呼び出し中' if allowed else '拒否'
        row = db.execute('''INSERT INTO calls
            (stamp, agent, prefix, allowed, exception, status)
            VALUES (?, ?, ?, ?, ?, ?)''',
            (now, redact(agent), prefix, int(allowed), int(exception), status))
        db.commit()
        return row.lastrowid, allowed, exception
    except BaseException:
        db.rollback()
        raise


def finish(db, row_id, status, usage=None):
    usage = usage if isinstance(usage, dict) else {}
    def number(key):
        value = usage.get(key)
        return value if type(value) is int and 0 <= value < 2 ** 63 else None
    db.execute('''UPDATE calls SET status = ?, incoming = ?, outgoing = ?,
        cache_read = ?, cache_write = ? WHERE id = ?''',
        (status, number('input_tokens'), number('output_tokens'),
         number('cache_read_input_tokens'), number('cache_creation_input_tokens'), row_id))


def show_log(db):
    found = False
    for row in db.execute('''SELECT stamp, agent, status, exception, incoming,
            outgoing, cache_read, cache_write FROM calls ORDER BY id'''):
        found = True
        stamp, agent, status, exception, *counts = row
        when = datetime.fromtimestamp(stamp).strftime('%Y-%m-%d %H:%M:%S')
        if exception:
            status += '（理由付き）'
        line = f'{when}　{redact(agent)}　{status}'
        if status.startswith(('練習', '拒否', '未起動')):
            line += '　送信なし'
        else:
            labels = ('入力', '出力', 'キャッシュ読込', 'キャッシュ作成')
            for label, value in zip(labels, counts):
                line += f'　{label}{value if value is not None else "不明"}'
        print(line)
    if not found:
        print('記録はまだありません。')


def session_id(value):
    try:
        return str(uuid.UUID(str(value)))
    except ValueError:
        raise ValueError('会話番号を確認してください。前の返事に表示された番号をそのまま指定してください。') from None


def request(db, agent, prompt, send=False, resume=None, reason=None, clock=time.time):
    if resume is not None:
        resume = session_id(resume)
    row_id, allowed, exception = reserve(db, agent, prompt, reason, clock)
    if not allowed:
        print(DENIED)
        print('前の会話番号を --resume に指定してください。別の仕事なら --reason に理由を書いてください。')
        return 1
    if not send:
        finish(db, row_id, '練習通過')
        print('理由付きで通過しました。送信していません。' if exception else '通過しました。送信していません。')
        return 0
    command = ['claude', '-p', '--output-format', 'json']
    if resume:
        command.extend(['--resume', resume])
    try:
        result = subprocess.run(command, input=prompt, capture_output=True,
                                encoding='utf-8', errors='replace', check=False)
    except OSError:
        db.execute('UPDATE calls SET allowed = 0, status = ? WHERE id = ?', ('未起動', row_id))
        print('公式コマンドを起動できません。claude --version が動くか確認してください。')
        return 2
    try:
        data = json.loads(result.stdout)
        if not isinstance(data, dict):
            raise ValueError()
    except ValueError:
        finish(db, row_id, '応答形式エラー')
        print('返事を読み取れません。送信済みの可能性があります。公式コマンドのバージョンを確認してください。')
        return 2
    usage = data.get('usage')
    if result.returncode or data.get('is_error') or not isinstance(data.get('result'), str):
        finish(db, row_id, '失敗', usage)
        print('呼び出しに失敗しました。公式コマンドのログイン状態と会話番号を確認してください。')
        return 2
    finish(db, row_id, '送信済み', usage)
    print(redact(data['result']))
    try:
        current = session_id(data.get('session_id'))
    except ValueError:
        print('会話番号が取得できません。公式コマンドの出力形式を確認してください。')
        return 2
    print('会話番号：' + redact(current))
    return 0


def demo():
    db = connect(':memory:')
    try:
        for i in range(1, 22):
            print(f'{i}回目：', end='')
            request(db, '見守り役', '栽培記録を確認して、変化を教えて')
    finally:
        db.close()
    return 0


def main(argv=None):
    args = arguments(argv)
    if args.help:
        print(HELP)
        return 0
    options = (args.agent, args.prompt, args.reason, args.resume)
    try:
        if args.demo or args.log:
            if any(x is not None for x in options) or (args.demo and (args.send or args.log)):
                raise ValueError('見本は --demo だけで、記録は --log または --send --log で確認してください。')
        if args.demo:
            return demo()
        if not args.log and (args.agent is None or args.prompt is None):
            raise ValueError('役名と頼みごとを指定してください。例：python3 gate.py --agent 見守り役 「栽培記録を確認して」')
        path = ROOT / ('calls.sqlite3' if args.send else 'practice.sqlite3')
        db = connect(path)
        try:
            if args.log:
                show_log(db)
                return 0
            return request(db, args.agent, args.prompt, args.send, args.resume, args.reason)
        finally:
            db.close()
    except ValueError as error:
        print(str(error), file=sys.stderr)
        return 2
    except sqlite3.Error:
        print(STORAGE_ERROR, file=sys.stderr)
        if args.send and not args.log:
            print('送信済みの可能性があるので、再実行の前に記録を確認してください。', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
