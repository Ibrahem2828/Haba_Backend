from django.db import models as m
from django.contrib.auth.models import User

def ref(model):
    return m.ForeignKey(model,on_delete=m.PROTECT)

class Record(m.Model):
    created=m.DateTimeField(auto_now_add=True)
    class Meta:
        abstract=True

class Profile(m.Model):
    user=m.OneToOneField(User,on_delete=m.PROTECT)
    role=m.CharField(max_length=16,default='customer')
    grants=m.JSONField(default=list)
    news=m.BooleanField(default=True)

class Session(Record):
    user=ref(User)
    digest=m.CharField(max_length=64,unique=True)
    expires=m.DateTimeField()

class Journal(Record):
    actor=ref(User)
    key=m.CharField(max_length=100)
    fingerprint=m.CharField(max_length=64)
    route=m.CharField(max_length=240)
    result=m.JSONField()
    class Meta:
        unique_together=('actor','key')

class Category(m.Model):
    name=m.CharField(max_length=100,unique=True)

class Product(Record):
    category=ref(Category)
    name=m.CharField(max_length=150)
    description=m.TextField(blank=True)
    images=m.JSONField(default=list)
    published=m.BooleanField(default=False)
    archived=m.BooleanField(default=False)

class Variant(m.Model):
    product=ref(Product)
    sku=m.CharField(max_length=80,unique=True)
    size=m.CharField(max_length=40)
    color=m.CharField(max_length=60)
    fabric=m.CharField(max_length=80)
    price=m.DecimalField(max_digits=16,decimal_places=2)
    shop=m.PositiveIntegerField(default=0)
    warehouse=m.PositiveIntegerField(default=0)
    shelves=m.JSONField(default=dict)
    version=m.PositiveIntegerField(default=0)

class Purchase(Record):
    supplier=m.CharField(max_length=150)
    number=m.CharField(max_length=80)
    lines=m.JSONField()
    actor=ref(User)
    received=m.DateTimeField(null=True)
    class Meta:
        unique_together=('supplier','number')

class Lot(Record):
    purchase=ref(Purchase)
    variant=ref(Variant)
    cost=m.DecimalField(max_digits=16,decimal_places=2)
    remaining=m.PositiveIntegerField()

class Movement(Record):
    variant=ref(Variant)
    actor=ref(User)
    location=m.CharField(max_length=10)
    delta=m.IntegerField()
    reason=m.TextField()
    balance=m.PositiveIntegerField()

class Hold(Record):
    variant=ref(Variant)
    customer=ref(User)
    mode=m.CharField(max_length=12)
    status=m.CharField(max_length=20)
    location=m.CharField(max_length=10,blank=True)
    expires=m.DateTimeField(null=True)
    amount=m.DecimalField(max_digits=16,decimal_places=2,default=0)
    reference=m.CharField(max_length=100,null=True,unique=True)
    confirmed_by=m.ForeignKey(User,on_delete=m.PROTECT,null=True,related_name='+')
    confirmed_at=m.DateTimeField(null=True)

class Request(Record):
    customer=ref(User)
    details=m.JSONField()
    status=m.CharField(max_length=20,default='new')

class Notice(Record):
    user=ref(User)
    event=m.CharField(max_length=60)
    target=m.BigIntegerField()
    seen=m.BooleanField(default=False)

class Invoice(Record):
    actor=ref(User)
    customer=m.ForeignKey(User,null=True,on_delete=m.PROTECT,related_name='+')
    hold=m.OneToOneField(Hold,null=True,on_delete=m.PROTECT)
    total=m.DecimalField(max_digits=18,decimal_places=2)
    due=m.DecimalField(max_digits=18,decimal_places=2,default=0)
    debtor=m.CharField(max_length=120,blank=True)
    plan=m.JSONField(default=list)
    settlement=m.CharField(max_length=20)

class Line(m.Model):
    invoice=ref(Invoice)
    variant=ref(Variant)
    lot=ref(Lot)
    label=m.CharField(max_length=400)
    location=m.CharField(max_length=10)
    quantity=m.PositiveIntegerField()
    returned=m.PositiveIntegerField(default=0)
    price=m.DecimalField(max_digits=16,decimal_places=2)
    discount=m.DecimalField(max_digits=16,decimal_places=2)

class Reversal(Record):
    actor=ref(User)
    line=ref(Line)
    reason=m.TextField()
    sellable=m.BooleanField()
    replacement=m.ForeignKey(Line,null=True,on_delete=m.PROTECT,related_name='+')

class Payment(Record):
    actor=ref(User)
    invoice=ref(Invoice)
    amount=m.DecimalField(max_digits=18,decimal_places=2)

class Expense(Record):
    actor=ref(User)
    reason=m.TextField()
    amount=m.DecimalField(max_digits=16,decimal_places=2)

class Conflict(Record):
    actor=ref(User)
    operation=m.CharField(max_length=100)
    payload=m.JSONField()
    resolution=m.TextField(blank=True)
    class Meta:
        unique_together=('actor','operation')
import uuid

class Identity(m.Model):
    id=m.UUIDField(primary_key=True,default=uuid.uuid4,editable=False)
    user=m.OneToOneField(User,on_delete=m.PROTECT)
    phone=m.CharField(max_length=16,unique=True)
    version=m.PositiveIntegerField(default=1)
    verified=m.BooleanField(default=False)

class Device(m.Model):
    id=m.UUIDField(primary_key=True)
    owner=ref(Identity)
    app=m.CharField(max_length=10)
    revoked=m.DateTimeField(null=True)
    seen=m.DateTimeField(auto_now=True)

class Credential(m.Model):
    device=ref(Device)
    access=m.OneToOneField(Session,on_delete=m.CASCADE)
    refresh=m.CharField(max_length=64,unique=True)
    deadline=m.DateTimeField()

class Challenge(Record):
    id=m.UUIDField(primary_key=True,default=uuid.uuid4)
    phone=m.CharField(max_length=16)
    purpose=m.CharField(max_length=10)
    digest=m.CharField(max_length=64)
    attempts=m.PositiveIntegerField(default=0)
    consumed=m.BooleanField(default=False)

class Event(Record):
    id=m.UUIDField(primary_key=True,default=uuid.uuid4)
    actor=m.ForeignKey(Identity,on_delete=m.PROTECT,null=True)
    action=m.CharField(max_length=60)
    entity=m.CharField(max_length=30)
    target=m.UUIDField()
    request_id=m.UUIDField(default=uuid.uuid4)
    reason=m.CharField(max_length=240,blank=True)
