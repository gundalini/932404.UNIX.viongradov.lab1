import json
import os
import signal
import socket
import sys
import threading
import time
import uuid
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse
HOSTNAME = socket.gethostname()
MAX_BODY = 2 * 1024 * 1024

class Broker:

    def __init__(self):
        self.cond = threading.Condition(threading.Lock())
        self.queues = {}
        self.messages = {}
        self.inflight = {}
        self.stats = {'published': 0, 'reserved': 0, 'acked': 0, 'requeued': 0, 'dead': 0}

    @staticmethod
    def _now():
        return time.monotonic()

    def _expire_locked(self):
        now = self._now()
        expired = [mid for mid, message in self.inflight.items() if message['lease_until'] <= now]
        for mid in expired:
            message = self.inflight.pop(mid)
            message['state'] = 'queued'
            message['lease_until'] = None
            self.queues.setdefault(message['queue'], deque()).appendleft(mid)
            self.stats['requeued'] += 1
        return len(expired)

    def publish(self, queue, body):
        with self.cond:
            self._expire_locked()
            mid = uuid.uuid4().hex
            message = {'id': mid, 'queue': queue, 'body': body, 'attempts': 0, 'state': 'queued', 'created_at': self._now(), 'lease_until': None}
            self.messages[mid] = message
            self.queues.setdefault(queue, deque()).append(mid)
            self.stats['published'] += 1
            self.cond.notify()
            return mid

    def reserve(self, queue, timeout, lease):
        timeout = max(0.0, min(float(timeout), 25.0))
        lease = max(1.0, min(float(lease), 300.0))
        deadline = self._now() + timeout
        with self.cond:
            while True:
                self._expire_locked()
                ready = self.queues.get(queue)
                if ready:
                    mid = ready.popleft()
                    message = self.messages[mid]
                    message['state'] = 'inflight'
                    message['attempts'] += 1
                    message['lease_until'] = self._now() + lease
                    self.inflight[mid] = message
                    self.stats['reserved'] += 1
                    return {'id': mid, 'body': message['body'], 'attempts': message['attempts']}
                remaining = deadline - self._now()
                if remaining <= 0:
                    return None
                self.cond.wait(remaining)

    def ack(self, mid):
        with self.cond:
            message = self.inflight.pop(mid, None)
            if message is None:
                return False
            self.messages.pop(mid, None)
            message['state'] = 'acked'
            self.stats['acked'] += 1
            self.cond.notify()
            return True

    def nack(self, mid, requeue=True):
        with self.cond:
            message = self.inflight.pop(mid, None)
            if message is None:
                return False
            if requeue:
                message['state'] = 'queued'
                message['lease_until'] = None
                self.queues.setdefault(message['queue'], deque()).appendleft(mid)
                self.stats['requeued'] += 1
            else:
                self.messages.pop(mid, None)
                message['state'] = 'dead'
                self.stats['dead'] += 1
            self.cond.notify()
            return True

    def snapshot(self):
        with self.cond:
            self._expire_locked()
            queues = {name: len(items) for name, items in self.queues.items() if items}
            return {'broker': HOSTNAME, 'queues': queues, 'inflight': len(self.inflight), 'messages': len(self.messages), 'stats': dict(self.stats)}
BROKER = Broker()

class Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    server_version = 'lab4-broker/1.0'

    def log_message(self, fmt, *args):
        sys.stderr.write('[broker] %s - %s\n' % (self.address_string(), fmt % args))

    def _send_json(self, status, payload):
        data = json.dumps(payload, ensure_ascii=False).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _send_empty(self, status):
        self.send_response(status)
        self.send_header('Content-Length', '0')
        self.end_headers()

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

    @staticmethod
    def _queue_name(payload):
        queue = payload.get('queue')
        if not isinstance(queue, str) or not queue:
            raise ValueError("'queue' must be a non-empty string")
        if len(queue) > 256:
            raise ValueError("'queue' is too long")
        return queue

    def do_GET(self):
        path = urlparse(self.path).path
        if path == '/health':
            self._send_json(200, {'status': 'ok', 'broker': HOSTNAME})
        elif path == '/stats':
            self._send_json(200, BROKER.snapshot())
        else:
            self._send_json(404, {'error': 'not found'})

    def do_POST(self):
        path = urlparse(self.path).path
        try:
            payload = self._read_json()
        except ValueError as exc:
            self._send_json(400, {'error': str(exc)})
            return
        try:
            if path == '/publish':
                queue = self._queue_name(payload)
                if 'body' not in payload:
                    raise ValueError("'body' is required")
                mid = BROKER.publish(queue, payload['body'])
                self._send_json(200, {'id': mid})
            elif path == '/reserve':
                queue = self._queue_name(payload)
                timeout = float(payload.get('timeout', 5))
                lease = float(payload.get('lease', 30))
                message = BROKER.reserve(queue, timeout, lease)
                if message is None:
                    self._send_empty(204)
                else:
                    self._send_json(200, message)
            elif path == '/ack':
                mid = payload.get('id')
                if not isinstance(mid, str) or not mid:
                    raise ValueError("'id' must be a non-empty string")
                acked = BROKER.ack(mid)
                self._send_json(200 if acked else 404, {'acked': acked})
            elif path == '/nack':
                mid = payload.get('id')
                if not isinstance(mid, str) or not mid:
                    raise ValueError("'id' must be a non-empty string")
                requeue = payload.get('requeue', True)
                if not isinstance(requeue, bool):
                    raise ValueError("'requeue' must be a boolean")
                nacked = BROKER.nack(mid, requeue=requeue)
                status = 200 if nacked else 404
                self._send_json(status, {'requeued': nacked and requeue})
            else:
                self._send_json(404, {'error': 'not found'})
        except ValueError as exc:
            self._send_json(400, {'error': str(exc)})
        except Exception as exc:
            self._send_json(500, {'error': 'internal error', 'detail': str(exc)})

def main():
    port = int(os.environ.get('BROKER_PORT', '9100'))
    server = ThreadingHTTPServer(('0.0.0.0', port), Handler)
    server.daemon_threads = True

    def stop(_signum, _frame):
        threading.Thread(target=server.shutdown, daemon=True).start()
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    print('[broker] listening on 0.0.0.0:%d (host %s)' % (port, HOSTNAME), flush=True)
    try:
        server.serve_forever()
    finally:
        server.server_close()
if __name__ == '__main__':
    main()
