from base64 import b64decode
from io import BytesIO
from pathlib import Path
from django.conf import settings
from django.core.signing import Signer
from django.http import HttpResponse
from django.utils.timezone import localtime
from reportlab.pdfgen.canvas import Canvas
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.lib.utils import ImageReader
from reportlab.graphics.barcode import createBarcodeDrawing
from arabic_reshaper import reshape
from bidi.algorithm import get_display


def export(r):
    font=next(p for p in (Path('/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf'),Path('C:/Windows/Fonts/arial.ttf')) if p.exists())
    pdfmetrics.registerFont(TTFont('Arabic',str(font)))
    logo=ImageReader(BytesIO(b64decode((settings.BASE_DIR/'receipt-logo.b64').read_bytes())))
    buf=BytesIO()
    c=Canvas(buf,pagesize=(595,842))
    c.setTitle(r.number)

    def text(x,y,value,size=12,color='#2A1D20'):
        c.setFillColor(color)
        c.setFont('Arabic',size)
        c.drawRightString(x,y,get_display(reshape(str(value))))

    def header():
        c.drawImage(logo,36,738,106,82,mask='auto',preserveAspectRatio=True)
        text(555,786,'فاتورة مبيعات مفرق',20,'#AE202B')
        text(555,758,r.number+'   |   '+localtime(r.sold).strftime('%Y-%m-%d  %H:%M'))
        if r.clerk:
            text(555,735,'الموظف '+r.clerk[:30])
        c.setFillColor('#FBE9ED')
        c.rect(35,687,525,29,fill=1,stroke=0)
        for x,v in zip([550,344,285,191,126],['القطعة','العدد','السعر','الحسم','الصافي']):
            text(x,696,v,11)
        return 662

    y=header()
    for line in r.invoice.line_set.order_by('pk'):
        if y<260:
            c.showPage()
            y=header()
        for x,v in zip([550,344,285,191,126],[line.label[:28],line.quantity,line.price,
                line.discount*line.quantity,(line.price-line.discount)*line.quantity]):
            text(x,y,v,10)
        y-=25
    text(550,y-15,'الإجمالي بالليرة السورية   '+str(r.invoice.total),15,'#AE202B')
    for i,t in enumerate(r.tender_set.all()):
        text(550,y-44-i*22,('نقداً' if t.method=='cash' else 'شام كاش')+'   '+str(t.amount))
    from .finance import policy
    terms=policy()
    if r.invoice.due:
        text(550,y-77,'المتبقي عند الطباعة '+str(r.invoice.due))
    text(550,96,f"الإرجاع خلال {terms['minutes']} دقيقة والتبديل خلال {terms['hours']} ساعة.",11)
    text(550,68,'شكراً لاختياركم حبّة رمان',13,'#AE202B')
    proof=Signer(salt='receipt-v1').sign(r.number)
    createBarcodeDrawing('QR',value=proof,width=100,height=100).drawOn(c,36,38)
    c.save()
    return HttpResponse(buf.getvalue(),content_type='application/pdf',headers={
        'Content-Disposition':f'attachment; filename="{r.number}.pdf"','Cache-Control':'private, no-store'})
