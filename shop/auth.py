from hashlib import sha256
from django.utils.timezone import now
from rest_framework.authentication import BaseAuthentication
from rest_framework.exceptions import AuthenticationFailed
from drf_spectacular.extensions import OpenApiAuthenticationExtension
from .models import Session

class Bearer(BaseAuthentication):
    def authenticate_header(self,request):
        return 'Bearer'
    def authenticate(self,request):
        header=request.headers.get('Authorization')
        if not header:
            return None
        parts=header.split()
        if len(parts)!=2 or parts[0]!='Bearer':
            raise AuthenticationFailed()
        session=Session.objects.select_related('user').filter(digest=sha256(parts[1].encode()).hexdigest(),
            credential__device__revoked=None, expires__gt=now(),user__is_active=True).first()
        if not session:
            raise AuthenticationFailed()
        return session.user,session

class Scheme(OpenApiAuthenticationExtension):
    target_class='shop.auth.Bearer'
    name='bearerAuth'
    def get_security_definition(self,auto_schema):
        return {'type':'http','scheme':'bearer'}
