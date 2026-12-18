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
    parent=m.ForeignKey('self',null=True,on_delete=m.PROTECT)
    active=m.BooleanField(default=True)
    version=m.PositiveIntegerField(default=1)
    name=m.CharField(max_length=100,unique=True)

class Product(Record):
    version=m.PositiveIntegerField(default=1)

    @property
    def code(self):
        return f"HR-{self.pk:06d}"

    category=ref(Category)
    name=m.CharField(max_length=150)
    description=m.TextField(blank=True)
    images=m.JSONField(default=list)
    published=m.BooleanField(default=False)
    archived=m.BooleanField(default=False)

class Variant(m.Model):
    pool=m.DecimalField(max_digits=26,decimal_places=6,null=True)

    active=m.BooleanField(default=True)
    attributes=m.JSONField(default=dict)
    locations=m.ManyToManyField('Location')
    signature=m.CharField(max_length=64,null=True)
    class Meta:
        constraints=[m.UniqueConstraint(fields=['product','signature'],name='variant_combination')]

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

class Supplier(Record):
    name=m.CharField(max_length=150,unique=True)
    contact=m.CharField(max_length=200,blank=True)
    address=m.CharField(max_length=240,blank=True)


class Purchase(Record):
    vendor=m.ForeignKey(Supplier,null=True,on_delete=m.PROTECT)
    invoice_at=m.DateTimeField(null=True)
    status=m.CharField(max_length=15,default='draft')
    terms=m.JSONField(default=dict)
    attachment=m.BinaryField(null=True)

    supplier=m.CharField(max_length=150)
    number=m.CharField(max_length=80)
    lines=m.JSONField()
    actor=ref(User)
    received=m.DateTimeField(null=True)
    class Meta:
        unique_together=('supplier','number')

class Lot(Record):
    site=m.CharField(max_length=10,default='shop')
    origin=m.PositiveBigIntegerField(null=True)
    line_id=m.UUIDField(null=True)
    base=m.DecimalField(max_digits=16,decimal_places=2,null=True)

    purchase=ref(Purchase)
    variant=ref(Variant)
    cost=m.DecimalField(max_digits=16,decimal_places=2)
    remaining=m.PositiveIntegerField()

class Movement(Record):
    source=m.UUIDField(null=True)
    kind=m.CharField(max_length=24,default='legacy')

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
    cost_method=m.CharField(max_length=12,default='fifo')
    book_cost=m.DecimalField(max_digits=22,decimal_places=6,null=True)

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
    units=m.PositiveIntegerField(default=1)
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
class Location(m.Model):
    kind=m.CharField(max_length=10)
    code=m.CharField(max_length=40,unique=True)
    label=m.CharField(max_length=100)
    parent=m.ForeignKey('self',null=True,on_delete=m.PROTECT)
    active=m.BooleanField(default=True)
    version=m.PositiveIntegerField(default=1)

class PriceChange(Record):
    variant=ref(Variant)
    actor=ref(User)
    before=m.DecimalField(max_digits=16,decimal_places=2)
    after=m.DecimalField(max_digits=16,decimal_places=2)

class Photo(Record):
    id=m.UUIDField(primary_key=True,default=uuid.uuid4)
    product=ref(Product)
    position=m.PositiveSmallIntegerField()
    original=m.BinaryField()
    preview=m.BinaryField()
    cutout=m.BooleanField(default=False)
    removed=m.BooleanField(default=False)

class StockTransfer(Record):
    actor=ref(User)
    source=ref(Location)
    destination=m.ForeignKey(Location,on_delete=m.PROTECT,related_name='+')
    lines=m.JSONField()


class StockCount(Record):
    scope=m.CharField(max_length=10,default='partial')
    actor=ref(User)
    location=ref(Location)
    snapshot=m.JSONField()
    lines=m.JSONField(default=list)
    status=m.CharField(max_length=16,default='draft')
    version=m.PositiveIntegerField(default=1)
    decision=m.JSONField(default=dict)


class Quota(Record):
    lease=m.JSONField(default=dict)
    actor=ref(User)
    device=ref(Device)
    variant=ref(Variant)
    location=ref(Location)
    qty=m.PositiveIntegerField()
    used=m.PositiveIntegerField(default=0)
    active=m.BooleanField(default=True)
    price_version=m.PositiveIntegerField()
    price=m.DecimalField(max_digits=16,decimal_places=2)
    ack=m.UUIDField(null=True,unique=True)
    resolution=m.JSONField(default=dict)


class Minimum(m.Model):
    variant=ref(Variant)
    location=ref(Location)
    qty=m.PositiveIntegerField()
    low=m.BooleanField(default=False)

    class Meta:
        unique_together=('variant','location')


class SupplierEntry(Record):
    actor=ref(User)
    purchase=ref(Purchase)
    kind=m.CharField(max_length=20)
    amount=m.DecimalField(max_digits=20,decimal_places=2)
    details=m.JSONField(default=dict)


class CostDecision(Record):
    actor=ref(User)
    method=m.CharField(max_length=12)
    reason=m.CharField(max_length=240)

class Till(Record):
    opened_by=ref(User)
    opening=m.DecimalField(max_digits=18,decimal_places=2)
    closed_by=m.ForeignKey(User,null=True,on_delete=m.PROTECT,related_name='+')
    closed=m.DateTimeField(null=True)
    counted=m.DecimalField(max_digits=18,decimal_places=2,null=True)
    reason=m.CharField(max_length=240,blank=True)
    singleton=m.BooleanField(default=True,unique=True,null=True)


class Receipt(Record):
    invoice=m.OneToOneField(Invoice,on_delete=m.PROTECT)
    operation=m.UUIDField(unique=True)
    fingerprint=m.CharField(max_length=64)
    number=m.CharField(max_length=48,unique=True)
    till=ref(Till)
    sold=m.DateTimeField()
    offline=m.BooleanField(default=False)
    reason=m.CharField(max_length=240,blank=True)
    clerk=m.CharField(max_length=80,blank=True)


class Tender(Record):
    till=ref(Till)
    actor=ref(User)
    receipt=m.ForeignKey(Receipt,null=True,on_delete=m.PROTECT)
    method=m.CharField(max_length=15)
    reference=m.CharField(max_length=100,null=True,unique=True)
    amount=m.DecimalField(max_digits=18,decimal_places=2)
    reason=m.CharField(max_length=240,blank=True)


class DiscountRule(Record):
    employee=m.ForeignKey(Identity,on_delete=m.PROTECT)
    actor=ref(User)
    percent=m.DecimalField(max_digits=5,decimal_places=2)
    reason=m.CharField(max_length=240)


class SyncReview(Record):
    operation=m.UUIDField(unique=True)
    device=ref(Device)
    fingerprint=m.CharField(max_length=64)
    payload=m.JSONField()
    error=m.CharField(max_length=64)
    resolved=m.DateTimeField(null=True)
    decision=m.JSONField(default=dict)

class Posting(Record):
    """One indivisible debit/credit pair. Corrections are new pairs."""
    actor=ref(User)
    source=m.CharField(max_length=100,unique=True)
    debit=m.CharField(max_length=32)
    credit=m.CharField(max_length=32)
    amount=m.DecimalField(max_digits=26,decimal_places=6)
    memo=m.CharField(max_length=240,blank=True)

    class Meta:
        constraints=[
            m.CheckConstraint(condition=m.Q(amount__gt=0),name='posting_positive'),
            m.CheckConstraint(condition=~m.Q(debit=m.F('credit')),name='posting_distinct'),
        ]


class FinanceRule(Record):
    actor=ref(User)
    scope=m.CharField(max_length=80,db_index=True)
    terms=m.JSONField()
