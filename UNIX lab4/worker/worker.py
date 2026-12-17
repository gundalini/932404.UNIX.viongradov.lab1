import http.client
import json
import os
import signal
import socket
import sys
import threading
import time
HOSTNAME = socket.gethostname()
BROKER_HOST = os.environ.get('BROKER_HOST', 'broker')
BROKER_PORT = int(os.environ.get('BROKER_PORT', '9100'))
RESERVE_TIMEOUT = float(os.environ.get('RESERVE_TIMEOUT', '2'))
LEASE_SECONDS = float(os.environ.get('LEASE_SECONDS', '30'))
STOP = threading.Event()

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

def is_number(value):
    return not isinstance(value, bool) and isinstance(value, (int, float))

def calculate(a, b, op, delay_ms):
    started = time.monotonic()
    if delay_ms:
        time.sleep(delay_ms / 1000.0)
    if op == 'add':
        value = a + b
    elif op == 'sub':
        value = a - b
    elif op == 'mul':
        value = a * b
    elif op == 'div':
        if b == 0:
            raise ValueError('division by zero')
        value = a / b
    else:
        raise ValueError('unknown operation: %s' % op)
    result = {'worker': HOSTNAME, 'a': a, 'b': b, 'op': op, 'result': value, 'delay_ms': delay_ms}
    result['processing_ms'] = round((time.monotonic() - started) * 1000.0, 1)
    return result

def publish_result(result, task_id):
    last_error = None
    for attempt in range(3):
        try:
            broker_call('POST', '/publish', {'queue': 'result:' + task_id, 'body': result}, timeout=5.0)
            return
        except Exception as exc:
            last_error = exc
            time.sleep(0.2 * (attempt + 1))
    raise RuntimeError('cannot publish result: %s' % last_error)

def process_message(message):
    mid = message['id']
    attempts = message.get('attempts', 1)
    body = message.get('body')
    if not isinstance(body, dict):
        broker_call('POST', '/nack', {'id': mid, 'requeue': False}, timeout=5.0)
        return
    task_id = body.get('task_id')
    a = body.get('a')
    b = body.get('b')
    op = body.get('op')
    delay_ms = body.get('delay_ms', 0)
    if not isinstance(task_id, str) or not is_number(a) or (not is_number(b)) or (not isinstance(op, str)) or isinstance(delay_ms, bool) or (not isinstance(delay_ms, int)):
        sys.stderr.write('[worker:%s] malformed task, dropping: %r\n' % (HOSTNAME, body))
        broker_call('POST', '/nack', {'id': mid, 'requeue': False}, timeout=5.0)
        return
    sys.stderr.write('[worker:%s] started task %s (%s %s %s, delay=%dms, attempt=%d)\n' % (HOSTNAME, task_id[:8], a, op, b, delay_ms, attempts))
    try:
        result = calculate(a, b, op, delay_ms)
        result['task_id'] = task_id
        publish_result(result, task_id)
        broker_call('POST', '/ack', {'id': mid}, timeout=5.0)
        sys.stderr.write('[worker:%s] finished task %s in %.1fms\n' % (HOSTNAME, task_id[:8], result['processing_ms']))
    except Exception as exc:
        sys.stderr.write('[worker:%s] task %s failed: %s\n' % (HOSTNAME, task_id[:8], exc))
        try:
            broker_call('POST', '/nack', {'id': mid, 'requeue': attempts < 5}, timeout=5.0)
        except Exception as nack_exc:
            sys.stderr.write('[worker:%s] nack failed: %s\n' % (HOSTNAME, nack_exc))

def main():

    def stop(_signum, _frame):
        STOP.set()
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    print('[worker:%s] started, broker=%s:%d' % (HOSTNAME, BROKER_HOST, BROKER_PORT), flush=True)
    while not STOP.is_set():
        try:
            status, message = broker_call('POST', '/reserve', {'queue': 'tasks', 'timeout': RESERVE_TIMEOUT, 'lease': LEASE_SECONDS}, timeout=RESERVE_TIMEOUT + 5.0)
        except Exception as exc:
            sys.stderr.write('[worker:%s] broker error: %s\n' % (HOSTNAME, exc))
            time.sleep(1.0)
            continue
        if status == 204 or message is None:
            continue
        try:
            process_message(message)
        except Exception as exc:
            sys.stderr.write('[worker:%s] unexpected error: %s\n' % (HOSTNAME, exc))
    print('[worker:%s] stopped' % HOSTNAME, flush=True)
if __name__ == '__main__':
    main()
