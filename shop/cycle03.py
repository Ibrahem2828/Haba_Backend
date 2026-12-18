import hashlib
import json
import re
import uuid
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import IntegrityError,transaction
from django.urls import path
from drf_spectacular.utils import extend_schema
from jsonschema import Draft202012Validator,FormatChecker
from rest_framework.decorators import api_view,parser_classes
from rest_framework.parsers import JSONParser,MultiPartParser
from rest_framework.response import Response
from . import procurement,stock
from .models import Journal,Session
from .identity import ensure,Reject
from .api import lock,clean
from .catalog import authorize

contract=json.loads((settings.BASE_DIR/'cycle03.json').read_text(encoding='utf8'))
routes=[]


def permission(route,user,method):
    authorize(user,'staff')
    if route.startswith('/suppliers'):
        authorize(user,'purchase')
        authorize(user,'cost')
    elif route.startswith('/purchases'):
        authorize(user,'purchase')
        authorize(user,'cost')
        if route.endswith('/receipts'):
            authorize(user,'receive')
        if route.endswith(('/payments','/returns')):
            authorize(user,'finance')
        if route.endswith('/returns'):
            authorize(user,'transfer')
    elif 'allocations' in route:
        if not route.endswith('/ack') and method!='GET':
            authorize(user,'allocate')
    elif 'counts' in route:
        authorize(user,'inventory')
        if route.endswith('/decision'):
            authorize(user,'adjust')
    elif 'thresholds' in route:
        authorize(user,'inventory')
    elif route.endswith('/transfers') and method=='POST':
        authorize(user,'transfer')
    elif route.endswith('/cost-policy'):
        authorize(user,'manager')
    elif route.endswith('/lots'):
        authorize(user,'cost')


def endpoint(route,operations):
    @extend_schema(exclude=True)
    @api_view([m.upper() for m in operations])
    @parser_classes([JSONParser,MultiPartParser])
    def view(request,**params):
        method=request.method.lower()
        spec=operations[method]
        status=int(next(iter(spec['responses'])))
        processor=stock.process if route.startswith('/inventory/') else procurement.process
        try:
            if method=='get':
                permission(route,request.user,'GET')
                value=processor(route,request,params,{})
                return Response(value) if isinstance(value,dict) else value
            d=request.data
            token=request.headers.get('Idempotency-Key','')
            ensure(re.fullmatch(r'[A-Za-z0-9._:-]{8,100}',token),'IDEMPOTENCY_REQUIRED')
            if route.endswith(('/attachment','/import')):
                ensure(request.FILES,'FILE_REQUIRED')
            else:
                ensure(not request.FILES,'UNEXPECTED_FILE')
            if request.FILES:
                upload=request.FILES.get('file')
                ensure(upload and upload.size<=5242880,'SIZE',413)
                raw=upload.read()
                upload.seek(0)
            else:
                schemas=spec.get('requestBody',{}).get('content',{})
                if 'application/json' in schemas:
                    schema=dict(schemas['application/json']['schema'],components=contract['components'])
                    ensure(Draft202012Validator(schema,format_checker=FormatChecker()).is_valid(d),'INVALID_FIELDS')
                else:
                    ensure(not d,'INVALID_FIELDS')
                raw=json.dumps(d,sort_keys=True).encode()
            fingerprint=hashlib.sha256((method+request.path).encode()+b'\0'+raw).hexdigest()
            with transaction.atomic():
                lock()
                if request.auth:
                    ensure(Session.objects.filter(pk=request.auth.pk,user__is_active=True).exists(),'TOKEN_INVALID',401)
                permission(route,request.user,request.method)
                if route.endswith('/ack'):
                    from .catalog import find
                    from .models import Quota
                    ensure(request.auth and find(Quota,params['id']).device_id==request.auth.credential.device_id,'DEVICE_REQUIRED',403)
                old=Journal.objects.filter(actor=request.user,key=token).first()
                if old:
                    ensure(old.fingerprint==fingerprint,'IDEMPOTENCY_CONFLICT',409)
                    return Response(old.result,status=status)
                result=clean(processor(route,request,params,d))
                Journal.objects.create(actor=request.user,key=token,fingerprint=fingerprint,route=request.path,result=result)
                return Response(result,status=status)
        except (Reject,IntegrityError,ValueError,TypeError,ValidationError) as e:
            failure=e if isinstance(e,Reject) else Reject('DUPLICATE',409) if isinstance(e,IntegrityError) else Reject('INVALID')
            return Response(dict(code=failure.code,message=failure.code,request_id=uuid.uuid4()),status=failure.status)
    return path('api/v1'+re.sub(r'{(\w+)}',r'<uuid:\1>',route),view)


routes=[endpoint(k,v) for k,v in contract['paths'].items()]
