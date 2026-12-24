"""Made-up image-only PDFs with bookmarks and links whose true words are known."""
import sys, os, json, math
import numpy as np, cv2
from PIL import Image, ImageDraw, ImageFont
import pikepdf
from pikepdf import Array, Dictionary, Name, String, OutlineItem
OUT=sys.argv[1]; os.makedirs(OUT,exist_ok=True)
F='/usr/share/fonts/liberation/LiberationSerif-Regular.ttf'; f=ImageFont.truetype(F,34); big=ImageFont.truetype(F,56)
WORDS='the river ran past stone houses where people kept their boats and carried grain over old wooden bridges each autumn before winter came'.split()
K=72/200   # images are 200 dpi
def page(seed,head,n=26,w=1100,h=1600):
    """Text page; returns image and {word: pixel box} for unique marker words."""
    rng=np.random.default_rng(seed); im=Image.new('RGB',(w,h),(250,248,242)); d=ImageDraw.Draw(im); box={}
    d.text((130,110),head,font=big,fill=(20,20,20)); box['HEAD']=d.textbbox((130,110),head,font=big)
    for i in range(n):
        y=230+i*48; x=130; k=0
        while True:
            if i%5==2 and k==2: t=f'mark{chr(97+i//5)}{seed:02d}'.replace('0','o').replace('1','l')
            else: t=WORDS[int(rng.integers(len(WORDS)))]
            if i%5==2 and k==2: t='Zebra'+'abcdefgh'[i//5].upper()+'QXVKWJHY'[seed%8]+'nob'
            b=d.textbbox((x,y),t,font=f)
            if b[2]>w-120: break
            d.text((x,y),t,font=f,fill=(20,20,20))
            if t.startswith('Zebra'): box[t]=b
            x=b[2]+12; k+=1
    return im,box
def build(name,pages,outline=True,labels=None,meta=True,rotate=None,crop=None,extra=None,links=True):
    """pages: [(PIL, {word:(x0,y0,x1,y1)}, transform or None)]"""
    pdf=pikepdf.new(); truth=[]; heads=[]
    for im,box in pages:
        im=im.convert('RGB'); p=f'{OUT}/_t.jpg'; im.save(p,quality=92)
        W,H=im.size[0]*K,im.size[1]*K
        pg=pdf.add_blank_page(page_size=(W,H))
        x=pdf.make_stream(open(p,'rb').read(),Type=Name.XObject,Subtype=Name.Image,Width=im.size[0],Height=im.size[1],ColorSpace=Name.DeviceRGB,BitsPerComponent=8,Filter=Name.DCTDecode)
        pg.obj.Resources=Dictionary(XObject=Dictionary(I=x)); pg.obj.Contents=pdf.make_stream(f'q {W} 0 0 {H} 0 0 cm /I Do Q'.encode())
    n=len(pdf.pages)
    for i,(im,box) in enumerate(pages):
        H=im.size[1]*K; ann=[]
        for j,(w,b) in enumerate(sorted(box.items())):
            r=[float(v) for v in (b[0]*K,H-b[3]*K,b[2]*K,H-b[1]*K)]
            if w.startswith('HEAD'): heads.append((i,r[0],r[3])); continue
            if not links: continue
            a=Dictionary(Type=Name.Annot,Subtype=Name.Link,Rect=Array(r),Border=Array([0,0,1]))
            if j%2: a.A=Dictionary(S=Name.URI,URI=String(f'https://example.org/{w}')); truth.append((i,w,'uri'))
            else: a.Dest=Array([pdf.pages[(i+1)%n].obj,Name.XYZ,None,None,None]); truth.append((i,w,'page'))
            ann.append(pdf.make_indirect(a))
        if ann: pdf.pages[i].obj.Annots=Array(ann)
    if crop: 
        for pg in pdf.pages: pg.cropbox=Array(crop(float(pg.mediabox[2]),float(pg.mediabox[3])))
    if rotate:
        for pg in pdf.pages: pg.obj.Rotate=rotate
    if outline:
        with pdf.open_outline() as ol:
            par=None
            for k,(i,l,t) in enumerate(heads):
                it=OutlineItem(f'Chapter {k+1} – Übung',Array([pdf.pages[i].obj,Name.XYZ,l,t,None]))
                if k%2==0: ol.root.append(it); par=it; it.is_closed=(k==2)
                else: par.children.append(it); it.children.append(OutlineItem(f'Section {k+1}.1',Array([pdf.pages[i].obj,Name.FitH,t-300])))
    if labels: pdf.Root.PageLabels=pdf.make_indirect(Dictionary(Nums=Array(labels)))
    if meta:
        pdf.docinfo['/Title']='A Made-up Book: Ærø & “quotes”'; pdf.docinfo['/Author']='Doe, Jane; Roe, R.'; pdf.docinfo['/Keywords']='one, two'; pdf.Root.Lang=String('en-GB')
    if extra: extra(pdf)
    pdf.save(f'{OUT}/{name}.pdf'); json.dump(truth,open(f'{OUT}/{name}.json','w'))
def rot(im,a): return im.rotate(a,resample=Image.BICUBIC,fillcolor=(250,248,242))
def tr(box,M):
    o={}
    for w,b in box.items():
        p=np.array([[b[0],b[1]],[b[2],b[1]],[b[2],b[3]],[b[0],b[3]]],float); q=np.c_[p,np.ones(4)]@M.T; q=q[:,:2]/q[:,2:]
        o[w]=(*q.min(0),*q.max(0))
    return o
P=[page(s,f'Heading number {s}') for s in range(1,5)]
build('plain',P,labels=[0,Dictionary(S=Name.r),2,Dictionary(S=Name.D,St=1)])
sk=[]
for (im,b),a in zip(P,(2.5,-3,1.5,-1)):
    c=(im.size[0]/2,im.size[1]/2); M=np.vstack([cv2.getRotationMatrix2D(c,a,1),[0,0,1]]); sk.append((rot(im,a),tr(b,M)))
build('skewed',sk)
# spreads: two pages with a dark fold
sp=[]
for a,b in ((0,1),(2,3)):
    (l,lb),(r,rb)=P[a],P[b]; w=l.size[0]; s=Image.new('RGB',(2*w,l.size[1])); s.paste(l,(0,0)); s.paste(r,(w,0)); g=np.array(s).astype(float)
    x=np.arange(2*w); g*= (1-0.55*np.exp(-((x-w)/35.0)**2))[None,:,None]; s=Image.fromarray(g.astype(np.uint8))
    bx={k:v for k,v in lb.items() if k!='HEAD'}; bx.update({k:(v[0]+w,v[1],v[2]+w,v[3]) for k,v in rb.items() if k!='HEAD'}); bx['HEADl']=lb['HEAD']; h=rb['HEAD']; bx['HEADr']=(h[0]+w,h[1],h[2]+w,h[3])
    bx['ZebraACROSS']=(w-200,700,w+200,740); sp.append((s,bx))
build('spread',sp,labels=[0,Dictionary(P=String('12-13')),1,Dictionary(P=String('plate'))])
build('rotated90',[(im.rotate(90,expand=True),{k:(b[1],im.size[0]-b[2],b[3],im.size[0]-b[0]) for k,b in bx.items()}) for im,bx in P],rotate=90)
build('cropped',P,crop=lambda w,h:[30,20,w-25,h-15])
build('dark_border',[(lambda c:(c.paste(im,(200,150)),(c,{k:(b[0]+200,b[1]+150,b[2]+200,b[3]+150) for k,b in bx.items()}))[1])(Image.new('RGB',(1500,1900),(25,25,25))) for im,bx in P])
ph=[]
for im,bx in P:   # phone photo: perspective on a desk
    w,h=im.size; dst=np.float32([[230,190],[1290,260],[1240,1830],[170,1740]]); M=cv2.getPerspectiveTransform(np.float32([[0,0],[w,0],[w,h],[0,h]]),dst)
    desk=np.full((2050,1500,3),(70,50,40),np.uint8); ph.append((Image.fromarray(cv2.warpPerspective(np.array(im),M,(1500,2050),dst=desk,borderMode=cv2.BORDER_TRANSPARENT)),tr(bx,M)))
build('photo',ph)
def nasty(pdf):
    p=pdf.pages[0].obj; h=lambda **k: pdf.make_indirect(Dictionary(Type=Name.Annot,Subtype=Name.Link,Rect=Array([50,50,90,70]),**k))
    for x in (h(A=Dictionary(S=Name.Launch,F=String('/bin/sh'))),h(A=Dictionary(S=Name.JavaScript,JS=String('app.alert(1)'))),h(A=Dictionary(S=Name.GoToR,F=String('other.pdf'),D=Array([0,Name.Fit]))),h(A=Dictionary(S=Name.URI,URI=String('file:///etc/passwd'))),h(A=Dictionary(S=Name.URI,URI=String('javascript:alert(1)'))),h(Dest=String('named-one')),h(Dest=String('nowhere')),h(A=Dictionary(S=Name.GoTo,D=String('named-one'),Next=Dictionary(S=Name.JavaScript,JS=String('x')))),h(),pdf.make_indirect(Dictionary(Type=Name.Annot,Subtype=Name.Widget,FT=Name.Tx,T=String('f'),Rect=Array([1,1,9,9])))): p.Annots.append(x)
    pdf.Root.Names=pdf.make_indirect(Dictionary(Dests=Dictionary(Kids=Array([pdf.make_indirect(Dictionary(Names=Array([String('named-one'),Dictionary(D=Array([pdf.pages[2].obj,Name.Fit]))]),Limits=Array([String('named-one'),String('named-one')])))]))))
    pdf.Root.OpenAction=Dictionary(S=Name.JavaScript,JS=String('app.alert(2)'))
    with pdf.open_outline() as ol: ol.root.append(OutlineItem('Bad action',action=Dictionary(S=Name.Launch,F=String('x')))); ol.root.append(OutlineItem('Web',action=Dictionary(S=Name.URI,URI=String('https://example.org/toc')))); ol.root.append(OutlineItem('Named',String('named-one')))
    # a loop in the chain
    last=pdf.Root.Outlines.Last; last.Next=pdf.Root.Outlines.First
build('nasty',P,extra=nasty)
build('none',P,outline=False,links=False,meta=False)
os.remove(f'{OUT}/_t.jpg')
