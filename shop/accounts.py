from .api import endpoint,form,s,listing,get
from .models import User,Notice,Profile
grants=['export','warehouse_sale','cashbox','receive','adjust','transfer','allocate','cost','publish','price','history','catalog','inventory','purchase','sale','discount','deposit','credit','returns','finance','link','requests','sync']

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
    for user in User.objects.filter(profile__role="manager",is_active=True):notify(user,event,target)
