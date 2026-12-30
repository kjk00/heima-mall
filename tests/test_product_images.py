"""Image ownership, gallery transactions and collection on both HTTP adapters."""
import asyncio
import base64
import contextlib
import io
import json
from pathlib import Path
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image
from app.database import Database
from app.async_contract import SyncDatabaseAdapter
from app.media import media_bytes, variant_key
from app.product_images import collect_media
from tests.test_product_content import product_payload
from tests.test_image_validation import pillow_image
from scripts.check_product_images import check_images


class _ImageContract:
    def setUp(self):
        self.directory = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(self.directory) / 'mall.db'
        self.boot()
        self.database = Database(self.path)
        credentials = {'phone':'13900006666','name':'图片管理员','password':'image-test-1234'}
        self.assertEqual(self.request('POST', '/api/auth/register', credentials)['status'], 201)
        from manage_admin import assign_admin
        with self.database.connection() as connection:
            assign_admin(connection, credentials['phone'], super_admin=True)
        self.login(credentials)

    def login(self, credentials):
        captcha = self.request('GET','/api/auth/captcha')['json']
        with self.database.connection() as connection:
            code = connection.execute('SELECT code FROM login_captchas WHERE id=?', (captcha['captcha_id'],)).fetchone()[0]
        login = {key:credentials[key] for key in ('phone','password')}
        result = self.request('POST','/api/admin/auth/login', login | {'captcha_id':captcha['captcha_id'],'captcha_code':code})
        self.assertEqual(result['status'], 200, result)

    def upload(self, color=(20, 80, 120)):
        buffer = io.BytesIO()
        Image.new('RGB',(1600,900),color).save(buffer,'PNG')
        result = self.request('POST','/api/admin/images',{'filename':'photo.png','data_base64':base64.b64encode(buffer.getvalue()).decode()})
        self.assertEqual(result['status'],201,result)
        return result['json']['image']

    def create(self, **changes):
        result = self.request('POST','/api/admin/products',product_payload(store_id=2,**changes))
        self.assertEqual(result['status'],201,result)
        return result['json']

    def update(self, product, **changes):
        from app.admin import PRODUCT_INPUT_FIELDS
        payload = {key:product[key] for key in PRODUCT_INPUT_FIELDS}
        payload['is_active'] = bool(payload['is_active'])
        return self.request('PUT','/api/admin/products/'+str(product['id']),payload | {'version':product['version']} | changes)

    def collect(self, **kwargs):
        return asyncio.run(collect_media(SyncDatabaseAdapter(self.database),self.app.state.storage,**kwargs))

    def test_gallery_roundtrip_order_cover_audit_and_conflict_rollback(self):
        uploaded = self.upload()
        images = [{'image':'coffee','alt':'第二张 <script>','kind':'gallery'},
                  {'image':uploaded,'alt':'材质细节','kind':'detail'}]
        product = self.create(images=images)
        self.assertEqual([row['image'] for row in product['images']],['mug','coffee',uploaded])
        public = self.request('GET','/api/products/'+str(product['id']))['json']
        self.assertEqual(public['images'],product['images'])
        result = self.update(product, image='coffee', images=product['images'])
        self.assertEqual(result['status'],200,result)
        latest = result['json']
        self.assertEqual(latest['images'][0]['image'],'coffee')
        conflict = self.update(product, images=[])
        self.assertEqual(conflict['status'],409,conflict)
        self.assertEqual(self.request('GET','/api/products/'+str(product['id']))['json']['images'],latest['images'])
        with self.database.connection() as connection:
            audit=connection.execute("SELECT after_json FROM audit_logs WHERE action='product_update' AND entity_id=? ORDER BY id DESC LIMIT 1",(str(product['id']),)).fetchone()
        self.assertEqual(json.loads(audit[0])['images'],latest['images'])

    def test_legacy_updates_preserve_gallery_and_lists_stay_small(self):
        product=self.create(images=[{'image':'coffee','kind':'gallery'}])
        result=self.update(product, name='旧客户端改名称')
        self.assertEqual(result['status'],200,result)
        self.assertEqual(result['json']['images'],product['images'])
        self.assertNotIn('images',self.request('GET','/api/products')['json']['items'][0])

    def test_invalid_gallery_and_missing_assets_never_create_product(self):
        invalid = [
            [{'image':'../secret','kind':'gallery'}],
            [{'image':'x'*300,'kind':'gallery'}],
            [{'image':'mug','kind':'gallery'}]*2,
            [{'image':'coffee','kind':'video'}],
            [{'image':'coffee','kind':[]}],
            [{'image':'coffee','kind':{}}],
            [{'image':'coffee','kind':True}],
            [{'image':'nonexistent-image','kind':'gallery'}],
            [{'image':'coffee','kind':'gallery','alt':'x'*101}],
            [{'image':'coffee','kind':'gallery','unexpected':1}],
            [{'image':'mug','kind':'detail'}]*21,
        ]
        for images in invalid:
            with self.subTest(images=images):
                result=self.request('POST','/api/admin/products',product_payload(store_id=2,images=images))
                self.assertEqual(result['status'],422,result)

    def test_store_owned_images_cannot_be_moved_to_another_store_or_reused_by_its_manager(self):
        image=self.upload()
        with self.database.connection() as connection:
            connection.execute('UPDATE media_assets SET store_id=3 WHERE image=?',(image,))
        result=self.request('POST','/api/admin/products',product_payload(store_id=2,image=image))
        self.assertEqual(result['status'],422,result)
        # Detail HTML must obey the same ownership check as the primary image.
        result=self.request('POST','/api/admin/products',product_payload(store_id=2,detail_html='<img src="'+image+'">'))
        self.assertEqual(result['status'],422,result)
        from manage_admin import assign_admin
        with self.database.connection() as connection:
            assign_admin(connection,'13900006666',store_id=2,super_admin=False)
        self.login({'phone':'13900006666','password':'image-test-1234'})
        result=self.request('POST','/api/admin/images',{'filename':'same.png','data_base64':base64.b64encode(self.app.state.storage.get(image[7:])).decode()})
        self.assertEqual(result['status'],409,result)

    def test_thumbnail_sizes_cache_original_and_bad_query(self):
        image=self.upload()
        for size, expected in [('thumb',(320,180)),('detail',(1280,720)),('original',(1600,900))]:
            with self.subTest(size=size):
                response=self.request('GET',image+'?size='+size)
                self.assertEqual(response['status'],200,response)
                with Image.open(io.BytesIO(response['body'])) as picture:
                    self.assertEqual(picture.size,expected)
                    self.assertEqual(picture.format,'PNG' if size=='original' else 'WEBP')
        self.assertEqual(self.request('GET',image+'?size=huge')['status'],422)
        self.assertIsNotNone(self.app.state.storage.get(variant_key(image[7:],'thumb')))

    def test_collection_is_preview_only_and_protects_gallery_html_orders_and_legacy(self):
        images=[self.upload((i*30,30,40)) for i in range(6)]
        product=self.create(image=images[0],images=[{'image':images[1],'kind':'gallery'}],
                            detail_html='<img src="'+images[2]+'">')
        with self.database.connection() as connection:
            user_id=connection.execute('SELECT id FROM users LIMIT 1').fetchone()[0]
            connection.execute("INSERT INTO orders(id,user_id,subtotal,shipping_fee,total,recipient,phone,address,idempotency_key) VALUES ('photo-order',?,1,0,1,'甲','13800000000','测试地址001','image-order-001')",(user_id,))
            connection.execute("INSERT INTO order_items(order_id,product_id,name,image,price,quantity) VALUES ('photo-order',?,'快照',?,1,1)",(product['id'],images[3]))
            connection.execute('UPDATE media_assets SET created_at=1')
            # Untracked legacy objects are deliberately excluded from collection.
            connection.execute('DELETE FROM media_assets WHERE image=?',(images[5],))
        before=self.collect()
        self.assertEqual(before['candidates'],[images[4]])
        self.assertTrue(self.app.state.storage.exists(images[4][7:]))
        media_bytes(self.app.state.storage,images[4][7:],'thumb')
        deleted=self.collect(apply=True)
        self.assertEqual(deleted['deleted'],[images[4]])
        self.assertIsNone(self.app.state.storage.get(images[4][7:]))
        self.assertIsNone(self.app.state.storage.get(variant_key(images[4][7:],'thumb')))
        self.assertEqual(self.collect(apply=True)['deleted'],[])
        for image in images[:4]+images[5:]:
            self.assertTrue(self.app.state.storage.exists(image[7:]))
        result=self.update(product,images=[{'image':images[4],'kind':'gallery'}])
        self.assertEqual(result['status'],422,result)

    def test_failed_collection_remains_marked_and_retries(self):
        image=self.upload()
        with self.database.connection() as connection:connection.execute('UPDATE media_assets SET created_at=1')
        with patch.object(self.app.state.storage,'delete',side_effect=OSError('offline')):
            failed=self.collect(apply=True)
        self.assertEqual(failed['failed'],[image])
        with self.database.connection() as connection:
            self.assertEqual(connection.execute('SELECT state FROM media_assets WHERE image=?',(image,)).fetchone()[0],'deleting')
        self.assertEqual(self.collect(apply=True)['deleted'],[image])

    def test_reupload_renews_grace_period_before_product_is_saved(self):
        image = self.upload()
        with self.database.connection() as connection:
            connection.execute('UPDATE media_assets SET created_at=1 WHERE image=?', (image,))
        self.assertEqual(self.collect()['candidates'], [image])
        self.assertEqual(self.upload(), image)
        self.assertEqual(self.collect(apply=True)['candidates'], [])
        self.assertTrue(self.app.state.storage.exists(image[7:]))


class WSGIProductImagesTests(_ImageContract,unittest.TestCase):
    def boot(self):
        from app.server import MallApplication
        from tests.client import Client
        self.app=MallApplication(self.path)
        self.addCleanup(self.app.close)
        self.client=Client(self.app)

    def request(self,method,path,payload=None):
        return self.client.request(method,path,payload)


class FastAPIProductImagesTests(_ImageContract,unittest.TestCase):
    def boot(self):
        from app.main import create_app
        from fastapi.testclient import TestClient
        self.app=create_app(self.path)
        self.client=self.enterContext(TestClient(self.app))

    def request(self,method,path,payload=None):
        response=self.client.request(method,path,json=payload,headers={'X-Requested-With':'HeimaMall'})
        try:data=response.json()
        except (ValueError,UnicodeDecodeError):data=None
        return {'status':response.status_code,'json':data,'body':response.content}


class ImageIntegrityTests(unittest.TestCase):
    def test_all_bundled_product_images_are_valid(self):
        self.assertEqual(check_images(), [])

    def test_checks_missing_files_bad_content_and_safe_paths(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            (root/'valid.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg"/>')
            (root/'bad.svg').write_text('not XML')
            rows=[(i,key,None,None,None,None,None,key) for i,key in enumerate(['valid','missing','bad','../escape'])]
            self.assertEqual([r['image'] for r in check_images(rows,root)],['missing','bad','../escape'])

    def test_derivative_failure_preserves_readable_original(self):
        from app.storage import ObjectStorage
        with tempfile.TemporaryDirectory() as directory:
            storage=ObjectStorage(directory)
            key='f'*64+'.png';content=pillow_image('PNG')
            storage.put(key,content,'image/png')
            with patch.object(storage,'put',side_effect=OSError('disk full')):
                self.assertEqual(media_bytes(storage,key,'thumb'),(content,'image/png'))

    def test_cleanup_preview_uses_existing_database_without_connecting_storage(self):
        from scripts.cleanup_product_media import run
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'mall.db'
            Database(path).initialize()
            output = io.StringIO()
            with patch('app.storage.ObjectStorage.from_environment') as storage, contextlib.redirect_stdout(output):
                status = asyncio.run(run(SimpleNamespace(database=path, apply=False, days=7, limit=100)))
            storage.assert_not_called()
            self.assertEqual(status, 0)
            self.assertEqual(json.loads(output.getvalue()),
                             {'mode':'dry-run', 'candidates':[], 'deleted':[], 'failed':[]})
