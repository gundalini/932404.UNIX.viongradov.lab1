import concurrent.futures
import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from collections import Counter
BASE_URL = os.environ.get('BASE_URL', 'http://127.0.0.1:8080').rstrip('/')
EXPECTED_API = int(os.environ.get('EXPECTED_API', '2'))
EXPECTED_WORKERS = int(os.environ.get('EXPECTED_WORKERS', '2'))

def check(condition, message):
    if not condition:
        print('FAIL: ' + message)
        raise AssertionError(message)
    print('PASS: ' + message)

def request(method, path, payload=None, timeout=30):
    data = None
    headers = {}
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode('utf-8')
        headers['Content-Type'] = 'application/json'
    req = urllib.request.Request(BASE_URL + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            raw = response.read()
            parsed = json.loads(raw.decode('utf-8')) if raw else None
            return (response.status, parsed, dict(response.headers))
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        try:
            parsed = json.loads(raw.decode('utf-8')) if raw else None
        except (UnicodeDecodeError, json.JSONDecodeError):
            parsed = raw.decode('utf-8', 'replace')
        return (exc.code, parsed, dict(exc.headers))

def wait_ready(timeout=40):
    deadline = time.monotonic() + timeout
    last_error = None
    while time.monotonic() < deadline:
        try:
            status, data, _ = request('GET', '/health', timeout=5)
            if status == 200 and isinstance(data, dict) and (data.get('status') == 'ok'):
                return data
            last_error = 'HTTP %s: %r' % (status, data)
        except Exception as exc:
            last_error = str(exc)
        time.sleep(0.5)
    raise AssertionError('service did not become ready: %s' % last_error)

def expected_analysis(text):
    tokens = re.findall('\\w+', text, flags=re.UNICODE)
    return {'sha256': hashlib.sha256(text.encode('utf-8')).hexdigest(), 'chars': len(text), 'words': len(tokens), 'unique_words': len({token.lower() for token in tokens}), 'lines': len(text.splitlines())}

def main():
    health = wait_ready()
    check(health.get('status') == 'ok', 'GET /health returns status ok through the proxy')
    check(bool(health.get('api')), 'API response identifies serving API replica')
    check(isinstance(health.get('broker'), dict), 'API reports healthy broker')
    status, backends, _ = request('GET', '/proxy/backends')
    check(status == 200 and isinstance(backends, dict), 'proxy backend discovery endpoint works')
    check(len(backends.get('backends', [])) >= EXPECTED_API, 'proxy discovers all %d API replica(s): %r' % (EXPECTED_API, backends.get('backends')))
    api_hosts = Counter()
    for _ in range(max(12, EXPECTED_API * 4)):
        status, data, _ = request('GET', '/health')
        check(status == 200, 'health request through proxy succeeds')
        api_hosts[data['api']] += 1
    check(len(api_hosts) >= EXPECTED_API, 'load balancer distributes API requests across replicas: %r' % dict(api_hosts))
    text = 'Hello, world! Hello UNIX.\nSecond line with 42 words and words.'
    status, result, _ = request('POST', '/analyze', {'text': text})
    check(status == 200 and isinstance(result, dict), 'POST /analyze returns 200 JSON')
    expected = expected_analysis(text)
    for field, value in expected.items():
        check(result.get(field) == value, "analysis field '%s' equals %r (got %r)" % (field, value, result.get(field)))
    check(bool(result.get('worker')), 'result contains worker hostname')
    check(result.get('task_id') and isinstance(result.get('task_id'), str), 'result contains task_id')
    check(result.get('api') in api_hosts, 'result contains serving API hostname')
    check(result.get('processing_ms') is not None, 'result contains processing time')
    total = max(12, EXPECTED_WORKERS * 3)
    payloads = [{'text': 'Concurrent task number %d with some unique text %d' % (i, i * 17), 'delay_ms': 300} for i in range(total)]
    started = time.monotonic()
    with concurrent.futures.ThreadPoolExecutor(max_workers=total) as pool:
        futures = [pool.submit(request, 'POST', '/analyze', payload) for payload in payloads]
        responses = [future.result() for future in futures]
    elapsed = time.monotonic() - started
    worker_hosts = Counter()
    for status, result, _ in responses:
        check(status == 200 and isinstance(result, dict), 'concurrent POST /analyze succeeds')
        worker_hosts[result['worker']] += 1
    if EXPECTED_WORKERS >= 2:
        check(len(worker_hosts) >= EXPECTED_WORKERS, 'tasks are processed by all %d worker replicas: %r' % (EXPECTED_WORKERS, dict(worker_hosts)))
        serial_time = total * 0.3
        check(elapsed < serial_time * 0.8, 'parallel workers finish faster than serial execution (%.2fs < %.2fs)' % (elapsed, serial_time * 0.8))
    status, stats, _ = request('GET', '/stats')
    check(status == 200 and isinstance(stats, dict), 'GET /stats returns broker statistics')
    broker_stats = stats.get('broker', {}).get('stats', {})
    check(broker_stats.get('acked', 0) >= total + 1, 'broker acknowledged all tasks (%s)' % broker_stats)
    status, _, _ = request('POST', '/analyze', {})
    check(status == 400, 'missing text is rejected with 400')
    status, _, _ = request('POST', '/analyze', {'text': '   '})
    check(status == 400, 'blank text is rejected with 400')
    status, _, _ = request('POST', '/analyze', {'text': 'ok', 'delay_ms': -1})
    check(status == 400, 'negative delay_ms is rejected with 400')
    status, _, _ = request('POST', '/analyze', {'text': 'ok', 'delay_ms': 6000})
    check(status == 400, 'too large delay_ms is rejected with 400')
    status, _, _ = request('GET', '/does-not-exist')
    check(status == 404, 'unknown route returns 404')
    print('')
    print('API replicas observed: %d %r' % (len(api_hosts), dict(api_hosts)))
    print('Worker replicas observed: %d %r' % (len(worker_hosts), dict(worker_hosts)))
    print('Concurrent batch: %d tasks in %.2fs' % (total, elapsed))
    print('ALL TESTS PASSED')
if __name__ == '__main__':
    try:
        main()
    except AssertionError as exc:
        print('TEST FAILURE: %s' % exc, file=sys.stderr)
        sys.exit(1)
