from getpass import getpass
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from shop.identity import create, phone, Reject, event

class Command(BaseCommand):
    help='Provision the first manager or a restricted support account interactively'

    def add_arguments(self, parser):
        parser.add_argument('role',choices=['manager','support'])

    @transaction.atomic
    def handle(self,*args,**options):
        try:
            number=phone(input('Mobile: '))
            secret=getpass('Password: ')
            if secret!=getpass('Confirm: '):
                raise CommandError('Mismatch')
            account=create(number,secret,options['role'])
            event(account,'provision',account)
        except Reject as e:
            raise CommandError(e.code)
