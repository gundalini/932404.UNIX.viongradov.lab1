import json
import os
import signal
import socket
import sys
import threading
import time
HOSTNAME = socket.gethostname()
REDIS_HOST = os.environ.get('REDIS_HOST', 'redis')
REDIS_PORT = int(os.environ.get('REDIS_PORT', '6379'))
RESERVE_TIMEOUT = float(os.environ.get('RESERVE_TIMEOUT', '2'))
STOP = threading.Event()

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

def process_task(raw_payload):
    try:
        body = json.loads(raw_payload)
    except (TypeError, json.JSONDecodeError):
        sys.stderr.write('[worker:%s] malformed task, dropping\n' % HOSTNAME)
        return
    if not isinstance(body, dict):
        sys.stderr.write('[worker:%s] malformed task, dropping\n' % HOSTNAME)
        return
    task_id = body.get('task_id')
    a = body.get('a')
    b = body.get('b')
    op = body.get('op')
    delay_ms = body.get('delay_ms', 0)
    if not isinstance(task_id, str) or not is_number(a) or (not is_number(b)) or (not isinstance(op, str)) or isinstance(delay_ms, bool) or (not isinstance(delay_ms, int)):
        sys.stderr.write('[worker:%s] malformed task, dropping: %r\n' % (HOSTNAME, body))
        return
    sys.stderr.write('[worker:%s] started task %s (%s %s %s, delay=%dms)\n' % (HOSTNAME, task_id[:8], a, op, b, delay_ms))
    try:
        result = calculate(a, b, op, delay_ms)
        result['task_id'] = task_id
        result_json = json.dumps(result, ensure_ascii=False)
        redis_call('LPUSH', 'result:' + task_id, result_json, timeout=5.0)
        redis_call('EXPIRE', 'result:' + task_id, '60', timeout=5.0)
        redis_call('INCR', 'stats:processed', timeout=5.0)
        sys.stderr.write('[worker:%s] finished task %s in %.1fms\n' % (HOSTNAME, task_id[:8], result['processing_ms']))
    except Exception as exc:
        sys.stderr.write('[worker:%s] task %s failed: %s\n' % (HOSTNAME, task_id[:8], exc))

def main():

    def stop(_signum, _frame):
        STOP.set()
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    print('[worker:%s] started, redis=%s:%d' % (HOSTNAME, REDIS_HOST, REDIS_PORT), flush=True)
    while not STOP.is_set():
        try:
            reply = redis_call('BRPOP', 'tasks', str(int(RESERVE_TIMEOUT)), timeout=RESERVE_TIMEOUT + 4.0)
        except Exception as exc:
            sys.stderr.write('[worker:%s] redis error: %s\n' % (HOSTNAME, exc))
            time.sleep(1.0)
            continue
        if reply is None:
            continue
        try:
            process_task(reply[1])
        except Exception as exc:
            sys.stderr.write('[worker:%s] unexpected error: %s\n' % (HOSTNAME, exc))
    print('[worker:%s] stopped' % HOSTNAME, flush=True)
if __name__ == '__main__':
    main()
