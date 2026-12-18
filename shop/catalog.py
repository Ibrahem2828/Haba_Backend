"""HR-SRS-C02. Serialize catalog mutations with the store transaction lock."""
import json
import re
import uuid
import unicodedata
from decimal import Decimal
from io import BytesIO

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.http import HttpResponse
from django.urls import path
from drf_spectacular.utils import extend_schema
from jsonschema import Draft202012Validator, FormatChecker
from PIL import Image, ImageChops, ImageDraw, ImageOps, UnidentifiedImageError
from rest_framework.decorators import api_view, parser_classes, permission_classes
from rest_framework.parsers import JSONParser, MultiPartParser
from rest_framework.permissions import AllowAny
from rest_framework.response import Response

from .api import allowed, lock
from .identity import ensure, Reject, digest
from .models import Category, Product, Variant, Location, Photo, PriceChange, Notice, Profile

contract=json.loads((settings.BASE_DIR/'cycle02.json').read_text(encoding='utf8'))
routes=[]


def uid(n):
    return str(uuid.UUID(int=n))


def key(value):
    number=uuid.UUID(str(value)).int
    ensure(0<number<2**63,'MISSING',404)
    return number


def find(model,identifier):
    row=model.objects.filter(pk=key(identifier)).first()
    ensure(row,'MISSING',404)
    return row


def label(value,n=100):
    value=' '.join(unicodedata.normalize('NFKC',value).split())
    ensure(0<len(value)<=n)
    return value


def authorize(user,grant):
    ensure(allowed(user,grant),'DENIED',403)


def listing(rows,q,render):
    if q.get('cursor'):
        rows=rows.filter(pk__gt=key(q['cursor']))
    data=list(rows.order_by('pk')[:51])
    result={'items':[render(x) for x in data[:50]]}
    if len(data)>50:
        result['next_cursor']=uid(data[49].pk)
    return result


def group(x):
    data=dict(id=uid(x.pk),version=x.version,active=x.active)
    if x.parent_id:
        data['parent_id']=uid(x.parent_id)
    if isinstance(x,Category):
        data['name']=x.name
    else:
        data.update(kind=x.kind,code=x.code,label=x.label)
    return data


def media(x):
    return dict(id=str(x.pk),url=f'/api/v1/media/{x.pk}',position=x.position,
                status='cutout' if x.cutout else 'original')


def product(x):
    return dict(id=uid(x.pk),code=x.code,name=x.name,description=x.description,version=x.version,
        category_id=uid(x.category_id),status='archived' if x.archived else 'published' if x.published else 'draft',
        media=[media(a) for a in x.photo_set.filter(removed=False).only('id','position','cutout').order_by('position')])


def variant(x):
    return dict(id=uid(x.pk),product_id=uid(x.product_id),sku=x.sku,
        attributes=x.attributes or dict(size=x.size,color=x.color,fabric=x.fabric),
        sale_price=str(x.price),active=x.active,version=x.version,
        location_ids=[uid(pk) for pk in x.locations.values_list('pk',flat=True)])


def photo_bytes(upload,remove):
    ensure(upload and upload.size<=5*1024*1024,'IMAGE_SIZE',413)
    raw=upload.read()
    try:
        with Image.open(BytesIO(raw)) as im:
            ensure(im.format in ('JPEG','PNG','WEBP') and not getattr(im,'is_animated',False),'IMAGE_TYPE',415)
            ensure(im.width*im.height<=12000000,'IMAGE_SIZE',413)
            im.thumbnail((1200,1200))
            image=ImageOps.exif_transpose(im).convert('RGBA')
    except (UnidentifiedImageError,OSError,Image.DecompressionBombError,SyntaxError):
        raise Reject('IMAGE_TYPE',415)
    changed=False
    if remove:
        rgb=image.convert('RGB')
        w,h=rgb.size
        bg=rgb.getpixel((0,0))
        diff=ImageChops.difference(rgb,Image.new('RGB',rgb.size,bg))
        r,g,b=diff.split()
        mask=ImageChops.lighter(r,ImageChops.lighter(g,b)).point(lambda c:255 if c>22 else 0)
        if all(mask.getpixel(p)==0 for p in [(0,h-1),(w-1,0),(w-1,h-1)]):
            ImageDraw.floodfill(mask,(0,0),128)
            ratio=mask.histogram()[128]/(w*h)
            if .08<ratio<.94:
                image.putalpha(ImageChops.darker(image.getchannel('A'),mask.point(lambda x:0 if x==128 else 255)))
                changed=True
    out=BytesIO()
    image.info.clear()
    image.save(out,'PNG')
    return raw,out.getvalue(),changed


@extend_schema(exclude=True)
@api_view(['GET'])
@permission_classes([AllowAny])
def preview(request,pk):
    row=Photo.objects.filter(pk=pk,removed=False).select_related('product__category').first()
    if not row or not ((row.product.published and row.product.category.active and not row.product.archived)
                       or (request.user.is_authenticated and allowed(request.user,'staff'))):
        return Response(status=404)
    response=HttpResponse(bytes(row.preview),content_type='image/png')
    response['Cache-Control']='private, no-store'
    return response


def version(row,d):
    ensure(row.version==d['expected_version'],'VERSION_CONFLICT',409)
    row.version+=1


def groups(user,model,method,pk,q,d):
    cat=model==Category
    if method=='GET':
        rows=model.objects.all()
        if 'active' in q:
            rows=rows.filter(active=q['active']=='true')
        if not cat and 'kind' in q:
            rows=rows.filter(kind=q['kind'])
        return listing(rows,q,group)
    authorize(user,'catalog' if cat else 'inventory')
    row=find(model,pk) if pk else model()
    if pk:
        version(row,d)
    if cat:
        row.name=label(d.get('name',row.name))
    else:
        row.label=label(d.get('label',row.label))
        if not pk:
            row.kind=d['kind']
            row.code=label(d['code'],40).upper()
    if d.get('parent_id'):
        parent=find(model,d['parent_id'])
        ensure(parent.active and (cat or parent.kind==row.kind),'INVALID_PARENT')
        node=parent
        while node:
            ensure(node.pk!=row.pk,'INVALID_PARENT')
            node=node.parent
        row.parent=parent
    if d.get('active') is False:
        ensure(not model.objects.filter(parent=row,active=True).exists(),'HAS_CHILDREN',409)
        used=Product.objects.filter(category=row,archived=False) if cat else row.variant_set.filter(active=True)
        ensure(not used.exists() and (cat or row.parent_id),'IN_USE',409)
    row.active=d.get('active',row.active)
    ensure(not row.active or not row.parent_id or row.parent.active,'INVALID_PARENT')
    row.save()
    return {'category' if cat else 'location':group(row)}


def write_variant(u,p,v,d):
    authorize(u,'catalog')
    ensure(not p.archived,'ARCHIVED',409)
    if v.pk:
        version(v,d)
    else:
        v.version=1
        v.sku=label(d.get('sku',f'{p.code}-{p.variant_set.count()+1:02d}'),80).upper()
        ensure(not Variant.objects.filter(sku__iexact=v.sku).exists(),'SKU_DUPLICATE',409)
    if 'attributes' in d:
        attrs={label(k,40).casefold():label(val,80) for k,val in d['attributes'].items()}
        ensure({'size','color','fabric'}<=attrs.keys() and len(attrs)<=15,'ATTRIBUTES')
        ensure(len(attrs['size'])<=40 and len(attrs['color'])<=60)
        v.attributes=attrs
        v.size,v.color,v.fabric=attrs['size'],attrs['color'],attrs['fabric']
        v.signature=digest(json.dumps(attrs,sort_keys=True,ensure_ascii=False).casefold())
        ensure(not p.variant_set.exclude(pk=v.pk).filter(signature=v.signature).exists(),'VARIANT_DUPLICATE',409)
    if 'sale_price' in d:
        authorize(u,'price')
        ensure(re.fullmatch(r'[0-9]{1,14}(?:\.[0-9]{1,2})?',d['sale_price']),'PRICE')
        price=Decimal(d['sale_price'])
        ensure(price>0,'PRICE')
        if v.pk and v.price!=price:
            PriceChange.objects.create(actor=u,variant=v,before=v.price,after=price)
        v.price=price
    v.active=d.get('active',v.active)
    if not v.active:
        ensure(not v.shop and not v.warehouse,'IN_STOCK',409)
        ensure(not p.published or p.variant_set.exclude(pk=v.pk).filter(active=True).exists(),'LAST_VARIANT',409)
    v.save()
    if 'location_ids' in d:
        ids={key(a) for a in d['location_ids']}
        locations=list(Location.objects.filter(pk__in=ids,active=True))
        ensure(len(ids)==len(locations) and ids,'INVALID_LOCATION')
        v.locations.set(locations)
        v.shelves={('shop' if x.kind=='store' else 'warehouse'):x.label for x in locations}
        v.save(update_fields=['shelves'])
    return dict(variant=variant(v))


def execute(request,route,pk,media_id,d):
    u,q,method=request.user,request.query_params,request.method
    authorize(u,'staff')
    if route.startswith('/categories') or route.startswith('/locations'):
        return groups(u,Category if route.startswith('/categories') else Location,method,pk,q,d)
    if route in ['/products','/variants'] and method=='GET':
        term=q.get('q','').strip()[:100]
        clause=Q(name__icontains=term)|Q(variant__sku__icontains=term)
        if re.fullmatch('HR-[0-9]{1,15}',term.upper()):
            clause|=Q(pk=int(term[3:]))
        rows=Product.objects.filter(clause).distinct()
        if 'category_id' in q:
            rows=rows.filter(category_id=key(q['category_id']))
        if route=='/products':
            if 'status' in q:
                rows=rows.filter(archived=q['status']=='archived',published=q['status']=='published')
            return listing(rows,q,product)
        variants=Variant.objects.filter(product__in=rows)
        if term and Variant.objects.filter(sku__iexact=term).exists():
            variants=variants.filter(sku__iexact=term)
        for k in ('color','size','fabric'):
            if k in q:
                variants=variants.filter(**{k+'__iexact':q[k]})
        return listing(variants,q,variant)
    if route.startswith('/variants/'):
        v=find(Variant,pk)
        if method=='GET':
            authorize(u,'history')
            return listing(v.pricechange_set.all(),q,lambda x:dict(variant_id=uid(v.pk),
                old_price=str(x.before),new_price=str(x.after),actor_id=str(x.actor.identity.pk),at=x.created))
        return write_variant(u,v.product,v,d)
    p=find(Product,pk) if pk else Product()
    if method=='GET':
        return dict(product=product(p),variants=[variant(x) for x in p.variant_set.all()])
    authorize(u,'catalog')
    if route.endswith('/variants'):
        return write_variant(u,p,Variant(product=p),d)
    if '/media' in route:
        photos=p.photo_set.filter(removed=False)
        if media_id:
            ensure(photos.filter(pk=media_id).update(removed=True),'MISSING',404)
            return dict(removed=True)
        ensure(photos.count()<8,'IMAGE_LIMIT',409)
        pos=int(d.get('position',-1))
        ensure(0<=pos<8 and not photos.filter(position=pos).exists(),'POSITION',409)
        original,preview_data,cut=photo_bytes(d.get('file'),d.get('remove_background')=='true')
        x=Photo.objects.create(product=p,position=pos,original=original,preview=preview_data,cutout=cut)
        return dict(media=media(x))
    if pk:
        version(p,d)
    if 'category_id' in d:
        p.category=find(Category,d['category_id'])
        ensure(p.category.active,'INVALID_CATEGORY')
    p.name=label(d.get('name',p.name),150)
    p.description=d.get('description',p.description)
    ensure(len(p.description)<=3000)
    was=p.published
    if 'status' in d:
        ensure(d['status'] in ['published','archived','draft'])
        authorize(u,'publish')
        p.published=d['status']=='published'
        p.archived=d['status']=='archived'
        if p.published:
            ensure(p.variant_set.filter(active=True).exists(),'NO_VARIANTS',409)
        if p.archived:
            ensure(not p.variant_set.filter(Q(shop__gt=0)|Q(warehouse__gt=0)).exists(),'IN_STOCK',409)
    p.save()
    if p.published and not was:
        Notice.objects.bulk_create([Notice(user_id=n,event='new_product',target=p.pk) for n in
            Profile.objects.filter(news=True,role='customer').values_list('user_id',flat=True)])
    return dict(product=product(p))


def endpoint(route,operations):
    @extend_schema(exclude=True)
    @api_view([m.upper() for m in operations])
    @parser_classes([JSONParser,MultiPartParser])
    def view(request,pk=None,media_id=None):
        op=operations[request.method.lower()]
        try:
            d=request.data
            if 'requestBody' in op and '/media' not in route:
                schema=op['requestBody']['content']['application/json']['schema']
                ensure(Draft202012Validator(schema,format_checker=FormatChecker()).is_valid(d))
                ensure(set(d)<=set(schema['properties']))
            with transaction.atomic():
                if request.method!='GET':
                    lock()
                result=execute(request,route,pk,media_id,d)
            return Response(result,status=int(next(iter(op['responses']))))
        except (Reject,IntegrityError,ValueError,TypeError) as e:
            err=e if isinstance(e,Reject) else Reject('DUPLICATE',409) if isinstance(e,IntegrityError) else Reject('INVALID')
            return Response(dict(code=err.code,message=err.code,request_id=uuid.uuid4()),status=err.status)
    return path('api/v1'+route.replace('{id}','<uuid:pk>').replace('{media_id}','<uuid:media_id>'),view)


routes=[endpoint(k,v) for k,v in contract['paths'].items()]+[path('api/v1/media/<uuid:pk>',preview)]
