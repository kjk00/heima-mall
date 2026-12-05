"""Small, process-local health signals; never a source of business truth."""
import asyncio
from datetime import datetime, timezone
import logging
import os
import sqlite3
import time
from sqlalchemy.exc import SQLAlchemyError

LOGGER = logging.getLogger(__name__)


def timestamp():
    return datetime.now(timezone.utc).isoformat()


class RuntimeHealth:
    def __init__(self):
        self.started_at = timestamp()
        self.workers = {}
        self.counters = {}
        self.alerts = {}
        self.backlog = {'status': 'not_sampled'}

    def increment(self, name):
        self.counters[name] = self.counters.get(name, 0) + 1

    def declare(self, name, *, enabled=True, stale_after=60):
        self.workers[name] = dict(enabled=enabled, stale_after=stale_after,
            started=time.monotonic(), last_success=None, last_tick=None,
            last_failure=None, consecutive_failures=0, stopped=False, stats={})

    def alert(self, name, active):
        previous = self.alerts.get(name, False)
        self.alerts[name] = bool(active)
        if active and not previous:
            LOGGER.warning('health_alert component=%s active=true', name)
        elif previous and not active:
            LOGGER.info('health_alert component=%s active=false', name)

    def success(self, name, **stats):
        worker = self.workers[name]
        worker.update(last_success=timestamp(), last_tick=time.monotonic(),
                      consecutive_failures=0, stopped=False, stats=stats)

    def failure(self, name):
        worker = self.workers[name]
        worker['last_failure'] = timestamp()
        worker['consecutive_failures'] += 1
        count = worker['consecutive_failures']
        if count == 1 or count % 3 == 0:
            LOGGER.warning('background_failure component=%s consecutive_failures=%s', name, count)

    def watch(self, name, task):
        def completed(finished):
            if not finished.cancelled():
                # Retrieve failures without printing exception text/connection strings.
                finished.exception()
                self.workers[name]['stopped'] = True
                self.failure(name)
        task.add_done_callback(completed)

    def snapshot(self):
        workers = {}
        now = time.monotonic()
        for name, worker in self.workers.items():
            age = now - (worker['last_tick'] if worker['last_tick'] is not None else worker['started'])
            status = ('disabled' if not worker['enabled'] else 'degraded'
                if worker['stopped'] or worker['consecutive_failures'] or age > worker['stale_after']
                else 'starting' if worker['last_success'] is None else 'ok')
            workers[name] = dict(status=status, last_success=worker['last_success'],
                last_failure=worker['last_failure'], age_seconds=round(age, 1),
                consecutive_failures=worker['consecutive_failures'], stats=dict(worker['stats']))
        return dict(started_at=self.started_at, workers=workers, counters=dict(self.counters),
                    alerts=dict(self.alerts), backlog=dict(self.backlog))


async def read_backlog(database):
    async with asyncio.timeout(2):
        async with database.connection() as connection:
            return await query_backlog(connection)


async def query_backlog(connection):
    from app.order_expiration import utc_now, PAYMENT_TIMEOUT
    outbox = (await connection.execute('SELECT COUNT(*) AS total FROM product_sync_outbox')).fetchone()
    expired = (await connection.execute(
        "SELECT COUNT(*) AS total FROM orders WHERE status='pending' AND created_at<=?",
        ((utc_now() - PAYMENT_TIMEOUT).strftime('%Y-%m-%dT%H:%M:%SZ'),))).fetchone()
    return dict(search_outbox=outbox['total'], overdue_orders=expired['total'])


async def sample_runtime_health(database, health, outbox_threshold=10000, overdue_threshold=100):
    try:
        health.backlog = await read_backlog(database)
        health.success('runtime_monitor')
        health.alert('search_outbox', health.workers['search_sync']['enabled']
                     and health.backlog['search_outbox'] >= outbox_threshold)
        health.alert('overdue_orders', health.backlog['overdue_orders'] >= overdue_threshold)
    except (SQLAlchemyError, sqlite3.DatabaseError, TimeoutError):
        health.backlog = {'status': 'unavailable'}
        health.failure('runtime_monitor')
    for name, worker in health.snapshot()['workers'].items():
        health.alert(name, worker['status'] == 'degraded')


def monitor_settings():
    outbox_threshold = int(os.getenv('SEARCH_OUTBOX_ALERT_ROWS', '10000'))
    overdue_threshold = int(os.getenv('OVERDUE_ORDER_ALERT_ROWS', '100'))
    if outbox_threshold < 1 or overdue_threshold < 1:
        raise ValueError('后台积压告警阈值必须为正整数')
    return outbox_threshold, overdue_threshold


async def stop_workers(*tasks):
    # Cancel every worker first; a failed task must not skip other workers or
    # subsequent database/client cleanup. Exceptions were observed by watch().
    active = [task for task in tasks if task is not None]
    for task in active:
        task.cancel()
    if active:
        await asyncio.gather(*active, return_exceptions=True)


async def run_runtime_monitor(database, health, interval=30, thresholds=None):
    outbox_threshold, overdue_threshold = thresholds if thresholds is not None else monitor_settings()
    while True:
        await asyncio.sleep(interval)
        await sample_runtime_health(database, health, outbox_threshold, overdue_threshold)


async def run_storage_recovery(storage, health, interval=30):
    while True:
        await asyncio.sleep(interval)
        try:
            stats = await asyncio.to_thread(storage.reconcile_pending, limit=4)
            if stats.get('failed') or not stats.get('available', True):
                health.failure('media_recovery')
            else:
                health.success('media_recovery', **stats)
        except Exception:
            health.failure('media_recovery')
