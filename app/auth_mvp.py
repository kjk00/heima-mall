"""Web-only login MVP: verified identities and revocable JWT cookie sessions.

OTP and OAuth challenges are bounded, process-local state. Deploy this MVP with
one worker. Persistent identities and refresh rotation remain database-backed.
"""
import hashlib
import hmac
import logging
import os
import re
import secrets
import sqlite3
import threading
import time
from collections import deque
from urllib.parse import urlencode, urlsplit

import jwt

from app.async_contract import transaction
from app.errors import MallError
from app.request_client import client_host
from app.security import hash_password_async, token_hash

LOGGER = logging.getLogger(__name__)

ACCESS_COOKIE = 'heima_access'
REFRESH_COOKIE = 'heima_refresh'
STATE_COOKIE = 'heima_wechat_state'
ACCESS_SECONDS = 15 * 60
REFRESH_SECONDS = 7 * 24 * 60 * 60
CHALLENGE_SECONDS = 5 * 60
USER_FIELDS = ('id', 'name', 'phone', 'role', 'is_active', 'notify_support', 'store_id', 'is_super_admin')


class SessionReplayError(MallError):
    clear_auth = True


def public_user(row):
    user = {key: row[key] for key in USER_FIELDS}
    # WeChat-only accounts have an internal unique placeholder, not a verified phone.
    user['phone'] = public_phone(user['phone'])
    return user


def public_phone(value):
    return value if isinstance(value, str) and re.fullmatch(r'1[3-9][0-9]{9}', value) else ''


def _https_url(value, name, *, root_only=False):
    url = urlsplit(value)
    if (url.scheme != 'https' or not url.hostname or url.username or url.password
            or url.query or url.fragment or (root_only and url.path not in ('', '/'))):
        raise ValueError(f'{name} 必须为不含凭证或查询参数的 HTTPS 地址' + ('，路径为 /' if root_only else ''))
    return value


class TokenCodec:
    def __init__(self, secret):
        if len(secret.encode()) < 32:
            raise ValueError('AUTH_JWT_SECRET 至少需要 32 字节的随机密钥')
        self.secret = secret

    def encode(self, user_id, session_id, use, *, expires_at=None):
        now = int(time.time())
        duration = ACCESS_SECONDS if use == 'access' else REFRESH_SECONDS
        claims = {'iss': 'heima-mall', 'aud': 'heima-web', 'sub': str(user_id),
                  'sid': session_id, 'jti': secrets.token_urlsafe(24), 'iat': now,
                  'exp': min(now + duration, expires_at) if expires_at else now + duration,
                  'token_use': use}
        return jwt.encode(claims, self.secret, algorithm='HS256', headers={'typ': 'at+jwt' if use == 'access' else 'rt+jwt'})

    def decode(self, token, use):
        try:
            if not isinstance(token, str) or len(token) > 4096:
                raise jwt.InvalidTokenError()
            claims = jwt.decode(token, self.secret, algorithms=['HS256'], audience='heima-web',
                                issuer='heima-mall', options={'require': ['iss', 'aud', 'sub', 'sid', 'jti', 'iat', 'exp', 'token_use'], 'strict_aud': True})
            header = jwt.get_unverified_header(token)
            if (claims['token_use'] != use or header.get('typ') != ('at+jwt' if use == 'access' else 'rt+jwt')
                    or not re.fullmatch(r'[1-9][0-9]{0,18}', claims['sub'])
                    or any(not isinstance(claims[key], str) or not re.fullmatch(r'[A-Za-z0-9_-]{24,100}', claims[key]) for key in ('sid', 'jti'))
                    or type(claims['iat']) is not int or type(claims['exp']) is not int
                    or claims['exp'] <= claims['iat']):
                raise jwt.InvalidTokenError()
            return claims
        except (jwt.InvalidTokenError, TypeError, ValueError, KeyError):
            raise MallError(401, '登录凭证无效或已过期，请重新登录') from None


class AuthService:
    def __init__(self):
        secret = os.getenv('AUTH_JWT_SECRET', '').strip()
        self.codec = TokenCodec(secret) if secret else None
        self.sms_url = os.getenv('SMS_GATEWAY_URL', '').strip()
        self.sms_token = os.getenv('SMS_GATEWAY_TOKEN', '').strip()
        if self.sms_url:
            _https_url(self.sms_url, 'SMS_GATEWAY_URL')
        self.wechat_app_id = os.getenv('WECHAT_APP_ID', '').strip()
        if self.wechat_app_id and not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', self.wechat_app_id):
            raise ValueError('WECHAT_APP_ID 格式不正确')
        self.wechat_secret = os.getenv('WECHAT_APP_SECRET', '').strip()
        self.wechat_redirect = os.getenv('WECHAT_REDIRECT_URI', '').strip()
        if self.wechat_redirect:
            _https_url(self.wechat_redirect, 'WECHAT_REDIRECT_URI', root_only=True)
        self.lock = threading.Lock()
        self.codes = {}
        self.states = {}
        self.attempts = deque()

    @property
    def sms_enabled(self):
        return bool(self.codec and self.sms_url and self.sms_token)

    @property
    def wechat_enabled(self):
        return bool(self.codec and self.wechat_app_id and self.wechat_secret and self.wechat_redirect)

    def require_codec(self):
        if self.codec is None:
            raise MallError(503, '新登录服务尚未配置，请使用账号密码登录')
        return self.codec

    def limit(self, key, *, count=10, seconds=60):
        now = time.monotonic()
        with self.lock:
            while self.attempts and now - self.attempts[0][1] >= 3600:
                self.attempts.popleft()
            if len(self.attempts) >= 10000 or sum(k == key and now - stamp < seconds for k, stamp in self.attempts) >= count:
                raise MallError(429, '操作过于频繁，请稍后重试')
            self.attempts.append((key, now))

    def code_digest(self, phone, code):
        return hmac.new(self.require_codec().secret.encode(), f'{phone}:{code}'.encode(), hashlib.sha256).hexdigest()

    async def deliver_sms(self, phone, code):
        import aiohttp
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10, connect=3)) as client:
                async with client.post(self.sms_url, json={'phone': phone, 'code': code, 'expires_in': CHALLENGE_SECONDS},
                                       headers={'Authorization': 'Bearer ' + self.sms_token}, allow_redirects=False) as response:
                    if response.status != 200:
                        raise MallError(503, '短信发送失败，请稍后重试')
        except (aiohttp.ClientError, TimeoutError):
            raise MallError(503, '短信服务暂时不可用，请稍后重试') from None

    async def exchange_wechat(self, code):
        import aiohttp
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10, connect=3)) as client:
                async with client.get('https://api.weixin.qq.com/sns/oauth2/access_token',
                                      params={'appid': self.wechat_app_id, 'secret': self.wechat_secret, 'code': code, 'grant_type': 'authorization_code'},
                                      allow_redirects=False) as response:
                    if response.status != 200:
                        raise MallError(503, '微信登录暂时不可用')
                    raw = bytearray()
                    async for chunk in response.content.iter_chunked(4096):
                        raw.extend(chunk)
                        if len(raw) > 16384:
                            raise MallError(503, '微信登录暂时不可用')
                    import json
                    body = json.loads(raw)
                    openid = body.get('openid')
                    if body.get('errcode') or not isinstance(openid, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', openid):
                        raise MallError(401, '微信授权无效或已过期，请重新扫码')
                    return openid
        except (aiohttp.ClientError, TimeoutError, ValueError, TypeError, AttributeError):
            raise MallError(503, '微信登录暂时不可用，请稍后重试') from None


def set_tokens(response, access, refresh):
    secure = os.getenv('COOKIE_SECURE') == '1'
    response.set_cookie(ACCESS_COOKIE, access, max_age=ACCESS_SECONDS, httponly=True, secure=secure, samesite='lax', path='/')
    response.set_cookie(REFRESH_COOKIE, refresh, max_age=REFRESH_SECONDS, httponly=True, secure=secure, samesite='lax', path='/api/auth')
    response.delete_cookie('heima_session', path='/')


def clear_tokens(response):
    secure = os.getenv('COOKIE_SECURE') == '1'
    response.delete_cookie(ACCESS_COOKIE, path='/', secure=secure)
    response.delete_cookie(REFRESH_COOKIE, path='/api/auth', secure=secure)
    response.delete_cookie(STATE_COOKIE, path='/api/auth/wechat', secure=secure)
    LOGGER.info('authentication_tokens_cleared')


async def _session(service, user_id, connection):
    codec = service.require_codec()
    sid = secrets.token_urlsafe(32)
    expires_at = int(time.time()) + REFRESH_SECONDS
    access = codec.encode(user_id, sid, 'access', expires_at=expires_at)
    refresh = codec.encode(user_id, sid, 'refresh', expires_at=expires_at)
    await connection.execute('DELETE FROM sessions WHERE expires_at<=?', (int(time.time()),))
    # Phase 1 has one Web end: a new login revokes the previous JWT session.
    await connection.execute("DELETE FROM sessions WHERE user_id=? AND kind='jwt' AND client='web'", (user_id,))
    await connection.execute("INSERT INTO sessions(token_hash,user_id,expires_at,kind,refresh_hash,client) VALUES (?,?,?,'jwt',?,'web')",
                             (token_hash(sid), user_id, expires_at, token_hash(refresh)))
    return access, refresh


async def jwt_user(request, connection):
    header = request.headers.get('authorization', '')
    token = request.cookies.get(ACCESS_COOKIE)
    if header:
        if not header.startswith('Bearer ') or ' ' in header[7:]:
            raise MallError(401, '登录凭证无效')
        token = header[7:]
    if not token:
        return None
    claims = request.app.state.auth_mvp.require_codec().decode(token, 'access')
    row = (await connection.execute("SELECT u.* FROM sessions s JOIN users u ON u.id=s.user_id WHERE s.token_hash=? AND s.user_id=? AND s.kind='jwt' AND s.expires_at>?",
                                    (token_hash(claims['sid']), int(claims['sub']), int(time.time())))).fetchone()
    if row is None:
        raise MallError(401, '登录已失效，请重新登录')
    if not row['is_active']:
        raise MallError(403, '账号已停用，请联系管理员')
    return public_user(row)


async def auth_options(request):
    service = request.app.state.auth_mvp
    sessions = getattr(request.app.state, 'session_store', None)
    return {'password': True, 'sms': service.sms_enabled, 'wechat': service.wechat_enabled,
            'jwt': service.codec is not None, 'session_mode': 'session-cookie',
            'session_backend': sessions.snapshot()['mode'] if sessions is not None else 'database',
            'jwt_providers': ['sms', 'wechat'] if service.codec is not None else [],
            'deployment': 'single-worker'}


async def sms_send(payload, request):
    service = request.app.state.auth_mvp
    if not service.sms_enabled:
        raise MallError(503, '短信登录尚未配置，请使用账号密码登录')
    host = client_host(request)
    service.limit('send-ip:' + host, count=5)
    service.limit('send-phone-minute:' + payload.phone, count=1)
    service.limit('send-phone-hour:' + payload.phone, count=10, seconds=3600)
    code = f'{secrets.randbelow(1000000):06d}'
    now = time.monotonic()
    challenge = {'digest': service.code_digest(payload.phone, code), 'expires': now + CHALLENGE_SECONDS, 'attempts': 0, 'ready': False}
    with service.lock:
        service.codes = {phone: value for phone, value in service.codes.items() if value['expires'] > now}
        if len(service.codes) >= 10000:
            raise MallError(429, '短信请求较多，请稍后重试')
        service.codes[payload.phone] = challenge
    try:
        await service.deliver_sms(payload.phone, code)
    except BaseException:
        with service.lock:
            if service.codes.get(payload.phone) is challenge:
                del service.codes[payload.phone]
        raise
    with service.lock:
        challenge['ready'] = True
    return {'message': '验证码已发送', 'expires_in': CHALLENGE_SECONDS, 'retry_after': 60}


async def _identity_login(service, provider, identifier, response, connection, request=None):
    # Serialize account creation/credential binding and issue the session together.
    # Unique(provider, identifier) provides the final database concurrency guard.
    async with transaction(connection):
        invalid_identity = '登录身份状态异常，请联系客服核实后重试'
        credential = (await connection.execute('SELECT user_id,verified_at FROM credentials WHERE provider=? AND identifier=?', (provider, identifier))).fetchone()
        if credential is not None and credential['verified_at'] <= 0:
            raise MallError(409, invalid_identity)
        row = (await connection.execute('SELECT * FROM users WHERE id=?', (credential['user_id'],))).fetchone() if credential else None
        if credential is not None and row is None:
            raise MallError(409, invalid_identity)
        if row is None and provider == 'phone':
            row = (await connection.execute('SELECT * FROM users WHERE phone=?', (identifier,))).fetchone()
        created_user = row is None
        if row is None:
            name = '用户' + identifier[-4:] if provider == 'phone' else '微信用户'
            password = await hash_password_async(secrets.token_urlsafe(48))
            for attempt in range(3):
                phone = identifier if provider == 'phone' else 'w' + secrets.token_hex(5)
                try:
                    result = await connection.execute('INSERT INTO users(phone,name,password_hash) VALUES (?,?,?)', (phone, name, password))
                    break
                except sqlite3.IntegrityError:
                    if provider == 'phone' or attempt == 2:
                        raise MallError(409, '账号创建发生冲突，请重新获取验证码后重试') from None
            row = (await connection.execute('SELECT * FROM users WHERE id=?', (result.lastrowid,))).fetchone()
        await connection.lock_user(row['id'])
        row = (await connection.execute('SELECT * FROM users WHERE id=?', (row['id'],))).fetchone()
        if row is None:
            raise MallError(409, invalid_identity)
        current_credential = (await connection.execute('SELECT user_id,verified_at FROM credentials WHERE provider=? AND identifier=?', (provider, identifier))).fetchone()
        if not row['is_active']:
            raise MallError(403, '账号已停用，请联系管理员')
        if row['role'] == 'admin':
            raise MallError(403, '管理员请使用账号密码及图形验证码登录')
        if (current_credential is not None and (current_credential['verified_at'] <= 0 or current_credential['user_id'] != row['id'])
                or provider == 'phone' and row['phone'] != identifier):
            raise MallError(409, invalid_identity)
        if current_credential is None:
            # An unverified legacy phone is not proof that its password/asset
            # owner is the person who just received this SMS. Do not merge it.
            if provider == 'phone' and not created_user:
                raise MallError(409, '该手机号已有密码账号，尚未绑定短信登录，请使用账号密码登录或联系客服核实')
            if credential is not None:
                raise MallError(409, invalid_identity)
            await connection.execute('INSERT INTO credentials(user_id,provider,identifier,verified_at) VALUES (?,?,?,?)', (row['id'], provider, identifier, int(time.time())))
        access, refresh = await _session(service, row['id'], connection)
        if request is not None:
            from app.notifications import record_login
            await record_login(row['id'], request, connection)
    set_tokens(response, access, refresh)
    return public_user(row)


async def sms_login(payload, request, response, connection):
    service = request.app.state.auth_mvp
    if not service.sms_enabled:
        raise MallError(503, '短信登录尚未配置，请使用账号密码登录')
    service.limit('login:' + client_host(request), count=20)
    digest = service.code_digest(payload.phone, payload.code)
    with service.lock:
        challenge = service.codes.get(payload.phone)
        valid = bool(challenge and challenge['ready'] and challenge['expires'] > time.monotonic() and challenge['attempts'] < 5)
        if valid:
            challenge['attempts'] += 1
            valid = hmac.compare_digest(challenge['digest'], digest)
        if challenge and (valid or challenge['attempts'] >= 5 or challenge['expires'] <= time.monotonic()):
            del service.codes[payload.phone]
    if not valid:
        raise MallError(401, '验证码不正确或已过期，请重新获取')
    return await _identity_login(service, 'phone', payload.phone, response, connection, request=request)


async def wechat_start(request, response):
    service = request.app.state.auth_mvp
    if not service.wechat_enabled:
        raise MallError(503, '微信登录尚未配置，请使用其他登录方式')
    service.limit('wechat:' + client_host(request), count=10)
    state, nonce = secrets.token_urlsafe(24), secrets.token_urlsafe(24)
    now = time.monotonic()
    with service.lock:
        service.states = {key: value for key, value in service.states.items() if value['expires'] > now}
        if len(service.states) >= 10000:
            raise MallError(429, '登录请求较多，请稍后重试')
        service.states[state] = {'binding': token_hash(nonce), 'expires': now + CHALLENGE_SECONDS}
    response.set_cookie(STATE_COOKIE, nonce, max_age=CHALLENGE_SECONDS, httponly=True, secure=os.getenv('COOKIE_SECURE') == '1', samesite='lax', path='/api/auth/wechat')
    query = urlencode({'appid': service.wechat_app_id, 'redirect_uri': service.wechat_redirect, 'response_type': 'code', 'scope': 'snsapi_login', 'state': state})
    return {'authorize_url': 'https://open.weixin.qq.com/connect/qrconnect?' + query + '#wechat_redirect'}


async def wechat_login(payload, request, response, connection):
    service = request.app.state.auth_mvp
    if not service.wechat_enabled:
        raise MallError(503, '微信登录尚未配置，请使用其他登录方式')
    nonce = request.cookies.get(STATE_COOKIE, '')
    with service.lock:
        state = service.states.get(payload.state)
        valid = bool(state and state['expires'] > time.monotonic() and nonce and hmac.compare_digest(state['binding'], token_hash(nonce)))
        if valid:
            del service.states[payload.state]
    if not valid:
        raise MallError(401, '微信登录状态无效或已过期，请重新扫码')
    response.delete_cookie(STATE_COOKIE, path='/api/auth/wechat')
    openid = await service.exchange_wechat(payload.code)
    return await _identity_login(service, 'wechat', service.wechat_app_id + ':' + openid, response, connection, request=request)


async def refresh_tokens(request, response, connection):
    service = request.app.state.auth_mvp
    codec = service.require_codec()
    raw = request.cookies.get(REFRESH_COOKIE, '')
    claims = codec.decode(raw, 'refresh')
    replay = False
    async with transaction(connection):
        await connection.lock_user(int(claims['sub']))
        row = (await connection.execute("SELECT s.*,u.is_active FROM sessions s JOIN users u ON u.id=s.user_id WHERE s.token_hash=? AND s.user_id=? AND s.kind='jwt' AND s.expires_at>?",
                                        (token_hash(claims['sid']), int(claims['sub']), int(time.time())))).fetchone()
        if row is None:
            raise MallError(401, '登录已失效，请重新登录')
        if not row['is_active']:
            raise MallError(403, '账号已停用，请联系管理员')
        if not hmac.compare_digest(row['refresh_hash'], token_hash(raw)):
            await connection.execute('DELETE FROM sessions WHERE token_hash=?', (row['token_hash'],))
            replay = True
        else:
            access = codec.encode(row['user_id'], claims['sid'], 'access', expires_at=row['expires_at'])
            refresh = codec.encode(row['user_id'], claims['sid'], 'refresh', expires_at=row['expires_at'])
            await connection.execute('UPDATE sessions SET refresh_hash=? WHERE token_hash=? AND refresh_hash=?', (token_hash(refresh), row['token_hash'], token_hash(raw)))
    if replay:
        clear_tokens(response)
        raise SessionReplayError(401, '登录凭证已使用，会话已撤销，请重新登录')
    set_tokens(response, access, refresh)
    return {'message': '登录已续期', 'expires_in': ACCESS_SECONDS, 'token_type': 'Bearer'}


async def revoke_session(request, response, connection):
    service = request.app.state.auth_mvp
    if service.codec:
        candidates = [(request.cookies.get(REFRESH_COOKIE), 'refresh'), (request.cookies.get(ACCESS_COOKIE), 'access')]
        authorization = request.headers.get('authorization', '')
        if authorization.startswith('Bearer '):
            candidates.append((authorization[7:], 'access'))
        for raw, use in candidates:
            if not raw:
                continue
            try:
                claims = service.codec.decode(raw, use)
            except MallError:
                continue
            await connection.execute("DELETE FROM sessions WHERE token_hash=? AND user_id=? AND kind='jwt'", (token_hash(claims['sid']), int(claims['sub'])))
    clear_tokens(response)
