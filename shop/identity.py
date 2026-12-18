from drf_spectacular.utils import extend_schema
"""Cycle 01. The shipped mobile contract is also the request allowlist."""
import hashlib
import json
import re
import secrets
import uuid
from datetime import timedelta

from django.conf import settings
from django.contrib.auth.models import User
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.urls import path
from django.utils.crypto import salted_hmac
from django.utils.timezone import now
from rest_framework.decorators import api_view, permission_classes, throttle_classes
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import UserRateThrottle
from .api import LoginThrottle, lock
from .accounts import grants
from .models import Identity, Device, Session, Credential, Profile, Challenge, Event

contract = json.loads((settings.BASE_DIR/'cycle01.json').read_text(encoding='utf8'))
routes = []
public = {'challenges','customer/register','login','refresh','password/reset'}


class Reject(Exception):
    def __init__(self, code, status=422):
        self.code, self.status = code, status


def ensure(ok, code='INVALID', status=422):
    if not ok:
        raise Reject(code, status)


def phone(raw):
    value = re.sub(r'[ ()-]', '', raw.translate(str.maketrans('٠١٢٣٤٥٦٧٨٩','0123456789')))
    if value.startswith('09'):
        value = '+963' + value[1:]
    if value.startswith('00963'):
        value = '+' + value[2:]
    ensure(re.fullmatch(r'\+9639[0-9]{8}', value), 'INVALID_PHONE')
    return value


def digest(raw):
    return hashlib.sha256(raw.encode()).hexdigest()


def role(i):
    return 'manager' if i.user.is_superuser else i.user.profile.role


def profile(i):
    return dict(id=i.pk, identifier=i.phone, active=i.user.is_active, role=role(i), verified=i.verified)


def staff_view(i):
    data = profile(i)
    del data['verified']
    return dict(**data, authz_version=i.version)


def event(actor, action, target, reason=''):
    Event.objects.create(actor=actor, action=action, entity=target.__class__.__name__,
                         target=target.pk, reason=reason)


def password(value, user):
    ensure(len(value) >= 10 and len(value)<=128, 'WEAK_PASSWORD')
    try:
        validate_password(value, user)
    except ValidationError:
        raise Reject('WEAK_PASSWORD')
    user.set_password(value)


def create(number, secret, kind, active=True):
    ensure(not Identity.objects.filter(phone=number).exists(), 'IDENTIFIER_EXISTS', 409)
    user = User(username=number, is_active=active)
    password(secret, user)
    user.save()
    Profile.objects.create(user=user, role=kind)
    return Identity.objects.create(user=user, phone=number, verified=kind=='customer')


def issue(i, device):
    token, refresh = secrets.token_urlsafe(36), secrets.token_urlsafe(48)
    Session.objects.filter(credential__device=device).delete()
    access = Session.objects.create(user=i.user, digest=digest(token), expires=now()+timedelta(minutes=15))
    Credential.objects.create(device=device, access=access, refresh=digest(refresh),
                              deadline=now()+timedelta(days=7))
    device.save()
    return dict(access_token=token, refresh_token=refresh, expires_in=900)


def challenge(number, purpose):
    # No production provider configured. Tests inject a private, in-memory delivery function.
    sender = getattr(settings,'TEST_OTP_SENDER',None)
    ensure(settings.LOCAL and sender, 'OTP_UNAVAILABLE', 503)
    previous = Challenge.objects.filter(phone=number,purpose=purpose)
    ensure(not previous.filter(created__gt=now()-timedelta(seconds=60)).exists(),'RATE_LIMIT',429)
    previous.update(consumed=True)
    cid = uuid.uuid4()
    code = f'{secrets.randbelow(1000000):06d}'
    Challenge.objects.create(id=cid,phone=number,purpose=purpose,
        digest=salted_hmac(str(cid),code,algorithm='sha256').hexdigest())
    sender(number,code)
    return dict(challenge_id=cid,retry_after=60)


def authentication(action, d):
    number = phone(d['identifier']) if 'identifier' in d else None
    if action=='challenges':
        return challenge(number,d['purpose'])
    if action=='refresh':
        c = Credential.objects.filter(refresh=digest(d['refresh_token']),device_id=d['device_id'],
            deadline__gt=now(),device__revoked=None,access__user__is_active=True).first()
        ensure(c,'TOKEN_INVALID',401)
        return issue(c.device.owner,c.device)
    i = Identity.objects.select_related('user').filter(phone=number).first()
    if action=='login':
        from django.contrib.auth.hashers import make_password
        if not i:
            make_password(d['password'])
            raise Reject('INVALID_CREDENTIALS',401)
        ensure(i.user.check_password(d['password']) and i.user.is_active,'INVALID_CREDENTIALS',401)
        ensure((role(i)=='customer')==(d['app']=='customer'),'WRONG_APP',403)
        ensure(d['platform']=='android','ANDROID_ONLY')
        device, _ = Device.objects.get_or_create(id=d['device_id'],defaults={'owner':i,'app':d['app']})
        ensure(device.owner_id==i.pk and not device.revoked and device.app==d['app'],'DEVICE_REVOKED',403)
        if role(i)=='staff':
            ensure(not Device.objects.filter(owner=i,revoked=None).exclude(pk=device.pk).exists(),'DEVICE_LIMIT',403)
        event(i,'login',device)
        return dict(**issue(i,device),user=profile(i))
    register = action=='customer/register'
    c = Challenge.objects.filter(pk=d['challenge_id'],phone=number,consumed=False,attempts__lt=5,
        created__gt=now()-timedelta(minutes=5),purpose='register' if register else 'reset').first()
    ensure(c,'INVALID_CHALLENGE')
    if not secrets.compare_digest(c.digest,salted_hmac(str(c.pk),d['code'],algorithm='sha256').hexdigest()):
        c.attempts+=1
        c.save()
        return Reject('INVALID_CHALLENGE')
    c.consumed=True
    c.save()
    if register:
        if i:
            return Reject('IDENTIFIER_EXISTS',409)
        i=create(number,d['password'],'customer')
        event(i,'registered',i)
        return dict(user_id=i.pk)
    ensure(i and i.user.is_active,'INVALID_CHALLENGE')
    password(d['new_password'],i.user)
    i.user.save()
    Session.objects.filter(user=i.user).delete()
    event(i,'password.reset',i)
    return dict(reset=True)


def page(rows,q,render):
    if q.get('cursor'):
        rows=rows.filter(pk__gt=uuid.UUID(q['cursor']))
    data=list(rows.order_by('pk')[:51])
    result=dict(items=[{k:v for k,v in render(i).items() if v is not None} for i in data[:50]])
    if len(data)>50:
        result['next_cursor']=str(data[49].pk)
    return result


def run(route,request,d,pk):
    method=request.method
    action=route.removeprefix('/auth/')
    if action in public:
        return authentication(action,d)
    i=Identity.objects.filter(user=request.user,user__is_active=True).first()
    ensure(i and Session.objects.filter(pk=request.auth.pk,credential__device__revoked=None,
           expires__gt=now()).exists(),'TOKEN_INVALID',401)
    kind=role(i)
    q=request.query_params
    Device.objects.filter(pk=request.auth.credential.device_id).update(seen=now())
    if action=='me':
        codes=grants if kind=='manager' else i.user.profile.grants
        return dict(user=profile(i),grants=codes,authz_version=i.version,server_time=now())
    if action=='logout':
        ensure(Credential.objects.filter(access=request.auth,refresh=digest(d['refresh_token'])).exists(),'TOKEN_INVALID',401)
        request.auth.delete()
        event(i,'logout',i)
        return dict(revoked=True)
    if action=='password/change':
        ensure(i.user.check_password(d['current_password']),'INVALID_CREDENTIALS',403)
        password(d['new_password'],i.user)
        i.user.save()
        Session.objects.filter(user=i.user).delete()
        event(i,'password.change',i)
        return dict(changed=True)
    if route=='/support/diagnostics':
        ensure(kind=='support','DENIED',403)
        rid=q.get('request_id')
        if rid:
            ensure(Event.objects.filter(actor=i,request_id=uuid.UUID(rid)).exists(),'MISSING',404)
        return dict(status='ok',version='0.1.0',request_id=rid or uuid.uuid4())
    ensure(kind=='manager','DENIED',403)
    if route=='/devices':
        rows=Device.objects.all()
        if q.get('user_id'):
            rows=rows.filter(owner_id=uuid.UUID(q['user_id']))
        return page(rows,q,lambda a:dict(id=a.pk,user_id=a.owner_id,platform='android',
            revoked_at=a.revoked,last_seen_at=a.seen))
    if route.endswith('/revoke'):
        device=Device.objects.filter(pk=pk).first()
        ensure(device,'MISSING',404)
        device.revoked=now()
        device.save(update_fields=['revoked'])
        Session.objects.filter(credential__device=device).delete()
        event(i,'device.revoke',device,d['reason'])
        return dict(revoked=True)
    if route=='/audit-events':
        rows=Event.objects.all()
        for key,field in [('action','action'),('from','created__gte'),('to','created__lte')]:
            if q.get(key):
                rows=rows.filter(**{field:q[key]})
        return page(rows,q,lambda a:dict(id=a.pk,actor_id=a.actor_id,action=a.action,entity_type=a.entity,
            entity_id=a.target,request_id=a.request_id,at=a.created,reason=a.reason))
    rows=Identity.objects.filter(user__profile__role='staff',user__is_superuser=False)
    if route=='/staff':
        if method=='POST':
            target=create(phone(d['identifier']),d['initial_password'],'staff',d['active'])
            event(i,'staff.created',target)
            return dict(staff=staff_view(target))
        if 'active' in q:
            rows=rows.filter(user__is_active=q['active']=='true')
        return page(rows.filter(phone__icontains=q.get('q','')),q,staff_view)
    target=rows.filter(pk=pk).first()
    ensure(target,'MISSING',404)
    if method=='PATCH':
        target.user.is_active=d['active']
        target.user.save()
        if not d['active']:
            Session.objects.filter(user=target.user).delete()
        event(i,'staff.enabled' if d['active'] else 'staff.disabled',target)
        return dict(staff=staff_view(target))
    p=target.user.profile
    if method=='PUT':
        ensure(target.version==d['expected_version'],'VERSION_CONFLICT',409)
        ensure(all(isinstance(v,str) and v in grants for v in d['codes']),'INVALID_GRANT')
        p.grants=sorted(set(d['codes']))
        p.save()
        target.version+=1
        target.save()
        event(i,'grants.changed',target,d['reason'])
    return dict(grants=p.grants,authz_version=target.version)


def validate(spec,d):
    ensure(isinstance(d,dict) and set(spec['required'])<=set(d)<=set(spec['properties']))
    for name,value in d.items():
        field=spec['properties'][name]
        ensure(type(value)=={'string':str,'boolean':bool,'integer':int,'array':list}[field['type']])
        if isinstance(value,str):
            ensure(value.strip() and len(value)<=240)
        if field.get('format')=='uuid' or name in ('device_id','challenge_id'):
            uuid.UUID(value)
        if 'enum' in field:
            ensure(value in field['enum'])


def endpoint(route,operations):
    anonymous=route.removeprefix('/auth/') in public
    @extend_schema(exclude=True)
    @api_view([m.upper() for m in operations])
    @permission_classes([AllowAny if anonymous else IsAuthenticated])
    @throttle_classes([LoginThrottle if anonymous else UserRateThrottle])
    def view(request,pk=None):
        op=operations[request.method.lower()]
        try:
            d=request.data
            if 'requestBody' in op:
                validate(op['requestBody']['content']['application/json']['schema'],d)
            with transaction.atomic():
                if request.method!='GET':
                    lock()
                result=run(route,request,d,pk)
            if isinstance(result,Reject):
                raise result
            return Response(result,status=int(next(iter(op['responses']))))
        except (Reject,ValueError,ValidationError,IntegrityError) as e:
            failure=e if isinstance(e,Reject) else Reject('CONFLICT',409) if isinstance(e,IntegrityError) else Reject('INVALID')
            return Response(dict(code=failure.code,message=failure.code,request_id=uuid.uuid4()),status=failure.status)
    return path('api/v1'+route.replace('{id}','<uuid:pk>'),view)


routes=[endpoint(k,v) for k,v in contract['paths'].items()]
