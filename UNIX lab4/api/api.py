import http.client
import json
import math
import os
import signal
import socket
import sys
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse
HOSTNAME = socket.gethostname()
BROKER_HOST = os.environ.get('BROKER_HOST', 'broker')
BROKER_PORT = int(os.environ.get('BROKER_PORT', '9100'))
API_PORT = int(os.environ.get('API_PORT', '8000'))
RESULT_TIMEOUT = float(os.environ.get('RESULT_TIMEOUT', '15'))
MAX_BODY = 1024 * 1024
MAX_DELAY_MS = 5000
ALLOWED_OPS = ('add', 'sub', 'mul', 'div')

def broker_call(method, path, payload=None, timeout=10.0):
    body = None
    headers = {}
    if payload is not None:
        body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
        headers['Content-Type'] = 'application/json'
    connection = http.client.HTTPConnection(BROKER_HOST, BROKER_PORT, timeout=timeout)
    try:
        connection.request(method, path, body=body, headers=headers)
        response = connection.getresponse()
        raw = response.read()
        if response.status == 204:
            return (204, None)
        if 200 <= response.status < 300:
            if not raw:
                return (response.status, None)
            return (response.status, json.loads(raw.decode('utf-8')))
        raise RuntimeError('broker returned %d: %s' % (response.status, raw[:300].decode('utf-8', 'replace')))
    finally:
        connection.close()

class Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    server_version = 'lab4-api/1.0'

    def log_message(self, fmt, *args):
        sys.stderr.write('[api:%s] %s - %s\n' % (HOSTNAME, self.address_string(), fmt % args))

    def _send_json(self, status, payload):
        data = json.dumps(payload, ensure_ascii=False).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(data)))
        self.send_header('X-Api-Host', HOSTNAME)
        self.end_headers()
        self.wfile.write(data)

    def _read_json(self):
        length_header = self.headers.get('Content-Length')
        if length_header is None:
            raise ValueError('Content-Length is required')
        try:
            length = int(length_header)
        except ValueError:
            raise ValueError('invalid Content-Length')
        if length < 0 or length > MAX_BODY:
            raise ValueError('request body is too large')
        raw = self.rfile.read(length) if length else b''
        if not raw:
            return {}
        try:
            payload = json.loads(raw.decode('utf-8'))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise ValueError('invalid JSON')
        if not isinstance(payload, dict):
            raise ValueError('JSON object is required')
        return payload

    def do_GET(self):
        path = urlparse(self.path).path
        if path == '/health':
            try:
                _, broker = broker_call('GET', '/health', timeout=2.0)
            except Exception as exc:
                self._send_json(503, {'status': 'degraded', 'service': 'api', 'api': HOSTNAME, 'error': str(exc)})
                return
            self._send_json(200, {'status': 'ok', 'service': 'api', 'api': HOSTNAME, 'hostname': HOSTNAME, 'broker': broker})
        elif path == '/stats':
            try:
                _, stats = broker_call('GET', '/stats', timeout=3.0)
            except Exception as exc:
                self._send_json(502, {'error': 'broker unavailable', 'detail': str(exc)})
                return
            self._send_json(200, {'api': HOSTNAME, 'broker': stats})
        else:
            self._send_json(404, {'error': 'not found'})

    def do_POST(self):
        path = urlparse(self.path).path
        if path != '/calculate':
            self._send_json(404, {'error': 'not found'})
            return
        try:
            payload = self._read_json()
        except ValueError as exc:
            self._send_json(400, {'error': str(exc)})
            return
        a = payload.get('a')
        b = payload.get('b')
        op = payload.get('op')
        if isinstance(a, bool) or not isinstance(a, (int, float)):
            self._send_json(400, {'error': "'a' must be a number"})
            return
        if isinstance(b, bool) or not isinstance(b, (int, float)):
            self._send_json(400, {'error': "'b' must be a number"})
            return
        if not math.isfinite(a) or not math.isfinite(b):
            self._send_json(400, {'error': "'a' and 'b' must be finite numbers"})
            return
        if not isinstance(op, str) or op not in ALLOWED_OPS:
            self._send_json(400, {'error': "'op' must be one of: %s" % ', '.join(ALLOWED_OPS)})
            return
        if op == 'div' and b == 0:
            self._send_json(400, {'error': 'division by zero is not allowed'})
            return
        delay_ms = payload.get('delay_ms', 0)
        if isinstance(delay_ms, bool) or not isinstance(delay_ms, int):
            self._send_json(400, {'error': "'delay_ms' must be an integer"})
            return
        if delay_ms < 0 or delay_ms > MAX_DELAY_MS:
            self._send_json(400, {'error': "'delay_ms' must be between 0 and %d" % MAX_DELAY_MS})
            return
        task_id = uuid.uuid4().hex
        task = {'task_id': task_id, 'a': a, 'b': b, 'op': op, 'delay_ms': delay_ms}
        try:
            broker_call('POST', '/publish', {'queue': 'tasks', 'body': task}, timeout=5.0)
            status, message = broker_call('POST', '/reserve', {'queue': 'result:' + task_id, 'timeout': RESULT_TIMEOUT, 'lease': 10}, timeout=RESULT_TIMEOUT + 5.0)
        except Exception as exc:
            self._send_json(502, {'error': 'broker unavailable', 'detail': str(exc), 'task_id': task_id})
            return
        if status == 204 or message is None:
            self._send_json(504, {'error': 'worker did not produce a result in time', 'task_id': task_id})
            return
        result = message.get('body')
        if not isinstance(result, dict):
            self._send_json(502, {'error': 'invalid result from worker', 'task_id': task_id})
            return
        try:
            broker_call('POST', '/ack', {'id': message['id']}, timeout=5.0)
        except Exception as exc:
            sys.stderr.write('[api:%s] failed to ack result: %s\n' % (HOSTNAME, exc))
        result = dict(result)
        result['api'] = HOSTNAME
        result['task_id'] = task_id
        self._send_json(200, result)

def main():
    server = ThreadingHTTPServer(('0.0.0.0', API_PORT), Handler)
    server.daemon_threads = True

    def stop(_signum, _frame):
        threading.Thread(target=server.shutdown, daemon=True).start()
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    print('[api:%s] listening on 0.0.0.0:%d' % (HOSTNAME, API_PORT), flush=True)
    try:
        server.serve_forever()
    finally:
        server.server_close()
if __name__ == '__main__':
    main()
