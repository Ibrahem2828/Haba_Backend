from django.db import migrations


def verify(apps, schema_editor):
    Variant=apps.get_model('shop','Variant')
    Lot=apps.get_model('shop','Lot')
    Purchase=apps.get_model('shop','Purchase')
    Line=apps.get_model('shop','Line')
    for item in Variant.objects.all().iterator():
        rows=list(Lot.objects.filter(variant_id=item.pk).select_related('purchase'))
        for lot in rows:
            if lot.origin:
                continue
            candidates={line.get('location') for line in lot.purchase.lines
                        if line.get('variantId')==item.pk}
            if len(candidates)!=1 or not candidates.issubset({'shop','warehouse'}):
                raise RuntimeError(f'Confirm legacy lot location before migration: {lot.pk}')
            lot.site=candidates.pop()
            lot.origin=lot.pk
            lot.base=lot.cost
            lot.save()
        for site in ('shop','warehouse'):
            if sum(x.remaining for x in rows if x.site==site)!=getattr(item,site):
                raise RuntimeError(f'Reconcile variant {item.pk} by site before migration')
        for line in Line.objects.filter(variant=item).select_related('lot'):
            if line.location!=line.lot.site:
                raise RuntimeError(f'Reconcile legacy sale lot: {line.pk}')
    Purchase.objects.filter(received__isnull=False,invoice_at=None).update(status='received')


class Migration(migrations.Migration):
    dependencies=[('shop','0007_stockcount_scope')]
    operations=[migrations.RunPython(verify,migrations.RunPython.noop)]
