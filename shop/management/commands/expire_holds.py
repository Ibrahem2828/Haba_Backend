from django.core.management.base import BaseCommand
from django.utils.timezone import now
from shop.reservations import expire
from shop.models import Session

class Command(BaseCommand):
    def handle(self,*args,**kwargs):
        expire()
        Session.objects.filter(credential__deadline__lte=now()).delete()
