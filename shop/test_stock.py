from uuid import uuid4
from decimal import Decimal
from io import BytesIO
from unittest import skipUnless
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from django.test import TestCase,TransactionTestCase,override_settings
from django.db import connection,connections
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils.timezone import now
from rest_framework.test import APIClient
from openpyxl import Workbook
from .catalog import uid
from .identity import create
from .models import Location,Variant,Product,Category,Lot,Device,Quota,Movement,Invoice,Line,Notice,Purchase
from .procurement import root
from .costing import split,slices,quote


class Fixture:
    def setUp(self):
        cache.clear()
        # TransactionTestCase flushes the roots created by migration 0005.
        if isinstance(self, TransactionTestCase):
            for code, kind, label in [('SHOP','store','المحل'),('WAREHOUSE','warehouse','المستودع')]:
                Location.objects.get_or_create(code=code, defaults={'kind':kind,'label':label})
        self.owner=create('+963911111111',uuid4().hex,'manager')
        self.employee=create('+963922222222',uuid4().hex,'staff')
        self.devices=[Device.objects.create(id=uuid4(),owner=i,app='staff') for i in [self.owner,self.employee]]
        p=Product.objects.create(name='Shirt',category=Category.objects.create(name='Kids'))
        self.v,self.w=[Variant.objects.create(product=p,sku=k,size=k,color='red',fabric='cotton',price=250) for k in ['S','M']]
        self.a,self.b=uid(root('shop').pk),uid(root('warehouse').pk)
        self.s=self.api('suppliers',dict(name='Factory'),201)['supplier']['id']

    def api(self,path,data=None,status=200,method=None,token=None,user=None):
        c=APIClient()
        c.force_authenticate((user or self.owner).user)
        url='/api/v1/'+path
        response=getattr(c,method or ('post' if data is not None else 'get'))(url,data,format='json',
            secure=True,HTTP_IDEMPOTENCY_KEY=token or uuid4().hex)
        if not status:return response.status_code
        self.assertEqual(response.status_code,status,(path,response.content[:200]))
        return response.json()

    def draft(self,n=10,cost=100,**kwargs):
        d=dict(supplier_id=self.s,external_ref=uuid4().hex,invoice_at=now().isoformat(),
            lines=[dict(variant_id=uid(self.v.pk),ordered_qty=n,unit_cost=str(cost))])
        d.update(kwargs)
        p=self.api('purchases',d,201)['purchase']
        path='purchases/'+p['id']
        return path,self.api(path)['lines'][0]['id']

    def receive(self,n=10,cost=100):
        p,line=self.draft(n,cost)
        self.api(p+'/receipts',dict(lines=[dict(location_id=self.a,purchase_line_id=line,qty=n)]),201)
        return p,line

    def allocate(self,i=0,status=201):
        return self.api('inventory/allocations',dict(device_id=str(self.devices[i].pk),
            variant_id=uid(self.v.pk),location_id=self.a,qty=3),status)

    def transfer(self,n):
        return self.api('inventory/transfers',dict(source_id=self.a,destination_id=self.b,
            lines=[dict(variant_id=uid(self.v.pk),qty=n)]),201)

    def count(self,n):
        x=self.api('inventory/counts',dict(location_id=self.a),201)['count']['id']
        path='inventory/counts/'+x
        self.api(path+'/lines',dict(expected_version=1,lines=[dict(variant_id=uid(self.v.pk),
            counted_qty=n,reason='loss')]),method='put')
        self.api(path+'/submit',dict(expected_version=2))
        return path+'/decision',dict(approve=True,expected_version=3,reason='verified')


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
@override_settings(ROOT_URLCONF='shop.legacy_test_urls')
class StockTests(Fixture,TestCase):
    def test_full_count_requires_all_variants(self):
        x=self.api('inventory/counts',dict(location_id=self.a,scope='full'),201)['count']['id']
        path='inventory/counts/'+x
        self.api(path+'/lines',dict(expected_version=1,lines=[dict(variant_id=uid(self.v.pk),counted_qty=0)]),method='put')
        self.assertEqual(self.api(path+'/submit',dict(expected_version=2),422)['code'],'INCOMPLETE')

    def test_count_approval(self):
        self.receive(6)
        path,d=self.count(4)
        self.api(path,d)
        self.api(path,d,409)
        self.assertEqual(Lot.objects.get().remaining,4)
        self.assertEqual(Movement.objects.get(kind='count').delta,-2)

    def test_device_ack(self):
        from .identity import issue
        self.receive(3)
        k=self.allocate()['allocation']['id']
        client=APIClient()
        path='inventory/allocations/'+k
        for i in (1,0):
            device=self.devices[i]
            tokens=issue(device.owner,device)
            client.credentials(HTTP_AUTHORIZATION='Bearer '+tokens['access_token'])
            res=client.post('/api/v1/'+path+'/ack',{},secure=True,format='json',HTTP_IDEMPOTENCY_KEY=uuid4().hex)
            self.assertEqual(res.status_code,403 if i else 200,res.content[:200])
        self.api(path+'/reconcile',dict(reason='released',device_ack_id=res.json()['device_ack_id']))
        self.assertFalse(Quota.objects.get().active)
        self.assertEqual(Variant.objects.get(pk=self.v.pk).shop,3)

    def test_idempotency_scope(self):
        p,line=self.draft()
        token=uuid4().hex
        for n in (1,2):
            self.api(p+'/receipts',dict(lines=[dict(location_id=self.a,purchase_line_id=line,qty=n)]),
                     201 if n==1 else 409,token=token)
        self.assertEqual(Variant.objects.get(pk=self.v.pk).shop,1)

    def test_notifications(self):
        self.receive(1)
        n=self.api('me/notifications')['items'][0]
        self.assertEqual(n['event'],'goods_received')
        self.api(f"me/notifications/{n['id']}/read",{})
        self.assertTrue(Notice.objects.get(pk=n['id']).seen)

    def test_fifo_transfer_source(self):
        self.receive(3,120)
        self.receive(4,140)
        self.transfer(2)
        self.sale()
        self.sale()
        self.assertEqual(list(Line.objects.order_by('pk').values_list('book_cost',flat=True)),[120,140])
        self.assertEqual(Lot.objects.get(site='warehouse').remaining,2)

    def test_invoice_attachment_private(self):
        from PIL import Image
        f=BytesIO()
        Image.new('RGB',(16,16),'white').save(f,'PNG')
        p,_=self.draft()
        c=APIClient()
        c.force_authenticate(self.owner.user)
        url='/api/v1/'+p+'/attachment'
        r=c.post(url,dict(file=SimpleUploadedFile('invoice.png',f.getvalue())),format='multipart',secure=True,
                 HTTP_IDEMPOTENCY_KEY=uuid4().hex)
        self.assertEqual(r.status_code,200)
        self.assertEqual(c.get(url,secure=True)['Content-Type'],'image/png')
        self.api(p+'/attachment',user=self.employee,status=403)

    def test_receipt_replay(self):
        p,line=self.draft()
        self.assertFalse(Lot.objects.exists())
        d=dict(lines=[dict(location_id=self.a,purchase_line_id=line,qty=10)])
        key=uuid4().hex
        for _ in range(2):self.api(p+'/receipts',d,201,token=key)
        self.assertEqual(Lot.objects.get().remaining,10)
        self.assertEqual(Movement.objects.count(),1)
        self.api(p+'/receipts',d,409)

    def test_transfer(self):
        self.receive()
        self.transfer(4)
        self.v.refresh_from_db()
        self.assertEqual((self.v.shop,self.v.warehouse),(6,4))
        self.assertEqual(Lot.objects.get(site='warehouse').cost,100)
        self.assertFalse(Invoice.objects.exists())

    def test_protected(self):
        self.receive()
        self.allocate()
        path,d=self.count(2)
        self.assertEqual(self.api(path,d,409)['code'],'PROTECTED_STOCK')
        self.assertEqual(Lot.objects.get().remaining,10)

    def test_scarcity(self):
        self.receive(3)
        self.allocate()
        self.allocate(1,409)
        self.assertEqual(Quota.objects.count(),1)

    def test_absent(self):
        self.receive(3)
        k=self.allocate()['allocation']['id']
        self.api('inventory/allocations/'+k+'/reconcile',dict(reason='missing',device_ack_id=str(uuid4())),409)
        self.assertTrue(Quota.objects.get().active)

    def test_stale(self):
        self.receive()
        path,d=self.count(7)
        self.transfer(1)
        self.assertEqual(self.api(path,d,409)['code'],'STALE_COUNT')

    def test_series_partial_rounding(self):
        p,line=self.draft(3,mode='series',packs=2,pack_price='100.01',shipping='7.03',
            lines=[dict(variant_id=uid(x.pk),ordered_qty=n) for x,n in [(self.v,2),(self.w,1)]])
        rows=self.api(p)['lines']
        for row in rows:
            for n in [1,row['ordered_qty']-1]:
                result=self.api(p+'/receipts',dict(lines=[dict(location_id=self.a,purchase_line_id=row['id'],qty=n)]),201)
        self.assertEqual(sum(l.cost*l.remaining for l in Lot.objects.all()),Decimal('207.05'))
        self.assertEqual(Decimal(result['purchase']['due']),Decimal('200.02'))
        self.assertEqual(result['purchase']['status'],'received')

    def test_distribution(self):
        for n in range(1,90):
            self.assertEqual(sum(split(n,[1,7,9])),n)
        r=quote(dict(mode='series',pack_price='200',series_basis='value',shipping='20',shipping_basis='quantity',
            lines=[dict(variant_id=uid(x.pk),ordered_qty=1,unit_cost=str(w)) for x,w in [(self.v,3),(self.w,1)]]))
        self.assertEqual([x['landed'] for x in r['lines']],['160.00','60.00'])

    def test_atomic(self):
        p,line=self.draft()
        self.api(p+'/receipts',dict(lines=[dict(location_id=self.a,purchase_line_id=line,qty=n) for n in (3,8)]),409)
        self.assertFalse(Lot.objects.exists())

    def test_vendor(self):
        p,line=self.receive()
        self.api(p+'/payments',dict(amount='800',reference='one'))
        self.api(p+'/payments',dict(amount='800',reference='two'),409)
        v=self.api(p+'/returns',dict(purchase_line_id=line,qty=3,location_id=self.a,reference='r',reason='bad'))
        self.assertEqual(Decimal(v['purchase']['credit']),100)
        self.assertEqual(Lot.objects.get().remaining,7)

    def test_excel(self):
        b=Workbook()
        b.active.append(['sku','qty','unit_cost'])
        b.active.append(['S',3,20])
        f=BytesIO()
        b.save(f)
        c=APIClient()
        c.force_authenticate(self.owner.user)
        res=c.post('/api/v1/purchases/import',dict(file=SimpleUploadedFile('a.xlsx',f.getvalue())),
            secure=True,format='multipart',HTTP_IDEMPOTENCY_KEY=uuid4().hex)
        self.assertEqual(res.status_code,200,res.content[:200])
        self.assertFalse(Purchase.objects.exists())

    def test_permissions(self):
        self.api('purchases',status=403,user=self.employee)
        self.api('inventory/lots',status=403,user=self.employee)
        self.api('inventory/balances',user=self.employee)

    def test_threshold(self):
        self.receive(4)
        self.api('inventory/thresholds/'+uid(self.v.pk)+'/'+self.a,dict(min_qty=2),method='put')
        self.transfer(2)
        self.assertTrue(Notice.objects.filter(event='low_stock').exists())

    def sale(self,lot=None,status=200):
        c=APIClient()
        c.force_authenticate(self.owner.user)
        item=dict(location='shop',variantId=self.v.pk,quantity=1)
        if lot:item['lotId']=lot.pk
        res=c.post('/v1/staff/sales',dict(settlement='cash',lines=[item]),secure=True,format='json',HTTP_IDEMPOTENCY_KEY=uuid4().hex)
        self.assertEqual(res.status_code,status,res.content[:100])

    def test_weighted(self):
        self.receive(2,100)
        self.receive(1,160)
        self.api('inventory/cost-policy',dict(method='average',reason='policy'),method='put')
        self.sale()
        self.assertEqual(Line.objects.get().book_cost,120)
        self.api('inventory/cost-policy',dict(method='fifo',reason='change'),409,'put')

    def test_manual(self):
        self.receive(1,100)
        self.receive(2,160)
        self.api('inventory/cost-policy',dict(method='manual',reason='policy'),method='put')
        self.sale(status=409)
        self.sale(Lot.objects.get(cost=160))
        self.assertEqual(Line.objects.get().book_cost,160)


@skipUnless(connection.vendor=='postgresql','PostgreSQL required')
class RaceStock(Fixture,TransactionTestCase):
    def test_simultaneous(self):
        self.receive(3)
        gate=Barrier(2)
        def run(i):
            try:
                gate.wait(10)
                return self.allocate(i,None)
            finally:connections.close_all()
        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sorted(pool.map(run,[0,1])),[201,409])

