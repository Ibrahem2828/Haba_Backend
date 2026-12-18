from .contracts import responses
from decimal import Decimal
import json, hashlib, re
from django.db import transaction, connection, IntegrityError
from django.shortcuts import get_object_or_404 as get
from django.urls import path
from django.core.serializers.json import DjangoJSONEncoder
from rest_framework import serializers as s
from rest_framework.decorators import api_view,permission_classes,throttle_classes
from rest_framework.permissions import AllowAny,IsAuthenticated
from rest_framework.exceptions import PermissionDenied,ValidationError
from rest_framework.response import Response
from rest_framework.throttling import AnonRateThrottle,UserRateThrottle
from drf_spectacular.utils import extend_schema,OpenApiParameter
from .models import Journal,Profile
from .errors import ConflictError

routes=[]
class LoginThrottle(AnonRateThrottle):
    scope='login'

class Strict(s.Serializer):
    def to_internal_value(self,data):
        if not isinstance(data,dict) or set(data)-set(self.fields):
            raise ValidationError({'non_field_errors':['Unexpected fields']})
        return super().to_internal_value(data)

def form(label,**fields):
    return type(label,(Strict,),fields)

def text(n=120,**kw): return s.CharField(max_length=n,**kw)
def num(**kw): return s.IntegerField(min_value=1,max_value=2147483647,**kw)
def money(**kw): return s.DecimalField(max_digits=14,decimal_places=2,min_value=Decimal(0),**kw)
def choice(*values,**kw):return s.ChoiceField(choices=values,**kw)
def clean(obj):return json.loads(json.dumps(obj,cls=DjangoJSONEncoder))
def require(condition,code):
    if not condition:raise ConflictError(code)

def allowed(user,grant):
    if user.is_superuser:return grant!='customer'
    profile=Profile.objects.filter(user=user).first()
    if not profile:return False
    if grant=='customer':return profile.role=='customer'
    return profile.role=='manager' or (profile.role=='staff' and (grant=='staff' or grant in profile.grants))

def check(user,grant):
    if grant and not allowed(user,grant):raise PermissionDenied()

def lock():
    # One store: serialize mutations, including expiry and offline replay.
    if connection.vendor=='postgresql':
        with connection.cursor() as c:c.execute('SELECT pg_advisory_xact_lock(824617)')

def endpoint(route,grant=None,body=None,public=False,tracked=True):
    def wrap(fn):
        write=body is not None
        audit=write and tracked
        params=[OpenApiParameter('Idempotency-Key',str,'header',required=True)] if audit else []
        if not write and fn.__name__ in ('catalog','inventory'):
            params.extend(OpenApiParameter(k,str,'query') for k in ('q','categoryId','minPrice','maxPrice','color','size','fabric','cursor'))
        if fn.__name__=='report':
            params.extend(OpenApiParameter(k,str,'query') for k in ('from','to','productId','categoryId'))
        @extend_schema(operation_id=fn.__name__,request=body,responses=responses(fn.__name__),parameters=params)
        @api_view(['POST' if write else 'GET'])
        @permission_classes([AllowAny if public else IsAuthenticated])
        @throttle_classes([LoginThrottle] if public and write else [AnonRateThrottle,UserRateThrottle])
        def view(request,**kwargs):
            user=request.user
            if not write:
                check(user,grant)
                result=fn(user,request.query_params,**kwargs)
                from django.http import HttpResponse
                if isinstance(result,HttpResponse):return result
                return Response(clean(result))
            ser=body(data=request.data)
            ser.is_valid(raise_exception=True)
            data=ser.validated_data
            if not tracked:
                return Response(clean(fn(request,data,**kwargs)))
            key=request.headers.get('Idempotency-Key','')
            if not re.fullmatch('[a-zA-Z0-9._:-]{8,100}',key):raise ValidationError('Idempotency-Key')
            fingerprint=hashlib.sha256(json.dumps([request.path,request.data],sort_keys=True).encode()).hexdigest()
            try:
                with transaction.atomic():
                    lock()
                    if request.auth and not type(request.auth).objects.filter(pk=request.auth.pk,user__is_active=True).exists():raise PermissionDenied()
                    check(user,grant)
                    old=Journal.objects.filter(actor=user,key=key).first()
                    if old:
                        require(old.fingerprint==fingerprint,'KEY_REUSED')
                        return Response(old.result)
                    result=clean(fn(user,data,**kwargs))
                    Journal.objects.create(actor=user,key=key,fingerprint=fingerprint,route=request.path,result=result)
                    return Response(result)
            except IntegrityError:
                raise ConflictError('CONSTRAINT_CONFLICT')
        prefix='api/v1/' if route.startswith('me/notifications') else 'v1/'
        routes.append(path(prefix+route,view,name=fn.__name__))
        return view
    return wrap

def listing(qs,q,render):
    cursor=q.get('cursor','0')
    if not re.fullmatch('[0-9]{1,18}',cursor):raise ValidationError('cursor')
    if int(cursor):qs=qs.filter(pk__lt=int(cursor))
    rows=list(qs.order_by('-pk')[:51])
    return dict(items=[render(i) for i in rows[:50]],nextCursor=rows[49].pk if len(rows)>50 else None)



