from decimal import Decimal,ROUND_HALF_UP
from django.http import JsonResponse
from django.conf import settings
from django.db import DatabaseError
from .api import *
from .models import Lot,Invoice,Payment,Product
from .sales import invoice

@endpoint('ready',public=True)
def ready(u,q):
    try:
        Invoice.objects.exists()
        return dict(status='ready')
    except DatabaseError:
        return JsonResponse({'status':'unavailable'},status=503)

@endpoint('staff/audit','manager')
def audit(u,q):
    return listing(Journal.objects.all(),q,lambda j:dict(id=j.pk,route=j.route,actor=j.actor_id,created=j.created,result=j.result))

@endpoint('staff/products/index','catalog')
def products(u,q):
    return listing(Product.objects.all(),q,lambda p:dict(productId=p.pk,name=p.name,categoryId=p.category_id,
        images=p.images,description=p.description,published=p.published,archived=p.archived))

@endpoint('staff/lots','finance')
def lots(u,q):
    return listing(Lot.objects.all(),q,lambda l:dict(lotId=l.pk,purchaseId=l.purchase_id,variantId=l.variant_id,
        cost=l.cost,remaining=l.remaining))

@endpoint('staff/price','finance',form('Pricing',lotId=num(),percent=money(required=False),price=money(required=False)))
def pricing(u,d):
    check(u,'catalog')
    check(u,'price')
    lot=get(Lot,pk=d['lotId'])
    v=lot.variant
    basis=settings.MARGIN_BASIS
    require(basis in ['cost','sale'] and lot.cost>0,'MARGIN_BASIS_REQUIRED')
    require(('price' in d)!=('percent' in d),'ONE_INPUT_REQUIRED')
    if 'percent' in d:
        frac=d['percent']/100
        require(basis=='cost' or frac<1,'PERCENT')
        price=lot.cost*(1+frac) if basis=='cost' else lot.cost/(1-frac)
    else:price=d['price']
    price=price.quantize(Decimal('0.01'),rounding=ROUND_HALF_UP)
    require(0<price<10**14,'PRICE')
    percent=(price-lot.cost)*100/(lot.cost if basis=='cost' else price)
    old=v.price
    from .models import PriceChange
    PriceChange.objects.create(variant=v,actor=u,before=old,after=price)
    v.price=price
    v.version+=1
    v.save()
    return dict(variantId=v.pk,oldPrice=old,price=price,percent=round(percent,2),basis=basis,lotId=lot.pk)

@endpoint('staff/debts','credit')
def debts(u,q):
    return listing(Invoice.objects.filter(settlement='credit'),q,lambda i:dict(id=i.pk,debtor=i.debtor,
        total=i.total,due=i.due,plan=i.plan,payments=list(Payment.objects.filter(invoice=i).values('amount','created','actor_id'))))

@endpoint('staff/invoices/<int:pk>/export','sale')
def export_invoice(u,q,pk):
    response=JsonResponse(invoice(get(Invoice,pk=pk)),json_dumps_params={'ensure_ascii':False})
    response['Content-Disposition']=f'attachment; filename="invoice-{pk}.json"'
    response['Cache-Control']='no-store'
    return response
