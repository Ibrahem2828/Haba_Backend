from decimal import Decimal
from datetime import timedelta
from django.utils.timezone import localdate,now
from django.conf import settings
from django.db.models import Sum
from django.http import Http404
from .api import *
from .inventory import move,locations
from .costing import cost_out,adjust
from .reservations import state
from .accounts import notify,managers
from .models import User,Variant,Line,Invoice,Reversal,Hold,Expense,Payment,Conflict

row=form('SaleItem',lotId=num(required=False),variantId=num(),quantity=num(),location=choice(*locations),discount=money(default=Decimal('0')),baseVersion=num(required=False))
instalment=form('Instalment',date=s.DateField(),amount=money())
sale_input=form('Sale',lines=row(many=True,max_length=100,allow_empty=False),reservationId=num(required=False),
    settlement=choice('cash','credit'),debtor=text(120,required=False),paid=money(required=False),plan=instalment(many=True,required=False,max_length=120))

def invoice(i):
    return dict(id=i.pk,created=i.created,total=Decimal(i.total),currency=settings.CURRENCY,due=Decimal(i.due),
        deposit=i.hold.amount if i.hold else Decimal('0.00'),settlement=i.settlement,plan=i.plan,
        lines=[dict(id=l.pk,label=l.label,price=l.price,discount=l.discount,quantity=l.quantity,returned=l.returned,
        actions=[dict(type='exchange' if r.replacement_id else 'return',created=r.created) for r in l.reversal_set.all()])
        for l in i.line_set.all()])

def sell_line(i,u,v,loc,n,discount,lot_id=None):
    parts,mode=cost_out(v,loc,n,lot_id)
    move(v,loc,-n,u,f'sale:{i.pk}')
    for lot,count,book in parts:
        line=Line.objects.create(invoice=i,variant=v,quantity=count,lot=lot,book_cost=book,cost_method=mode,location=loc,discount=discount,
            price=v.price,label=f'{v.product.name} / {v.color} / {v.size}')
    return line

def issue(u,d,offline=False):
    check(u,'sale')
    h=None
    if 'reservationId' in d:
        h=get(Hold,pk=d['reservationId'])
        require(state(h)=='active','HOLD_INACTIVE')
        require(any(x['variantId']==h.variant_id and x['location']==h.location for x in d['lines']),'HOLD_MISMATCH')
        h.status='sold'
        h.save()
    i=Invoice.objects.create(actor=u,hold=h,customer=h.customer if h else None,total=Decimal('0'),settlement=d['settlement'])
    for item in d['lines']:
        v=get(Variant,pk=item['variantId'])
        require((v.active and not v.product.archived) or (h and h.variant_id==v.pk),'ARCHIVED')
        if offline or 'baseVersion' in item:require(item.get('baseVersion')==v.version,'STALE_VERSION')
        discount=item['discount']
        if discount:
            check(u,'discount')
            require(discount<=v.price and discount*100<=settings.DISCOUNT_MAX*v.price,'DISCOUNT_LIMIT')
        sell_line(i,u,v,item['location'],item['quantity'],discount,item.get('lotId'))
        i.total+=(v.price-discount)*item['quantity']
    require(i.total<10**16,'TOTAL_OVERFLOW')
    balance=i.total-(h.amount if h else 0)
    require(balance>=0,'DEPOSIT_REVIEW')
    paid=d.get('paid',balance)
    if i.settlement=='credit':
        check(u,'credit')
        require(d.get('debtor'),'DEBTOR_REQUIRED')
        i.debtor=d['debtor']
        require(0<=paid<balance and d.get('plan'),'CREDIT_TERMS')
        i.due=balance-paid
        require(sum(x['amount'] for x in d['plan'])==i.due and all(x['date']>=localdate() and x['amount']>0 for x in d['plan']),'PLAN_INVALID')
        i.plan=clean(d['plan'])
    else:require(paid==balance and not d.get('plan'),'CASH_MISMATCH')
    if paid:Payment.objects.create(invoice=i,actor=u,amount=paid)
    i.save()
    if i.customer:notify(i.customer,'purchase',i.pk)
    return invoice(i)

@endpoint('staff/sales','sale',sale_input)
def sale(u,d):return issue(u,d)

@endpoint('staff/invoices','sale')
def invoices(u,q):return listing(Invoice.objects.all(),q,invoice)

@endpoint('me/purchases','customer')
def purchases_mine(u,q):return listing(Invoice.objects.filter(customer=u),q,invoice)

@endpoint('me/purchases/<int:pk>','customer')
def purchase_detail(u,q,pk):return invoice(get(Invoice,pk=pk,customer=u))

@endpoint('staff/invoices/<int:pk>/link','link',form('Link',customerId=num(),verification=text()))
def link(u,d,pk):
    i=get(Invoice,pk=pk)
    require(settings.LINK_POLICY=='manual','VERIFICATION_POLICY_REQUIRED')
    require(not i.customer_id,'ALREADY_LINKED')
    i.customer=get(User,pk=d['customerId'],is_active=True,profile__role='customer')
    i.save()
    notify(i.customer,'purchase',pk)
    return dict(id=pk,customerId=i.customer_id,verification=d['verification'])

@endpoint('staff/invoices/<int:pk>/payment','credit',form('Pay',amount=money()))
def payment(u,d,pk):
    i=get(Invoice,pk=pk)
    require(0<d['amount']<=i.due,'PAYMENT_INVALID')
    Payment.objects.create(invoice=i,actor=u,**d)
    i.due-=d['amount']
    i.save()
    return dict(id=pk,due=Decimal(i.due))

@endpoint('staff/returns','returns',form('ReturnItem',lineId=num(),reason=text(500),sellable=s.BooleanField(),replacementId=num(required=False)))
def reverse(u,d):
    line=get(Line,pk=d['lineId'])
    i=line.invoice
    exchange='replacementId' in d
    require(now()<=i.created+timedelta(hours=48 if exchange else 1),'WINDOW_EXPIRED')
    require(line.returned<line.quantity,'ALREADY_RETURNED')
    require(not i.due and not (i.hold and i.hold.amount),'SETTLEMENT_REVIEW')
    line.returned+=1
    line.save()
    if d['sellable']:
        move(line.variant,line.location,1,u,f'return:{line.pk}')
        adjust(line.variant,line.book_cost if line.book_cost is not None else line.lot.cost)
        lot=line.lot
        lot.remaining+=1
        lot.save()
    replacement=None
    if exchange:
        v=get(Variant,pk=d['replacementId'],product__archived=False)
        require(v.price==line.price-line.discount,'PRICE_DIFFERENCE_REVIEW')
        replacement=sell_line(i,u,v,line.location,1,Decimal('0'))
    r=Reversal.objects.create(line=line,replacement=replacement,actor=u,reason=d['reason'],sellable=d['sellable'])
    return dict(id=r.pk,refund=0 if exchange else line.price-line.discount)

@endpoint('staff/expenses','finance',form('ExpenseInput',amount=money(),reason=text()))
def expense(u,d):return dict(id=Expense.objects.create(actor=u,**d).pk)

@endpoint('staff/report','finance')
def report(u,q):
    start=s.DateField().run_validation(q.get('from',localdate().isoformat()))
    end=s.DateField().run_validation(q.get('to',localdate().isoformat()))
    require(start<=end and (end-start).days<=366,'DATE_RANGE')
    dates={'created__date__range':(start,end)}
    sales=cost=refund=Decimal('0')
    lines=Line.objects.filter(invoice__created__date__range=(start,end)).exclude(pk__in=Reversal.objects.exclude(replacement=None).values('replacement_id'))
    events=Reversal.objects.filter(**dates)
    scoped=False
    for param,field in [('productId','variant__product_id'),('categoryId','variant__product__category_id')]:
        if param in q:
            scoped=True
            value=num().run_validation(q[param])
            lines=lines.filter(**{field:value})
            events=events.filter(**{'line__'+field:value})
    for l in lines.select_related('lot'):
        sales+=(l.price-l.discount)*l.quantity
        cost+=(l.book_cost if l.book_cost is not None else l.lot.cost)*l.quantity
    for r in events.select_related('line__lot','replacement__lot'):
        if r.sellable:cost-=(r.line.book_cost if r.line.book_cost is not None else r.line.lot.cost)
        if r.replacement_id:cost+=(r.replacement.book_cost if r.replacement.book_cost is not None else r.replacement.lot.cost)
        else:refund+=r.line.price-r.line.discount
    expenses=Expense.objects.filter(**dates).aggregate(x=Sum('amount'))['x'] or 0
    cost=round(cost,2)
    gross=sales-refund-cost
    return dict(sales=sales,refunds=refund,netSales=sales-refund,cost=cost,gross=gross,expenses=None if scoped else expenses,
        estimatedNet=None if scoped else gross-expenses,currency=settings.CURRENCY)

operation=form('OfflineSale',deviceId=text(80,required=False),occurredAt=s.DateTimeField(required=False),operationId=s.RegexField(r'^[a-zA-Z0-9._:-]{8,100}$'),payload=sale_input())
@endpoint('staff/sync','sync',form('Sync',operations=operation(many=True,allow_empty=False,max_length=30)))
def sync(u,d):
    check(u,'sale')
    results=[]
    for op in d['operations']:
        key='offline/'+op['operationId']
        payload=op['payload']
        fp=hashlib.sha256(json.dumps(clean(op),sort_keys=True).encode()).hexdigest()
        old=Journal.objects.filter(actor=u,key=key).first()
        if old:
            require(old.fingerprint==fp,'OPERATION_REUSED')
            results.append(dict(old.result,replayed=True))
            continue
        result=dict(operationId=op['operationId'],deviceId=op.get('deviceId'),occurredAt=clean(op.get('occurredAt')))
        try:
            with transaction.atomic():
                require(payload['settlement']=='cash' and 'reservationId' not in payload,'OFFLINE_REVIEW')
                result.update(status='applied',invoiceId=issue(u,payload,True)['id'])
        except (ConflictError,Http404,PermissionDenied) as e:
            c=Conflict.objects.create(actor=u,operation=op['operationId'],payload=clean(op))
            managers('conflict',c.pk)
            result.update(status='conflict',conflictId=c.pk,reason=str(e.detail) if isinstance(e,ConflictError) else 'REVIEW')
        Journal.objects.create(actor=u,key=key,route='sync',fingerprint=fp,result=result)
        results.append(result)
    return dict(items=results)

@endpoint('staff/conflicts','manager')
def conflicts(u,q):
    return listing(Conflict.objects.all(),q,lambda c:dict(id=c.pk,payload=c.payload,resolution=c.resolution,actor=c.actor_id))

@endpoint('staff/conflicts/<int:pk>/resolve','manager',form('Resolve',reason=text(500)))
def resolve(u,d,pk):
    c=get(Conflict,pk=pk)
    require(not c.resolution,'CLOSED')
    c.resolution=d['reason']
    c.save()
    return dict(id=pk,resolution=c.resolution)
