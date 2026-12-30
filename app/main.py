from app import admin, logic, photo_search, auth_mvp
from app.modules import MODULES
import asyncio
import inspect
import logging
import re
import os
import secrets
import sqlite3
import threading
import time
from contextlib import AsyncExitStack, asynccontextmanager, suppress
from pathlib import Path
from typing import Annotated
from urllib.parse import urlsplit
from fastapi import Depends, FastAPI, Query, Request, Response, Path as APIPath
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from app.async_database import AsyncDatabase as Database, AsyncConnection
from app.async_cache import AsyncCatalogCache as CatalogCache
from app.sessions import SessionStore
from app.commerce import Commerce
from app.order_expiration import expire_orders_once, run_order_expiration
from app.config import load_environment, validate_security_environment
from app.errors import MallError
from app.media import media_file, media_bytes
from app.storage import ObjectStorage
from app.routes import openapi_document, ROUTES, ORDER_ID_PATTERN, ORDER_ID_MAX_LENGTH, operation_id
from app.request_guard import RequestGuard
from app.request_client import request_scheme
from app.search import SearchEngine, sync_enabled
from app.resilience import RuntimeHealth, run_storage_recovery, run_runtime_monitor, monitor_settings, stop_workers
from app.logging_buffer import install_log_buffer, remove_log_buffer
from app.logging_buffer import normalize_trace_id, restore_trace_id, set_trace_id
from app.schemas import (AdminProductInput, AdminProductUpdateInput, CartInput, CheckoutInput,
                         ImageUploadInput, LoginInput, ProductStatusInput, QuantityInput,
                         RegisterInput, ShipmentInput, UserStatusInput)
from app.security import hash_password
from sqlalchemy.exc import SQLAlchemyError, IntegrityError
ROOT = Path(__file__).resolve().parent.parent
LOGGER = logging.getLogger(__name__)
COOKIE = 'heima_session'
ProductId = Annotated[int, APIPath(ge=1, le=2**63 - 1)]
UserId = Annotated[int, APIPath(ge=1, le=2**63 - 1)]
OrderId = Annotated[str, APIPath(min_length=1, max_length=ORDER_ID_MAX_LENGTH, pattern=ORDER_ID_PATTERN)]

async def get_connection(request: Request):
    async with request.app.state.database.connection() as connection:
        yield connection
Connection = Annotated[AsyncConnection, Depends(get_connection)]

async def current_user(request: Request, connection: Connection):
    return (await logic.current_user(request, connection))
User = Annotated[dict, Depends(current_user)]


async def current_admin(request: Request, connection: Connection):
    return (await admin.current_admin(request, connection))


Admin = Annotated[dict, Depends(current_admin)]


def admin_query(request: Request, operation: str):
    return admin.query_arguments({key: request.query_params.getlist(key) for key in request.query_params}, operation)

def create_app(database_path: str | Path | None=None):
    if database_path is None:
        load_environment()
    validate_security_environment()
    monitor_thresholds = monitor_settings()
    database = Database(database_path)
    catalog_cache = CatalogCache.from_environment(database.path)
    search_engine = SearchEngine.from_environment(database.path)
    commerce = Commerce()
    concurrency = int(os.getenv('MAX_IN_FLIGHT_REQUESTS','128'))
    queue_wait = float(os.getenv('REQUEST_QUEUE_TIMEOUT_SECONDS','3'))
    if not 1 <= concurrency <= 4096 or not 0 < queue_wait <= 60:
        raise ValueError('请求并发或排队超时配置无效')
    admission = asyncio.Semaphore(concurrency)
    readiness_admission = asyncio.Semaphore(1)
    runtime_health = RuntimeHealth()
    runtime_health.declare('order_expiration')
    runtime_health.declare('search_sync', enabled=sync_enabled(), stale_after=120)
    runtime_health.declare('search_consumer', enabled=sync_enabled(), stale_after=120)
    runtime_health.declare('runtime_monitor', stale_after=90)

    @asynccontextmanager
    async def lifespan(application):
        expiration_task = None
        sync_task = None
        media_task = None
        monitor_task = None
        async with AsyncExitStack() as resources:
            log_runtime = install_log_buffer(application)
            async def close_log_runtime():
                await asyncio.to_thread(remove_log_buffer, log_runtime)
                application.state.log_buffer = None
            resources.push_async_callback(close_log_runtime)
            resources.push_async_callback(database.close)
            resources.push_async_callback(asyncio.to_thread, application.state.photo_search.close)
            if search_engine is not None:
                resources.push_async_callback(search_engine.close)
            resources.push_async_callback(catalog_cache.close)
            resources.push_async_callback(application.state.session_store.close)
            async def close_workers():
                await stop_workers(monitor_task, media_task, sync_task, expiration_task)
            resources.push_async_callback(close_workers)
            await database.initialize()
            await expire_orders_once(database)
            runtime_health.success('order_expiration', expired=0)
            expiration_task = asyncio.create_task(run_order_expiration(database, health=runtime_health))
            application.state.order_expiration_task = expiration_task
            runtime_health.watch('order_expiration', expiration_task)
            if sync_enabled():
                from app.search_sync import run_search_sync
                sync_task = asyncio.create_task(run_search_sync(database, health=runtime_health))
                runtime_health.watch('search_sync', sync_task)
            if runtime_health.workers['media_recovery']['enabled']:
                media_task = asyncio.create_task(run_storage_recovery(application.state.storage, runtime_health))
                runtime_health.watch('media_recovery', media_task)
            monitor_task = asyncio.create_task(run_runtime_monitor(database, runtime_health, thresholds=monitor_thresholds))
            runtime_health.watch('runtime_monitor', monitor_task)
            yield
    application = FastAPI(title='黑马商城 API', version='2.0.0', lifespan=lifespan, docs_url=None, redoc_url=None, description='商品、用户、购物车和订单接口。金额单位：人民币分。支付仅用于演示。')
    application.openapi = openapi_document
    application.add_middleware(RequestGuard)
    application.state.database = database
    application.state.commerce = commerce
    application.state.catalog_cache = catalog_cache
    application.state.session_store = SessionStore.from_environment(database.path, asynchronous=True)
    application.state.search_engine = search_engine
    application.state.runtime_health = runtime_health
    application.state.log_buffer = None
    application.state.media_root = database.path.parent / 'uploads'
    application.state.storage = ObjectStorage.from_environment(application.state.media_root)
    runtime_health.declare('media_recovery', enabled=bool(application.state.storage.primary
        or application.state.storage._primary_factory), stale_after=120)
    application.state.photo_search = photo_search.PhotoSearch.from_environment()
    application.state.auth_mvp = auth_mvp.AuthService()
    templates = Jinja2Templates(directory=ROOT / 'app' / 'templates')
    application.mount('/static', StaticFiles(directory=ROOT / 'app' / 'static'), name='static')

    @application.exception_handler(MallError)
    async def business_error(request: Request, error: MallError):
        response = JSONResponse({'detail': error.detail}, status_code=error.status_code)
        if getattr(error, 'clear_auth', False):
            auth_mvp.clear_tokens(response)
        return response

    @application.exception_handler(SQLAlchemyError)
    @application.exception_handler(sqlite3.DatabaseError)
    async def database_error(request: Request, error):
        conflict = isinstance(error, (IntegrityError, sqlite3.IntegrityError))
        if not conflict:
            runtime_health.increment('database_errors')
            LOGGER.warning('database_unavailable request_id=%s error_type=%s',
                getattr(request.state, 'request_id', 'unavailable'), type(error).__name__)
        return JSONResponse({'detail':'数据发生冲突，请刷新后重试' if conflict else '数据库暂时繁忙，请稍后重试'},status_code=409 if conflict else 503)

    @application.exception_handler(RequestValidationError)
    async def validation_error(request: Request, error: RequestValidationError):
        # Model-level errors can include the entire body in input, while custom
        # validator messages/context can contain submitted passwords as well.
        detail = [{'type': item['type'], 'loc': item['loc'],
                   'msg': '请求字段类型、范围或内容不正确'} for item in error.errors()]
        return JSONResponse({'detail': detail}, status_code=422)

    @application.get('/docs', include_in_schema=False)
    async def api_docs(request: Request):
        return templates.TemplateResponse(request=request, name='docs.html')

    @application.middleware('http')
    async def protect_requests(request: Request, call_next):
        request.state.request_id = secrets.token_hex(12)
        traces = request.headers.getlist('x-trace-id')
        request.state.trace_id = normalize_trace_id(traces[0] if len(traces) == 1 else None)
        previous_trace = set_trace_id(request.state.trace_id)
        started = time.monotonic()
        def secure(response):
            response.headers['X-Request-ID'] = request.state.request_id
            response.headers['X-Trace-ID'] = request.state.trace_id
            response.headers['X-Content-Type-Options'] = 'nosniff'
            response.headers['X-Frame-Options'] = 'DENY'
            response.headers['Referrer-Policy'] = 'strict-origin-when-cross-origin'
            response.headers['Content-Security-Policy'] = "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; object-src 'none'; base-uri 'self'; frame-ancestors 'none'"
            if request.url.path.startswith('/api/'):
                response.headers['Cache-Control'] = 'no-store'
                log = LOGGER.warning if response.status_code >= 500 else LOGGER.info
                log('request_completed request_id=%s method=%s status=%s duration_ms=%s',
                    request.state.request_id, request.method, response.status_code, round((time.monotonic()-started)*1000))
            return response
        try:
            response = None
            if request.method in {'POST', 'PUT', 'PATCH', 'DELETE'} and request.url.path.startswith('/api/'):
                origin = request.headers.get('origin')
                if request.headers.get('x-requested-with') != 'HeimaMall':
                    return secure(JSONResponse({'detail': '请求缺少 X-Requested-With: HeimaMall 标头'}, status_code=403))
                try:
                    same_origin = not origin or (urlsplit(origin).scheme, urlsplit(origin).netloc) == (request_scheme(request, request.url.scheme), request.url.netloc)
                except ValueError:
                    same_origin = False
                if not same_origin:
                    return secure(JSONResponse({'detail': '不允许跨站提交请求'}, status_code=403))
            acquired = False
            if request.url.path.startswith('/api/') and request.url.path != '/api/health':
                try:
                    async with asyncio.timeout(queue_wait):
                        await admission.acquire()
                    acquired = True
                except TimeoutError:
                    runtime_health.increment('admission_rejected')
                    return secure(JSONResponse({'detail':'请求过于繁忙，请稍后重试'},status_code=503,headers={'Retry-After':'1'}))
            try:
                response = await call_next(request)
            except Exception as error:
                runtime_health.increment('unexpected_errors')
                LOGGER.error('request_failed request_id=%s error_type=%s',
                    request.state.request_id, type(error).__name__)
                response = JSONResponse({'detail': '服务暂时不可用，请稍后重试',
                    'request_id': request.state.request_id}, status_code=500)
            return secure(response)
        finally:
            if locals().get('acquired', False):
                admission.release()
            restore_trace_id(previous_trace)

    @application.get('/', include_in_schema=False)
    async def storefront(request: Request):
        return templates.TemplateResponse(request=request, name='index.html')

    @application.get('/products/{product_id}', include_in_schema=False)
    async def product_page(product_id: ProductId,request: Request):
        return templates.TemplateResponse(request=request,name='index.html')

    @application.get('/stores/{store_id}', include_in_schema=False)
    async def store_page(store_id: ProductId,request: Request):
        return templates.TemplateResponse(request=request,name='index.html')

    @application.api_route('/admin/login', methods=['GET', 'HEAD'], include_in_schema=False)
    @application.api_route('/admin/login/', methods=['GET', 'HEAD'], include_in_schema=False)
    async def store_login_page(request: Request):
        return templates.TemplateResponse(request=request, name='admin_login.html', context={'login_scope': 'store'})

    @application.api_route('/admin/super-login', methods=['GET', 'HEAD'], include_in_schema=False)
    @application.api_route('/admin/super-login/', methods=['GET', 'HEAD'], include_in_schema=False)
    async def super_login_page(request: Request):
        return templates.TemplateResponse(request=request, name='admin_login.html', context={'login_scope': 'super'})

    @application.get('/admin', include_in_schema=False)
    @application.get('/admin/', include_in_schema=False)
    async def admin_page(request: Request):
        return templates.TemplateResponse(request=request, name='admin.html')

    @application.get('/media/{filename}', include_in_schema=False)
    async def uploaded_media(filename: str, size: str = 'original'):
        content, content_type = await asyncio.to_thread(media_bytes, application.state.storage, filename, size)
        return Response(content=content, media_type=content_type,
                        headers={'Cache-Control': 'public, max-age=31536000, immutable'})

    @application.get('/livez', include_in_schema=False)
    async def live(response: Response):
        response.headers['Cache-Control'] = 'no-store'
        return {'status': 'ok'}

    @application.get('/readyz', include_in_schema=False)
    @application.get('/api/health', tags=['系统'])
    async def health(response: Response):
        response.headers['Cache-Control'] = 'no-store'
        try:
            async with asyncio.timeout(1.5):
                async with readiness_admission:
                    async with database.connection() as connection:
                        return await logic.health(connection=connection)
        except (SQLAlchemyError, sqlite3.DatabaseError, TimeoutError):
            return JSONResponse({'status': 'unavailable'}, status_code=503,
                headers={'Retry-After': '1', 'Cache-Control': 'no-store'})

    @application.get('/api/admin/diagnostics', tags=['系统'])
    async def diagnostics(request: Request, user: Admin, connection: Connection):
        return await admin.admin_diagnostics(user, request, connection)

    @application.get('/api/admin/logs', tags=['系统'])
    async def system_logs(request: Request, user: Admin, level: str='all', q: str=Query('', max_length=100), page: int=Query(1, ge=1, le=2147483647), page_size: int=Query(50, ge=1, le=100)):
        return admin.admin_system_logs(user, request, level, q, page, page_size)

    @application.get('/api/admin/audit-logs', tags=['系统'])
    async def audit_logs(request: Request, user: Admin, connection: Connection, q: str=Query('', max_length=100), action: str=Query('all', pattern='^(all|product_update|product_status|order_cancel|refund_decision|coupon_save)$'), page: int=Query(1, ge=1, le=2147483647), page_size: int=Query(50, ge=1, le=100)):
        return await admin.admin_audit_logs(user, connection, q, action, page, page_size)

    def snapshot_headers(response, metadata):
        response.headers.update({'X-Catalog-Mode': 'snapshot',
            'X-Snapshot-At': metadata['snapshot_at'], 'Warning': '110 - "Response is stale"'})

    @application.get('/api/categories', tags=['商品'])
    async def categories(response: Response, connection: Connection):
        return (await catalog_cache.read(connection, 'categories', {}, lambda: logic.categories(connection=connection),
            on_degraded=lambda metadata: snapshot_headers(response, metadata)))

    @application.get('/api/products', tags=['商品'])
    async def products(response: Response, connection: Connection, q: str=Query('', max_length=100), category: str=Query('', max_length=30), sort: str=Query('recommended', pattern='^(recommended|newest|popular|price_asc|price_desc)$'), page: int=Query(1, ge=1, le=2147483647), page_size: int=Query(12, ge=1, le=50), on_sale: bool=False,store_id: int | None=Query(None,ge=1,le=2**63-1)):
        arguments = dict(q=q, category=category, sort=sort, page=page, page_size=page_size, on_sale=on_sale, store_id=store_id)
        return (await catalog_cache.read(connection, 'products', arguments, lambda: logic.products(connection=connection, search=search_engine, **arguments),
            on_degraded=lambda metadata: snapshot_headers(response, metadata)))

    @application.get('/api/products/{product_id}', tags=['商品'])
    async def product(product_id: ProductId, response: Response, connection: Connection):
        return (await catalog_cache.read(connection, 'product', {'product_id': product_id}, lambda: logic.product(product_id=product_id, connection=connection),
            on_degraded=lambda metadata: snapshot_headers(response, metadata)))

    @application.post('/api/auth/register', status_code=201, tags=['用户'])
    async def register(payload: RegisterInput, response: Response, request: Request, connection: Connection):
        return (await logic.register(payload=payload, response=response, connection=connection, request=request))

    @application.get('/api/auth/captcha', tags=['用户'])
    async def login_captcha(request: Request, connection: Connection):
        return (await logic.login_captcha(request=request, connection=connection))

    @application.post('/api/auth/login', tags=['用户'])
    async def login(payload: LoginInput, response: Response, request: Request, connection: Connection):
        return (await logic.login(payload=payload, response=response, request=request, connection=connection))

    @application.get('/api/auth/me', tags=['用户'])
    async def me(user: User):
        return logic.me(user=user)

    @application.post('/api/auth/logout', tags=['用户'])
    async def logout(request: Request, response: Response, connection: Connection):
        return (await logic.logout(request=request, response=response, connection=connection))

    @application.get('/api/cart', tags=['购物车'])
    async def get_cart(user: User, connection: Connection):
        return (await logic.get_cart(user=user, connection=connection))

    @application.post('/api/cart', tags=['购物车'])
    async def add_cart(payload: CartInput, user: User, connection: Connection):
        return (await commerce.add_cart(payload=payload, user=user, connection=connection))

    @application.patch('/api/cart/{product_id}', tags=['购物车'])
    async def update_cart(product_id: ProductId, payload: QuantityInput, user: User, connection: Connection):
        return (await commerce.update_cart(product_id=product_id, payload=payload, user=user, connection=connection))

    @application.delete('/api/cart/{product_id}', tags=['购物车'])
    async def remove_cart(product_id: ProductId, user: User, connection: Connection):
        return (await commerce.remove_cart(product_id=product_id, user=user, connection=connection))

    @application.post('/api/orders', status_code=201, tags=['订单'])
    async def checkout(payload: CheckoutInput, user: User, connection: Connection):
        return (await commerce.checkout(payload=payload, user=user, connection=connection))

    @application.get('/api/orders', tags=['订单'])
    async def orders(user: User, connection: Connection, page: int=Query(1, ge=1, le=2147483647), page_size: int=Query(10, ge=1, le=50)):
        return (await logic.orders(user=user, connection=connection, page=page, page_size=page_size))

    @application.get('/api/orders/{order_id}', tags=['订单'])
    async def order(order_id: OrderId, user: User, connection: Connection):
        return (await logic.order(order_id=order_id, user=user, connection=connection))

    @application.get('/api/orders/by-idempotency/{key}', tags=['订单'])
    async def order_by_idempotency(user: User, connection: Connection,
            key: str=APIPath(min_length=16, max_length=80, pattern='^[a-zA-Z0-9_-]+$')):
        return await logic.order_by_idempotency(key, user, connection)

    @application.post('/api/orders/{order_id}/pay', tags=['订单'])
    async def pay(order_id: OrderId, user: User, connection: Connection):
        return (await commerce.pay(order_id=order_id, user=user, connection=connection))

    @application.post('/api/orders/{order_id}/cancel', tags=['订单'])
    async def cancel(order_id: OrderId, user: User, connection: Connection):
        return (await commerce.cancel(order_id=order_id, user=user, connection=connection))

    @application.post('/api/orders/{order_id}/receive', tags=['订单'])
    async def receive(order_id: OrderId, user: User, connection: Connection):
        return (await commerce.receive(order_id, user, connection))

    @application.get('/api/admin/setup', tags=['后台登录'])
    async def admin_setup_status(request: Request, connection: Connection):
        return (await admin.admin_setup_status(request, connection))

    @application.post('/api/admin/auth/login', tags=['后台登录'])
    async def admin_login(payload: LoginInput, response: Response, request: Request, connection: Connection):
        return (await admin.admin_login(payload, response, request, connection))

    @application.post('/api/admin/auth/store-login', tags=['后台登录'])
    async def admin_store_login(payload: LoginInput, response: Response, request: Request, connection: Connection):
        return await admin.admin_store_login(payload, response, request, connection)

    @application.post('/api/admin/auth/super-login', tags=['后台登录'])
    async def admin_super_login(payload: LoginInput, response: Response, request: Request, connection: Connection):
        return await admin.admin_super_login(payload, response, request, connection)

    @application.get('/api/admin/auth/me', tags=['后台登录'])
    async def admin_me(user: Admin):
        return admin.admin_me(user)

    @application.get('/api/admin/dashboard', tags=['后台管理'])
    async def admin_dashboard(user: Admin, connection: Connection, timezone_name: str = Query('Asia/Shanghai', min_length=1, max_length=64)):
        return (await admin.admin_dashboard(user, connection, timezone_name=timezone_name))

    @application.get('/api/admin/options', tags=['后台管理'])
    async def admin_options(user: Admin, connection: Connection):
        return (await admin.admin_options(user, connection))

    @application.get('/api/admin/products', tags=['后台商品'])
    async def admin_products(request: Request, user: Admin, connection: Connection):
        return (await admin.admin_products(user, connection, **admin_query(request, 'admin_products')))

    @application.post('/api/admin/products', status_code=201, tags=['后台商品'])
    async def admin_create_product(payload: AdminProductInput, request: Request, user: Admin, connection: Connection):
        return (await admin.admin_create_product(payload, user, request, connection))

    @application.get('/api/admin/products/{product_id}', tags=['后台商品'])
    async def admin_product(product_id: ProductId, user: Admin, connection: Connection):
        return (await admin.admin_product(product_id, user, connection))

    @application.put('/api/admin/products/{product_id}', tags=['后台商品'])
    async def admin_update_product(product_id: ProductId, payload: AdminProductUpdateInput, request: Request, user: Admin, connection: Connection):
        return (await admin.admin_update_product(product_id, payload, user, request, connection))

    @application.patch('/api/admin/products/{product_id}/status', tags=['后台商品'])
    async def admin_product_status(product_id: ProductId, payload: ProductStatusInput, request: Request, user: Admin, connection: Connection):
        return (await admin.admin_product_status(product_id, payload, user, connection, request))

    @application.post('/api/admin/images', status_code=201, tags=['后台商品'])
    async def admin_upload_image(payload: ImageUploadInput, request: Request, user: Admin, connection: Connection):
        return await admin.admin_upload_image(payload, user, request, connection)

    @application.get('/api/admin/orders', tags=['后台订单'])
    async def admin_orders(request: Request, user: Admin, connection: Connection):
        return (await admin.admin_orders(user, connection, **admin_query(request, 'admin_orders')))

    @application.get('/api/admin/orders/{order_id}', tags=['后台订单'])
    async def admin_order(order_id: OrderId, user: Admin, connection: Connection):
        return (await admin.admin_order(order_id, user, connection))

    @application.post('/api/admin/orders/{order_id}/ship', tags=['后台订单'])
    async def admin_ship_order(order_id: OrderId, payload: ShipmentInput, user: Admin, connection: Connection):
        return (await admin.admin_ship_order(order_id, payload, user, connection))

    @application.post('/api/admin/orders/{order_id}/cancel', tags=['后台订单'])
    async def admin_cancel_order(order_id: OrderId, request: Request, user: Admin, connection: Connection):
        return (await admin.admin_cancel_order(order_id, user, connection, request))

    @application.get('/api/admin/users', tags=['后台用户'])
    async def admin_users(request: Request, user: Admin, connection: Connection):
        return (await admin.admin_users(user, connection, **admin_query(request, 'admin_users')))

    @application.patch('/api/admin/users/{user_id}/status', tags=['后台用户'])
    async def admin_user_status(user_id: UserId, payload: UserStatusInput, user: Admin, connection: Connection):
        return (await admin.admin_user_status(user_id, payload, user, connection))
    def feature_endpoint(route):
        handler=getattr(MODULES[route.module],route.operation)
        path_names=set(re.findall(r'\{(\w+)\}',route.path))
        async def endpoint(**arguments):
            if 'request' in inspect.signature(handler).parameters:
                arguments.setdefault('request', arguments.get('request'))
            if route.operation in CatalogCache.OPERATIONS:
                cache_arguments = {key: value for key, value in arguments.items() if key != 'connection'}
                return (await catalog_cache.read(arguments['connection'], route.operation, cache_arguments, lambda: handler(**arguments)))
            return (await handler(**arguments))
        parameters=[]
        for name,param in inspect.signature(handler).parameters.items():
            if name.endswith('_id') and name not in path_names and name not in {'after_id','before_id','store_id'}:
                continue
            default=inspect.Parameter.empty
            if name=='payload': annotation=route.model
            elif name=='connection': annotation=Connection
            elif name=='user': annotation=Admin if route.admin else User
            elif name=='response': annotation=Response
            elif name=='request': annotation=Request
            elif name in path_names:
                annotation=OrderId if name=='order_id' else Annotated[int,APIPath(ge=1,le=2**63-1)]
            elif name=='kind':
                annotation=str;default=Query('comments',pattern='^(comments|reviews)$')
            elif name=='q':
                annotation=str;default=Query('',max_length=100)
            elif name=='action':
                annotation=str;default=Query('all')
            elif name=='status':
                annotation=str;default=Query('all',pattern='^(all|active|inactive)$')
            elif name=='store_id':
                annotation=int | None if param.default is None else int
                default=Query(param.default,ge=1,le=2**63-1)
            elif name in {'stock_threshold','order_min_total'}:
                annotation=int
                default=Query(param.default,ge=0,le=1_000_000 if name=='stock_threshold' else 100_000_000)
            elif name=='page_size' and route.operation in {'admin_system_logs','admin_audit_logs'}:
                annotation=int;default=Query(param.default,ge=1,le=100)
            else:
                annotation=int
                default=Query(param.default,ge=0 if name in {'after_id','before_id'} else 1,le=50 if name=='page_size' else 2**63-1)
            parameters.append(inspect.Parameter(name,inspect.Parameter.KEYWORD_ONLY,default=default,annotation=annotation))
        endpoint.__signature__=inspect.Signature(parameters)
        endpoint.__name__=operation_id(route.method, route.path)
        return endpoint
    for route in ROUTES:
        if route.module:
            application.add_api_route(route.path,feature_endpoint(route),methods=[route.method],status_code=route.status,tags=[route.tag],summary=route.summary,operation_id=operation_id(route.method, route.path))
    application.state.login_attempts = []
    application.state.captcha_attempts = []
    application.state.login_lock = threading.Lock()
    application.state.dummy_password = hash_password(secrets.token_urlsafe(24))
    return application


class LazyApplication:
    """Compatibility ASGI entry point; importing the module opens no pools."""
    def __init__(self):
        self.application = None

    async def __call__(self, scope, receive, send):
        # No await before assignment: a single ASGI loop cannot initialize twice.
        if self.application is None:
            self.application = create_app()
        await self.application(scope, receive, send)


app = LazyApplication()
