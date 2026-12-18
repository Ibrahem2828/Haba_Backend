from django.conf import settings
from django.utils.timezone import now
from django.db.models import Q
from .api import *
from .models import Category,Product,Variant,Movement,Lot,Purchase,Hold,Notice
from .accounts import notify

locations=('shop','warehouse')
def reserved(v,loc):
    return Hold.objects.filter(variant=v,location=loc,status='active',expires__gt=now()).count()

def available(v,loc):
    return getattr(v,loc)-reserved(v,loc)

def allocate(v):
    for loc in locations:
        if available(v,loc)>0:return loc
    raise ConflictError('OUT_OF_STOCK')

def move(v,loc,delta,u,reason):
    require(available(v,loc)+delta>=0,'OUT_OF_STOCK')
    balance=getattr(v,loc)+delta
    setattr(v,loc,balance)
    v.version+=1
    v.save()
    Movement.objects.create(variant=v,location=loc,delta=delta,actor=u,reason=reason,balance=balance)

def stock(v):
    return dict(variantId=v.pk,productId=v.product_id,sku=v.sku,name=v.product.name,size=v.size,color=v.color,
        fabric=v.fabric,price=v.price,currency=settings.CURRENCY,version=v.version,shelves=v.shelves,
        locations={l:dict(actual=getattr(v,l),reserved=reserved(v,l),available=available(v,l)) for l in locations})

@endpoint('categories',public=True)
def categories(u,q):
    return listing(Category.objects.all(),q,lambda c:dict(id=c.pk,name=c.name))

@endpoint('staff/categories','catalog',form('CategoryInput',id=num(required=False),name=text(100)))
def category(u,d):
    c=get(Category,pk=d['id']) if 'id' in d else Category()
    c.name=d['name']
    c.save()
    return dict(id=c.pk)

@endpoint('staff/products','catalog',form('ProductInput',id=num(required=False),categoryId=num(),name=text(150),
    description=text(3000,allow_blank=True),images=s.ListField(child=s.URLField(max_length=500),max_length=12),
    published=s.BooleanField(),archived=s.BooleanField()))
def product(u,d):
    p=get(Product,pk=d['id']) if 'id' in d else Product()
    publish=d['published'] and not p.published
    require(not (d['published'] and d['archived']),'ARCHIVED')
    require(all(i.startswith('https://') for i in d['images']),'HTTPS_REQUIRED')
    p.category=get(Category,pk=d['categoryId'])
    for k in ('name','description','images','published','archived'):setattr(p,k,d[k])
    p.save()
    if publish:
        Notice.objects.bulk_create([Notice(user_id=i,event='new_product',target=p.pk) for i in
            Profile.objects.filter(news=True,role='customer').values_list('user_id',flat=True)],batch_size=500)
    return dict(productId=p.pk)

@endpoint('staff/variants','catalog',form('VariantInput',id=num(required=False),productId=num(),sku=text(80),
    size=text(40),color=text(60),fabric=text(80),price=money(),shop=text(80,allow_blank=True),warehouse=text(80,allow_blank=True)))
def variant(u,d):
    p=get(Product,pk=d['productId'],archived=False)
    v=get(Variant,pk=d['id'],product=p) if 'id' in d else Variant(product=p)
    require(d['price']>0,'PRICE')
    for k in ('sku','size','color','fabric','price'):setattr(v,k,d[k])
    v.shelves={k:d[k] for k in locations}
    v.version+=1
    v.save()
    return dict(variantId=v.pk,version=v.version,price=v.price)

def search(q):
    term=q.get('q','')[:120]
    vs=Variant.objects.filter(Q(product__name__icontains=term)|Q(sku__icontains=term)|Q(product__category__name__icontains=term)).select_related('product')
    for k in ('color','size','fabric'):
        if k in q:vs=vs.filter(**{k+'__iexact':q[k]})
    for k,field in [('minPrice','price__gte'),('maxPrice','price__lte')]:
        if k in q:vs=vs.filter(**{field:money().run_validation(q[k])})
    if 'categoryId' in q:vs=vs.filter(product__category_id=num().run_validation(q['categoryId']))
    return vs

@endpoint('catalog',public=True)
def catalog(u,q):
    vs=search(q).filter(product__published=True,product__archived=False)
    def render(p):
        return dict(productId=p.pk,name=p.name,description=p.description,images=p.images,categoryId=p.category_id,
            variants=[dict(variantId=v.pk,color=v.color,size=v.size,fabric=v.fabric,price=v.price,currency=settings.CURRENCY,
            available=any(available(v,l)>0 for l in locations)) for v in vs.filter(product=p)])
    return listing(Product.objects.filter(pk__in=vs.values('product_id')),q,render)

@endpoint('staff/inventory','staff')
def inventory(u,q):return listing(search(q),q,stock)

@endpoint('staff/movements','inventory')
def movements(u,q):
    return listing(Movement.objects.all(),q,lambda x:dict(id=x.pk,actor=x.actor_id,variantId=x.variant_id,
        location=x.location,delta=x.delta,balance=x.balance,reason=x.reason,created=x.created))

purchase_line=form('PurchaseLine',variantId=num(),quantity=num(),cost=money(),location=choice(*locations))
@endpoint('staff/purchases/create','purchase',form('PurchaseInput',number=text(80),supplier=text(150),lines=purchase_line(many=True,allow_empty=False,max_length=100)))
def purchase(u,d):
    for row in d['lines']:get(Variant,pk=row['variantId'])
    p=Purchase.objects.create(actor=u,**clean(d))
    return dict(id=p.pk)

@endpoint('staff/purchases','purchase')
def purchases(u,q):
    return listing(Purchase.objects.all(),q,lambda p:dict(id=p.pk,number=p.number,supplier=p.supplier,lines=p.lines,received=p.received))

@endpoint('staff/purchases/<int:pk>/receive','purchase',form('Receive'))
def receive(u,d,pk):
    p=get(Purchase,pk=pk)
    require(not p.received,'ALREADY_RECEIVED')
    for row in p.lines:
        v=get(Variant,pk=row['variantId'])
        Lot.objects.create(variant=v,purchase=p,cost=row['cost'],remaining=row['quantity'])
        move(v,row['location'],row['quantity'],u,f'purchase:{pk}')
    p.received=now()
    p.save()
    return dict(received=p.received)

@endpoint('staff/transfer','inventory',form('Transfer',variantId=num(),location=choice(*locations),quantity=num(),reason=text()))
def transfer(u,d):
    v=get(Variant,pk=d['variantId'])
    src=d['location']
    move(v,src,-d['quantity'],u,d['reason'])
    move(v,next(l for l in locations if l!=src),d['quantity'],u,d['reason'])
    return stock(v)

def consume(v,n):
    lots=Lot.objects.filter(variant=v,remaining__gt=0).order_by('pk')
    if lots.values('cost').order_by().distinct().count()>1:
        require(settings.COST_POLICY=='fifo','COST_POLICY_REQUIRED')
    for lot in lots:
        count=min(n,lot.remaining)
        lot.remaining-=count
        lot.save()
        yield lot,count
        n-=count
        if not n:return
    raise ConflictError('MISSING_COST')

@endpoint('staff/count','inventory',form('Count',variantId=num(),location=choice(*locations),actual=s.IntegerField(min_value=0,max_value=2147483647),reason=text(),lotId=num(required=False)))
def count(u,d):
    v=get(Variant,pk=d['variantId'])
    loc=d['location']
    delta=d['actual']-getattr(v,loc)
    if delta<0:list(consume(v,-delta))
    if delta>0:
        lot=get(Lot,pk=d.get('lotId'),variant=v)
        lot.remaining+=delta
        lot.save()
    move(v,loc,delta,u,d['reason'])
    return stock(v)

