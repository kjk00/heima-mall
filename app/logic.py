"""Framework-independent shop operations shared by both HTTP servers."""
import os
import secrets
import sqlite3
import time
from app.async_contract import transaction
from app.errors import MallError as HTTPException
from app.order_expiration import expire_due_orders, expire_order, payment_metadata
from app.security import SESSION_SECONDS, create_session, hash_password_async, token_hash, verify_password_async
from app.request_client import client_host

COOKIE = 'heima_session'
CAPTCHA_SECONDS = 300

async def login_captcha(request, connection):
    attempts = request.app.state.captcha_attempts
    now = time.monotonic()
    key = client_host(request)
    with request.app.state.login_lock:
        attempts[:] = [(host, stamp) for host, stamp in attempts if now - stamp < 60]
        if sum((host == key for host, _ in attempts)) >= 30 or len(attempts) >= 10000:
            raise HTTPException(429, '验证码获取过于频繁，请一分钟后重试')
        attempts.append((key, now))
    from app.captcha import generate
    code, image = generate()
    captcha_id = secrets.token_urlsafe(16)
    expires_at = int(time.time()) + CAPTCHA_SECONDS
    await connection.execute('DELETE FROM login_captchas WHERE expires_at <= ?', (int(time.time()),))
    await connection.execute('INSERT INTO login_captchas(id,code,expires_at) VALUES (?,?,?)', (captcha_id, code, expires_at))
    return {'captcha_id': captcha_id, 'image': image, 'expires_in': CAPTCHA_SECONDS}

async def consume_captcha(connection, payload):
    if not payload.captcha_id or not payload.captcha_code:
        raise HTTPException(422, '请输入图形验证码')
    async with transaction(connection):
        row = (await connection.execute('SELECT code,expires_at FROM login_captchas WHERE id=?', (payload.captcha_id,))).fetchone()
        deleted = await connection.execute('DELETE FROM login_captchas WHERE id=?', (payload.captcha_id,))
        valid = (row is not None and deleted.rowcount == 1
                 and row['expires_at'] > int(time.time())
                 and row['code'] == payload.captcha_code.upper())
    if not valid:
        raise HTTPException(400, '验证码不正确或已过期，请点击图片刷新后重试')

async def current_user(request, connection):
    from app.auth_mvp import jwt_user
    jwt_identity = await jwt_user(request, connection)
    if jwt_identity is not None:
        return jwt_identity
    token = request.cookies.get(COOKIE)
    if token:
        user = (await connection.execute("SELECT u.id,u.name,u.phone,u.role,u.is_active,u.notify_support,u.store_id,u.is_super_admin FROM sessions s JOIN users u ON u.id=s.user_id WHERE s.token_hash=? AND s.kind='legacy' AND s.expires_at>?", (token_hash(token), int(time.time())))).fetchone()
        if user:
            if not user['is_active']:
                raise HTTPException(403, '账号已停用，请联系管理员')
            return dict(user)
    raise HTTPException(401, '请先登录，再继续操作')

def session_cookie(response, token):
    from app.auth_mvp import clear_tokens
    clear_tokens(response)
    response.set_cookie(COOKIE, token, max_age=SESSION_SECONDS, httponly=True, secure=os.getenv('COOKIE_SECURE') == '1', samesite='lax', path='/')

async def cart_data(connection, user_id, store_id=None):
    from app.shops import product_data_many
    rows = (await connection.execute('SELECT p.*,c.quantity FROM cart_items c JOIN products p ON p.id=c.product_id WHERE c.user_id=? ORDER BY p.id', (user_id,))).fetchall()
    rows = [row for row in rows if store_id is None or row['store_id']==store_id]
    items = [item | {'line_total': item['price'] * item['quantity']}
             for item in await product_data_many(rows,connection)]
    groups={}
    for item in items:
        group=groups.setdefault(item['store_id'],{'store_id':item['store_id'],'store_name':item['store_name'],
            'store_active':item['store_active'],'store_version':item['store_version'],
            'free_shipping_threshold':item['free_shipping_threshold'],'items':[]})
        group['items'].append(item)
    for group in groups.values():
        group['subtotal']=sum(i['line_total'] for i in group['items'])
        group['count']=sum(i['quantity'] for i in group['items'])
        group['shipping_fee']=0 if group['subtotal']>=group['free_shipping_threshold'] else group['items'][0]['store_shipping_fee']
        group['total']=group['subtotal']+group['shipping_fee']
    subtotal = sum((item['line_total'] for item in items))
    shipping = sum(g['shipping_fee'] for g in groups.values())
    return {'items': items, 'groups':list(groups.values()),'count': sum((item['quantity'] for item in items)), 'subtotal': subtotal, 'shipping_fee': shipping, 'total': subtotal + shipping}

async def order_data(connection, order_id, user_id):
    row = (await connection.execute('SELECT * FROM orders WHERE id=? AND user_id=?', (order_id, user_id))).fetchone()
    if not row:
        raise HTTPException(404, '订单不存在')
    return (await order_data_many(connection,[row]))[0]

async def order_data_many(connection, rows):
    """Assemble an authorized order page with three batched child queries."""
    rows=list(rows)
    if not rows:return []
    order_ids=tuple(dict.fromkeys(row['id'] for row in rows))
    placeholders=','.join('?' for _ in order_ids)
    items={order_id:[] for order_id in order_ids}
    tracking={order_id:[] for order_id in order_ids}
    for row in (await connection.execute(
        f'SELECT order_id,product_id,name,image,price,quantity FROM order_items WHERE order_id IN ({placeholders}) ORDER BY id',
        order_ids)).fetchall():
        item=dict(row)
        items[item.pop('order_id')].append(item)
    refunds={}
    for row in (await connection.execute(
        'SELECT order_id,id,reason,amount,status,note,created_at,processed_at FROM refunds WHERE id IN '
        f'(SELECT MAX(id) FROM refunds WHERE order_id IN ({placeholders}) GROUP BY order_id)',order_ids)).fetchall():
        refund=dict(row)
        refunds[refund.pop('order_id')]=refund
    for row in (await connection.execute(
        f'SELECT order_id,stage,note,created_at FROM tracking_events WHERE order_id IN ({placeholders}) ORDER BY id',
        order_ids)).fetchall():
        event=dict(row)
        tracking[event.pop('order_id')].append(event)
    result=[]
    for row in rows:
        order=dict(row)
        order.pop('idempotency_key')
        order.pop('request_hash',None)
        order.pop('created_seq',None)
        order.update(items=items[order['id']],refund=refunds.get(order['id']),
                     tracking_events=tracking[order['id']])
        order.update(payment_metadata(order,order['tracking_events']))
        result.append(order)
    return result

async def health(connection):
    (await connection.execute('SELECT 1'))
    return {'status': 'ok'}

async def categories(connection):
    return [dict(row) for row in (await connection.execute('SELECT category AS name,COUNT(*) AS count FROM products WHERE is_active=1 AND store_id IN (SELECT id FROM stores WHERE is_active=1) GROUP BY category ORDER BY MIN(id)'))]

async def products(connection, q='', category='', sort='recommended', page=1, page_size=12, on_sale=False,store_id=None, search=None):
    from app.shops import product_data_many
    if search is not None:
        result = await search.read(connection, dict(q=q, category=category, sort=sort, page=page,
                                                    page_size=page_size, on_sale=on_sale, store_id=store_id))
        if result is not None:
            rows = []
            if result['ids']:
                placeholders = ','.join('?' for _ in result['ids'])
                fresh = {row['id']: row for row in (await connection.execute(
                    f'SELECT * FROM products WHERE id IN ({placeholders})', tuple(result['ids']))).fetchall()}
                # ES is eventually consistent; displayed fields and visibility
                # always come from the live database rows.
                rows = [fresh[i] for i in result['ids'] if i in fresh and fresh[i]['is_active']]
            return {'items': await product_data_many(rows, connection),
                    'total': result['total'], 'page': page, 'page_size': page_size}
    conditions, parameters = (['is_active=1','store_id IN (SELECT id FROM stores WHERE is_active=1)'], [])
    if store_id is not None:
        conditions.append('store_id=?');parameters.append(store_id)
    if on_sale: conditions.append('original_price>price')
    if q.strip():
        conditions.append("(name LIKE ? ESCAPE '\\' OR subtitle LIKE ? ESCAPE '\\' OR store_id IN (SELECT id FROM stores WHERE name LIKE ? ESCAPE '\\'))")
        escaped = q.strip().replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')
        parameters.extend([f'%{escaped}%', f'%{escaped}%', f'%{escaped}%'])
    if category:
        conditions.append('category=?')
        parameters.append(category)
    where = ' WHERE ' + ' AND '.join(conditions) if conditions else ''
    sorting = {'recommended': 'id ASC', 'newest': 'id DESC', 'popular': 'sales DESC,id ASC', 'price_asc': 'price ASC,id ASC', 'price_desc': 'price DESC,id ASC'}[sort]
    total = (await connection.execute('SELECT COUNT(*) FROM products' + where, parameters)).fetchone()[0]
    rows = (await connection.execute('SELECT * FROM products' + where + ' ORDER BY ' + sorting + ' LIMIT ? OFFSET ?', parameters + [page_size, (page - 1) * page_size])).fetchall()
    return {'items': await product_data_many(rows,connection), 'total': total, 'page': page, 'page_size': page_size}

async def product(product_id, connection):
    from app.shops import product_detail
    row = (await connection.execute('SELECT * FROM products WHERE id=? AND is_active=1 AND store_id IN (SELECT id FROM stores WHERE is_active=1)', (product_id,))).fetchone()
    if not row:
        raise HTTPException(404, '商品不存在')
    return (await product_detail(row,connection))

async def register(payload, response, connection):
    password = (await hash_password_async(payload.password))
    try:
        async with transaction(connection):
            result = (await connection.execute('INSERT INTO users(phone,name,password_hash) VALUES (?,?,?)', (payload.phone, payload.name, password)))
            token = (await create_session(connection, result.lastrowid))
    except sqlite3.IntegrityError:
        raise HTTPException(409, '该手机号已注册，请直接登录')
    session_cookie(response, token)
    return {'id': result.lastrowid, 'name': payload.name, 'phone': payload.phone, 'role': 'customer', 'is_active': 1}

async def login(payload, response, request, connection, admin_only=False):
    attempts = request.app.state.login_attempts
    now = time.monotonic()
    key = client_host(request)
    with request.app.state.login_lock:
        attempts[:] = [(host, stamp) for host, stamp in attempts if now - stamp < 60]
        if sum((host == key for host, _ in attempts)) >= 20 or len(attempts) >= 10000:
            raise HTTPException(429, '登录尝试过于频繁，请一分钟后重试')
        attempts.append((key, now))
    await consume_captcha(connection, payload)
    row = (await connection.execute('SELECT * FROM users WHERE phone=?', (payload.phone,))).fetchone()
    encoded = row['password_hash'] if row else request.app.state.dummy_password
    valid = (await verify_password_async(payload.password, encoded))
    if not row or not valid:
        raise HTTPException(401, '手机号或密码不正确')
    if not row['is_active']:
        raise HTTPException(403, '账号已停用，请联系管理员')
    async with transaction(connection):
        await connection.lock_user(row['id'])
        current = (await connection.execute('SELECT * FROM users WHERE id=?', (row['id'],))).fetchone()
        if not current or current['password_hash'] != encoded:
            raise HTTPException(401, '手机号或密码不正确')
        if not current['is_active']:
            raise HTTPException(403, '账号已停用，请联系管理员')
        if admin_only:
            from app.admin import require_admin
            if current['role'] != 'admin':
                raise HTTPException(403, '该账号没有后台管理权限')
            require_admin(dict(current))
        token = await create_session(connection, current['id'])
    session_cookie(response, token)
    return {key: current[key] for key in ('id','name','phone','role','is_active','store_id','is_super_admin')}

def me(user):
    return user

async def logout(request, response, connection):
    from app.auth_mvp import revoke_session
    await revoke_session(request, response, connection)
    token = request.cookies.get(COOKIE)
    if token:
        (await connection.execute("DELETE FROM sessions WHERE token_hash=? AND kind='legacy'", (token_hash(token),)))
    response.delete_cookie(COOKIE, path='/')
    return {'message': '已退出登录'}

async def get_cart(user, connection):
    return (await cart_data(connection, user['id']))





async def orders(user, connection, page=1, page_size=10):
    await expire_due_orders(connection, user_id=user['id'])
    total = (await connection.execute('SELECT COUNT(*) FROM orders WHERE user_id=?', (user['id'],))).fetchone()[0]
    rows = (await connection.execute('SELECT * FROM orders WHERE user_id=? ORDER BY created_at DESC,rowid DESC LIMIT ? OFFSET ?', (user['id'], page_size, (page - 1) * page_size))).fetchall()
    return {'items': await order_data_many(connection, rows), 'total': total, 'page': page, 'page_size': page_size}

async def order(order_id, user, connection):
    await expire_order(connection, order_id, user['id'])
    return (await order_data(connection, order_id, user['id']))
