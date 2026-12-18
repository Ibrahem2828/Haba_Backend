"""Cycle 04 API, including replay-safe per-device sales."""
from datetime import timedelta
import json
import re
import uuid
from django.conf import settings
from django.core import signing
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.urls import path
from django.utils.dateparse import parse_datetime
from django.utils.timezone import now
from drf_spectacular.utils import extend_schema
from jsonschema import Draft202012Validator, FormatChecker
from rest_framework.decorators import api_view
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response
from .accounts import grants, managers
from .api import allowed, clean, lock
from .catalog import authorize, find, label, listing, uid, variant
from .costing import method
from .errors import ConflictError
from .identity import ensure, Reject
from .models import Journal, Quota, Receipt, Session, SyncReview, Till, Variant
from .register import drawer, rules, pricing, quote, post, hash_data, history, limit, manager, details
from .stock import quota_view

contract=json.loads((settings.BASE_DIR/'cycle04.json').read_text(encoding='utf8'))


def snapshot(request):
    u=request.user
    ensure(request.auth,'DEVICE_REQUIRED',403)
    d=request.auth.credential.device
    t=Till.objects.filter(singleton=True).first()
    allocations=[]
    if method()!='manual' and t and allowed(u,'sync') and allowed(u,'sale'):
        for x in Quota.objects.filter(device=d,active=True,ack=None,variant__active=True):
            if x.location.kind=='warehouse' and not allowed(u,'warehouse_sale'):
                continue
            if not x.lease:
                x.lease=dict(until=(x.created+timedelta(hours=24)).isoformat(),cap=str(limit(u)))
                x.save(update_fields=['lease'])
            allocations.append(dict(**quota_view(x),expires_at=x.lease['until'],price=str(x.price),discount_limit=x.lease['cap']))
    return dict(cursor=str(uuid.uuid4()),server_time=now(),grants=grants if manager(u) else u.profile.grants,
        authz_version=u.identity.version,variants=[variant(x) for x in Variant.objects.filter(active=True,product__archived=False)],
        allocations=allocations,tombstones=[],till_id=uid(t.pk) if t else '',discount_limit=str(limit(u)))


def conflict_view(c):
    result=dict(id=uid(c.pk),operation_id=c.operation,reason_code=c.error,status='resolved' if c.resolved else 'open')
    if c.resolved:
        result.update(resolved_at=c.resolved,resolution=c.decision['resolution'])
    return result


def sync(request,d):
    u=request.user
    ensure(request.auth and str(request.auth.credential.device_id)==d['device_id'],'DEVICE_REQUIRED',403)
    ensure(0<len(d['operations'])<=30)
    device=request.auth.credential.device
    results=[]
    for op in d['operations']:
        operation=op['operation_id']
        fp=hash_data([d['device_id'],op])
        old=SyncReview.objects.filter(operation=operation).first()
        out=dict(operation_id=operation)
        if old:
            if old.fingerprint!=fp:
                out.update(status='rejected',code='IDEMPOTENCY_CONFLICT')
            else:
                out.update(status='conflict',code=old.error)
        else:
            try:
                with transaction.atomic():
                    if not Receipt.objects.filter(operation=operation).exists():
                        ensure(allowed(u,'sale') and allowed(u,'sync') and u.identity.version==op['authz_version'],
                               'AUTH_CHANGED',403)
                    result=post(u,dict(op['payload'],operation_id=operation),device,parse_datetime(op['client_at']),fp)
                out.update(status='accepted',sale_id=result['sale']['id'],invoice=result['invoice'])
            except (Reject,ConflictError,PermissionDenied,IntegrityError) as e:
                code=e.code if isinstance(e,Reject) else 'REVIEW_REQUIRED'
                if code=='IDEMPOTENCY_CONFLICT':
                    out.update(status='rejected',code=code)
                else:
                    c=SyncReview.objects.create(operation=operation,device=device,fingerprint=fp,payload=op,error=code)
                    managers('sale_conflict',c.pk)
                    out.update(status='conflict',code=code)
        results.append(out)
    return dict(results=results)


def execute(route,request,pk,d):
    u=request.user
    if route.startswith('/till'):
        return drawer(u,route,d)
    if route=='/discounts':
        return rules(u,d)
    if route=='/pricing/preview':
        return pricing(d)
    if route=='/sales/quote':
        return quote(u,d)
    if route=='/sales' and request.method=='POST':
        ensure(not SyncReview.objects.filter(operation=d['operation_id']).exists(),'IDEMPOTENCY_CONFLICT',409)
        return post(u,d)
    if route=='/invoices/check':
        try:
            number=signing.Signer(salt='receipt-v1').unsign(d['proof'])
        except signing.BadSignature:
            raise Reject('INVALID_PROOF')
        ensure(Receipt.objects.filter(number=number).exists(),'MISSING',404)
        return dict(number=number,verified=True)
    if route=='/sync/pull':
        return snapshot(request)
    if route=='/sync/push':
        return sync(request,d)
    if route=='/sync/conflicts':
        rows=SyncReview.objects.all()
        if 'status' in request.query_params:
            rows=rows.filter(resolved__isnull=request.query_params['status']=='open')
        return listing(rows,request.query_params,conflict_view)
    if route.endswith('/resolve'):
        x=find(SyncReview,pk)
        ensure(not x.resolved,'CLOSED',409)
        x.resolved=now()
        x.decision=dict(actor=u.pk,reason=label(d['reason'],240),resolution=label(d['resolution'],240))
        x.save()
        return dict(conflict=conflict_view(x))
    return history(u,request.query_params,route,pk)


def endpoint(route,operations):
    @extend_schema(exclude=True)
    @api_view([m.upper() for m in operations])
    def view(request,pk=None):
        verb=request.method.lower()
        spec=operations[verb]
        status=int(next(iter(spec['responses'])))
        try:
            u=request.user
            with transaction.atomic():
                if verb!='get' or route=='/sync/pull':
                    lock()
                if request.auth:
                    ensure(Session.objects.filter(pk=request.auth.pk,user__is_active=True,expires__gt=now()).exists(),'AUTH',401)
                authorize(u,'staff')
                if route.startswith('/sync/conflicts') or route=='/discounts':
                    authorize(u,'manager')
                elif route.startswith('/till/'):
                    authorize(u,'cashbox')
                elif route=='/pricing/preview':
                    authorize(u,'price')
                    authorize(u,'cost')
                elif not route.startswith('/sync/'):
                    authorize(u,'sale')
                    if route.endswith('/pdf'):
                        authorize(u,'export')
                if verb=='get':
                    result=execute(route,request,pk,{})
                    return Response(result) if isinstance(result,dict) else result
                d=request.data
                schema=dict(spec['requestBody']['content']['application/json']['schema'],components=contract['components'])
                ensure(Draft202012Validator(schema,format_checker=FormatChecker()).is_valid(d),'INVALID_FIELDS')
                token=request.headers.get('Idempotency-Key','')
                ensure(re.fullmatch(r'[A-Za-z0-9._:-]{8,100}',token),'IDEMPOTENCY_REQUIRED')
                if route=='/sales':
                    ensure(token==d['operation_id'],'KEY_MISMATCH')
                if route in ('/sync/push','/sales/quote','/pricing/preview','/invoices/check'):
                    return Response(execute(route,request,pk,d))
                fp=hash_data([request.path,verb,d])
                old=Journal.objects.filter(actor=u,key=token).first()
                if old:
                    ensure(old.fingerprint==fp,'IDEMPOTENCY_CONFLICT',409)
                    return Response(old.result,status=status)
                result=clean(execute(route,request,pk,d))
                Journal.objects.create(actor=u,key=token,fingerprint=fp,route=request.path,result=result)
                return Response(result,status=status)
        except (Reject,IntegrityError,ValueError,TypeError,ValidationError) as e:
            failure=e if isinstance(e,Reject) else Reject('DUPLICATE',409) if isinstance(e,IntegrityError) else Reject('INVALID')
            return Response(dict(code=failure.code,message=failure.code,request_id=uuid.uuid4()),status=failure.status)
    return path('api/v1'+route.replace('{id}','<uuid:pk>'),view)


routes=[endpoint(k,v) for k,v in contract['paths'].items()]
