from io import BytesIO
from django.test import override_settings
from PIL import Image,ImageDraw
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from rest_framework.test import APIClient
from .identity import create
from .models import Variant,PriceChange,Photo
from .catalog import contract


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class Catalog(TestCase):
    def call(self,path,data=None,status=200,verb=None):
        response=getattr(self.c,verb or ('post' if data else 'get'))('/api/v1/'+path,data,secure=True,format='json')
        self.assertEqual(response.status_code,status,(path,response.content[:160]))
        if status<300:
            from jsonschema import validate
            import re
            route='/'+re.sub(r'[0-9a-f-]{36}','{id}',path.split('?')[0])
            spec=contract['paths'][route][response.wsgi_request.method.lower()]
            schema=spec['responses'][str(status)]['content']['application/json']['schema']
            validate(response.json(),dict(schema,components=contract['components']))
        return response.json()

    def setUp(self):
        self.c=APIClient()
        self.owner=create('+963911111111','Test_Store_01!','manager')
        self.c.force_authenticate(self.owner.user)
        self.loc=self.call('locations')['items'][0]['id']
        self.cat=self.call('categories',dict(name='Summer'),201)['category']['id']
        self.p=self.call('products',dict(name='Shirt',category_id=self.cat),201)['product']
        self.path='products/'+self.p['id']
        self.item=dict(attributes=dict(size='M',fabric='Cotton',color='Red'),sale_price='24000',location_ids=[self.loc])

    def add(self,data=None):
        return self.call(self.path+'/variants',data or self.item,201)['variant']

    def test_matrix(self):
        for size in 'SML':
            for color in ['Red','Blue']:
                self.add(dict(self.item,attributes=dict(self.item['attributes'],size=size,color=color)))
        self.assertEqual(len({x.sku for x in Variant.objects.all()}),6)
        self.assertEqual(len(self.call('variants?q='+self.p['code'])['items']),6)
        self.assertEqual(len(self.call('variants?color=Blue&size=M')['items']),1)

    def test_duplicate(self):
        v=self.add()
        self.call(self.path+'/variants',dict(self.item,attributes=dict(self.item['attributes'],color=' RED ')),409)
        self.call(self.path+'/variants',dict(self.item,sku=v['sku'],attributes=dict(self.item['attributes'],size='S')),409)
        self.call(self.path+'/variants',dict(self.item,barcode='123'),422)

    def test_publish(self):
        self.call(self.path,dict(status='published',expected_version=1),409,'patch')
        self.add()
        self.call(self.path,dict(status='published',expected_version=1),200,'patch')
        item=self.c.get('/v1/catalog',secure=True).json()['items'][0]['variants'][0]
        self.assertFalse(item['available'])
        self.assertNotIn('location_ids',item)
        self.assertNotIn('cost',item)
        self.assertEqual(Variant.objects.get().shop,0)

    def test_version(self):
        v=self.add()
        path='variants/'+v['id']
        data=dict(expected_version=v['version'],sale_price='25000')
        self.call(path,data,200,'patch')
        self.call(path,data,409,'patch')
        self.assertEqual(PriceChange.objects.count(),1)
        self.assertEqual(len(self.call(path+'/price-history')['items']),1)

    def test_permissions(self):
        self.c.force_authenticate(create('+963922222222','Test_Store_02!','customer').user)
        for path in ['locations','variants','products','categories']:
            self.call(path,status=403)
        self.c.force_authenticate(create('+963933333333','Test_Store_03!','staff').user)
        self.call('products')
        self.call('categories',dict(name='Other'),403)

    def test_groups(self):
        child=self.call('categories',dict(name='child',parent_id=self.cat),201)['category']
        self.call('categories/'+self.cat,dict(parent_id=child['id'],expected_version=1),422,'patch')
        self.call('locations',dict(kind='store',parent_id=self.loc,code='A1',label='Shelf'),201)

    def test_photo(self):
        im=Image.new('RGB',(50,50),'white')
        ImageDraw.Draw(im).rectangle((10,10,40,40),fill='red')
        out=BytesIO()
        im.save(out,'PNG')
        url='/api/v1/'+self.path+'/media'
        upload=SimpleUploadedFile('sample.png',out.getvalue(),content_type='image/png')
        response=self.c.post(url,dict(file=upload,position=0,remove_background='true'),format='multipart',secure=True)
        self.assertEqual(response.status_code,201,response.content)
        photo=Photo.objects.get()
        self.assertTrue(photo.cutout)
        self.assertEqual(bytes(photo.original),out.getvalue())
        self.assertEqual(Image.open(BytesIO(photo.preview)).getpixel((0,0))[3],0)
        self.assertEqual(APIClient().get(response.json()['media']['url'],secure=True).status_code,404)
        self.assertEqual(self.c.delete(url+'/'+str(photo.pk),secure=True).status_code,200)
