from pathlib import Path
from reportlab.pdfgen import canvas
from reportlab.lib.pagesizes import A4
from PIL import Image,ImageDraw

root=Path(__file__).resolve().parent.parent
target=root/'examples'
target.mkdir(exist_ok=True)
pdf=canvas.Canvas(str(target/'text-statement.pdf'),pagesize=A4)
pdf.setFont('Courier',8)
lines=['date;account;currency;amount;description;external_id','2026-09-01;DEMO-PDF;RUB;100.25;Payment;pdf-1','2026-09-02;DEMO-PDF;RUB;-30.10;Service;pdf-2']
for i,line in enumerate(lines):pdf.drawString(30,800-i*18,line)
pdf.save()
img=Image.new('RGB',(1200,400),'white');draw=ImageDraw.Draw(img)
draw.text((30,30),'SYNTHETIC SCANNED STATEMENT\nDate: 2026-09-01\nAmount: 100.25 RUB\nOCR required',fill='black',font_size=28)
img.save(target/'scan-statement.png')
img.save(target/'scan-statement.jpg')
pdf=canvas.Canvas(str(target/'scan-statement.pdf'),pagesize=A4)
pdf.drawInlineImage(img,25,600,width=540,height=180);pdf.save()
print('Synthetic PDF / PNG / JPG fixtures created')
