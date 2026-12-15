import http.client
import json
import os
import signal
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse
HOSTNAME = socket.gethostname()
UPSTREAM_HOST = os.environ.get('UPSTREAM_HOST', 'api')
UPSTREAM_PORT = int(os.environ.get('UPSTREAM_PORT', '8000'))
LISTEN_PORT = int(os.environ.get('LISTEN_PORT', '8080'))
UPSTREAM_TIMEOUT = float(os.environ.get('UPSTREAM_TIMEOUT', '30'))
RESOLVE_INTERVAL = float(os.environ.get('RESOLVE_INTERVAL', '0.5'))
MAX_BODY = 2 * 1024 * 1024

class BackendPool:

    def __init__(self):
        self.lock = threading.Lock()
        self.backends = []
        self.last_refresh = 0.0
        self.rr = 0
        self.dispatched = {}
        self.last_error = None

    def _refresh(self, force=False):
        now = time.monotonic()
        with self.lock:
            if not force and self.backends and (now - self.last_refresh < RESOLVE_INTERVAL):
                return list(self.backends)
        try:
            infos = socket.getaddrinfo(UPSTREAM_HOST, UPSTREAM_PORT, family=socket.AF_INET, type=socket.SOCK_STREAM)
            ips = sorted({info[4][0] for info in infos})
        except OSError as exc:
            with self.lock:
                self.last_error = str(exc)
                self.last_refresh = now
                return list(self.backends)
        with self.lock:
            if ips:
                self.backends = ips
            self.last_refresh = now
            self.last_error = None
            return list(self.backends)

    def current(self):
        return self._refresh(force=False)

    def next_backend(self):
        backends = self._refresh(force=False)
        if not backends:
            backends = self._refresh(force=True)
        if not backends:
            return None
        with self.lock:
            backend = backends[self.rr % len(backends)]
            self.rr += 1
            self.dispatched[backend] = self.dispatched.get(backend, 0) + 1
            return backend

    def snapshot(self):
        backends = self._refresh(force=False)
        with self.lock:
            return {'proxy': HOSTNAME, 'upstream_host': UPSTREAM_HOST, 'upstream_port': UPSTREAM_PORT, 'backends': backends, 'round_robin_index': self.rr, 'dispatched': dict(self.dispatched), 'last_error': self.last_error}
POOL = BackendPool()

class Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    server_version = 'lab4-proxy/1.0'

    def log_message(self, fmt, *args):
        sys.stderr.write('[proxy:%s] %s - %s\n' % (HOSTNAME, self.address_string(), fmt % args))

    def _send_json(self, status, payload):
        data = json.dumps(payload, ensure_ascii=False).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _proxy(self, method):
        parsed = urlparse(self.path)
        if method == 'GET' and parsed.path == '/proxy/backends':
            self._send_json(200, POOL.snapshot())
            return
        if method == 'GET' and parsed.path == '/proxy/health':
            self._send_json(200, {'status': 'ok', 'service': 'proxy', 'proxy': HOSTNAME})
            return
        body = b''
        length_header = self.headers.get('Content-Length')
        if length_header is not None:
            try:
                length = int(length_header)
            except ValueError:
                self._send_json(400, {'error': 'invalid Content-Length'})
                return
            if length < 0 or length > MAX_BODY:
                self._send_json(413, {'error': 'request body is too large'})
                return
            if length:
                body = self.rfile.read(length)
        headers = {}
        for key, value in self.headers.items():
            if key.lower() in ('host', 'connection', 'proxy-connection', 'keep-alive', 'transfer-encoding', 'content-length', 'upgrade'):
                continue
            headers[key] = value
        client_ip = self.client_address[0]
        forwarded_for = self.headers.get('X-Forwarded-For')
        headers['X-Forwarded-For'] = forwarded_for + ', ' + client_ip if forwarded_for else client_ip
        headers['X-Forwarded-Host'] = self.headers.get('Host', '')
        headers['Host'] = '%s:%d' % (UPSTREAM_HOST, UPSTREAM_PORT)
        backends = POOL.current()
        attempts = max(1, len(backends))
        last_error = None
        for attempt in range(attempts):
            backend = POOL.next_backend()
            if backend is None:
                last_error = POOL.snapshot().get('last_error') or 'no backends available'
                break
            connection = http.client.HTTPConnection(backend, UPSTREAM_PORT, timeout=UPSTREAM_TIMEOUT)
            try:
                connection.request(method, self.path, body=None if method in ('GET', 'HEAD') else body, headers=headers)
                response = connection.getresponse()
                response_body = response.read()
                status = response.status
                response_headers = response.getheaders()
            except (OSError, http.client.HTTPException) as exc:
                last_error = '%s: %s' % (backend, exc)
                continue
            finally:
                connection.close()
            self.send_response(status)
            for key, value in response_headers:
                if key.lower() in ('connection', 'keep-alive', 'transfer-encoding', 'content-length', 'server', 'date'):
                    continue
                self.send_header(key, value)
            self.send_header('Content-Length', str(len(response_body)))
            self.send_header('X-Proxy-Backend', '%s:%d' % (backend, UPSTREAM_PORT))
            self.send_header('X-Proxy-Attempts', str(attempt + 1))
            self.end_headers()
            if method != 'HEAD':
                self.wfile.write(response_body)
            sys.stderr.write('[proxy:%s] %s %s -> %s (%d, attempt %d)\n' % (HOSTNAME, method, self.path, backend, status, attempt + 1))
            return
        self._send_json(502, {'error': 'all API backends are unavailable', 'detail': last_error})

    def do_GET(self):
        self._proxy('GET')

    def do_POST(self):
        self._proxy('POST')

def main():
    server = ThreadingHTTPServer(('0.0.0.0', LISTEN_PORT), Handler)
    server.daemon_threads = True

    def stop(_signum, _frame):
        threading.Thread(target=server.shutdown, daemon=True).start()
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    print('[proxy:%s] listening on 0.0.0.0:%d -> %s:%d' % (HOSTNAME, LISTEN_PORT, UPSTREAM_HOST, UPSTREAM_PORT), flush=True)
    try:
        server.serve_forever()
    finally:
        server.server_close()
if __name__ == '__main__':
    main()
