"""Password storage contracts using only synthetic, isolated fixtures."""
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from app.database import Database
from app.security import verify_password
from app.server import MallApplication
from manage_admin import assign_admin, generate_store_admins
from tests.client import Client

ROOT = Path(__file__).resolve().parents[1]
PASSWORD = 'synthetic-storage-contract-password'
NEW_PASSWORD = 'synthetic-storage-contract-new-password'
ASGI_AVAILABLE = all(importlib.util.find_spec(name) for name in
    ('fastapi', 'httpx', 'sqlalchemy', 'aiomysql', 'aiosqlite', 'greenlet'))
HASH_PATTERN = re.compile(r'pbkdf2_sha256\$600000\$[0-9a-f]{32}\$[0-9a-f]{64}')


def assert_encoded_password(case, encoded, password):
    case.assertTrue(isinstance(encoded, str) and HASH_PATTERN.fullmatch(encoded) is not None,
                    'Stored password must use the supported salted PBKDF2 format')
    case.assertTrue(encoded != password and password not in encoded,
                    'Stored password contains plaintext')
    case.assertTrue(verify_password(password, encoded), 'Stored hash does not verify')


def assert_public_response(case, result, secrets=()):
    def visit(value):
        if isinstance(value, dict):
            case.assertFalse(any(str(key).lower() in
                {'password', 'password_hash', 'old_password', 'new_password'} for key in value),
                'Response exposes a password field')
            for item in value.values():
                visit(item)
        elif isinstance(value, list):
            for item in value:
                visit(item)
    visit(result['json'])
    serialized = json.dumps(result['json'], ensure_ascii=False)
    for secret in secrets:
        case.assertTrue(secret not in serialized, 'Response echoes password material')


class _PasswordStorageContract:
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {
            'DATABASE_BACKEND': 'sqlite', 'COOKIE_SECURE': '0', 'AUTH_JWT_SECRET': '',
            'SMS_GATEWAY_URL': '', 'SMS_GATEWAY_TOKEN': '', 'WECHAT_APP_ID': '',
            'WECHAT_APP_SECRET': '', 'WECHAT_REDIRECT_URI': '', 'REDIS_URL': '',
            'ELASTICSEARCH_URL': '', 'RABBITMQ_URL': '', 'MONGODB_URL': '',
            'OSS_ENDPOINT': '', 'PHOTO_SEARCH_API_KEY': '',
        }))
        self.enterContext(patch('app.mysql.MySQLDatabase.connect',
                                side_effect=AssertionError('Real MySQL forbidden')))
        self.enterContext(patch('socket.create_connection',
                                side_effect=AssertionError('External network forbidden')))
        self.enterContext(patch('socket.socket.connect',
                                side_effect=AssertionError('External network forbidden')))
        directory = self.enterContext(tempfile.TemporaryDirectory(prefix='heima-password-storage-'))
        self.path = Path(directory) / 'synthetic.db'
        self.database = Database(self.path)
        self.open_application()
        self.client = self.new_client()
        self.sequence = 0

    def register(self, password=PASSWORD):
        self.sequence += 1
        credentials = {'name': '合成密码测试', 'phone': f'139{self.sequence:08d}',
                       'password': password}
        result = self.request(self.client, 'POST', '/api/auth/register', credentials)
        self.assertEqual(result['status'], 201)
        assert_public_response(self, result, (password,))
        return credentials, result['json']

    def stored_hash(self, user_id):
        with self.database.connection() as connection:
            return connection.execute('SELECT password_hash FROM users WHERE id=?',
                                      (user_id,)).fetchone()[0]

    def login(self, credentials, endpoint='/api/auth/login'):
        challenge = self.request(self.client, 'GET', '/api/auth/captcha')['json']
        with self.database.connection() as connection:
            code = connection.execute('SELECT code FROM login_captchas WHERE id=?',
                                      (challenge['captcha_id'],)).fetchone()[0]
        scope = 'super' if endpoint.endswith('/super-login') else 'store' if endpoint.endswith('/store-login') else None
        return self.request(self.client, 'POST', endpoint, {
            'phone': credentials['phone'], 'password': credentials['password'],
            'captcha_id': challenge['captcha_id'], 'captcha_code': code,
        }, headers={'X-Admin-Scope': scope} if scope else None)

    def test_registration_stores_only_hashes_with_distinct_salts(self):
        _, first = self.register()
        _, second = self.register()
        a, b = self.stored_hash(first['id']), self.stored_hash(second['id'])
        assert_encoded_password(self, a, PASSWORD)
        assert_encoded_password(self, b, PASSWORD)
        self.assertTrue(a != b and a.split('$')[2] != b.split('$')[2],
                        'Identical passwords must receive independent salts')
        with self.database.connection() as connection:
            columns = {row['name'] for row in connection.execute('PRAGMA table_info(users)')}
            self.assertFalse(columns & {'password', 'old_password', 'new_password'})

    def test_password_change_replaces_hash_and_revokes_previous_sessions(self):
        credentials, user = self.register()
        before = self.stored_hash(user['id'])
        old_browser = self.new_client()
        old_browser.cookies.update(self.client.cookies)
        result = self.request(self.client, 'POST', '/api/settings/password',
                              {'old_password': PASSWORD, 'new_password': NEW_PASSWORD})
        self.assertEqual(result['status'], 200)
        after = self.stored_hash(user['id'])
        assert_encoded_password(self, after, NEW_PASSWORD)
        self.assertTrue(before != after and not verify_password(PASSWORD, after),
                        'Password change must invalidate the previous password')
        assert_public_response(self, result, (PASSWORD, NEW_PASSWORD, before, after))
        self.assertEqual(self.request(old_browser, 'GET', '/api/auth/me')['status'], 401)
        self.assertEqual(self.request(self.client, 'GET', '/api/auth/me')['status'], 200)
        with self.database.connection() as connection:
            self.assertEqual(connection.execute('SELECT COUNT(*) FROM sessions WHERE user_id=?',
                                               (user['id'],)).fetchone()[0], 1)
        self.assertEqual(self.login(credentials | {'password': NEW_PASSWORD})['status'], 200)

    def test_wrong_old_password_preserves_existing_hash_and_session(self):
        _, user = self.register()
        before = self.stored_hash(user['id'])
        result = self.request(self.client, 'POST', '/api/settings/password',
                              {'old_password': 'synthetic-wrong-old-password', 'new_password': NEW_PASSWORD})
        self.assertEqual(result['status'], 400)
        self.assertTrue(self.stored_hash(user['id']) == before, 'Failed change altered password')
        assert_public_response(self, result, (PASSWORD, NEW_PASSWORD, before, 'synthetic-wrong-old-password'))
        self.assertEqual(self.request(self.client, 'GET', '/api/auth/me')['status'], 200)

    def test_customer_login_and_profile_responses_exclude_password_material(self):
        credentials, user = self.register()
        encoded = self.stored_hash(user['id'])
        result = self.login(credentials)
        self.assertEqual(result['status'], 200)
        assert_public_response(self, result, (PASSWORD, encoded))
        for path in ('/api/auth/me', '/api/settings'):
            result = self.request(self.client, 'GET', path)
            self.assertEqual(result['status'], 200)
            assert_public_response(self, result, (PASSWORD, encoded))

    def test_store_and_super_admin_grants_preserve_hash_and_public_responses(self):
        for super_admin in (False, True):
            with self.subTest(super_admin=super_admin):
                credentials, user = self.register()
                before = self.stored_hash(user['id'])
                with self.database.connection() as connection:
                    assign_admin(connection, credentials['phone'],
                                 store_id=None if super_admin else 2, super_admin=super_admin)
                self.assertTrue(self.stored_hash(user['id']) == before, 'Role grant changed password')
                endpoint = '/api/admin/auth/super-login' if super_admin else '/api/admin/auth/store-login'
                result = self.login(credentials, endpoint)
                self.assertEqual(result['status'], 200)
                assert_public_response(self, result, (PASSWORD, before))
                for path in ('/api/auth/me', '/api/admin/auth/me', '/api/settings', '/api/admin/users'):
                    result = self.request(self.client, 'GET', path,
                                          headers={'X-Admin-Scope': 'super' if super_admin else 'store'})
                    self.assertEqual(result['status'], 200)
                    assert_public_response(self, result, (PASSWORD, before))

    def test_invalid_registration_never_echoes_password_in_validation_details(self):
        payload = {'name': '', 'phone': '13900000099', 'password': PASSWORD}
        result = self.request(self.client, 'POST', '/api/auth/register', payload)
        self.assertEqual(result['status'], 422)
        assert_public_response(self, result, (PASSWORD,))

    def test_invalid_password_change_never_echoes_old_or_new_password(self):
        self.register()
        result = self.request(self.client, 'POST', '/api/settings/password',
                              {'old_password': PASSWORD, 'new_password': 'short'})
        self.assertEqual(result['status'], 422)
        assert_public_response(self, result, (PASSWORD, 'short'))


class WSGIPasswordStorageTests(_PasswordStorageContract, unittest.TestCase):
    def open_application(self):
        self.application = MallApplication(self.path)
        self.addCleanup(self.application.state.photo_search.close)

    def new_client(self):
        return Client(self.application)

    def request(self, client, method, path, payload=None, headers=None):
        return client.request(method, path, payload, headers=headers)


@unittest.skipUnless(ASGI_AVAILABLE, 'ASGI test dependencies are not installed')
class FastAPIPasswordStorageTests(_PasswordStorageContract, unittest.TestCase):
    def open_application(self):
        import httpx2
        from fastapi.testclient import TestClient
        from app.main import create_app
        self.application = create_app(self.path)
        transport = self.enterContext(TestClient(self.application, raise_server_exceptions=False))

        class Browser:
            def __init__(self):
                self.cookies = httpx2.Cookies()

            def request(self, method, path, **kwargs):
                transport.cookies.clear()
                transport.cookies.update(self.cookies)
                response = transport.request(method, path, **kwargs)
                self.cookies = httpx2.Cookies(transport.cookies)
                return response
        self.browser_type = Browser

    def new_client(self):
        return self.browser_type()

    def request(self, client, method, path, payload=None, headers=None):
        response = client.request(method, path, json=payload,
                                  headers={'X-Requested-With': 'HeimaMall', **(headers or {})})
        return {'status': response.status_code, 'json': response.json()}


class GeneratedAdministratorPasswordStorageTests(unittest.TestCase):
    def test_generated_administrators_store_independent_hashes_and_export_no_passwords(self):
        with tempfile.TemporaryDirectory(prefix='heima-generated-password-storage-') as directory, \
                patch.dict(os.environ, {'DATABASE_BACKEND': 'sqlite', 'ELASTICSEARCH_URL': '',
                                       'RABBITMQ_URL': '', 'REDIS_URL': ''}), \
                patch('app.mysql.MySQLDatabase.connect', side_effect=AssertionError('Real MySQL forbidden')), \
                patch('socket.create_connection', side_effect=AssertionError('External network forbidden')), \
                patch('socket.socket.connect', side_effect=AssertionError('External network forbidden')):
            database = Database(Path(directory) / 'synthetic.db')
            database.initialize()
            output = Path(directory) / 'synthetic-accounts.md'
            stdout = io.StringIO()
            with database.connection() as connection, patch('sys.stdout', stdout):
                expected = connection.execute('SELECT COUNT(*) FROM stores').fetchone()[0]
                count = generate_store_admins(connection, output, password_provider=lambda store: PASSWORD)
                rows = [dict(row) for row in connection.execute('SELECT * FROM users')]
            self.assertEqual(count, expected)
            self.assertEqual(len(rows), expected)
            hashes = []
            for row in rows:
                assert_encoded_password(self, row['password_hash'], PASSWORD)
                self.assertEqual(row['role'], 'admin')
                self.assertFalse(row['is_super_admin'])
                self.assertIsNotNone(row['store_id'])
                hashes.append(row['password_hash'])
            self.assertEqual(len(set(hashes)), expected)
            roster = output.read_text(encoding='utf-8')
            self.assertTrue(PASSWORD not in roster and PASSWORD not in stdout.getvalue(),
                            'Generated password leaked outside password storage')
            self.assertFalse(any(encoded in roster for encoded in hashes), 'Roster contains hashes')
            self.assertNotIn('| 密码 |', roster)


BROWSER_CONTRACT = r'''
'use strict';
const assert=require('node:assert/strict'),fs=require('node:fs');
const {environment,response}=require('./tests/test_pages');
const {loginPage}=require('./tests/test_admin_login');
const password='synthetic-browser-storage-password',newPassword='synthetic-browser-storage-new-password';
const tick=()=>new Promise(setImmediate);
function monitors(context,document,writes=[]){
  const storage={getItem(){return null;},removeItem(){},setItem(key,value){writes.push(String(key)+' '+String(value));}};
  context.localStorage=storage;context.sessionStorage=storage;
  context.window.localStorage=storage;context.window.sessionStorage=storage;
  let blockedPersistence=0;
  const blocked={open(){blockedPersistence++;throw Error('Unexpected browser persistence');}};
  context.indexedDB=blocked;context.caches=blocked;context.window.indexedDB=blocked;context.window.caches=blocked;
  Object.defineProperty(document,'cookie',{configurable:true,get(){return '';},set(value){writes.push(String(value));}});
  return ()=>{assert.equal(blockedPersistence,0);for(const value of writes){const text=typeof value==='string'?value:JSON.stringify(value);assert.ok(!text.includes(password),'Password persisted');assert.ok(!text.includes(newPassword),'New password persisted');assert.doesNotMatch(text,/password_hash|old_password|new_password/);}};
}
async function storefront(mode,failed=false){
  const writes=[],storage={getItem(){return null;},removeItem(){},setItem(k,v){writes.push(String(k)+' '+String(v));}};
  const e=environment('/',storage),check=monitors(e.ctx,e.ctx.document,writes),requests=[];
  e.ctx.FormData=class{constructor(form){return form.values;}};
  e.state.authMode=mode;
  e.respond=async(url,options)=>{requests.push({url,options});if(url==='/api/auth/'+mode)return response(failed?{detail:'synthetic-denied'}:{id:1,name:'synthetic',role:'customer',is_active:1},failed?401:mode==='register'?201:200);if(url==='/api/cart')return response({items:[],count:0,subtotal:0,shipping_fee:0,total:0});if(url==='/api/auth/captcha')return response({captcha_id:'synthetic-captcha',image:'data:image/png;base64,synthetic'});throw Error('Unexpected route');};
  const form=e.element('#auth-form');form.values=[['phone','13900000001'],['name','synthetic'],['password',password],['captcha_id','synthetic-captcha'],['captcha_code','ABCD']];
  let reset=0;form.reset=()=>{reset++;form.values=[];};e.ctx.event={target:form,preventDefault(){}};
  await e.run('submitAuth(event)');await tick();
  const request=requests.find(x=>x.url==='/api/auth/'+mode);assert.ok(request);assert.equal(JSON.parse(request.options.body).password,password);
  if(!failed)assert.equal(reset,1);
  check();
}
async function administrator(scope,failed=false){
  const e=loginPage({scope}),check=monitors(e.context,e.document,e.storageWrites),original=e.respond;
  e.respond=(url,options)=>failed&&url==='/api/admin/auth/'+scope+'-login'?Promise.resolve(response({detail:'synthetic-denied'},401)):original(url,options);
  await e.start();e.fill();e.e('admin-login-password').value=password;await e.fire('admin-login-form','submit');
  assert.equal(e.e('admin-login-password').value,'');check();
}
async function passwordChange(failed=false){
  const e=environment(),check=monitors(e.ctx,e.ctx.document),listeners=[],requests=[];
  const original=e.ctx.document.addEventListener;e.ctx.document.addEventListener=(type,fn)=>{if(type==='submit')listeners.push(fn);original(type,fn);};
  e.element('#checkout-form').elements=Object.fromEntries(['recipient','phone','address'].map(k=>[k,e.element('#checkout-'+k)]));
  e.ctx.FormData=class{constructor(form){return form.values;}};
  e.respond=async(url,options)=>{requests.push({url,options});assert.equal(url,'/api/settings/password');return response(failed?{detail:'synthetic-denied'}:{message:'synthetic-changed'},failed?400:200);};
  e.run(fs.readFileSync('app/static/account_features.js','utf8'));
  const submit={disabled:false},error={textContent:''};let reset=0;
  const form={id:'password-form',values:[['old_password',password],['new_password',newPassword]],querySelector:s=>s==='[type="submit"]'?submit:error,reset(){reset++;this.values=[];}};
  for(const fn of listeners)await fn({target:form,preventDefault(){}});
  assert.equal(requests.length,1);assert.deepEqual(JSON.parse(requests[0].options.body),{old_password:password,new_password:newPassword});
  if(!failed)assert.equal(reset,1);check();
}
(async()=>{for(const mode of ['register','login'])for(const failed of [false,true])await storefront(mode,failed);for(const scope of ['store','super'])for(const failed of [false,true])await administrator(scope,failed);for(const failed of [false,true])await passwordChange(failed);console.log('Password browser storage contract passed: 10 actual-script scenarios');})().catch(error=>{console.error(error);process.exitCode=1;});
'''


class BrowserPasswordStorageTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which('node'), 'Node.js is not installed')
    def test_authentication_and_password_changes_never_persist_passwords(self):
        result = subprocess.run([shutil.which('node'), '-e', BROWSER_CONTRACT],
                                cwd=ROOT, capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('10 actual-script scenarios', result.stdout)


if __name__ == '__main__':
    unittest.main()
