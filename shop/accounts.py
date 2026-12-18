import secrets
from datetime import timedelta
from django.contrib.auth import authenticate
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as BadPassword
from django.utils.timezone import now
from rest_framework.exceptions import AuthenticationFailed
from .api import *
from .models import User,Session,Notice

credentials=form('Credentials',username=s.RegexField(r'^[a-zA-Z0-9_.@+-]{3,100}$'),password=text(128,trim_whitespace=False,write_only=True))
grants=['catalog','inventory','purchase','sale','discount','deposit','credit','returns','finance','link','requests','sync']

@endpoint('register',body=credentials,public=True,tracked=False)
def register(request,d):
    try:
        validate_password(d['password'],User(username=d['username']))
        with transaction.atomic():
            user=User.objects.create_user(**d)
            Profile.objects.create(user=user)
            return dict(id=user.pk)
    except BadPassword as e:raise ValidationError({'password':e.messages})
    except IntegrityError:raise ConflictError('USERNAME_UNAVAILABLE')

@endpoint('login',body=credentials,public=True,tracked=False)
def login(request,d):
    user=authenticate(**d)
    if not user:raise AuthenticationFailed()
    token=secrets.token_urlsafe(40)
    expires=now()+timedelta(hours=12)
    Session.objects.create(user=user,digest=hashlib.sha256(token.encode()).hexdigest(),expires=expires)
    return dict(token=token,expiresAt=expires,**identity(user,{}))

@endpoint('logout',body=form('Logout'),tracked=False)
def logout(request,d):
    request.auth.delete()
    return dict(ok=True)

def identity(user,q):
    if user.is_superuser:return dict(id=user.pk,role='manager',grants=grants)
    p=get(Profile,user=user)
    return dict(id=user.pk,role=p.role,grants=p.grants,news=p.news)
endpoint('me')(identity)

@endpoint('staff/permissions','manager',form('Access',userId=num(),role=choice('staff','support','customer'),grants=s.ListField(child=choice(*grants)),active=s.BooleanField()))
def permissions(u,d):
    p=get(Profile,user_id=d['userId'],user__is_superuser=False)
    require(p.role!='manager' and (d['role']=='staff' or not d['grants']),'INVALID_ROLE')
    p.role=d['role']
    p.grants=d['grants']
    p.save()
    p.user.is_active=d['active']
    p.user.save(update_fields=['is_active'])
    Session.objects.filter(user=p.user).delete()
    return dict(id=p.user_id,role=p.role,grants=p.grants,active=d['active'])

@endpoint('me/preferences','customer',form('Preferences',news=s.BooleanField()))
def preferences(u,d):
    Profile.objects.filter(user=u).update(**d)
    return d

@endpoint('me/notifications')
def notifications(u,q):
    return listing(Notice.objects.filter(user=u),q,lambda n:dict(id=n.pk,event=n.event,target=n.target,seen=n.seen,created=n.created))

@endpoint('me/notifications/<int:pk>/read',body=form('MarkRead'))
def read_notice(u,d,pk):
    n=get(Notice,user=u,pk=pk)
    n.seen=True
    n.save()
    return dict(id=pk)

def notify(user,event,target):
    Notice.objects.create(user=user,event=event,target=target)

def managers(event,target):
    for user in User.objects.filter(is_superuser=True,is_active=True):notify(user,event,target)
