from django.db import migrations, models as m
from django.conf import settings


def fields():
    return [
        ('id',m.BigAutoField(auto_created=True,primary_key=True,serialize=False,verbose_name='ID')),
        ('created',m.DateTimeField(auto_now_add=True)),
        ('actor',m.ForeignKey(to=settings.AUTH_USER_MODEL,on_delete=m.PROTECT)),
    ]


class Migration(migrations.Migration):
    dependencies=[('shop','0009_quota_lease_discountrule_receipt_syncreview_till_and_more')]
    operations=[
        migrations.AddField(model_name='reversal',name='units',field=m.PositiveIntegerField(default=1)),
        migrations.CreateModel(name='Posting',fields=fields()+[
            ('source',m.CharField(max_length=100,unique=True)),
            ('debit',m.CharField(max_length=32)),
            ('credit',m.CharField(max_length=32)),
            ('amount',m.DecimalField(max_digits=26,decimal_places=6)),
            ('memo',m.CharField(max_length=240,blank=True)),
        ],options={'constraints':[
            m.CheckConstraint(condition=m.Q(amount__gt=0),name='posting_positive'),
            m.CheckConstraint(condition=~m.Q(debit=m.F('credit')),name='posting_distinct'),
        ]}),
        migrations.CreateModel(name='FinanceRule',fields=fields()+[
            ('scope',m.CharField(max_length=80,db_index=True)),
            ('terms',m.JSONField()),
        ]),
    ]
