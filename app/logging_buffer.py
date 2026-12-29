"""Structured asynchronous logging with a bounded administrator-visible tail."""
from collections import deque
from datetime import datetime, timezone
from contextvars import ContextVar
import json
import logging
import re
from logging.handlers import QueueHandler, QueueListener
from queue import Full, Queue
import secrets
import threading
import sys


TRACE_FIELD = 'trace_id'
TRACE_CONTEXT = ContextVar('heima_trace_id', default=None)


def normalize_trace_id(value):
    return value if isinstance(value, str) and re.fullmatch(r'[A-Za-z0-9_-]{8,64}', value) else secrets.token_hex(16)


def current_trace_id():
    return TRACE_CONTEXT.get()


def set_trace_id(value):
    return TRACE_CONTEXT.set(value)


def restore_trace_id(value):
    TRACE_CONTEXT.reset(value)


def _redact(text):
    import re

    text = re.sub(r'(?i)(["\']?(?:password|passwd|token|authorization|cookie|secret|api[_-]?key)["\']?\s*[:=]\s*["\']?)([^"\'\s,;}&]+)',
                  r'\1[REDACTED]', text)
    text = re.sub(r'(?i)([?&](?:token|access_token|refresh_token|api_key|password)=)([^&\s]+)',
                  r'\1[REDACTED]', text)
    text = re.sub(r'(?i)(authorization\s*[:=]\s*)([^\s,;]+)', r'\1[REDACTED]', text)
    text = re.sub(r'(?<!\d)1[3-9]\d{9}(?!\d)', '[REDACTED_PHONE]', text)
    text = re.sub(r'(?i)\bBearer\s+[A-Za-z0-9._~+/-]+=*', 'Bearer [REDACTED]', text)
    return text


class TraceFilter(logging.Filter):
    def filter(self, record):
        if not getattr(record, TRACE_FIELD, None):
            record.trace_id = current_trace_id() or '-'
        return True


class JsonFormatter(logging.Formatter):
    def format(self, record):
        message = _redact(record.getMessage())
        entry = {
            'timestamp': datetime.fromtimestamp(record.created, timezone.utc).isoformat(),
            'level': record.levelname,
            'logger': record.name,
            'message': message,
            'trace_id': getattr(record, TRACE_FIELD, '-') or '-',
        }
        if record.exc_info:
            entry['exception_type'] = record.exc_info[0].__name__
        return json.dumps(entry, ensure_ascii=False, separators=(',', ':'))


class RecentLogHandler(logging.Handler):
    def __init__(self, capacity=2000):
        super().__init__(level=logging.INFO)
        self.records = deque(maxlen=capacity)
        self.lock = threading.RLock()

    def emit(self, record):
        try:
            if not record.name.startswith('app.'):
                return
            message = _redact(record.getMessage())
            entry = {
                'id': secrets.token_hex(8),
                'timestamp': datetime.fromtimestamp(record.created, timezone.utc).isoformat(),
                'level': record.levelname,
                'logger': record.name[:120],
                'message': message[:1000],
                'trace_id': getattr(record, TRACE_FIELD, '-') or '-',
            }
            if record.exc_info:
                entry['exception_type'] = record.exc_info[0].__name__
            with self.lock:
                self.records.append(entry)
        except Exception:
            self.handleError(record)

    def page(self, *, level='all', q='', page=1, page_size=50):
        with self.lock:
            entries = list(reversed(self.records))
        if level != 'all':
            entries = [entry for entry in entries if entry['level'] == level]
        if q:
            needle = q.casefold()
            entries = [entry for entry in entries
                       if needle in entry['message'].casefold()
                       or needle in entry['logger'].casefold()
                       or needle in entry['trace_id'].casefold()]
        total = len(entries)
        start = (page - 1) * page_size
        return {'items': entries[start:start + page_size], 'total': total,
                'page': page, 'page_size': page_size, 'capacity': self.records.maxlen}


class NonBlockingQueueHandler(QueueHandler):
    def enqueue(self, record):
        try:
            self.queue.put_nowait(record)
        except Full:
            # Log producers must never block business requests during a burst.
            pass


class DrainingQueueListener(QueueListener):
    def enqueue_sentinel(self):
        # Producers are detached at shutdown. Wait for space behind pending logs.
        self.queue.put(self._sentinel)


class LoggingRuntime:
    def __init__(self, capacity=2000):
        self.buffer = RecentLogHandler(capacity)
        self.stream = logging.StreamHandler(sys.stderr)
        self.stream.setFormatter(JsonFormatter())
        self.stream.setLevel(logging.INFO)
        self.queue = Queue(maxsize=10000)
        self.queue_handler = NonBlockingQueueHandler(self.queue)
        self.queue_handler.addFilter(TraceFilter())
        self.listener = DrainingQueueListener(self.queue, self.buffer, self.stream, respect_handler_level=True)
        self.references = 0
        self.lock = threading.Lock()
        self.started = False
        self._previous_root_level = None

    def acquire(self):
        with self.lock:
            self.references += 1
            if not self.started:
                root = logging.getLogger()
                self._previous_root_level = root.level
                if root.level > logging.INFO:
                    root.setLevel(logging.INFO)
                root.addHandler(self.queue_handler)
                self.listener.start()
                self.started = True
        return self.buffer

    def release(self):
        with self.lock:
            self.references = max(0, self.references - 1)
            if self.references == 0 and self.started:
                root = logging.getLogger()
                root.removeHandler(self.queue_handler)
                self.listener.stop()
                self.started = False
                if self._previous_root_level is not None:
                    root.setLevel(self._previous_root_level)
                    self._previous_root_level = None


_RUNTIME = LoggingRuntime()


def install_log_buffer(application):
    application.state.log_buffer = _RUNTIME.acquire()
    return _RUNTIME


def remove_log_buffer(runtime):
    runtime.release()
