from decimal import Decimal
from .models import Posting


def pair(actor,source,debit,credit,value,memo=''):
    amount=Decimal(value)
    if amount:
        Posting.objects.create(actor=actor,source=source,debit=debit,credit=credit,
                               amount=amount,memo=memo[:240])
