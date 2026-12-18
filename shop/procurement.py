from .ledger import pair
from decimal import Decimal as D
from io import BytesIO
from uuid import uuid4
from zipfile import ZipFile, BadZipFile
from xml.etree.ElementTree import ParseError
from django.http import HttpResponse
from django.utils.dateparse import parse_datetime
from django.utils.timezone import now
from django.db.models import Sum
from openpyxl import load_workbook
from .models import Purchase, Supplier, SupplierEntry, Lot, Variant, Location
from .catalog import uid, key, find, listing, label, photo_bytes
from .identity import ensure, Reject
from .accounts import managers
from .inventory import move, reserved, available, allocated
from .costing import quote, slices, money, cents, quantity, adjust, pool, take


def site(identifier):
    x=find(Location,identifier)
    ensure(x.active and not x.parent_id,'ROOT_LOCATION_REQUIRED')
    return 'shop' if x.kind=='store' else 'warehouse'


def root(loc):
    return Location.objects.get(parent=None,kind='store' if loc=='shop' else 'warehouse')


def balance(v,loc):
    return dict(variant_id=uid(v.pk),location_id=uid(root(loc).pk),sellable_qty=getattr(v,loc),
        held_qty=reserved(v,loc),allocated_qty=allocated(v,loc),available_qty=available(v,loc),version=v.version)


def dated(rows,q,field='created'):
    for k,op in [('from','gte'),('to','lte')]:
        if q.get(k):
            rows=rows.filter(**{field+'__'+op:q[k]})
    return rows


def summary(p):
    def amount(kind):
        return p.supplierentry_set.filter(kind=kind).aggregate(t=Sum('amount'))['t'] or D('0.00')
    paid,returned=amount('payment'),amount('return')
    accrued=sum(base*n for r in p.lines for n,base,_ in slices(r,0,r['received_qty']))
    outstanding=accrued-paid-returned
    result=dict(id=uid(p.pk),external_ref=p.number,status=p.status,invoice_at=p.invoice_at,
        paid=str(paid),returned=str(returned),due=str(max(D(0),outstanding)),credit=str(max(D(0),-outstanding)),
        has_attachment=bool(p.attachment))
    if p.vendor_id:
        result['supplier_id']=uid(p.vendor_id)
    for k in ('total','landed','shipping','mode','packs'):
        result[k]=p.terms[k]
    return result


def supplier(x):
    purchases=x.purchase_set.filter(invoice_at__isnull=False)
    total=sum((base*n for p in purchases for r in p.lines for n,base,_ in slices(r,0,r['received_qty'])),D(0))
    settled=SupplierEntry.objects.filter(purchase__vendor=x).aggregate(t=Sum('amount'))['t'] or 0
    return dict(id=uid(x.pk),name=x.name,contact=x.contact,address=x.address,active=True,balance=str(total-settled))


def spreadsheet(file):
    ensure(file and file.size<=2_000_000,'SIZE',413)
    raw=file.read()
    try:
        with ZipFile(BytesIO(raw)) as z:
            ensure(len(z.infolist())<250 and sum(x.file_size for x in z.infolist())<12_000_000,'SIZE',413)
        book=load_workbook(BytesIO(raw),read_only=True,data_only=False,keep_links=False)
        sheet=book.active
        ensure(sheet.max_row is not None and sheet.max_row<=201 and sheet.max_column==3,'EXCEL_HEADER')
        rows=sheet.iter_rows(max_col=3,max_row=202,values_only=True)
        ensure(next(rows)==('sku','qty','unit_cost'),'EXCEL_HEADER')
        result=[]
        for n,(code,qty,cost) in enumerate(rows,2):
            if (code,qty,cost)==(None,None,None):
                continue
            v=Variant.objects.filter(sku__iexact=str(code),active=True).first()
            ensure(v and type(qty)==int and qty>0 and cost is not None,f'ROW_{n}')
            result.append(dict(variant_id=uid(v.pk),ordered_qty=quantity(qty),unit_cost=money(cents(cost))))
        book.close()
        quote(dict(lines=result))
        return dict(lines=result)
    except (BadZipFile,ValueError,TypeError,KeyError,StopIteration,ParseError,OSError,IndexError):
        raise Reject('INVALID_XLSX')


def receive(p,u,lines):
    ensure(lines and p.status in ('draft','partial'),'STATE_CONFLICT',409)
    source=uuid4()
    balances={}
    for item in lines:
        row=next((x for x in p.lines if x['id']==item['purchase_line_id']),None)
        ensure(row,'UNKNOWN_LINE')
        n=quantity(item['qty'])
        loc=site(item['location_id'])
        start=row['received_qty']
        ensure(start+n<=row['ordered_qty'],'OVER_RECEIPT',409)
        v=find(Variant,row['variant_id'])
        ensure(v.active and not v.product.archived,'INACTIVE')
        pool(v)
        for count,base,cost in slices(row,start,n):
            lot=Lot.objects.create(variant=v,purchase=p,site=loc,base=base,cost=cost,remaining=count,line_id=row['id'])
            pair(u,f'goods:{lot.pk}','inventory','payable',base*count)
            if cost!=base:
                dr,cr=('inventory','freight_due') if cost>base else ('freight_due','inventory')
                pair(u,f'freight:{lot.pk}',dr,cr,abs(cost-base)*count)
            lot.origin=lot.pk
            lot.save(update_fields=['origin'])
            adjust(v,cost*count)
        row['received_qty']+=n
        move(v,loc,n,u,'receipt','receipt',source)
        balances[(v.pk,loc)]=balance(v,loc)
        v.locations.add(root(loc))
    p.status='partial' if any(r['ordered_qty']!=r['received_qty'] for r in p.lines) else 'received'
    if p.status=='received':
        p.received=now()
    p.save(update_fields=['lines','received','status'])
    managers('goods_received',p.pk)
    return dict(receipt_id=source,purchase=summary(p),balances=list(balances.values()))


def supplier_return(p,u,d):
    row=next((r for r in p.lines if r['id']==d['purchase_line_id']),None)
    ensure(row,'UNKNOWN_LINE')
    loc=site(d['location_id'])
    n=quantity(d['qty'])
    v=find(Variant,row['variant_id'])
    ensure(available(v,loc)>=n,'PROTECTED_STOCK',409)
    pool(v)
    source=uuid4()
    lots=take(v,loc,n,purchase=p,line_id=row['id'])
    credit=sum(x.base*q for x,q in lots)
    landed=sum(x.cost*q for x,q in lots)
    if landed!=credit:
        dr,cr=('expense','inventory') if landed>credit else ('inventory','expense')
        pair(u,f'freight-return:{source}',dr,cr,abs(landed-credit))
    adjust(v,-landed)
    move(v,loc,-n,u,label(d['reason'],240),'supplier_return',source)
    row['returned_qty']=row.get('returned_qty',0)+n
    p.save(update_fields=['lines'])
    return credit


def process(route,request,params,d):
    q,u=request.query_params,request.user
    if route=='/suppliers':
        if request.method=='GET':
            return listing(Supplier.objects.filter(name__icontains=q.get('q','')),q,supplier)
        return dict(supplier=supplier(Supplier.objects.create(name=label(d['name'],150),
            contact=d.get('contact','')[:200],address=d.get('address','')[:240])))
    if route=='/purchases/quote':
        return quote(d)
    if route=='/purchases/import':
        return spreadsheet(d.get('file'))
    if route=='/purchases':
        if request.method=='GET':
            rows=dated(Purchase.objects.filter(invoice_at__isnull=False),q,'invoice_at')
            if q.get('status'):
                rows=rows.filter(status=q['status'])
            return listing(rows,q,summary)
        supplier_obj=find(Supplier,d['supplier_id']) if d.get('supplier_id') else None
        terms=quote(d)
        p=Purchase.objects.create(vendor=supplier_obj,supplier=supplier_obj.name if supplier_obj else '',
            actor=u,invoice_at=parse_datetime(d['invoice_at']),number=label(d['external_ref'],80),
            lines=terms.pop('lines'),terms=terms)
        return dict(purchase=summary(p))
    p=find(Purchase,params['id'])
    ensure(p.invoice_at,'LEGACY_INVOICE',409)
    action=route.split('/')[-1]
    if action=='receipts':
        return receive(p,u,d['lines'])
    if action=='attachment':
        if request.method=='GET':
            ensure(p.attachment,'MISSING',404)
            return HttpResponse(bytes(p.attachment),content_type='image/png',headers={'Cache-Control':'private, no-store'})
        ensure(not p.attachment,'ALREADY_ATTACHED',409)
        _,p.attachment,_=photo_bytes(d.get('file'),False)
        p.save(update_fields=['attachment'])
        return dict(attached=True)
    if action=='ledger':
        return listing(p.supplierentry_set.all(),q,lambda x:dict(id=uid(x.pk),kind=x.kind,
            amount=str(x.amount),details=x.details,at=x.created))
    if action in ('returns','payments'):
        ref=label(d['reference'])
        ensure(not p.supplierentry_set.filter(details__reference=ref).exists(),'REFERENCE_USED',409)
        if action=='returns':
            value=supplier_return(p,u,d)
        else:
            value=D(money(cents(d['amount'])))
            ensure(0<value<=D(summary(p)['due']),'OVERPAYMENT',409)
        entry=SupplierEntry.objects.create(actor=u,purchase=p,kind='return' if action=='returns' else 'payment',
            amount=value,details={**d,'reference':ref})
        pair(u,f'vendor:{entry.pk}','payable','inventory' if action=='returns' else 'supplier_funds',value,ref)
        return dict(purchase=summary(p))
    return dict(purchase=summary(p),lines=p.lines)
