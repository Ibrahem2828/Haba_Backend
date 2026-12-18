from datetime import timedelta
from django.utils.timezone import now
from django.conf import settings
from .api import *
from .accounts import notify,managers
from .inventory import allocate,threshold
from .models import Hold,Variant,Request

def state(h):
    if h.status=='active' and h.expires<=now():return 'expired'
    return h.status

def expire():
    with transaction.atomic():
        lock()
        for h in Hold.objects.filter(status='active',expires__lte=now()):
            h.status='expired'
            h.save()
            threshold(h.variant,h.location)
            notify(h.customer,'expired',h.pk)
            if h.amount:managers('deposit_review',h.pk)

def brief(h):
    return dict(id=h.pk,variantId=h.variant_id,mode=h.mode,status=state(h),expiresAt=h.expires,serverTime=now())

@endpoint('reservations','customer',form('Reserve',variantId=num(),mode=choice('free','deposit')))
def reserve(u,d):
    v=get(Variant,pk=d['variantId'],active=True,product__category__active=True,product__published=True,product__archived=False)
    loc=allocate(v)
    free=d['mode']=='free'
    previous=Hold.objects.filter(customer=u,variant__product=v.product,mode='free')
    if free:
        if settings.FREE_SCOPE=='variant':previous=previous.filter(variant=v)
        for old in previous:
            if state(old)=='expired':
                require(old.variant_id!=v.pk,'DEPOSIT_REQUIRED')
                require(settings.FREE_SCOPE=='variant','DEPOSIT_REQUIRED' if settings.FREE_SCOPE=='product' else 'SCOPE_REVIEW')
    else:require(settings.DEPOSIT_POLICY=='manual','DEPOSIT_POLICY_REQUIRED')
    h=Hold.objects.create(customer=u,variant=v,mode=d['mode'],status='active' if free else 'pending',
        location=loc if free else '',expires=now()+timedelta(hours=2) if free else None)
    if free:threshold(v,loc)
    managers('reservation',h.pk)
    notify(u,h.status,h.pk)
    return brief(h)

@endpoint('me/reservations','customer')
def my_holds(u,q):return listing(Hold.objects.filter(customer=u),q,brief)

@endpoint('staff/reservations','staff')
def holds(u,q):
    return listing(Hold.objects.all(),q,lambda h:dict(**brief(h),customerId=h.customer_id,location=h.location))

@endpoint('staff/reservations/<int:pk>/confirm','deposit',form('ConfirmDeposit',reference=text(100),amount=money()))
def confirm(u,d,pk):
    h=get(Hold,pk=pk)
    require(state(h)=='pending' and d['amount']>0,'INVALID_DEPOSIT')
    try:
        h.location=allocate(h.variant)
    except ConflictError:
        h.status='deposit_review'
        managers('deposit_review',pk)
        h.reference=d['reference']
        h.amount=d['amount']
        h.confirmed_at=now()
        h.confirmed_by=u
        h.save()
        notify(h.customer,h.status,pk)
        return brief(h)
    h.confirmed_at=now()
    h.expires=h.confirmed_at+timedelta(hours=48)
    h.confirmed_by=u
    h.amount=d['amount']
    h.reference=d['reference']
    h.status='active'
    h.save()
    threshold(h.variant,h.location)
    notify(h.customer,'active',pk)
    return brief(h)

@endpoint('staff/reservations/<int:pk>/cancel','deposit',form('Cancellation',reason=text()))
def cancel(u,d,pk):
    h=get(Hold,pk=pk)
    require(state(h) in ('pending','active') and not h.amount,'MANUAL_REVIEW')
    h.status='cancelled'
    h.save()
    if h.location:threshold(h.variant,h.location)
    notify(h.customer,h.status,pk)
    return dict(**brief(h),reason=d['reason'])

@endpoint('product-requests','customer',form('ProductRequest',variantId=num(required=False),description=text(1000),
    size=text(40,required=False),color=text(60,required=False),fabric=text(80,required=False),quantity=num(),image=s.URLField(required=False)))
def request_product(u,d):
    if 'variantId' in d:get(Variant,pk=d['variantId'],active=True,product__category__active=True,product__published=True,product__archived=False)
    r=Request.objects.create(customer=u,details=d)
    managers('request',r.pk)
    return dict(id=r.pk,status=r.status)

def details(r):return dict(id=r.pk,status=r.status,details=r.details,created=r.created)

@endpoint('me/requests','customer')
def my_requests(u,q):return listing(Request.objects.filter(customer=u),q,details)

@endpoint('staff/requests','requests')
def requests(u,q):return listing(Request.objects.all(),q,lambda r:dict(**details(r),customerId=r.customer_id))

@endpoint('staff/requests/<int:pk>/status','requests',form('RequestStatus',status=choice('review','sourcing','unavailable','available','closed','cancelled')))
def change_status(u,d,pk):
    r=get(Request,pk=pk)
    transitions={'new':['review','cancelled'],'review':['sourcing','available','unavailable','cancelled'],
        'sourcing':['available','unavailable','cancelled'],'available':['closed','cancelled'],'unavailable':['closed','cancelled']}
    require(d['status'] in transitions.get(r.status,[]),'INVALID_TRANSITION')
    r.status=d['status']
    r.save()
    notify(r.customer,'request_'+r.status,pk)
    return details(r)
