from reportlab.pdfgen import canvas
from reportlab.lib.pagesizes import A4
from reportlab.pdfbase.pdfmetrics import stringWidth
from pypdf import PdfReader, PdfWriter
from io import BytesIO

SRC = '/Users/affa/Documents/Application Form-UG A4 15112023.pdf'
OUT = 'output/pdf/Application Form-UG A4 15112023 - filled.pdf'
W, H = A4

def fit(c, text, x, y, w, size=9, align='left', min_size=5.5):
    s=size
    while s > min_size and stringWidth(text, 'Helvetica', s) > w:
        s -= .25
    c.setFont('Helvetica', s)
    tw=stringWidth(text,'Helvetica',s)
    xx=x if align=='left' else x+(w-tw)/2
    c.drawString(xx, y, text)

def page_overlay(page_no):
    b=BytesIO(); c=canvas.Canvas(b,pagesize=A4); c.setFillColorRGB(0.05,0.05,0.05)
    def t(text,x,y,w=100,size=9,align='left'): fit(c,text,x,y,w,size,align)
    def check(x,y): c.setLineWidth(1.2); c.line(x,y,x+5,y+5); c.line(x+5,y+5,x+11,y-3)
    if page_no==1:
        pass
    elif page_no==2:
        # Personal particulars
        t('ABDULLOH USANOV',158,803,398)
        t('404616653',158,783,195); t('Muslim',425,783,130); t('Tajik',425,763,130)
        check(163,748)
        for x,ch in zip([158,173], '25'): t(ch,x,757,10,8,'center')
        for x,ch in zip([200,215], '01'): t(ch,x,757,10,8,'center')
        for x,ch in zip([250,265,280,295], '2006'): t(ch,x,757,10,8,'center')
        for x,ch in zip([364,379], '20'): t(ch,x,757,10,8,'center')
        t('usanov_2501@mail.ru',158,739,195); t('Tajik',425,739,130)
        t('+992927104010',158,719,195); t('+998883334010',425,719,130)
        # grid addresses, two lines each
        t('Chkalova Street 10/33',158,701,390,8); t('Buston, Sughd Region',158,689,390,8); t('Tajikistan',158,677,390,8)
        t('Buston',195,661,150); t('73073',365,661,70,8,'center')
        t('USANOV NURMUHAMMAD',158,642,398); check(163,620); t('Accountant',348,622,205)
        t('+992927104010',158,601,195); t('+992927104010',425,601,130)
        t('Chkalova Street 10/33',158,583,390,8); t('Buston, Sughd Region',158,571,390,8); t('Tajikistan',158,559,390,8)
        # emergency
        t('USANOV NURMUHAMMAD',158,526,398); t('+992927104010',158,506,170); t('+992927104010',343,506,190); check(163,485)
        # qualifications
        check(280,423); t('High School Graduation Certificate',338,424,215,8)
        t('2024',50,376,60,8,'center'); t('High School Graduation Certificate',100,376,160,7.2,'center'); t('School No. 75, Tashkent, Uzbekistan',265,376,225,7.2,'center'); t('Excellent - 5.0 out of 5.0',493,376,62,6.5,'center')
        check(123,324); t('5.5',493,324,40,8,'center')
        # work experience rows
        rows=[('Programming Education Center','Junior Programming Teacher','2023','2023'),('Mobile App Startup (Uzbekistan)','Mobile Application Developer','2024','2024'),('Self-Employed','Mobile Application Developer','2025','Present')]
        ys=[274,252,230]
        for (co,pos,fr,to),y in zip(rows,ys):
            t(co,35,y,220,7.2,'center'); t(pos,260,y,145,7.2,'center'); t(fr,410,y,70,8,'center'); t(to,480,y,70,7.5,'center')
    elif page_no==4:
        t('ABDULLOH USANOV',378,520,180,9)
        t('404616653',378,489,180,9)
        t('USANOV NURMUHAMMAD',378,331,180,8)
        t('ABDULLOH USANOV',350,210,190,8)
        t('404616653',350,189,190,8)
    c.save(); b.seek(0); return PdfReader(b).pages[0]

reader=PdfReader(SRC); writer=PdfWriter()
for i,p in enumerate(reader.pages):
    if i in (1,3): p.merge_page(page_overlay(i+1))
    writer.add_page(p)
with open(OUT,'wb') as f: writer.write(f)
print(OUT)
