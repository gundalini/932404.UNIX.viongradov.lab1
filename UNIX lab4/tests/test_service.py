import concurrent.futures
import json
import os
import sys
import time
import urllib.error
import urllib.request
from collections import Counter
BASE_URL = os.environ.get('BASE_URL', 'http://127.0.0.1:8080').rstrip('/')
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

def calculate_expected(a, b, op):
    if op == 'add':
        return a + b
    if op == 'sub':
        return a - b
    if op == 'mul':
        return a * b
    if op == 'div':
        return a / b
    raise ValueError(op)

def main():
    health = wait_ready()
    check(health.get('status') == 'ok', 'GET /health returns status ok')
    check(bool(health.get('api')), 'API response identifies the API container')
    check(isinstance(health.get('broker'), dict) and health['broker'].get('type') == 'redis' and (health['broker'].get('status') == 'ok'), 'API reports healthy Redis broker')
    cases = [('add', 2, 3, 5), ('sub', 10, 4, 6), ('mul', 6, 7, 42), ('div', 7, 2, 3.5)]
    for op, a, b, expected in cases:
        status, result, _ = request('POST', '/calculate', {'a': a, 'b': b, 'op': op})
        check(status == 200 and isinstance(result, dict), 'POST /calculate %s returns 200 JSON' % op)
        check(result.get('result') == expected, '%s(%s, %s) equals %r (got %r)' % (op, a, b, expected, result.get('result')))
        check(result.get('a') == a and result.get('b') == b and (result.get('op') == op), 'result echoes operands for %s' % op)
        check(bool(result.get('worker')), 'result contains worker hostname')
        check(bool(result.get('api')), 'result contains API hostname')
        check(result.get('task_id') and isinstance(result.get('task_id'), str), 'result contains task_id')
        check(result.get('processing_ms') is not None, 'result contains processing time')
    total = max(12, EXPECTED_WORKERS * 3)
    operations = ('add', 'sub', 'mul', 'div')
    payloads = []
    for i in range(total):
        op = operations[i % len(operations)]
        payloads.append({'a': i + 1, 'b': i % 5 + 1, 'op': op, 'delay_ms': 300})
    started = time.monotonic()
    with concurrent.futures.ThreadPoolExecutor(max_workers=total) as pool:
        futures = [pool.submit(request, 'POST', '/calculate', payload) for payload in payloads]
        responses = [future.result() for future in futures]
    elapsed = time.monotonic() - started
    worker_hosts = Counter()
    for payload, (status, result, _) in zip(payloads, responses):
        check(status == 200 and isinstance(result, dict), 'concurrent POST /calculate succeeds')
        expected = calculate_expected(payload['a'], payload['b'], payload['op'])
        check(result.get('result') == expected, 'concurrent %s(%s, %s) equals %r' % (payload['op'], payload['a'], payload['b'], expected))
        worker_hosts[result['worker']] += 1
    if EXPECTED_WORKERS >= 2:
        check(len(worker_hosts) >= EXPECTED_WORKERS, 'tasks are processed by all %d worker replicas: %r' % (EXPECTED_WORKERS, dict(worker_hosts)))
        serial_time = total * 0.3
        check(elapsed < serial_time * 0.8, 'parallel workers finish faster than serial execution (%.2fs < %.2fs)' % (elapsed, serial_time * 0.8))
    processed = len(cases) + total
    status, stats, _ = request('GET', '/stats')
    check(status == 200 and isinstance(stats, dict), 'GET /stats returns broker statistics')
    check(stats.get('broker', {}).get('type') == 'redis', 'GET /stats reports Redis broker')
    broker_stats = stats.get('broker', {}).get('stats', {})
    check(broker_stats.get('published', 0) >= processed and broker_stats.get('processed', 0) >= processed, 'Redis processed all tasks (%s)' % broker_stats)
    bad_payloads = [({}, 'empty body'), ({'a': '2', 'b': 3, 'op': 'add'}, 'non-number a'), ({'a': 2, 'b': '3', 'op': 'add'}, 'non-number b'), ({'a': True, 'b': 3, 'op': 'add'}, 'boolean operand'), ({'a': 2, 'b': 3, 'op': 'pow'}, 'unknown operation'), ({'a': 2, 'b': 0, 'op': 'div'}, 'division by zero'), ({'a': 2, 'b': 3, 'op': 'add', 'delay_ms': -1}, 'negative delay_ms'), ({'a': 2, 'b': 3, 'op': 'add', 'delay_ms': 6000}, 'too large delay_ms')]
    for payload, label in bad_payloads:
        status, _, _ = request('POST', '/calculate', payload)
        check(status == 400, '%s is rejected with 400' % label)
    status, _, _ = request('GET', '/does-not-exist')
    check(status == 404, 'unknown route returns 404')
    print('')
    print('Worker replicas observed: %d %r' % (len(worker_hosts), dict(worker_hosts)))
    print('Concurrent batch: %d tasks in %.2fs' % (total, elapsed))
    print('ALL TESTS PASSED')
if __name__ == '__main__':
    try:
        main()
    except AssertionError as exc:
        print('TEST FAILURE: %s' % exc, file=sys.stderr)
        sys.exit(1)
