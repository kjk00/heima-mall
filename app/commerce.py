"""One shopping transaction implementation for both ASGI and WSGI adapters.

MySQL uses buyer/order/product/coupon locks; SQLite uses BEGIN IMMEDIATE.
Conditional writes also protect inventory and single-use coupon reservations.
"""
import secrets
import time
from itertools import batched

from app import logic, features
from app.async_contract import transaction
from app.errors import MallError
from app.order_expiration import EXPIRED_MESSAGE, expire_locked_order
from app.schemas import AddressInput, checkout_fingerprint
from app.shops import store_row

STALE_CART = '购物车商品、数量或费用已变化，请重新打开购物车核对后再结算'


class Commerce:
    OPERATIONS = frozenset({'add_cart', 'update_cart', 'remove_cart', 'checkout', 'pay', 'cancel', 'receive'})

    @staticmethod
    async def buyer(connection, user_id, *, allow_inactive=False):
        await connection.lock_user(user_id)
        user = (await connection.execute('SELECT * FROM users WHERE id=?', (user_id,))).fetchone()
        if not user or (not user['is_active'] and not allow_inactive):
            raise MallError(403, '账号已停用，无法继续操作')
        return user

    @staticmethod
    async def owned_order(connection, order_id, user_id):
        await connection.lock_order(order_id)
        return await logic.order_data(connection, order_id, user_id)

    async def add_cart(self, payload, user, connection):
        async with transaction(connection, serialized=False):
            await self.buyer(connection, user['id'])
            await connection.lock_products([payload.product_id])
            product = (await connection.execute('SELECT * FROM products WHERE id=?', (payload.product_id,))).fetchone()
            if not product:
                raise MallError(404, '商品不存在')
            if not product['is_active']:
                raise MallError(409, '商品已下架')
            await store_row(product['store_id'], connection, active=True)
            item = (await connection.execute('SELECT quantity FROM cart_items WHERE user_id=? AND product_id=?',
                                            (user['id'], payload.product_id))).fetchone()
            quantity = (item['quantity'] if item else 0) + payload.quantity
            if quantity > min(product['stock'], 99):
                raise MallError(409, '库存不足，或购物车数量已达到上限')
            await connection.execute('INSERT INTO cart_items(user_id,product_id,quantity) VALUES (?,?,?) '
                'ON CONFLICT(user_id,product_id) DO UPDATE SET quantity=excluded.quantity',
                (user['id'], payload.product_id, quantity))
            return await logic.cart_data(connection, user['id'])

    async def update_cart(self, product_id, payload, user, connection):
        async with transaction(connection, serialized=False):
            await self.buyer(connection, user['id'])
            await connection.lock_products([product_id])
            item = (await connection.execute('SELECT p.* FROM cart_items c JOIN products p ON p.id=c.product_id '
                'WHERE c.user_id=? AND c.product_id=?', (user['id'], product_id))).fetchone()
            if not item:
                raise MallError(404, '购物车中没有该商品')
            if not item['is_active']:
                raise MallError(409, '商品已下架，请从购物车移除')
            await store_row(item['store_id'], connection, active=True)
            if payload.quantity > item['stock']:
                raise MallError(409, '商品库存不足')
            await connection.execute('UPDATE cart_items SET quantity=? WHERE user_id=? AND product_id=?',
                                     (payload.quantity, user['id'], product_id))
            return await logic.cart_data(connection, user['id'])

    async def remove_cart(self, product_id, user, connection):
        async with transaction(connection, serialized=False):
            await self.buyer(connection, user['id'])
            await connection.execute('DELETE FROM cart_items WHERE user_id=? AND product_id=?', (user['id'], product_id))
            return await logic.cart_data(connection, user['id'])

    async def checkout(self, payload, user, connection):
        async with transaction(connection, serialized=False):
            await self.buyer(connection, user['id'])
            existing = (await connection.execute('SELECT id,store_id,request_hash FROM orders '
                'WHERE user_id=? AND idempotency_key=?', (user['id'], payload.idempotency_key))).fetchone()
            if existing:
                store_id = payload.store_id or existing['store_id']
                if (store_id != existing['store_id'] or existing['request_hash']
                        and existing['request_hash'] != checkout_fingerprint(payload, store_id)):
                    raise MallError(409, '幂等键已用于不同的下单请求')
                order = await self.owned_order(connection, existing['id'], user['id'])
                if await expire_locked_order(connection, order):
                    return await logic.order_data(connection, existing['id'], user['id'])
                return order
            cart_scope = ' AND p.store_id=?' if payload.store_id is not None else ''
            cart_args = (user['id'], payload.store_id) if payload.store_id is not None else (user['id'],)
            items = (await connection.execute('SELECT c.product_id,c.quantity FROM cart_items c '
                'JOIN products p ON p.id=c.product_id WHERE c.user_id=?' + cart_scope + ' ORDER BY c.product_id',
                cart_args)).fetchall()
            if not items:
                if payload.cart_revision is not None:
                    raise MallError(409, STALE_CART)
                raise MallError(400, '所选店铺的购物车为空' if payload.store_id is not None else '购物车为空，请先选购商品')
            # Acquire every product lock in deterministic order before catalog writes.
            await connection.lock_products(item['product_id'] for item in items)
            products = (await connection.execute('SELECT p.*,c.quantity FROM cart_items c '
                'JOIN products p ON p.id=c.product_id WHERE c.user_id=?' + cart_scope + ' ORDER BY p.id',
                cart_args)).fetchall()
            if [row['id'] for row in products] != [item['product_id'] for item in items]:
                raise MallError(409, '购物车商品已发生变化，请重新结算')
            store_ids = {item['store_id'] for item in products}
            if payload.store_id is None and len(store_ids) > 1:
                raise MallError(409, '购物车包含多家店铺，请选择店铺分别结算')
            store_id = payload.store_id or next(iter(store_ids))
            rows = [item for item in products if item['store_id'] == store_id]
            if not rows:
                raise MallError(400, '所选店铺的购物车为空')
            store = await store_row(store_id, connection, active=True)
            for item in rows:
                if not item['is_active']:
                    raise MallError(409, f"{item['name']} 已下架")
                if item['quantity'] > item['stock']:
                    raise MallError(409, f"{item['name']} 库存不足")
            subtotal = sum(item['price'] * item['quantity'] for item in rows)
            shipping = 0 if subtotal >= store['free_shipping_threshold'] else store['shipping_fee']
            if payload.cart_revision is not None and payload.cart_revision != logic.cart_revision(
                    user['id'], store_id, rows, shipping):
                raise MallError(409, STALE_CART)
            if payload.coupon_id:
                await connection.lock_coupon(payload.coupon_id)
            discount = await features.coupon_discount(payload.coupon_id, subtotal, user, connection, store_id)
            address = {'recipient': payload.recipient, 'phone': payload.phone, 'address': payload.address}
            if payload.address_id:
                saved = await features.address_row(payload.address_id, user, connection)
                # Legacy clients may send placeholder fields when selecting a saved address.
                if payload.cart_revision is not None and any(saved[key] != value for key, value in address.items()):
                    raise MallError(409, '已保存的收货信息已变化，请重新选择地址并核对后再提交')
                address = saved
            order_id = 'HM' + time.strftime('%Y%m%d') + secrets.token_hex(6).upper()
            await connection.execute('INSERT INTO orders(id,user_id,subtotal,shipping_fee,total,recipient,phone,address,'
                'idempotency_key,discount,coupon_id,store_id,store_name,request_hash) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                (order_id, user['id'], subtotal, shipping, subtotal + shipping - discount,
                 address['recipient'], address['phone'], address['address'], payload.idempotency_key,
                 discount, payload.coupon_id, store_id, store['name'], checkout_fingerprint(payload, store_id)))
            if payload.coupon_id:
                reserved = await connection.execute('UPDATE user_coupons SET used_order_id=? '
                    'WHERE user_id=? AND coupon_id=? AND used_order_id IS NULL',
                    (order_id, user['id'], payload.coupon_id))
                if reserved.rowcount != 1:
                    raise MallError(409, '优惠券未领取、已使用或已失效')
            for item in rows:
                changed = await connection.execute('UPDATE products SET stock=stock-?,version=version+1 '
                    'WHERE id=? AND is_active=1 AND stock>=?', (item['quantity'], item['id'], item['quantity']))
                if changed.rowcount != 1:
                    raise MallError(409, f"{item['name']} 库存不足或已下架")
            for batch in batched(rows, 200):
                await connection.executemany('INSERT INTO order_items(order_id,product_id,name,image,price,quantity) '
                    'VALUES (?,?,?,?,?,?)', [(order_id, item['id'], item['name'], item['image'], item['price'], item['quantity'])
                                           for item in batch])
                placeholders = ','.join('?' for _ in batch)
                await connection.execute(f'DELETE FROM cart_items WHERE user_id=? AND product_id IN ({placeholders})',
                                         (user['id'], *(item['id'] for item in batch)))
            if payload.save_address and not payload.address_id and not (await connection.execute(
                'SELECT 1 FROM addresses WHERE user_id=? AND recipient=? AND phone=? AND address=?',
                (user['id'], payload.recipient, payload.phone, payload.address))).fetchone():
                await features.save_address(AddressInput(payload.recipient, payload.phone, payload.address), user, connection)
            await features.tracking_event(connection, order_id, 'awaiting', '订单已创建，等待支付')
            return await logic.order_data(connection, order_id, user['id'])

    async def pay(self, order_id, user, connection):
        async with transaction(connection, serialized=False):
            await self.buyer(connection, user['id'])
            order = await self.owned_order(connection, order_id, user['id'])
            expired = await expire_locked_order(connection, order)
            if not expired:
                if await features.refund_open(order_id, connection):
                    raise MallError(409, '订单正在退款或已退款')
                if order['status'] == 'cancelled':
                    raise MallError(409, EXPIRED_MESSAGE if order['is_expired'] else '订单已取消，无法支付')
                if order['status'] == 'pending':
                    items = sorted(order['items'], key=lambda row: row['product_id'])
                    await connection.lock_products(item['product_id'] for item in items)
                    store = await store_row(order['store_id'], connection)
                    # The lock or store lookup may cross the deadline. Expiry must
                    # commit even if the store has stopped accepting payments.
                    expired = await expire_locked_order(connection, order, locked_items=items)
                    if not expired:
                        if not store['is_active']:
                            raise MallError(409, '店铺已暂停营业')
                        changed = await connection.execute("UPDATE orders SET status='paid' WHERE id=? AND status='pending'", (order_id,))
                        if changed.rowcount != 1:
                            raise MallError(409, '订单状态已变化，请刷新后重试')
                        for item in items:
                            await connection.execute('UPDATE products SET sales=sales+?,version=version+1 WHERE id=?',
                                                     (item['quantity'], item['product_id']))
                        await features.tracking_event(connection, order_id, 'awaiting', '支付成功，等待店铺处理')
            result = await logic.order_data(connection, order_id, user['id'])
        # Commit expiry cancellation and stock release before rejecting payment.
        if expired:
            raise MallError(409, EXPIRED_MESSAGE)
        return result | {'message': '演示支付成功，未发生真实扣款'}

    async def cancel(self, order_id, user, connection, *, allow_inactive_buyer=False, audit_actor=None, audit_request=None):
        async with transaction(connection, serialized=False):
            await self.buyer(connection, user['id'], allow_inactive=allow_inactive_buyer)
            order = await self.owned_order(connection, order_id, user['id'])
            if await features.refund_open(order_id, connection):
                raise MallError(409, '订单正在退款或已退款')
            if order['status'] == 'paid':
                raise MallError(409, '已支付订单暂不支持取消')
            if order['status'] == 'pending':
                items = sorted(order['items'], key=lambda row: row['product_id'])
                await connection.lock_products(item['product_id'] for item in items)
                if await expire_locked_order(connection, order, locked_items=items):
                    return await logic.order_data(connection, order_id, user['id'])
                changed = await connection.execute("UPDATE orders SET status='cancelled' WHERE id=? AND status='pending'", (order_id,))
                if changed.rowcount != 1:
                    raise MallError(409, '订单状态已变化，请刷新后重试')
                for item in items:
                    await connection.execute('UPDATE products SET stock=stock+?,version=version+1 WHERE id=?',
                                             (item['quantity'], item['product_id']))
                await connection.execute('UPDATE user_coupons SET used_order_id=NULL WHERE used_order_id=?', (order_id,))
                if audit_actor is not None:
                    from app.admin import audit_event
                    await audit_event(connection, audit_actor, audit_request, 'order_cancel', 'order', order_id,
                        {'status': order['status'], 'refund_status': order.get('refund_status'), 'total': order['total']},
                        {'status': 'cancelled', 'refund_status': order.get('refund_status'), 'total': order['total']})
            return await logic.order_data(connection, order_id, user['id'])

    async def receive(self, order_id, user, connection):
        async with transaction(connection, serialized=False):
            await self.buyer(connection, user['id'])
            order = await self.owned_order(connection, order_id, user['id'])
            if await features.refund_open(order_id, connection):
                raise MallError(409, '退款中的订单无法确认收货')
            if order['status'] != 'paid' or order['fulfillment_status'] not in {'shipped', 'completed'}:
                raise MallError(409, '订单尚未发货，无法确认收货')
            if order['fulfillment_status'] == 'shipped':
                await connection.execute("UPDATE orders SET fulfillment_status='completed',delivery_stage='delivered',completed_at=? "
                                         "WHERE id=? AND fulfillment_status='shipped'", (features.now(), order_id))
                await features.tracking_event(connection, order_id, 'delivered', '用户已确认收货')
            return await logic.order_data(connection, order_id, user['id'])
