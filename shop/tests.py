from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest import skipUnless
from uuid import uuid4
from datetime import timedelta
from django.test import TestCase,TransactionTestCase,override_settings
from django.db import connection,connections
from django.utils.timezone import now,localdate
from django.core.cache import cache
from rest_framework.test import APIClient
from .models import *
from .reservations import expire

class Fixture:
    def setUp(self):
        cache.clear()
        self.manager=User.objects.create(username='owner',is_superuser=True)
        self.a=User.objects.create(username='alice')
        self.b=User.objects.create(username='bob')
        self.staff=User.objects.create(username='staff')
        for user in [self.a,self.b]:Profile.objects.create(user=user)
        Profile.objects.create(user=self.staff,role='staff',grants=['sale'])
        self.product=Product.objects.create(name='Shirt',category=Category.objects.create(name='Kids'),published=True)
        self.v=Variant.objects.create(product=self.product,sku='S1',size='M',color='red',fabric='cotton',price=20)
        self.item=dict(variantId=self.v.pk,location='shop',quantity=1)
        self.order=dict(lines=[self.item],settlement='cash')
        self.free=dict(variantId=self.v.pk,mode='free')
        self.receive(1)

    def call(self,path,data=None,user=None,status=200,key=None):
        c=APIClient()
        c.force_authenticate(user or self.manager)
        url='/v1/'+path
        response=c.get(url,secure=True) if data is None else c.post(url,data,format='json',secure=True,HTTP_IDEMPOTENCY_KEY=key or uuid4().hex)
        if status:self.assertEqual(response.status_code,status,response.content)
        return response.json() if status else response.status_code

    def receive(self,n):
        self.v.refresh_from_db()
        before=self.v.shop
        p=self.call('staff/purchases/create',dict(number=uuid4().hex,supplier='supplier',lines=[dict(self.item,cost='10',quantity=n)]))
        self.v.refresh_from_db()
        self.assertEqual(self.v.shop,before)
        self.call(f"staff/purchases/{p['id']}/receive",{})

@override_settings(DEPOSIT_POLICY='manual',DISCOUNT_MAX=20,FREE_SCOPE='product')
class Flows(Fixture,TestCase):
    def test_auth(self):
        c=APIClient()
        d=dict(username='customer',password=uuid4().hex)
        for action in ['register','login']:
            r=c.post('/v1/'+action,d,format='json',secure=True)
            self.assertEqual(r.status_code,200,r.content)
        c.credentials(HTTP_AUTHORIZATION='Bearer '+r.json()['token'])
        self.assertEqual(c.get('/v1/me',secure=True).json()['role'],'customer')
        self.assertEqual(c.post('/v1/logout',{},secure=True).status_code,200)
        self.assertEqual(c.get('/v1/me',secure=True).status_code,401)

    def test_catalog(self):
        v=self.call('catalog?q=S1',user=self.a)['items'][0]['variants'][0]
        self.assertEqual(set(v),{'variantId','price','size','color','fabric','currency','available'})
        self.call('staff/inventory',user=self.a,status=403)
        self.call('staff/report',user=self.staff,status=403)
        self.assertEqual(self.call('staff/inventory',user=self.staff)['items'][0]['price'],'20.00')

    def test_sale_and_repeat(self):
        self.receive(9)
        d=dict(self.order,lines=[dict(self.item,quantity=3,discount='2')])
        i=self.call('staff/sales',d,key='sale1234')
        self.assertEqual(i,self.call('staff/sales',d,key='sale1234'))
        self.call('staff/sales',self.order,status=409,key='sale1234')
        self.v.refresh_from_db()
        self.assertEqual(self.v.shop,7)
        self.call('staff/expenses',dict(reason='rent',amount='4'))
        self.assertEqual(self.call('staff/report')['estimatedNet'],'20.00')

    def test_filtered_report(self):
        self.call('staff/sales',self.order)
        result=self.call('staff/report?productId='+str(self.product.pk))
        self.assertEqual(result['gross'],'10.00')
        self.assertIsNone(result['estimatedNet'])

    def test_create_product(self):
        c=self.call('staff/categories',dict(name='Summer'))
        p=self.call('staff/products',dict(name='Blue',images=[],categoryId=c['id'],description='',published=True,archived=False))
        self.call('staff/variants',dict(productId=p['productId'],sku='NEW',color='blue',fabric='cotton',size='M',price=50,shop='B',warehouse='C'))
        self.assertFalse(self.call('catalog?q=NEW')['items'][0]['variants'][0]['available'])
        self.assertTrue(Notice.objects.filter(user=self.a,event='new_product').exists())

    def test_atomic(self):
        self.call('staff/sales',dict(self.order,lines=[self.item,self.item]),status=409)
        self.assertFalse(Invoice.objects.exists())
        self.assertEqual(Lot.objects.get().remaining,1)
        self.assertEqual(Variant.objects.get().shop,1)

    def test_hold(self):
        h=self.call('reservations',self.free,self.a)
        self.call('reservations',self.free,self.b,409)
        self.call('staff/sales',self.order,status=409)
        self.call('product-requests',dict(quantity=1,description='M',variantId=self.v.pk),self.b)
        i=self.call('staff/sales',dict(self.order,reservationId=h['id']))
        self.assertEqual(Variant.objects.get().shop,0)
        self.call('me/purchases/'+str(i['id']),user=self.b,status=404)
        self.assertEqual(self.call('me/purchases',user=self.a)['items'][0]['id'],i['id'])

    def test_expiry(self):
        self.call('reservations',self.free,self.a)
        Hold.objects.update(expires=now()-timedelta(seconds=1))
        self.call('reservations',self.free,self.a,409)
        self.call('reservations',self.free,self.b)
        expire()
        expire()
        self.assertEqual(Notice.objects.filter(event='expired').count(),1)

    def test_deposit(self):
        h=self.call('reservations',dict(self.free,mode='deposit'),self.a)
        self.assertIsNone(h['expiresAt'])
        path=f"staff/reservations/{h['id']}/confirm"
        d=dict(amount='5',reference='ref1')
        self.call(path,d,self.staff,403)
        self.call(path,d)
        hold=Hold.objects.get()
        self.assertEqual(hold.expires-hold.confirmed_at,timedelta(hours=48))
        self.call('staff/sales',dict(self.order,reservationId=h['id']))
        self.assertEqual(Payment.objects.get().amount,15)

    def test_recheck_deposit(self):
        h=self.call('reservations',dict(self.free,mode='deposit'),self.a)
        self.call('staff/sales',self.order)
        result=self.call(f"staff/reservations/{h['id']}/confirm",dict(amount='5',reference='ref'))
        self.assertEqual(result['status'],'deposit_review')
        self.assertIsNone(result['expiresAt'])
        self.assertEqual(Hold.objects.get().reference,'ref')

    def test_credit(self):
        d=dict(self.order,settlement='credit',debtor='test-account',paid=5,plan=[dict(date=localdate().isoformat(),amount=15)])
        self.call('staff/sales',d,self.staff,403)
        self.call('staff/permissions',dict(userId=self.staff.pk,active=True,role='staff',grants=['sale','credit']))
        i=self.call('staff/sales',d,self.staff)
        path=f"staff/invoices/{i['id']}/payment"
        self.call(path,dict(amount=16),status=409)
        self.call(path,dict(amount=15))
        self.assertEqual(Invoice.objects.get().due,0)
        self.assertEqual(self.call('staff/report')['sales'],'20.00')

    def test_return(self):
        i=self.call('staff/sales',self.order)
        d=dict(lineId=i['lines'][0]['id'],reason='size',sellable=True)
        self.call('staff/returns',d)
        self.call('staff/returns',d,status=409)
        self.assertEqual(Variant.objects.get().shop,1)
        self.assertEqual(self.call('staff/report')['gross'],'0.00')

    def test_window(self):
        i=self.call('staff/sales',self.order)
        d=dict(lineId=i['lines'][0]['id'],reason='size',sellable=True)
        Invoice.objects.update(created=now()-timedelta(hours=2))
        self.call('staff/returns',d,status=409)
        Invoice.objects.update(created=now()-timedelta(hours=49))
        self.call('staff/returns',dict(d,replacementId=self.v.pk),status=409)

    def test_sync(self):
        d=dict(operations=[dict(operationId='offline01',payload=dict(self.order,lines=[dict(self.item,baseVersion=1)]))])
        self.assertEqual(self.call('staff/sync',d)['items'][0]['status'],'applied')
        self.assertTrue(self.call('staff/sync',d)['items'][0]['replayed'])
        d['operations'][0]['operationId']='offline02'
        self.assertEqual(self.call('staff/sync',d)['items'][0]['status'],'conflict')
        self.assertEqual(Invoice.objects.count(),1)
        self.call('staff/sync',d,self.staff,403)

    @override_settings(MARGIN_BASIS='cost')
    def test_price(self):
        r=self.call('staff/price',dict(lotId=Lot.objects.get().pk,percent=25))
        self.assertEqual(r['price'],'12.50')
        self.assertEqual(r['percent'],'25.00')

    @override_settings(LINK_POLICY='manual')
    def test_export_and_link(self):
        pk=self.call('staff/sales',self.order)['id']
        path=f'staff/invoices/{pk}'
        self.call(path+'/link',dict(customerId=self.a.pk,verification='verified'))
        self.call(path+'/link',dict(customerId=self.b.pk,verification='verified'),status=409)
        self.call(path+'/export',user=self.a,status=403)
        self.assertEqual(self.call(path+'/export')['id'],pk)
        self.call('me/purchases/'+str(pk),user=self.a)
        self.call('me/purchases/'+str(pk),user=self.b,status=404)

    def test_exchange(self):
        i=self.call('staff/sales',self.order)
        self.call('staff/returns',dict(lineId=i['lines'][0]['id'],reason='swap',replacementId=self.v.pk,sellable=True))
        self.assertEqual(self.call('staff/report')['gross'],'10.00')
        self.assertEqual(Variant.objects.get().shop,0)

    def test_resolution(self):
        d=dict(operations=[dict(operationId='offline01',payload=dict(self.order,lines=[dict(self.item,baseVersion=999)]))])
        pk=self.call('staff/sync',d)['items'][0]['conflictId']
        path=f'staff/conflicts/{pk}/resolve'
        self.call(path,dict(reason='reviewed'),self.staff,403)
        self.call(path,dict(reason='reviewed'))
        self.assertFalse(Invoice.objects.exists())

    def test_validation(self):
        self.call('register',dict(username='wrong',password='fake',role='manager'),status=422)
        self.call('reservations',dict(self.free,quantity=-1),self.a,422)
        self.call('staff/sales',dict(self.order,lines=[]),status=422)
        self.call('staff/count',dict(variantId=self.v.pk,location='shop',actual=-1,reason='test'),status=422)

    def test_transfer(self):
        self.call('staff/transfer',dict(self.item,reason='shelf'))
        self.call('staff/count',dict(variantId=self.v.pk,location='warehouse',actual=0,reason='lost'))
        self.assertEqual(Lot.objects.get().remaining,0)
        self.assertFalse(Invoice.objects.exists())

@skipUnless(connection.vendor=='postgresql','PostgreSQL required')
class Race(Fixture,TransactionTestCase):
    def test_last_piece(self):
        gate=Barrier(2)
        def run(user):
            try:
                gate.wait(timeout=10)
                return self.call('reservations',self.free,user,None)
            finally:connections.close_all()
        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sorted(pool.map(run,[self.a,self.b])),[200,409])
        self.assertEqual(Hold.objects.count(),1)
