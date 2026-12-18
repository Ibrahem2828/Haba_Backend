from datetime import timedelta
from decimal import Decimal as D
from uuid import uuid4
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest import skipUnless
from django.db import connections, connection
from django.test import TestCase, TransactionTestCase, override_settings
from django.utils.timezone import localdate, now
from .test_stock import Fixture
from .identity import create
from .catalog import uid
from .models import Receipt, Posting, Profile, Invoice, Variant, FinanceRule


class Setup(Fixture):
    def setUp(self):
        super().setUp()
        self.receive(10,100)
        self.t=self.api('till/open',dict(opening='500'))['id']
        self.customer=create('+963933333333',uuid4().hex,'customer')
        self.line=dict(variant_id=uid(self.v.pk),qty=1,location_id=self.a,discount='110',expected_unit_price='250')
        self.data=dict(till_id=self.t,lines=[self.line])
        self.person=dict(phone=self.customer.phone)
        self.api('finance/customer',dict(self.person,limit='100'))
        self.credit=dict(self.data,**self.person,down='40',plan=[dict(date=str(localdate()),amount='100')])

    def sale(self):
        token=str(uuid4())
        body=dict(self.data,operation_id=token,payments=[dict(method='cash',amount='140')])
        sale=self.api('sales',body,201,token=token)
        return dict(till_id=self.t,number=sale['invoice']['number'],line_id=self.api('finance/lookup',dict(number=sale['invoice']['number']))['lines'][0]['id'],
                    qty=1,reason='size',sellable=True)


@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class Finance(Setup,TestCase):
    def test_two_exchanges_then_refund_credit(self):
        bill=self.api('finance/credit',self.credit)['invoice']
        number=bill['number']
        for step in range(3):
            line=self.api('finance/lookup',dict(number=number))['lines'][0]
            request=dict(number=number,line_id=line['id'],qty=1,sellable=True,
                         reason='size',till_id=self.t)
            if step<2:
                request['lines']=[self.line]
            result=self.api('finance/return',request)
            number=result['replacement']
        self.assertEqual(D(result['reduced']),100)
        self.assertEqual(D(result['refund']),40)
        self.assertFalse(Invoice.objects.filter(due__gt=0).exists())
        self.assertEqual(D(self.api('till')['expected']),500)
        self.assertEqual(Variant.objects.get(pk=self.v.pk).shop,10)
        report=self.api('finance/report',{})
        self.assertEqual(D(report['profit']),0)
        self.assertEqual(D(report['balances']['receivable']),0)

    def test_cheaper_and_repeat_reversal(self):
        body=self.sale()
        body['lines']=[dict(self.line,discount='130')]
        key=str(uuid4())
        first=self.api('finance/return',body,token=key)
        self.assertEqual(first,self.api('finance/return',body,token=key))
        self.assertEqual(D(first['refund']),20)
        self.assertEqual(Receipt.objects.count(),2)
        self.assertEqual(D(self.api('till')['expected']),620)

    def test_insufficient_cash_rolls_back(self):
        d=self.sale()
        self.api('finance/drawing',dict(till_id=self.t,amount='640',reason='owner'))
        before=Posting.objects.count()
        self.api('finance/return',d,409)
        self.assertEqual(Posting.objects.count(),before)
        self.assertEqual(Variant.objects.get(pk=self.v.pk).shop,9)
        self.assertEqual(Invoice.objects.get().line_set.get().returned,0)

    def test_policy_and_closed_till(self):
        d=self.sale()
        self.api('finance/policy',dict(minutes=5,hours=1,categories=['rent']))
        Receipt.objects.update(sold=now()-timedelta(minutes=6))
        self.api('finance/return',d,403)
        self.api('finance/return',dict(d,override=True))
        self.api('till/close',dict(till_id=self.t,counted='500',reason=''))
        self.api('finance/expense',dict(till_id=self.t,category='rent',amount='1',reason='rent'),409)
        self.assertEqual(D(self.api('finance/report',{})['balances']['cash']),0)

    def test_plan_and_date_boundaries(self):
        self.api('finance/report',dict(start='2027-01-02',end='2027-01-01'),422)
        for plan in [[],[dict(date=str(localdate()),amount='99')],
                     [dict(date=str(localdate()-timedelta(days=1)),amount='100')],
                     [dict(date=str(localdate()),amount='50')]*2]:
            self.api('finance/credit',dict(self.credit,plan=plan),422)
        self.assertFalse(Invoice.objects.exists())
        plan=[dict(date=str(localdate()+timedelta(days=i)),amount='50') for i in [1,2]]
        bill=self.api('finance/credit',dict(self.credit,plan=plan))['invoice']
        d=dict(till_id=self.t,amount='75',invoice_id=bill['id'])
        self.api('finance/collect',d)
        due=self.api('finance/debts',self.person)['items'][0]
        self.assertEqual(len(due['plan']),1)
        self.assertEqual(D(due['plan'][0]['amount']),25)
        self.api('finance/collect',d,409)
        self.api('finance/collect',dict(d,amount='25'))
        self.assertEqual(self.api('finance/debts',{})['items'],[])

    def test_permissions_matrix(self):
        for action in ('policy','customer','staff','expense','drawing','collect','debts','credit',
                       'report','return','lookup','damaged'):
            for user in [self.customer,self.employee]:
                self.api('finance/'+action,{},403,user=user)
        self.assertFalse(Invoice.objects.exists())

    def test_stale_till_cannot_change_sales_debt_or_stock(self):
        sale=self.sale()
        bill=self.api('finance/credit',self.credit)['invoice']
        self.api('till/close',dict(till_id=self.t,counted='680',reason=''))
        new=self.api('till/open',dict(opening='500'))
        before=Posting.objects.count()
        self.api('finance/collect',dict(invoice_id=bill['id'],amount='10',till_id=self.t),409)
        self.api('finance/return',dict(sale,lines=[self.line]),409)
        self.api('finance/expense',dict(till_id=self.t,category='إيجار',amount='5',reason='rent'),409)
        self.api('finance/drawing',dict(till_id=self.t,amount='5',reason='owner'),409)
        self.assertEqual(Posting.objects.count(),before)
        self.assertEqual(Receipt.objects.count(),2)
        self.assertEqual(Variant.objects.get(pk=self.v.pk).shop,8)
        self.assertEqual(Invoice.objects.get(customer=self.customer.user).due,100)
        self.assertEqual(D(self.api('till')['expected']),500)
        self.assertNotEqual(new['id'],self.t)

    def test_replay_expense_drawing_and_till_balance(self):
        for action in ('expense','drawing'):
            token=str(uuid4())
            body=dict(till_id=self.t,category='إيجار',amount='10',reason='test')
            first=self.api('finance/'+action,body,token=token)
            self.assertEqual(first,self.api('finance/'+action,body,token=token))
            self.api('finance/'+action,dict(body,amount='20'),409,token=token)
        report=self.api('finance/report',{})
        self.assertEqual(D(report['profit']),-10)
        self.assertEqual(D(report['balances']['drawing']),10)
        self.assertEqual(D(report['balances']['cash']),480)
        self.assertEqual(D(self.api('till')['expected']),480)

    def test_profit_and_drawings(self):
        self.sale()
        d=dict(till_id=self.t,amount='10',reason='rent',category='إيجار')
        self.api('finance/expense',d)
        self.api('finance/drawing',d)
        report=self.api('finance/report',{})
        self.assertEqual(D(report['profit']),30)
        self.assertEqual(sum(map(D,report['balances'].values())),0)
        self.api('finance/report',{},403,user=self.employee)
        self.api('finance/report',{},403,user=self.customer)

    def test_return_window_and_damage(self):
        d=self.sale()
        Receipt.objects.update(sold=now()-timedelta(minutes=61))
        self.api('finance/return',d,403)
        Receipt.objects.update(sold=now()-timedelta(minutes=59))
        d['sellable']=False
        self.api('finance/return',d)
        self.api('finance/return',d,409)
        self.assertEqual(Variant.objects.get(pk=self.v.pk).shop,9)
        self.assertEqual(Posting.objects.get(debit='damage').amount,100)
        self.assertEqual(self.api('finance/damaged',{})['items'][0]['qty'],1)
        self.api('finance/damaged',{},403,user=self.employee)

    def test_exchange(self):
        d=self.sale()
        d['lines']=[dict(self.line,discount='0')]
        Receipt.objects.update(sold=now()-timedelta(hours=49))
        self.api('finance/return',d,403)
        Receipt.objects.update(sold=now()-timedelta(hours=47))
        self.assertEqual(D(self.api('finance/return',d)['received']),110)
        self.assertEqual(Variant.objects.get(pk=self.v.pk).shop,9)

    def test_authority(self):
        Profile.objects.filter(user=self.employee.user).update(grants=['sale','credit'])
        self.line.update(discount='0')
        self.credit['down']='150'
        self.api('finance/credit',self.credit,403,user=self.employee)
        grant=dict(phone=self.employee.phone,hours=1,limit='100')
        self.api('finance/staff',grant)
        FinanceRule.objects.filter(scope__startswith='staff:').update(terms=dict(limit='100',until=0))
        self.api('finance/credit',self.credit,403,user=self.employee)
        self.api('finance/staff',grant)
        self.api('finance/credit',self.credit,user=self.employee)
        self.api('finance/credit',self.credit,409,user=self.employee)

    def test_replay_and_offset(self):
        bill=self.api('finance/credit',self.credit)['invoice']
        token=str(uuid4())
        d=dict(invoice_id=bill['id'],amount='40',till_id=self.t)
        for _ in range(2):
            self.assertEqual(D(self.api('finance/collect',d,token=token)['due']),60)
        self.api('finance/collect',dict(d,amount='20'),409,token=token)
        lookup=self.api('finance/lookup',dict(number=bill['number']))
        reversal=dict(till_id=self.t,number=bill['number'],line_id=lookup['lines'][0]['id'],
                      qty=1,reason='size',sellable=True)
        self.assertEqual(D(self.api('finance/return',reversal)['refund']),80)
        self.assertEqual(Invoice.objects.get().due,0)
        self.assertEqual(D(self.api('till')['expected']),500)


@skipUnless(connection.vendor=='postgresql','PostgreSQL required')
@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class ParallelCollection(Setup,TransactionTestCase):
    def test_two_cashiers(self):
        bill=self.api('finance/credit',self.credit)['invoice']
        Profile.objects.filter(user=self.employee.user).update(grants=['credit'])
        barrier=Barrier(2)
        def collect(index):
            try:
                barrier.wait(timeout=10)
                return self.api('finance/collect',dict(till_id=self.t,invoice_id=bill['id'],amount='80'),0,user=(self.owner,self.employee)[index])
            finally:
                connections.close_all()
        with ThreadPoolExecutor(max_workers=2) as workers:
            self.assertEqual(sorted(workers.map(collect,range(2))),[200,409])
        self.assertEqual(Invoice.objects.get().due,20)
