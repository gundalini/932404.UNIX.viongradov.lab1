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
REDIS_HOST = os.environ.get('REDIS_HOST', 'redis')
REDIS_PORT = int(os.environ.get('REDIS_PORT', '6379'))
API_PORT = int(os.environ.get('API_PORT', '8000'))
RESULT_TIMEOUT = float(os.environ.get('RESULT_TIMEOUT', '15'))
MAX_BODY = 1024 * 1024
MAX_DELAY_MS = 5000
ALLOWED_OPS = ('add', 'sub', 'mul', 'div')

class RedisError(RuntimeError):
    pass

def _read_reply(reader):
    line = reader.readline()
    if not line:
        raise RedisError('connection closed')
    prefix = line[:1]
    data = line[1:].rstrip(b'\r\n')
    if prefix == b'+':
        return data.decode('utf-8', 'replace')
    if prefix == b'-':
        raise RedisError(data.decode('utf-8', 'replace'))
    if prefix == b':':
        return int(data)
    if prefix == b'$':
        size = int(data)
        if size == -1:
            return None
        payload = reader.read(size + 2)
        return payload[:-2].decode('utf-8', 'replace')
    if prefix == b'*':
        count = int(data)
        if count == -1:
            return None
        return [_read_reply(reader) for _ in range(count)]
    raise RedisError('unexpected Redis reply')

def redis_call(*args, timeout=5.0):
    parts = [b'*' + str(len(args)).encode('ascii') + b'\r\n']
    for arg in args:
        raw = arg if isinstance(arg, bytes) else str(arg).encode('utf-8')
        parts.append(b'$' + str(len(raw)).encode('ascii') + b'\r\n')
        parts.append(raw + b'\r\n')
    payload = b''.join(parts)
    with socket.create_connection((REDIS_HOST, REDIS_PORT), timeout=timeout) as sock:
        sock.sendall(payload)
        reader = sock.makefile('rb')
        try:
            return _read_reply(reader)
        finally:
            reader.close()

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
                redis_call('PING', timeout=2.0)
            except Exception as exc:
                self._send_json(503, {'status': 'degraded', 'service': 'api', 'api': HOSTNAME, 'error': str(exc)})
                return
            self._send_json(200, {'status': 'ok', 'service': 'api', 'api': HOSTNAME, 'hostname': HOSTNAME, 'broker': {'type': 'redis', 'status': 'ok'}})
        elif path == '/stats':
            try:
                published = int(redis_call('GET', 'stats:published', timeout=3.0) or 0)
                processed = int(redis_call('GET', 'stats:processed', timeout=3.0) or 0)
                pending = int(redis_call('LLEN', 'tasks', timeout=3.0) or 0)
            except Exception as exc:
                self._send_json(502, {'error': 'redis unavailable', 'detail': str(exc)})
                return
            self._send_json(200, {'api': HOSTNAME, 'broker': {'type': 'redis', 'stats': {'published': published, 'processed': processed, 'tasks': pending}}})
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
        task_json = json.dumps(task, ensure_ascii=False)
        try:
            redis_call('LPUSH', 'tasks', task_json, timeout=5.0)
            redis_call('INCR', 'stats:published', timeout=5.0)
            reply = redis_call('BRPOP', 'result:' + task_id, str(int(RESULT_TIMEOUT)), timeout=RESULT_TIMEOUT + 5.0)
        except Exception as exc:
            self._send_json(502, {'error': 'redis unavailable', 'detail': str(exc), 'task_id': task_id})
            return
        if reply is None:
            self._send_json(504, {'error': 'worker did not produce a result in time', 'task_id': task_id})
            return
        try:
            result = json.loads(reply[1])
        except (IndexError, TypeError, json.JSONDecodeError):
            self._send_json(502, {'error': 'invalid result from worker', 'task_id': task_id})
            return
        if not isinstance(result, dict):
            self._send_json(502, {'error': 'invalid result from worker', 'task_id': task_id})
            return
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
    print('[api:%s] listening on 0.0.0.0:%d, redis=%s:%d' % (HOSTNAME, API_PORT, REDIS_HOST, REDIS_PORT), flush=True)
    try:
        server.serve_forever()
    finally:
        server.server_close()
if __name__ == '__main__':
    main()
