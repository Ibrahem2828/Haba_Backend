from .ledger import pair
"""Inventory actions share the transaction boundary used by reservations and sales."""
from uuid import uuid4
from decimal import Decimal
from django.db.models import F,Sum
from .models import (Variant, Location, Lot, Movement, StockTransfer, StockCount, Minimum,
                     CostDecision, Quota, Device)
from .catalog import find,listing,uid,key,label
from .identity import ensure
from .inventory import move,available,threshold,locations
from .costing import cost_out,method,quantity,adjust,relocate
from .procurement import balance,site,root,dated


def transfer(request,d):
    src,dst=site(d['source_id']),site(d['destination_id'])
    ensure(src!=dst and d['lines'],'INVALID_TRANSFER')
    t=StockTransfer.objects.create(actor=request.user,source=root(src),destination=root(dst),lines=d['lines'])
    output=[]
    for row in d['lines']:
        v=find(Variant,row['variant_id'])
        n=quantity(row['qty'])
        ensure(available(v,src)>=n,'STOCK_UNAVAILABLE',409)
        relocate(v,src,dst,n)
        move(v,src,-n,request.user,'transfer','transfer',uid(t.pk))
        move(v,dst,n,request.user,'transfer','transfer',uid(t.pk))
        v.locations.add(root(dst))
        output.extend([balance(v,src),balance(v,dst)])
    return dict(transfer_id=uid(t.pk),balances=output)


def count_view(x):
    return dict(id=uid(x.pk),location_id=uid(x.location_id),scope=x.scope,
        status=x.status,version=x.version,started_at=x.created)


def counts(action,request,params,d):
    u,q=request.user,request.query_params
    if action=='counts':
        if request.method=='GET':
            rows=StockCount.objects.all()
            if q.get('status'):
                rows=rows.filter(status=q['status'])
            return listing(rows,q,count_view)
        loc=site(d['location_id'])
        snapshot={uid(v.pk):[getattr(v,loc),v.version] for v in Variant.objects.filter(active=True,product__archived=False)}
        x=StockCount.objects.create(actor=u,location=root(loc),snapshot=snapshot,scope=d.get('scope','partial'))
        return dict(count=count_view(x))
    x=find(StockCount,params['id'])
    if request.method=='GET':
        by_id={row['variant_id']:row for row in x.lines}
        return dict(count=count_view(x),lines=[dict(variant_id=k,expected_qty=n,snapshot_version=version,
            **{a:b for a,b in by_id.get(k,{}).items() if a in ('counted_qty','reason')})
            for k,(n,version) in x.snapshot.items()])
    ensure(x.version==d['expected_version'],'VERSION_CONFLICT',409)
    ensure(x.status==('submitted' if action=='decision' else 'draft'),'STATE_CONFLICT',409)
    x.version+=1
    result={}
    if action=='lines':
        ids=set()
        for row in d['lines']:
            k=row['variant_id']
            ensure(k not in ids and k in x.snapshot and 0<=row['counted_qty']<=1000000,'INVALID_LINE')
            ids.add(k)
            if row['counted_qty']!=x.snapshot[k][0]:
                label(row.get('reason',''),240)
        x.lines=d['lines']
    elif action=='submit':
        ensure(x.lines and (x.scope=='partial' or len(x.lines)==len(x.snapshot)),'INCOMPLETE')
        x.status='submitted'
    else:
        x.decision=dict(actor=u.pk,reason=label(d['reason'],240))
        x.status='approved' if d['approve'] else 'rejected'
        result['balances']=[]
        loc=site(uid(x.location_id))
        for row in x.lines if d['approve'] else []:
            k=row['variant_id']
            v=find(Variant,k)
            expected,snapshot=x.snapshot[k]
            ensure(getattr(v,loc)==expected and v.version==snapshot,'STALE_COUNT',409)
            delta=row['counted_qty']-expected
            ensure(available(v,loc)+delta>=0,'PROTECTED_STOCK',409)
            if delta<0:
                parts,_=cost_out(v,loc,-delta,adjustment=True)
                pair(u,f'count:{x.pk}:{v.pk}','damage','inventory',sum(q*c for _,q,c in parts),row['reason'])
            if delta>0:
                ensure(row.get('lot_id'),'LOT_REQUIRED',409)
                lot=find(Lot,row['lot_id'])
                ensure(lot.site==loc and lot.variant_id==v.pk,'INVALID_LOT')
                pair(u,f'count:{x.pk}:{v.pk}','inventory','gain',lot.cost*delta,row['reason'])
                adjust(v,lot.cost*delta)
                lot.remaining+=delta
                lot.save()
            if delta:
                move(v,loc,delta,u,row['reason'],'count',uid(x.pk))
            result['balances'].append(balance(v,loc))
    x.save()
    return dict(count=count_view(x),**result)


def quota_view(x):
    return dict(id=uid(x.pk),device_id=x.device_id,variant_id=uid(x.variant_id),location_id=uid(x.location_id),
        allocated_qty=x.qty,consumed_qty=x.used,status='active' if x.active else 'reconciled',price_version=x.price_version)


def allocations(action,request,params,d):
    u,q=request.user,request.query_params
    if action=='allocations':
        if request.method=='GET':
            rows=Quota.objects.all()
            from .api import allowed
            if not allowed(u,'allocate'):
                ensure(request.auth,'DEVICE_REQUIRED',403)
                rows=rows.filter(device_id=request.auth.credential.device_id)
            if q.get('device_id'):
                rows=rows.filter(device_id=q['device_id'])
            if q.get('status'):
                rows=rows.filter(active=q['status']=='active')
            return listing(rows,q,quota_view)
        v=find(Variant,d['variant_id'])
        loc=site(d['location_id'])
        n=quantity(d['qty'])
        device=Device.objects.filter(pk=d['device_id'],app='staff',revoked=None,
            owner__user__is_active=True,owner__user__profile__role__in=['staff','manager']).first()
        ensure(device and v.active and not v.product.archived,'INVALID_DEVICE_OR_ITEM')
        ensure(n<=available(v,loc),'STOCK_UNAVAILABLE',409)
        x=Quota.objects.create(actor=u,variant=v,device=device,location=root(loc),qty=n,
            price_version=v.version,price=v.price)
    else:
        x=find(Quota,params['id'])
        v=x.variant
        loc=site(uid(x.location_id))
        ensure(x.active,'CLOSED',409)
        if action=='ack':
            ensure(request.auth and request.auth.credential.device_id==x.device_id,'DEVICE_REQUIRED',403)
            from .models import SyncReview
            ensure(not SyncReview.objects.filter(device=x.device,resolved=None).exists(),'OFFLINE_UNSETTLED',409)
            if not x.ack:
                x.ack=uuid4()
                x.save()
            return dict(device_ack_id=x.ack)
        ensure(x.ack and str(x.ack)==d.get('device_ack_id'),'OFFLINE_UNSETTLED',409)
        x.active=False
        x.resolution={'reason':label(d['reason'],240),'actor':u.pk}
        x.save()
    v.version+=1
    v.save(update_fields=['version'])
    threshold(v,loc)
    return dict(allocation=quota_view(x))


def process(route,request,params,d):
    q,u=request.query_params,request.user
    action=route.split('/')[-1]
    if '/counts' in route:
        return counts(action,request,params,d)
    if '/allocations' in route:
        return allocations(action,request,params,d)
    if action=='cost-policy':
        if request.method=='PUT':
            if method()=='average' and d['method']!='average':
                for v in Variant.objects.exclude(pool=None):
                    ensure(v.pool==sum(l.cost*l.remaining for l in v.lot_set.all()),'SETTLE_VALUE_FIRST',409)
            ensure(not Quota.objects.filter(active=True).exists(),'OFFLINE_UNSETTLED',409)
            CostDecision.objects.create(actor=u,reason=label(d['reason'],240),method=d['method'])
        return dict(method=method())
    if action=='lots':
        rows=Lot.objects.all()
        if 'variant_id' in q:
            rows=rows.filter(variant_id=key(q['variant_id']))
        return listing(rows,q,lambda l:dict(id=uid(l.pk),variant_id=uid(l.variant_id),location_id=uid(root(l.site).pk),
            remaining=l.remaining,cost=str(l.cost),origin=uid(l.origin or l.pk),purchase_id=uid(l.purchase_id)))
    if action=='transfers':
        if request.method=='POST':
            return transfer(request,d)
        return listing(dated(StockTransfer.objects.all(),q),q,lambda t:dict(id=uid(t.pk),
            source_id=uid(t.source_id),destination_id=uid(t.destination_id),at=t.created,lines=t.lines))
    if '/thresholds' in route:
        if request.method=='GET':
            return listing(Minimum.objects.all(),q,lambda r:dict(variant_id=uid(r.variant_id),
                location_id=uid(r.location_id),min_qty=r.qty))
        v=find(Variant,params['variant_id'])
        loc=site(params['location_id'])
        ensure(0<=d['min_qty']<=1000000)
        Minimum.objects.update_or_create(variant=v,location=root(loc),defaults={'qty':d['min_qty']})
        threshold(v,loc)
        return dict(min_qty=d['min_qty'])
    if action=='balances':
        rows=Variant.objects.all()
        if q.get('variant_id'):
            rows=rows.filter(pk=key(q['variant_id']))
        result=listing(rows,q,lambda v:v)
        locs=[site(q['location_id'])] if q.get('location_id') else locations
        result['items']=[balance(v,l) for v in result['items'] for l in locs]
        return result
    rows=dated(Movement.objects.all(),q)
    if q.get('variant_id'):
        rows=rows.filter(variant_id=key(q['variant_id']))
    if q.get('location_id'):
        rows=rows.filter(location=site(q['location_id']))
    if q.get('kind'):
        rows=rows.filter(kind=q['kind'])
    return listing(rows,q,lambda x:dict(id=uid(x.pk),variant_id=uid(x.variant_id),location_id=uid(root(x.location).pk),
        delta=x.delta,kind=x.kind,source_type=x.kind,source_id=x.source or uid(x.pk),
        at=x.created,actor_id=x.actor.identity.pk if hasattr(x.actor,'identity') else uid(x.actor_id)))
