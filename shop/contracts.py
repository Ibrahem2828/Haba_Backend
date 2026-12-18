"""Response definitions for mobile clients."""
from drf_spectacular.utils import OpenApiResponse

def obj(**props):
    return {'type':'object','properties':props,'required':list(props)}

def array(items):
    return {'type':'array','items':items}

def page(item):
    return obj(items=array(item),nextCursor={'type':'integer','nullable':True})

string={'type':'string'}
number={'type':'integer'}
boolean={'type':'boolean'}
instant={'type':'string','format':'date-time'}
money={'type':'string','format':'decimal'}
profile=obj(id=number,role=string,grants=array(string))
login=obj(token=string,expiresAt=instant,**profile['properties'])
variant=obj(variantId=number,color=string,size=string,fabric=string,price=money,currency=string,available=boolean)
catalog=page(obj(productId=number,name=string,description=string,images=array(string),categoryId=number,variants=array(variant)))
balance=obj(actual=number,reserved=number,available=number)
stock=obj(variantId=number,productId=number,sku=string,name=string,size=string,color=string,fabric=string,price=money,
    currency=string,version=number,shelves={'type':'object'},locations=obj(shop=balance,warehouse=balance))
hold=obj(id=number,variantId=number,mode=string,status=string,expiresAt={**instant,'nullable':True},serverTime=instant)
line=obj(id=number,label=string,price=money,discount=money,quantity=number,returned=number,actions=array(obj(type=string,created=instant)))
invoice=obj(id=number,created=instant,total=money,currency=string,due=money,deposit=money,settlement=string,plan=array(obj(date=string,amount=money)),lines=array(line))
schemas={'login':login,'identity':profile,'catalog':catalog,'inventory':page(stock),'reserve':hold,'confirm':hold,
    'my_holds':page(hold),'holds':page(obj(**hold['properties'],customerId=number,location=string)),
    'sale':invoice,'purchase_detail':invoice,'invoices':page(invoice),'purchases_mine':page(invoice),'export_invoice':invoice,
    'notifications':page(obj(id=number,event=string,target=number,seen=boolean,created=instant)),
    'categories':page(obj(id=number,name=string)),'count':stock,'transfer':stock}

def responses(name):
    result={200:schemas.get(name,dict)}
    for code in (401,403,404,409,422,429):
        result[code]=OpenApiResponse(response=obj(code=string,requestId=string,fieldErrors={}),description='Request rejected')
    return result
