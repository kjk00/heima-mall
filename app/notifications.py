"""Scoped notifications derived from real commerce state and successful logins."""
import hashlib
import re
import secrets
from datetime import datetime, timedelta, timezone

from app.admin import scope_clause
from app.async_contract import transaction
from app.errors import MallError
from app.request_client import client_host
from app.schemas import number

CHANNELS = {'in_app': True, 'browser': True, 'sms': False, 'email': False, 'push': False}


async def record_login(user_id, request, connection):
    """Called inside the successful-login transaction, never for token refresh."""
    agent = (request.headers.get('user-agent', '') or '')[:512]
    source = hashlib.sha256(f'{user_id}|{client_host(request)}|{agent}'.encode()).hexdigest()
    previous = (await connection.execute(
        'SELECT 1 FROM login_events WHERE user_id=? LIMIT 1', (user_id,))).fetchone()
    known = (await connection.execute(
        'SELECT 1 FROM login_events WHERE user_id=? AND source_hash=? LIMIT 1',
        (user_id, source))).fetchone()
    stamp = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
    await connection.execute(
        'INSERT INTO login_events(id,user_id,source_hash,is_new_source,created_at) VALUES (?,?,?,?,?)',
        (secrets.token_hex(16), user_id, source, int(bool(previous) and not known), stamp))
    # Retain a bounded time window, without keeping raw IP addresses or agents.
    cutoff = (datetime.now(timezone.utc) - timedelta(days=90)).strftime('%Y-%m-%dT%H:%M:%SZ')
    await connection.execute('DELETE FROM login_events WHERE user_id=? AND created_at<?', (user_id, cutoff))


async def _items(user, connection, stock_threshold, order_min_total):
    number(stock_threshold, '库存预警阈值', 0, 1_000_000)
    number(order_min_total, '订单提醒最低金额（分）', 0, 100_000_000)
    manager = user.get('role') == 'admin' and user.get('is_active') and (user.get('is_super_admin') or user.get('store_id'))
    where, args = scope_clause(user) if manager else ('user_id=?', (user['id'],))
    rows = await connection.execute(
        'SELECT id,status,fulfillment_status,refund_status,total,created_at,shipped_at FROM orders WHERE '
        + where + ' AND total>=? ORDER BY created_at DESC,id DESC LIMIT 100', (*args, order_min_total))
    labels = {'pending': '待支付', 'paid': '已支付', 'cancelled': '已取消'}
    fulfillment = {'unfulfilled': '待发货', 'shipped': '已发货', 'completed': '已完成'}
    refunds = {'none': '', 'pending': '退款审核中', 'approved': '已退款', 'rejected': '退款被拒绝'}
    items = []
    for row in rows:
        identifier = f"order:{row['id']}:{row['status']}:{row['fulfillment_status']}:{row['refund_status']}"
        items.append({'id': identifier, 'kind': 'order', 'title': '订单动态',
                      'body': ' · '.join(filter(None, (f"订单 {row['id']}", labels.get(row['status'], row['status']),
                          fulfillment.get(row['fulfillment_status']) if row['status']=='paid' else '',
                          refunds.get(row['refund_status']), f"CNY {row['total']/100:.2f}"))),
                      'created_at': row['shipped_at'] or row['created_at'], 'critical': False})
    if manager:
        where, args = scope_clause(user, 'p.store_id')
        rows = await connection.execute(
            'SELECT p.id,p.name,p.stock,p.version FROM products p JOIN stores s ON s.id=p.store_id '
            'WHERE p.is_active=1 AND s.is_active=1 AND p.stock<=? AND ' + where
            + ' ORDER BY p.stock,p.id LIMIT 100', (stock_threshold, *args))
        observed = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
        for row in rows:
            items.append({'id': f"inventory:{row['id']}:{row['version']}:{row['stock']}",
                          'kind': 'inventory', 'title': '库存预警',
                          'body': f"{row['name']} · 剩余 {row['stock']} 件",
                          'created_at': observed, 'critical': False})
    rows = await connection.execute(
        'SELECT id,is_new_source,created_at FROM login_events WHERE user_id=? ORDER BY created_at DESC,id DESC LIMIT 100', (user['id'],))
    for row in rows:
        unusual = bool(row['is_new_source'])
        items.append({'id': 'security:' + row['id'], 'kind': 'security',
                      'title': '新来源登录提醒' if unusual else '登录成功提醒',
                      'body': '检测到与近期不同的设备或网络来源。若非本人操作，请立即修改密码。' if unusual else '你的账号已成功登录。',
                      'created_at': row['created_at'], 'critical': unusual})
    return items


async def notifications(user, connection, stock_threshold=10, order_min_total=0):
    items = await _items(user, connection, stock_threshold, order_min_total)
    if items:
        ids = [item['id'] for item in items]
        rows = await connection.execute(
            'SELECT notification_id FROM notification_reads WHERE user_id=? AND notification_id IN ('
            + ','.join('?' for _ in ids) + ')', (user['id'], *ids))
        seen = {row['notification_id'] for row in rows}
        for item in items:
            item['is_read'] = item['id'] in seen
    # Reserve space for each event type, then fill unused slots. Otherwise a
    # large low-stock list could crowd every order out of the same response.
    items.sort(key=lambda item: (item['critical'], item['created_at'], item['id']), reverse=True)
    selected = [item for item in items if item['critical']][:100]
    selected_ids = {item['id'] for item in selected}
    for kind, quota in (('security',20),('order',45),('inventory',35)):
        for item in [item for item in items if item['kind']==kind and item['id'] not in selected_ids][:quota]:
            if len(selected)>=100:
                break
            selected.append(item)
            selected_ids.add(item['id'])
    for item in items:
        if len(selected)>=100:
            break
        if item['id'] not in selected_ids:
            selected.append(item)
            selected_ids.add(item['id'])
    items = sorted(selected, key=lambda item: (item['critical'],item['created_at'],item['id']), reverse=True)
    return {'items': items, 'unread': sum(not item['is_read'] for item in items),
            'channels': dict(CHANNELS), 'limit': 100}


async def read_notifications(payload, user, connection):
    async with transaction(connection):
        await connection.lock_user(user['id'])
        # Authorize underlying entities so an already displayed state remains
        # readable after stock/order state changes. A future state has its own id.
        patterns = {
            'order': r'order:([A-Za-z0-9_-]{1,40}):(pending|paid|cancelled):(unfulfilled|shipped|completed):(none|pending|approved|rejected)',
            'inventory': r'inventory:([1-9][0-9]{0,18}):[1-9][0-9]{0,18}:(0|[1-9][0-9]{0,6})',
            'security': r'security:([a-f0-9]{32})',
        }
        groups = {kind: {} for kind in patterns}
        for identifier in payload.ids:
            for kind, pattern in patterns.items():
                match = re.fullmatch(pattern, identifier)
                if match:
                    groups[kind][identifier] = match[1]
                    break
        allowed = set()
        manager = user.get('role')=='admin' and user.get('is_active') and (user.get('is_super_admin') or user.get('store_id'))
        for kind, identifiers in groups.items():
            if not identifiers or kind=='inventory' and not manager:
                continue
            if kind=='security':
                table, where, args = 'login_events', 'user_id=?', (user['id'],)
            elif kind=='order':
                table = 'orders'
                where, args = scope_clause(user) if manager else ('user_id=?',(user['id'],))
            else:
                table = 'products'
                where, args = scope_clause(user)
            values = tuple(identifiers.values())
            rows = await connection.execute('SELECT id FROM ' + table + ' WHERE ' + where
                + ' AND id IN (' + ','.join('?' for _ in values) + ')', (*args, *values))
            owned = {str(row['id']) for row in rows}
            allowed.update(identifier for identifier, entity in identifiers.items() if entity in owned)
        if any(identifier not in allowed for identifier in payload.ids):
            raise MallError(404, '通知不存在或无权访问')
        stamp = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
        for identifier in dict.fromkeys(payload.ids):
            await connection.execute(
                'INSERT OR IGNORE INTO notification_reads(user_id,notification_id,read_at) VALUES (?,?,?)',
                (user['id'], identifier, stamp))
    return {'read_ids': list(dict.fromkeys(payload.ids))}
