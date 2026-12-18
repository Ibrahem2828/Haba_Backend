from decimal import Decimal
from uuid import uuid4
from datetime import timedelta
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest import skipUnless
from django.db import connection, connections
from django.test import TestCase,override_settings,TransactionTestCase
from django.utils.timezone import now
from rest_framework.test import APIClient
from .test_stock import Fixture
from .identity import issue
from .models import Receipt,Tender,Variant,Line,Quota,SyncReview,Profile
from .catalog import uid


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class Checkout(Fixture,TestCase):
    def setUp(self):
        super().setUp()
        Profile.objects.filter(user=self.employee.user).update(grants=['sale','discount','sync'])
        self.receive(10,100)
        self.t=self.api('till/open',dict(opening='500'))
        self.line=dict(variant_id=uid(self.v.pk),location_id=self.a,qty=3,expected_unit_price='250',discount='0')
        self.body=dict(operation_id=str(uuid4()),lines=[self.line],till_id=self.t['id'],payments=[dict(method='cash',amount='750')])

    def sale(self,status=201,user=None):
        return self.api('sales',self.body,status,token=self.body['operation_id'],user=user)

    def test_employee_cannot_administer_shared_register(self):
        self.api('discounts',dict(employee_id=str(self.employee.pk),percent='90',reason='self'),403,method='put',user=self.employee)
        self.api('till/close',dict(till_id=self.t['id'],counted='500'),403,user=self.employee)
        self.assertNotIn('expected',self.api('till',user=self.employee))
        self.assertFalse(self.api('till')['closed'])

    def test_once(self):
        self.assertEqual(self.sale(),self.sale())
        self.assertEqual(Receipt.objects.count(),1)
        self.assertEqual(Variant.objects.get(pk=self.v.pk).shop,7)
        self.assertEqual(Decimal(self.api('till')['expected']),1250)
        self.line['qty']=4
        self.sale(409)

    def test_legacy_closed(self):
        c=APIClient()
        c.force_authenticate(self.owner.user)
        for path in ('sales','sync'):
            self.assertEqual(c.post('/v1/staff/'+path,{},secure=True).status_code,404)

    def test_markup(self):
        x=self.api('pricing/preview',dict(unit_cost='100',mode='markup',rate='50'))
        self.assertEqual(Decimal(x['sale_price']),150)
        self.api('pricing/preview',dict(unit_cost='100',mode='margin',rate='100'),422)
        self.v.price=150
        self.v.save(update_fields=['price'])
        self.line.update(expected_unit_price='150',discount='10',qty=1)
        self.body['payments'][0]['amount']='140'
        self.sale()
        l=Line.objects.get()
        self.assertEqual(l.price-l.discount-l.book_cost,40)

    def test_limit_combines_both(self):
        self.api('discounts',dict(employee_id=str(self.employee.pk),percent='5',reason='approved'),method='put')
        self.line['discount']='25'
        self.body.update(invoice_discount='15')
        self.body['payments'][0]['amount']='710'
        self.assertEqual(self.sale(403,self.employee)['code'],'DISCOUNT_LIMIT')
        self.assertFalse(Receipt.objects.exists())
        self.body['invoice_discount']='10'
        self.body['payments'][0]['amount']='715'
        self.sale(user=self.employee)
        self.assertEqual(sum(l.discount*l.quantity for l in Line.objects.all()),35)
        self.assertEqual(Decimal(self.api('till')['expected']),1215)

    def test_mixed(self):
        self.body['payments']=[dict(method='cash',amount='500'),dict(method='sham_cash',amount='250',reference='ref-1')]
        self.sale(user=self.employee)
        self.body['operation_id']=str(uuid4())
        self.sale(409)
        self.assertEqual(Tender.objects.count(),2)
        self.assertEqual(Decimal(self.api('till')['expected']),1000)
        self.assertEqual(Decimal(self.api('till')['sham_cash']),250)

    def test_drawer(self):
        self.api('till/open',dict(opening='1'),409)
        self.api('till/movements',dict(till_id=self.t['id'],amount='10',kind='deposit',reason='cash'))
        self.api('till/movements',dict(till_id=self.t['id'],amount='20',kind='withdrawal',reason='supplies'))
        self.api('till/close',dict(till_id=self.t['id'],counted='480',reason=''),422)
        result=self.api('till/close',dict(till_id=self.t['id'],counted='480',reason='short'))
        self.assertEqual(Decimal(result['difference']),-10)
        self.sale(409)

    def test_pdf(self):
        pk=self.sale()['invoice']['id']
        c=APIClient()
        path='/api/v1/invoices/'+pk+'/pdf'
        c.force_authenticate(self.employee.user)
        self.assertEqual(c.get(path,secure=True).status_code,403)
        c.force_authenticate(self.owner.user)
        res=c.get(path,secure=True)
        self.assertEqual(res.status_code,200)
        self.assertTrue(res.content.startswith(b'%PDF'))
        self.assertEqual(res['Cache-Control'],'private, no-store')

    def test_quote_rechecked(self):
        self.api('sales/quote',dict(lines=[self.line]))
        self.v.refresh_from_db()
        self.v.price=260
        self.v.save(update_fields=['price'])
        self.sale(409)
        self.assertFalse(Tender.objects.exists())

    def test_loss_rollback(self):
        self.line.update(discount='500')
        self.body['payments'][0]['amount']='250'
        self.sale(403)
        self.assertFalse(Receipt.objects.exists())
        self.assertEqual(Variant.objects.get(pk=self.v.pk).shop,10)
        self.body['reason']='clearance'
        self.sale()

    def offline(self):
        self.allocate(1)
        c=APIClient()
        c.credentials(HTTP_AUTHORIZATION='Bearer '+issue(self.employee,self.devices[1])['access_token'])
        snap=c.get('/api/v1/sync/pull',secure=True).json()
        a=snap['allocations'][0]
        op=dict(operation_id=str(uuid4()),client_at=now().isoformat(),kind='offline_sale',
            authz_version=snap['authz_version'],payload=dict(till_id=snap['till_id'],lines=[
            dict(self.line,price_version=a['price_version'],allocation_id=a['id'])],payments=self.body['payments']))
        def push():
            r=c.post('/api/v1/sync/push',dict(device_id=str(self.devices[1].pk),operations=[op]),
                format='json',secure=True,HTTP_IDEMPOTENCY_KEY=uuid4().hex)
            self.assertEqual(r.status_code,200,r.content[:140])
            return r.json()['results'][0]
        return push,op

    def test_offline(self):
        push,op=self.offline()
        result=push()
        self.assertEqual(result['status'],'accepted')
        self.assertEqual(result,push())
        self.assertEqual(Quota.objects.get().used,3)
        self.assertEqual(Variant.objects.get(pk=self.v.pk).shop,7)
        op['payload']['lines'][0]['qty']=2
        self.assertEqual(push()['code'],'IDEMPOTENCY_CONFLICT')

    def test_expired(self):
        push,op=self.offline()
        q=Quota.objects.get()
        q.lease['until']=(now()-timedelta(seconds=30)).isoformat()
        q.save()
        self.assertEqual(push()['status'],'conflict')
        self.assertEqual(push()['status'],'conflict')
        self.assertEqual(SyncReview.objects.count(),1)
        self.assertFalse(Receipt.objects.exists())
        self.assertEqual(Quota.objects.get().used,0)



@skipUnless(connection.vendor=='postgresql','PostgreSQL advisory lock required')
@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class RaceCheckout(Fixture,TransactionTestCase):
    def test_concurrent_replay(self):
        self.receive(10,100)
        t=self.api('till/open',dict(opening='500'))
        token=str(uuid4())
        body=dict(operation_id=token,till_id=t['id'],payments=[dict(method='cash',amount='750')],
                  lines=[dict(variant_id=uid(self.v.pk),location_id=self.a,qty=3,expected_unit_price='250',discount='0')])
        barrier=Barrier(2)
        def submit(_):
            try:
                barrier.wait(timeout=10)
                return self.api('sales',body,201,token=token)
            finally:
                connections.close_all()
        with ThreadPoolExecutor(max_workers=2) as pool:
            first,second=pool.map(submit,range(2))
        self.assertEqual(first,second)
        self.assertEqual(Receipt.objects.count(),1)
        self.assertEqual(Tender.objects.count(),1)
        self.assertEqual(Variant.objects.get(pk=self.v.pk).shop,7)
