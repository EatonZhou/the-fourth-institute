"""Shared test fixtures for three platform local tools."""

from __future__ import annotations


LSP_STUB = r'''
import json, pathlib, subprocess, sys, time
child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])
pathlib.Path('child.pid').write_text(str(child.pid))
while True:
    size = 0
    while True:
        line = sys.stdin.buffer.readline()
        if not line:
            sys.exit(0)
        if line == b'\r\n':
            break
        if line.lower().startswith(b'content-length:'):
            size = int(line.split(b':')[1])
    message = json.loads(sys.stdin.buffer.read(size))
    if message['method'] == 'exit':
        sys.exit(0)
    if message['method'] == 'initialize' and pathlib.Path('hang').exists():
        time.sleep(60)
    if 'id' in message:
        result = {'capabilities': {}} if message['method'] == 'initialize' else message.get('params')
        data = json.dumps({'jsonrpc': '2.0', 'id': message['id'], 'result': result}, ensure_ascii=False).encode('utf-8')
        sys.stdout.buffer.write(f'Content-Length: {len(data)}\r\n\r\n'.encode('ascii') + data)
        sys.stdout.buffer.flush()
'''
