from uuid import uuid4
from django.test import TestCase, override_settings
from django.core.cache import cache
from rest_framework.test import APIClient
from .identity import create
from .models import Challenge, Identity, Session

@override_settings(PASSWORD_HASHERS=['django.contrib.auth.hashers.MD5PasswordHasher'])
class IdentityTests(TestCase):
    def setUp(self):
        cache.clear()
        self.c=APIClient()
        self.secret=uuid4().hex
        self.id=str(uuid4())
        self.owner=create('+963911111111',self.secret,'manager')
        self.staff=create('+963922222222',self.secret,'staff')

    def request(self,path,data=None,status=200,verb=None,token=''):
        self.c.credentials(**({'HTTP_AUTHORIZATION':'Bearer '+token} if token else {}))
        response=getattr(self.c,verb or ('post' if data is not None else 'get'))(
            '/api/v1/'+path,data,secure=True,format='json')
        self.assertEqual(response.status_code,status,(path,response.content[:160]))
        if status<300:
            from jsonschema import validate
            from .identity import contract
            import re
            route='/'+re.sub(r'[0-9a-f-]{36}','{id}',path.split('?')[0])
            spec=contract['paths'][route][response.wsgi_request.method.lower()]
            schema=spec['responses'][str(status)]['content']['application/json']['schema']
            validate(response.json(),dict(schema,components=contract['components']))
        return response.json()

    def login(self,i,app='staff',status=200):
        return self.request('auth/login',dict(identifier=i.phone,password=self.secret,
            app=app,platform='android',device_id=self.id if i==self.staff else str(uuid4())),status)

    def test_wrong_app(self):
        self.assertEqual(self.login(self.staff,'customer',403)['code'],'WRONG_APP')
        self.assertFalse(Session.objects.exists())

    def test_registration(self):
        inbox=[]
        number='٠٩٣٣٣٣٣٣٣٣'
        with override_settings(LOCAL=True,TEST_OTP_SENDER=lambda n,c:inbox.append(c)):
            x=self.request('auth/challenges',dict(identifier=number,purpose='register'),202)
        self.assertNotIn('code',x)
        d=dict(challenge_id=x['challenge_id'],identifier='+963933333333',code=inbox[0],password=self.secret)
        self.request('auth/customer/register',dict(d,code='incorrect'),422)
        self.assertEqual(Challenge.objects.get().attempts,1)
        self.request('auth/customer/register',d,201)
        self.request('auth/customer/register',d,422)
        self.assertEqual(Identity.objects.filter(phone=d['identifier']).count(),1)
        self.login(Identity.objects.get(phone=d['identifier']),'customer')

    def test_provider_disabled(self):
        self.request('auth/challenges',dict(identifier=self.staff.phone,purpose='reset'),503)

    def test_denied(self):
        token=self.login(self.staff)['access_token']
        self.request(f'staff/{self.staff.pk}/grants',dict(codes=['finance'],expected_version=1,reason='test'),403,'put',token)
        for path in ['staff','devices','audit-events','support/diagnostics']:
            self.request(path,status=403,token=token)

    def test_live_grants(self):
        owner=self.login(self.owner)['access_token']
        token=self.login(self.staff)['access_token']
        path=f'staff/{self.staff.pk}/grants'
        change=dict(codes=['finance'],expected_version=1,reason='test')
        self.request(path,change,verb='put',token=owner)
        self.request(path,change,409,'put',owner)
        self.assertEqual(self.request(path,token=owner)['authz_version'],2)
        self.c.credentials(HTTP_AUTHORIZATION='Bearer '+token)
        self.assertEqual(self.c.get('/v1/staff/report',secure=True).status_code,404)
        self.assertEqual(self.c.post('/api/v1/finance/report',{},format='json',secure=True).status_code,200)
        self.request(path,dict(change,codes=[],expected_version=2),verb='put',token=owner)
        self.assertEqual(self.request('auth/me',token=token)['grants'],[])
        self.assertEqual(self.c.post('/api/v1/finance/report',{},format='json',secure=True).status_code,403)
        self.assertTrue(self.request('audit-events',token=owner)['items'])

    def test_rotation_revocation(self):
        owner=self.login(self.owner)['access_token']
        session=self.login(self.staff)
        body=dict(device_id=self.id,refresh_token=session['refresh_token'])
        active=self.request('auth/refresh',body)
        self.request('auth/refresh',body,401)
        self.request('auth/me',status=401,token=session['access_token'])
        self.assertTrue(self.request('devices',token=owner)['items'])
        self.request(f'devices/{self.id}/revoke',dict(reason='lost'),token=owner)
        self.request('auth/refresh',dict(body,refresh_token=active['refresh_token']),401)
        self.request('auth/me',status=401,token=active['access_token'])
        self.login(self.staff,status=403)

    def test_manager(self):
        token=self.login(self.owner)['access_token']
        data=dict(identifier='0944444444',initial_password=self.secret,active=True)
        i=self.request('staff',data,201,token=token)['staff']['id']
        self.request('staff',dict(data,identifier='+963944444444'),409,token=token)
        self.request('staff/'+i,dict(active=False),verb='patch',token=token)
        self.assertEqual(len(self.request('staff?active=false',token=token)['items']),1)

    def test_reset(self):
        token=self.login(self.staff)['access_token']
        inbox=[]
        with override_settings(LOCAL=True,TEST_OTP_SENDER=lambda n,c:inbox.append(c)):
            x=self.request('auth/challenges',dict(identifier=self.staff.phone,purpose='reset'),202)
        self.request('auth/password/reset',dict(identifier=self.staff.phone,challenge_id=x['challenge_id'],
            code=inbox[0],new_password=uuid4().hex))
        self.request('auth/me',status=401,token=token)

    def test_support_logout(self):
        support=create('+963955555555',self.secret,'support')
        s=self.login(support)
        token=s['access_token']
        self.request('support/diagnostics',token=token)
        self.request('staff',status=403,token=token)
        self.request('auth/logout',dict(refresh_token=s['refresh_token']),token=token)
        self.request('auth/me',status=401,token=token)

    def test_password_change(self):
        token=self.login(self.staff)['access_token']
        self.request('auth/password/change',dict(current_password=self.secret,new_password=uuid4().hex),token=token)
        self.request('auth/me',status=401,token=token)
