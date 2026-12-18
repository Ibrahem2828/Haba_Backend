from .ledger import pair
"""One shared register, retail pricing and immutable receipts."""
from datetime import timedelta
from decimal import Decimal as D, ROUND_HALF_UP
import hashlib
import json
import uuid
from django.core import signing
from django.db.models import Sum
from django.utils.timezone import localdate, now
from .api import allowed, clean
from .catalog import uid, key, label, find, authorize, listing
from .identity import ensure
from .inventory import move, available
from .procurement import root, site, dated
from .costing import cents, money, split, quantity, cost_out
from .models import (User,Identity,Till,Receipt,Tender,DiscountRule,Invoice,Line,Payment,
                     Variant,Quota)


def hash_data(data):
    return hashlib.sha256(json.dumps(data,sort_keys=True).encode()).hexdigest()


def manager(u):
    return allowed(u,'manager')


def limit(u):
    if manager(u):
        return D('100')
    if not allowed(u,'discount'):
        return D(0)
    return DiscountRule.objects.filter(employee=u.identity).order_by('-pk').values_list('percent',flat=True).first() or D(0)


def till_total(t):
    cash=t.tender_set.exclude(method='sham_cash').aggregate(n=Sum('amount'))['n'] or D(0)
    return t.opening+cash


def active():
    t=Till.objects.filter(singleton=True).first()
    ensure(t,'TILL_CLOSED',409)
    return t


def register_view(t,u):
    result=dict(id=uid(t.pk),opened=t.created,closed=t.closed,discount_limit=str(limit(u)))
    if manager(u) or allowed(u,'cashbox'):
        expected=till_total(t)
        digital=t.tender_set.filter(method='sham_cash').aggregate(n=Sum('amount'))['n'] or D(0)
        result.update(opening=str(t.opening),expected=str(expected),sham_cash=str(digital),
            counted=str(t.counted) if t.closed else None,difference=str(t.counted-expected) if t.closed else None,
            entries=[dict(actor=str(e.actor.identity.pk),method=e.method,amount=str(e.amount),reason=e.reason,
                      at=e.created) for e in t.tender_set.select_related('actor__identity').order_by('-pk')[:100]])
    return result


def drawer(u,route,d):
    if route=='/till':
        t=Till.objects.order_by('-pk').first()
        return register_view(t,u) if t else dict(closed=True,discount_limit=str(limit(u)))
    if route=='/till/open':
        ensure(not Till.objects.filter(singleton=True).exists(),'TILL_OPEN',409)
        t=Till.objects.create(opened_by=u,opening=money(cents(d['opening'])))
        pair(u,f'open:{t.pk}','cash','clearing',t.opening)
    else:
        t=active()
        ensure(d['till_id']==uid(t.pk),'TILL_CHANGED',409)
        if route=='/till/close':
            t.counted=D(money(cents(d['counted'])))
            t.reason=label(d['reason'],240) if t.counted!=till_total(t) else d['reason'][:240]
            variance=t.counted-till_total(t)
            dr,cr=('cash','clearing') if variance>0 else ('clearing','cash')
            pair(u,f'variance:{t.pk}',dr,cr,abs(variance),t.reason)
            pair(u,f'close:{t.pk}','clearing','cash',t.counted)
            t.closed=now()
            t.closed_by=u
            t.singleton=None
            t.save()
        else:
            amount=D(money(cents(d['amount'])))
            ensure(amount>0)
            if d['kind']=='withdrawal':
                ensure(amount<=till_total(t),'INSUFFICIENT_CASH',409)
                amount=-amount
            entry=Tender.objects.create(till=t,actor=u,method=d['kind'],amount=amount,reason=label(d['reason'],240))
            debit,credit=('cash','clearing') if amount>0 else ('clearing','cash')
            pair(u,f'move:{entry.pk}',debit,credit,abs(amount),entry.reason)
    t.refresh_from_db()
    return register_view(t,u)


def rules(u,d):
    if d:
        target=Identity.objects.filter(pk=d['employee_id'],user__profile__role='staff').first()
        ensure(target,'MISSING',404)
        pct=cents(d['percent'])
        ensure(pct<=10000,'INVALID_RATE')
        DiscountRule.objects.create(actor=u,employee=target,percent=money(pct),reason=label(d['reason'],240))
        target.version+=1
        target.save()
    return dict(items=[dict(employee_id=x.pk,identifier=x.phone,enabled=allowed(x.user,'discount'),
        percent=str(x.discountrule_set.order_by('-pk').values_list('percent',flat=True).first() or 0))
        for x in Identity.objects.filter(user__profile__role='staff')])


def pricing(d):
    cost=D(cents(d['unit_cost']))/100
    ensure(cost>0 and (('rate' in d)!=('sale_price' in d)),'UNDEFINED_RATE')
    markup=d['mode']=='markup'
    if 'rate' in d:
        rate=D(cents(d['rate']))/100
        ensure(markup or rate<100,'INVALID_RATE')
        price=(cost*(1+rate/100) if markup else cost/(1-rate/100)).quantize(D('.01'),rounding=ROUND_HALF_UP)
    else:
        price=D(cents(d['sale_price']))/100
        ensure(price>0,'INVALID_PRICE')
        rate=round(100*(price-cost)/(cost if markup else price),2)
    return dict(mode=d['mode'],sale_price=str(price),rate=str(rate))


def details(r,full=False):
    i=r.invoice
    sale=dict(id=uid(i.pk),operation_id=r.operation,employee_id=i.actor.identity.pk,status='completed',
        sold_at=r.sold,accepted_at=r.created,currency='SYP',net_total=str(i.total),source='offline' if r.offline else 'online')
    bill=dict(id=uid(i.pk),sale_id=uid(i.pk),number=r.number,issued_at=r.created,total=str(i.total),currency='SYP')
    result=dict(sale=sale,invoice=bill)
    if full:
        result.update(lines=[dict(id=uid(l.pk),variant_id=uid(l.variant_id),location_id=uid(root(l.location).pk),
            qty=l.quantity,unit_price=str(l.price),discount=str(l.discount*l.quantity),
            line_net=str((l.price-l.discount)*l.quantity)) for l in i.line_set.all()],
            payments=[dict(id=uid(e.pk),method=e.method,amount=str(e.amount),posted_at=e.created,
            **({'reference':e.reference} if e.reference else {})) for e in r.tender_set.all()])
    return result


def history(u,q,route,pk):
    rows=Receipt.objects.select_related('invoice__actor__identity')
    if not manager(u) and not allowed(u,'finance'):
        rows=rows.filter(invoice__actor=u)
    if pk:
        row=rows.filter(invoice_id=key(pk)).first()
        ensure(row,'MISSING',404)
        if route.endswith('/pdf'):
            from .receipt_pdf import export
            return export(row)
        return details(row,True)
    if route.endswith('summary'):
        rows=rows.filter(sold__date=q.get('date') or localdate())
        top=Line.objects.filter(invoice__receipt__in=rows).values('variant_id','label').annotate(n=Sum('quantity')).order_by('-n')[:6]
        return dict(count=rows.count(),net_sales=str(rows.aggregate(n=Sum('invoice__total'))['n'] or 0),
            top_items=[dict(variant_id=uid(x['variant_id']),name=x['label'],qty=x['n']) for x in top])
    if q.get('number'):
        rows=rows.filter(number__iexact=q['number'])
    return listing(dated(rows,q,'sold'),q,lambda r:details(r)['sale'])


def line_quote(u,d,device=None,sold=None):
    ensure(0<len(d['lines'])<=100,'INVALID_CART')
    rows=[]
    seen=set()
    for x in d['lines']:
        v=find(Variant,x['variant_id'])
        n=quantity(x['qty'])
        loc=site(x['location_id'])
        ensure(v.active and not v.product.archived,'INACTIVE',409)
        if loc=='warehouse':
            authorize(u,'warehouse_sale')
        quota=None
        cap=limit(u)
        price=v.price
        if device:
            quota=find(Quota,x['allocation_id'])
            ensure(quota.active and not quota.ack and quota.device_id==device.pk and quota.variant_id==v.pk
                and uid(quota.location_id)==x['location_id'] and quota.price_version==x['price_version']
                and quota.qty-quota.used>=n,'INVALID_ALLOCATION',409)
            from django.utils.dateparse import parse_datetime
            ensure(quota.lease and quota.created<=sold<=parse_datetime(quota.lease['until'])
                and sold<=now()+timedelta(minutes=2),'LEASE_EXPIRED',409)
            cap=min(cap,D(quota.lease['cap']))
            price=quota.price
        else:
            ensure(available(v,loc)>=n,'STOCK_UNAVAILABLE',409)
        ensure(cents(x['expected_unit_price'])==int(price*100),'PRICE_CHANGED',409)
        k=(v.pk,loc)
        ensure(k not in seen,'DUPLICATE_LINE')
        seen.add(k)
        gross=n*int(price*100)
        discount=cents(x['discount'])
        ensure(discount<gross,'DISCOUNT_LIMIT',403)
        rows.append((x,v,n,price,quota,cap,gross,discount))
    weights=[gross-disc for *_,gross,disc in rows]
    extra=cents(d.get('invoice_discount','0'))
    ensure(extra<sum(weights),'DISCOUNT_LIMIT',403)
    result=[]
    for row,part in zip(rows,split(extra,weights)):
        x,v,n,price,quota,cap,gross,discount=row
        discount+=part
        ensure(discount<gross and discount*100<=cap*gross,'DISCOUNT_LIMIT',403)
        result.append(dict(variant_id=x['variant_id'],location_id=x['location_id'],qty=n,unit_price=str(price),
                           discount=money(discount),line_net=money(gross-discount)))
    return result


def quote(u,d):
    lines=line_quote(u,d)
    return dict(quote_id=uuid.uuid4(),lines=lines,net_total=str(sum(D(x['line_net']) for x in lines)),
                expires_at=now()+timedelta(minutes=3))


def post(u,d,device=None,sold=None,fp=None,internal=None):
    operation=d['operation_id']
    fingerprint=fp or hash_data(d)
    old=Receipt.objects.filter(operation=operation).first()
    if old:
        ensure(old.fingerprint==fingerprint and old.invoice.actor_id==u.pk,'IDEMPOTENCY_CONFLICT',409)
        return details(old)
    t=active()
    ensure(d.get('till_id')==uid(t.pk),'TILL_CHANGED',409)
    ensure(not sold or sold>=t.created,'TILL_CHANGED',409)
    lines=line_quote(u,d,device,sold)
    total=sum(D(x['line_net']) for x in lines)
    ensure(total<10**16,'TOTAL_OVERFLOW')
    payments=d['payments']
    ensure(1<=len(payments)<=2 and len({x['method'] for x in payments})==len(payments),'PAYMENT_METHOD')
    ensure(sum(cents(x['amount']) for x in payments)==total*100,'PAYMENT_MISMATCH')
    i=Invoice.objects.create(actor=u,total=total,settlement='cash' if all(x['method']=='cash' for x in payments) else 'mixed')
    r=Receipt.objects.create(invoice=i,number=f'HR-{localdate().year}-{i.pk:06d}',operation=operation,
        fingerprint=fingerprint,till=t,sold=sold or now(),offline=bool(device),reason=d.get('reason','')[:240],
        clerk=u.first_name[:80])
    for payment in payments:
        amount=D(money(cents(payment['amount'])))
        ensure(amount>0,'PAYMENT_MISMATCH')
        ref=None
        if payment['method']=='sham_cash':
            ensure(not device,'OFFLINE_CASH_ONLY',409)
            ref=label(payment.get('reference',''),100).upper()
            ensure(not Tender.objects.filter(reference=ref).exists(),'DUPLICATE_TRANSFER',409)
        method=payment['method']
        ensure(method in ('cash','sham_cash') or (internal and method==internal),'PAYMENT_METHOD')
        pair(u,f'sale:{i.pk}:{method}',method,'sales',amount)
        if method in ('receivable','exchange'):
            continue
        Tender.objects.create(actor=u,till=t,receipt=r,amount=amount,method=payment['method'],reference=ref)
        Payment.objects.create(invoice=i,actor=u,amount=amount)
    for x,row in zip(d['lines'],lines):
        v=find(Variant,x['variant_id'])
        loc=site(x['location_id'])
        if device:
            quota=find(Quota,x['allocation_id'])
            quota.used+=x['qty']
            quota.save()
        parts,mode=cost_out(v,loc,x['qty'],key(x['lot_id']) if x.get('lot_id') else None)
        price=D(row['unit_price'])
        base,rest=divmod(cents(row['discount']),x['qty'])
        for lot,n,cost in parts:
            extra=min(rest,n)
            rest-=extra
            for count,unit in [(extra,base+1),(n-extra,base)]:
                if not count:
                    continue
                discount=D(money(unit))
                ensure(price-discount>=cost or (manager(u) and r.reason.strip() and not device),'BELOW_COST',403)
                Line.objects.create(invoice=i,variant=v,quantity=count,lot=lot,book_cost=cost,cost_method=mode,
                    location=loc,discount=discount,price=price,label=f'{v.product.name} / {v.color} / {v.size}')
        move(v,loc,-x['qty'],u,f'sale:{i.pk}','sale',operation)
    pair(u,f'cost:{i.pk}','cogs','inventory',sum(x.book_cost*x.quantity for x in i.line_set.all()))
    return details(r)
