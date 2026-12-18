"""Exact integer minor units for invoice splits. Historical sale costs are immutable."""
from decimal import Decimal
import re
import uuid
from django.db.models import Sum
from .models import Lot, CostDecision, Variant
from .identity import ensure
from .errors import ConflictError
from .catalog import find, uid

D=Decimal


def cents(value):
    ensure(re.fullmatch(r'[0-9]{1,12}(?:\.[0-9]{1,2})?',str(value)),'INVALID_MONEY')
    return int(D(str(value))*100)


def money(n):
    return str((D(n)/100).quantize(D('.01')))


def split(amount,weights):
    total=sum(weights)
    ensure(total>0 and amount>=0,'INVALID_WEIGHTS')
    parts=[amount*w//total for w in weights]
    order=sorted(range(len(weights)),key=lambda i:-(amount*weights[i]%total))
    for i in order[:amount-sum(parts)]:
        parts[i]+=1
    return parts


def quantity(n):
    ensure(type(n)==int and 0<n<=100000,'INVALID_QUANTITY')
    return n


def quote(data):
    lines=data['lines']
    ensure(0<len(lines)<=200,'INVALID_LINES')
    packs=quantity(data.get('packs',1))
    series=data.get('mode','piece')=='series'
    if not series:
        ensure(packs==1 and 'pack_price' not in data,'INVALID_PACKS')
    rows=[]
    for item in lines:
        v=find(Variant,item['variant_id'])
        ensure(v.active and not v.product.archived,'INACTIVE')
        n=quantity(item['ordered_qty'])*packs
        ensure(n<=100000,'INVALID_QUANTITY')
        rows.append(dict(id=str(uuid.uuid4()),variant_id=uid(v.pk),ordered_qty=n,received_qty=0,
                         weight=cents(item.get('unit_cost','0'))*n))
    ensure(len({r['variant_id'] for r in rows})==len(rows),'DUPLICATE_VARIANT',409)
    quantities=[r['ordered_qty'] for r in rows]
    values=[r.pop('weight') for r in rows]
    if series:
        total=cents(data.get('pack_price',0))*packs
        if data.get('series_basis')=='value':
            ensure(all(values),'WEIGHTS_REQUIRED')
            values=split(total,values)
        else:
            values=split(total,quantities)
    ensure(all(values) and sum(values)<10**16,'PRICE_REQUIRED')
    shipping=cents(data.get('shipping','0'))
    fees=split(shipping,values if data.get('shipping_basis')=='value' else quantities)
    for row,amount,fee in zip(rows,values,fees):
        n=row['ordered_qty']
        ensure(amount>=n and amount+fee<10**16,'INVALID_MONEY')
        row.update(goods=money(amount),freight=money(fee),landed=money(amount+fee),
                   unit_cost=money((amount+fee)//n),extra_units=(amount+fee)%n)
    return dict(lines=rows,total=money(sum(values)),shipping=money(shipping),
                landed=money(sum(values)+shipping),mode='series' if series else 'piece',packs=packs,
                pack_price=data.get('pack_price') if series else None,
                shipping_basis=data.get('shipping_basis','quantity'),series_basis=data.get('series_basis','quantity'))


def slices(row,start,count):
    # Split at the two rounding boundaries, never once per garment.
    n=row['ordered_qty']
    goods,rest=divmod(cents(row['goods']),n)
    freight,rem=divmod(cents(row['freight']),n)
    points=sorted({start,start+count,*[x for x in (rest,n-rem) if start<x<start+count]})
    for left,right in zip(points,points[1:]):
        base=goods+int(left<rest)
        yield right-left,D(money(base)),D(money(base+freight+int(left>=n-rem)))


def method():
    return CostDecision.objects.order_by('-id').values_list('method',flat=True).first() or 'fifo'


def pool(v):
    if v.pool is None:
        v.pool=sum((x.remaining*x.cost for x in v.lot_set.filter(remaining__gt=0)),D(0))
    return v.pool


def adjust(v,amount):
    v.pool=pool(v)+amount
    if v.pool<0:
        raise ConflictError('COST_REVIEW')
    v.save(update_fields=['pool'])


def take(v,site,n,lot_id=None,purchase=None,line_id=None):
    rows=v.lot_set.filter(site=site,remaining__gt=0).order_by('origin','pk')
    if lot_id:
        rows=rows.filter(pk=lot_id)
    if purchase:
        rows=rows.filter(purchase=purchase)
    if line_id:
        rows=rows.filter(line_id=line_id)
    result=[]
    for lot in rows:
        qty=min(n,lot.remaining)
        lot.remaining-=qty
        lot.save(update_fields=['remaining'])
        result.append((lot,qty))
        n-=qty
        if not n:
            return result
    raise ConflictError('INSUFFICIENT_LOT')


def relocate(v,source,destination,n):
    for lot,qty in take(v,source,n):
        Lot.objects.create(variant=v,purchase=lot.purchase,cost=lot.cost,base=lot.base,
            remaining=qty,origin=lot.origin or lot.pk,site=destination,line_id=lot.line_id)


def cost_out(v,site,n,lot_id=None,adjustment=False):
    mode=method()
    if mode=='manual' and not lot_id and not adjustment:
        raise ConflictError('SELECT_LOT')
    value=pool(v)
    stock=v.shop+v.warehouse
    if stock<n:
        raise ConflictError('OUT_OF_STOCK')
    items=take(v,site,n,lot_id if mode=='manual' else None)
    if mode=='average':
        total=(value*n/stock).quantize(D('.000001'))
        per=(total/n).quantize(D('.000001'))
        result=[(lot,k,per) for lot,k in items]
        adjust(v,-total)
    else:
        result=[(lot,k,lot.cost) for lot,k in items]
        adjust(v,-sum(k*cost for lot,k,cost in result))
    return result,mode
