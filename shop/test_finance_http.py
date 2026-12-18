"""Run against Django's disposable test database only. No external API or real accounts."""
import os
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal as D
from unittest import skipUnless
from uuid import uuid4

from django.test import LiveServerTestCase, override_settings
from django.utils.timezone import now

from .identity import issue
from .models import Device, Invoice, Posting, Profile, Tender
from .test_finance import Setup


@skipUnless(os.getenv('HABA_PLAYWRIGHT') == '1', 'Requires isolated Playwright test job')
@override_settings(STATIC_URL='/static/', SECURE_SSL_REDIRECT=False, PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class FinanceHTTP(Setup, LiveServerTestCase):
    host = '127.0.0.1'

    def setUp(self):
        super().setUp()
        # Keep Playwright's event loop off the synchronous Django ORM thread.
        self.worker = ThreadPoolExecutor(max_workers=1)
        self.addCleanup(self.worker.shutdown)
        self.worker.submit(self.start_http).result()
        self.addCleanup(lambda: self.worker.submit(self.stop_http).result())
        self.manager_token = issue(self.owner, self.devices[0])['access_token']
        self.staff_token = issue(self.employee, self.devices[1])['access_token']
        phone_device = Device.objects.create(id=uuid4(), owner=self.customer, app='customer')
        self.customer_token = issue(self.customer, phone_device)['access_token']

    def start_http(self):
        from playwright.sync_api import sync_playwright
        self.driver = sync_playwright().start()
        try:
            self.http = self.driver.request.new_context(base_url=self.live_server_url, timeout=10000)
        except Exception:
            self.driver.stop()
            raise

    def stop_http(self):
        try:
            self.http.dispose()
        finally:
            self.driver.stop()

    def send(self, action, data, status=200, token=None, key=None):
        return self.worker.submit(self.request_json, action, data, status, token, key).result()

    def request_json(self, action, data, status, token, key):
        headers = {'Idempotency-Key': key or str(uuid4())}
        if token:
            headers['Authorization'] = 'Bearer ' + token
        response = self.http.post('/api/v1/finance/' + action, data=data,
                                  headers=headers, max_redirects=0)
        try:
            self.assertEqual(response.status, status, action)
            self.assertIn('application/json', response.headers['content-type'])
            return response.json()
        finally:
            response.dispose()

    def test_denial_and_device_revocation(self):
        before = Posting.objects.count()
        self.send('report', {}, 401)
        for token in (self.customer_token, self.staff_token):
            for action in ('report', 'drawing', 'expense', 'collect', 'credit', 'return',
                           'lookup', 'debts', 'policy', 'staff', 'customer', 'damaged'):
                denied = self.send(action, {}, 403, token)
                self.assertFalse(set(denied) & {'balances', 'profit', 'items', 'entries', 'phone'})
        self.send('report', {}, token=self.manager_token)
        Device.objects.filter(pk=self.devices[0].pk).update(revoked=now())
        self.send('report', {}, 401, self.manager_token)
        self.assertEqual(before, Posting.objects.count())

    def test_credit_replay_collection_refund_and_profit(self):
        token = self.manager_token
        key = str(uuid4())
        first = self.send('credit', self.credit, token=token, key=key)
        self.assertEqual(first, self.send('credit', self.credit, token=token, key=key))
        self.assertEqual(Invoice.objects.count(), 1)
        bill = first['invoice']
        self.assertEqual(D(first['due']), 100)
        self.assertEqual(D(self.send('report', {}, token=token)['profit']), 40)
        payment = dict(invoice_id=bill['id'], amount='40', till_id=self.t)
        key = str(uuid4())
        paid = self.send('collect', payment, token=token, key=key)
        self.assertEqual(D(paid['due']), 60)
        self.assertEqual(paid, self.send('collect', payment, token=token, key=key))
        self.send('collect', dict(payment, amount='41'), 409, token, key)
        self.assertEqual(Tender.objects.filter(method='collection').count(), 1)
        line = self.send('lookup', dict(number=bill['number']), token=token)['lines'][0]
        body = dict(till_id=self.t, number=bill['number'], line_id=line['id'],
                    qty=1, sellable=True, reason='مقاس')
        result = self.send('return', body, token=token)
        self.assertEqual((D(result['refund']), D(result['reduced'])), (80, 60))
        self.send('return', body, 409, token)
        report = self.send('report', {}, token=token)
        self.assertEqual(D(report['profit']), 0)
        self.assertEqual(D(report['balances']['cash']), 500)
        self.assertEqual(D(report['balances']['receivable']), 0)
        self.assertEqual(sum(map(D, report['balances'].values())), 0)

    def test_revoked_permission_blocks_saved_response(self):
        profile = Profile.objects.get(user=self.employee.user)
        profile.grants = ['finance']
        profile.save(update_fields=['grants'])
        key = str(uuid4())
        body = dict(till_id=self.t, amount='10', category='إيجار', reason='اختبار')
        self.send('expense', body, token=self.staff_token, key=key)
        profile.grants = []
        profile.save(update_fields=['grants'])
        self.send('expense', body, 403, self.staff_token, key)
        self.assertEqual(Posting.objects.filter(debit='expense').count(), 1)
