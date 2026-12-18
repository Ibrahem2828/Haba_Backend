from django.db import migrations
import hashlib
import json
import unicodedata


def seed(apps,schema_editor):
    location=apps.get_model('shop','Location')
    roots={}
    for k,label,kind in [('shop','المحل','store'),('warehouse','المستودع','warehouse')]:
        roots[k]=location.objects.create(kind=kind,code=k.upper(),label=label)
    for v in apps.get_model('shop','Variant').objects.all().iterator():
        attrs={k:' '.join(unicodedata.normalize('NFKC',getattr(v,k)).split()) for k in ['color','size','fabric']}
        v.attributes=attrs
        v.signature=hashlib.sha256(json.dumps(attrs,sort_keys=True,ensure_ascii=False).casefold().encode()).hexdigest()
        v.save()
        for key,root in roots.items():
            if v.shelves.get(key) or getattr(v,key):
                v.locations.add(root)


class Migration(migrations.Migration):
    dependencies=[('shop','0004_photo_pricechange_category_active_category_parent_and_more')]
    operations=[migrations.RunPython(seed,migrations.RunPython.noop)]
