"""HR-SRS-C05. Online only. All writes share the POS transaction lock."""
from datetime import date, timedelta
from decimal import Decimal as D
from uuid import UUID

from django.db import transaction, IntegrityError
from django.db.models import Sum
from django.urls import path
from django.utils.timezone import localdate, now
from drf_spectacular.utils import extend_schema
from rest_framework.decorators import api_view
from rest_framework.response import Response

from .api import clean, lock
from .catalog import uid, find, label, authorize
from .costing import cents, money, quantity, pool, adjust
from .identity import ensure, Reject, phone
from .inventory import move
from .ledger import pair
from .models import (FinanceRule, Posting, Receipt, Reversal, Payment, Invoice,
                     Identity, Tender, Lot, Journal, Session)
from .register import manager, active, till_total, quote, post, hash_data


def rule(scope,default=None):
    row=FinanceRule.objects.filter(scope=scope).order_by('-pk').first()
    return row.terms if row else default


def configure(u,scope,terms):
    FinanceRule.objects.create(actor=u,scope=scope,terms=terms)
    return dict(saved=True)


def amount(x):
    return D(money(cents(x)))


def person(d,role='customer'):
    x=Identity.objects.filter(phone=phone(d['phone']),user__profile__role=role,user__is_active=True).first()
    ensure(x,'MISSING',404)
    return x


def policy():
    return rule('policy',dict(minutes=60,hours=48,categories=['إيجار','رواتب','كهرباء','نقل','أخرى']))


def total_due(user):
    return Invoice.objects.filter(customer=user,due__gt=0).aggregate(v=Sum('due'))['v'] or D(0)


def till(d):
    t=active()
    ensure(uid(t.pk)==d['till_id'],'TILL_CHANGED',409)
    return t


def cash(u,t,value,kind,reason):
    ensure(value>0 or till_total(t)>=-value,'INSUFFICIENT_CASH',409)
    return Tender.objects.create(till=t,actor=u,method=kind,amount=value,reason=reason)


def payments(plan,reduction):
    result=[]
    for row in plan:
        due=D(row['amount'])
        paid=min(due,reduction)
        reduction-=paid
        if due>paid:
            result.append(dict(date=row['date'],amount=str(due-paid)))
    ensure(not reduction,'PLAN_MISMATCH',409)
    return result


def checkout(u,d,key):
    authorize(u,'sale')
    x=person(d)
    ensure(isinstance(d['plan'],list),'PLAN_MISMATCH')
    terms=rule('customer:'+str(x.pk))
    ensure(terms,'CREDIT_DENIED',403)
    total=D(quote(u,d)['net_total'])
    down=amount(d.get('down','0'))
    debt=total-down
    ensure(0<debt and total_due(x.user)+debt<=D(terms['limit']),'CREDIT_LIMIT',409)
    if not manager(u):
        grant=rule('staff:'+str(u.identity.pk))
        ensure(grant and now().timestamp()<grant['until'] and debt<=D(grant['limit']),'CREDIT_DENIED',403)
    plan=[]
    previous=localdate()-timedelta(days=1)
    ensure(1<=len(d['plan'])<=60)
    for row in d['plan']:
        ensure(isinstance(row,dict) and isinstance(row.get('date'),str),'PLAN_MISMATCH')
        day=date.fromisoformat(row['date'])
        value=amount(row['amount'])
        ensure(day>previous and value>0,'PLAN_MISMATCH')
        plan.append(dict(date=day.isoformat(),amount=str(value)))
        previous=day
    ensure(sum(D(x['amount']) for x in plan)==debt,'PLAN_MISMATCH')
    parts=[dict(method='receivable',amount=str(debt))]
    if down:
        parts.append(dict(method='cash',amount=str(down)))
    sale=post(u,dict(d,operation_id=key,payments=parts),internal='receivable')
    i=find(Invoice,sale['invoice']['id'])
    i.customer=x.user
    i.due=debt
    i.plan=plan
    i.settlement='credit'
    i.save()
    return dict(invoice=sale['invoice'],due=str(debt))


def collect(u,d):
    t=till(d)
    i=find(Invoice,d['invoice_id'])
    value=amount(d['amount'])
    ensure(i.customer_id and hasattr(i,'receipt') and 0<value<=i.due,'OVERPAYMENT',409)
    i.plan=payments(i.plan,value)
    i.due-=value
    i.save(update_fields=['plan','due'])
    p=Payment.objects.create(actor=u,invoice=i,amount=value)
    cash(u,t,value,'collection',i.receipt.number)
    pair(u,f'collection:{p.pk}','cash','receivable',value,i.receipt.number)
    return dict(due=str(i.due))


def by_number(d):
    r=Receipt.objects.filter(number__iexact=label(d['number'],48)).first()
    ensure(r,'MISSING',404)
    return r


def debt_origin(invoice):
    """Replacement receipts settle against the original invoice, even after multiple swaps."""
    seen=set()
    while True:
        ensure(invoice.pk not in seen,'EXCHANGE_CHAIN',409)
        seen.add(invoice.pk)
        parent=Reversal.objects.filter(replacement__invoice=invoice).select_related('line__invoice').first()
        if parent is None:
            return invoice
        invoice=parent.line.invoice


def reverse(u,d,key):
    t=till(d)
    r=by_number(d)
    i=r.invoice
    from .catalog import key as identifier
    x=i.line_set.filter(pk=identifier(d['line_id'])).first()
    n=quantity(d['qty'])
    ensure(x and x.returned+n<=x.quantity,'ALREADY_RETURNED',409)
    reason=label(d['reason'],240)
    exchange='lines' in d
    if exchange:
        ensure(isinstance(d['lines'],list) and len(d['lines'])==1,'INVALID_CART')
    limit=timedelta(hours=policy()['hours']) if exchange else timedelta(minutes=policy()['minutes'])
    if now()>r.sold+limit:
        ensure(manager(u) and d.get('override') is True,'WINDOW_CLOSED',403)
    ensure(type(d['sellable']) is bool)
    value=(x.price-x.discount)*n
    cost=x.book_cost*n
    credit=value
    replacement=None
    offset=D(0)
    if exchange:
        authorize(u,'sale')
        ensure(len(d['lines'])==1 and d['lines'][0]['qty']==n)
        total=D(quote(u,d)['net_total'])
        offset=min(value,total)
        parts=[dict(method='exchange',amount=str(offset))]
        if total>offset:
            parts.append(dict(method='cash',amount=str(total-offset)))
        result=post(u,dict(d,operation_id=key,payments=parts),internal='exchange')
        replacement=find(Invoice,result['invoice']['id'])
        replacement.customer=i.customer
        replacement.save(update_fields=['customer'])
        credit-=offset
        pair(u,'swap:'+key,'returns','exchange',offset,reason)
    original=debt_origin(i)
    reduction=min(original.due,credit)
    if reduction:
        original.plan=payments(original.plan,reduction)
        original.due-=reduction
        original.save(update_fields=['due','plan'])
        pair(u,'offset:'+key,'returns','receivable',reduction,reason)
    refund=credit-reduction
    if refund:
        cash(u,t,-refund,'refund',reason)
        pair(u,'refund:'+key,'returns','cash',refund,reason)
    if d['sellable']:
        v=x.variant
        pool(v)
        Lot.objects.create(variant=v,purchase=x.lot.purchase,base=x.lot.base,cost=x.book_cost.quantize(D('.01')),
                           remaining=n,origin=x.lot.origin or x.lot_id,site=x.location,line_id=x.lot.line_id)
        adjust(v,cost)
        move(v,x.location,n,u,reason,'customer_return',UUID(key))
    pair(u,'restore:'+key,'inventory' if d['sellable'] else 'damage','cogs',cost,reason)
    x.returned+=n
    x.save(update_fields=['returned'])
    record=Reversal.objects.create(actor=u,line=x,units=n,reason=reason,sellable=d['sellable'],
                                   replacement=replacement.line_set.first() if replacement else None)
    return dict(id=uid(record.pk),qty=n,refund=str(refund),reduced=str(reduction),
                received=str(total-offset) if exchange else '0',
                replacement=replacement.receipt.number if replacement else '')


def report(d):
    rows=Posting.objects.all()
    if d.get('start') and d.get('end'):
        ensure(date.fromisoformat(d['start'])<=date.fromisoformat(d['end']),'INVALID_PERIOD')
    if d.get('start'):
        rows=rows.filter(created__date__gte=date.fromisoformat(d['start']))
    if d.get('end'):
        rows=rows.filter(created__date__lte=date.fromisoformat(d['end']))
    balances={}
    for entry in rows.values('debit','credit').annotate(value=Sum('amount')):
        dr,cr=entry['debit'],entry['credit']
        balances[dr]=balances.get(dr,0)+entry['value']
        balances[cr]=balances.get(cr,0)-entry['value']
    net=-balances.get('sales',0)-balances.get('returns',0)
    cost=balances.get('cogs',0)
    expenses=balances.get('expense',0)+balances.get('damage',0)
    return dict(sales=str(net),cost=str(cost),expenses=str(expenses),profit=str(net-cost-expenses-balances.get('gain',0)),
                balances=balances,entries=list(rows.order_by('-pk').values('source','debit','credit','amount','memo','created')[:100]))


def execute(u,action,d,key):
    if action=='policy':
        ensure(type(d['minutes']) is int and type(d['hours']) is int and isinstance(d['categories'],list))
        ensure(1<=d['minutes']<=43200 and 1<=d['hours']<=720 and 1<=len(d['categories'])<=50)
        return configure(u,'policy',dict(minutes=int(d['minutes']),hours=int(d['hours']),
                                         categories=list(dict.fromkeys(label(x,60) for x in d['categories']))))
    if action in ('customer','staff'):
        x=person(d,action)
        terms=dict(limit=str(amount(d['limit'])))
        if action=='staff':
            ensure(1<=d['hours']<=720)
            terms['until']=(now()+timedelta(hours=d['hours'])).timestamp()
        return configure(u,action+':'+str(x.pk),terms)
    if action=='credit':
        return checkout(u,d,key)
    if action=='collect':
        return collect(u,d)
    if action=='return':
        if d.get('lines'):
            authorize(u,'sale')
        return reverse(u,d,key)
    if action in ('expense','drawing'):
        t=till(d)
        value=amount(d['amount'])
        ensure(value>0)
        memo=label(d['reason'],160)
        if action=='expense':
            ensure(d['category'] in policy()['categories'])
            memo=d['category']+' · '+memo
        cash(u,t,-value,action,memo)
        pair(u,action+':'+key,action,'cash',value,memo)
        return dict(saved=True)
    if action=='report':
        return report(d)
    if action=='lookup':
        if d.get('phone'):
            receipts=Receipt.objects.filter(invoice__customer=person(d).user).order_by('-pk')
            return dict(numbers=list(receipts.values_list('number',flat=True)[:100]))
        r=by_number(d)
        return dict(number=r.number,sold=r.sold,lines=[
            dict(id=uid(x.pk),name=x.label,remaining=x.quantity-x.returned,price=str(x.price-x.discount))
            for x in r.invoice.line_set.all() if x.quantity>x.returned])
    if action=='damaged':
        rows=Reversal.objects.filter(sellable=False).select_related('line__invoice__receipt').order_by('-pk')
        return dict(items=[dict(id=uid(x.pk),number=x.line.invoice.receipt.number,name=x.line.label,
                                reason=x.reason,qty=x.units,created=x.created) for x in rows[:100] if hasattr(x.line.invoice,'receipt')])
    if action=='debts':
        rows=Invoice.objects.filter(due__gt=0,receipt__isnull=False,customer__isnull=False).order_by('pk')
        if d.get('phone'):
            rows=rows.filter(customer=person(d).user)
        return dict(items=[dict(invoice_id=uid(i.pk),number=i.receipt.number,phone=i.customer.identity.phone,
                                due=str(i.due),plan=i.plan,days=(date.fromisoformat(i.plan[0]['date'])-localdate()).days)
                           for i in rows if i.plan])
    t=active_or_none()
    return dict(policy=policy(),till_id=uid(t.pk) if t else '')


def active_or_none():
    from .models import Till
    return Till.objects.filter(singleton=True).first()


permissions={'damaged':'manager','settings':'staff','policy':'manager','customer':'manager','staff':'manager',
             'credit':'credit','collect':'credit','debts':'credit','lookup':'returns','return':'returns',
             'expense':'finance','drawing':'manager','report':'finance'}
reads={'damaged','settings','report','lookup','debts'}


@extend_schema(exclude=True)
@api_view(['POST'])
def finance(request,action):
    try:
        with transaction.atomic():
            lock()
            u=request.user
            ensure(action in permissions,'MISSING',404)
            if request.auth:
                ensure(Session.objects.filter(pk=request.auth.pk,user__is_active=True,expires__gt=now()).exists(),'AUTH',401)
            authorize(u,permissions[action])
            if action=='credit':
                authorize(u,'sale')
            d=request.data
            ensure(isinstance(d,dict))
            if action in reads:
                return Response(clean(execute(u,action,d,None)))
            key=str(UUID(request.headers.get('Idempotency-Key','')))
            ensure(not Receipt.objects.filter(operation=key).exclude(invoice__actor=u).exists(),'IDEMPOTENCY_CONFLICT',409)
            fp=hash_data([action,d])
            old=Journal.objects.filter(actor=u,key=key).first()
            if old:
                ensure(old.fingerprint==fp,'IDEMPOTENCY_CONFLICT',409)
                return Response(old.result)
            ensure(not Receipt.objects.filter(operation=key).exists(),'IDEMPOTENCY_CONFLICT',409)
            result=clean(execute(u,action,d,key))
            Journal.objects.create(actor=u,key=key,fingerprint=fp,route=request.path,result=result)
            return Response(result)
    except Reject as e:
        return Response(dict(code=e.code),status=e.status)
    except IntegrityError:
        return Response(dict(code='IDEMPOTENCY_CONFLICT'),status=409)
    except (ValueError,TypeError,KeyError,AttributeError,OverflowError,IndexError):
        return Response(dict(code='INVALID_FIELDS'),status=422)


routes=[path('api/v1/finance/<str:action>',finance)]
