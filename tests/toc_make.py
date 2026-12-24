"""Made-up books (page pictures only) whose table of contents is known. python3 toc_make.py OUTDIR [seed]"""
import sys, os, json, io
import numpy as np, cv2
from PIL import Image, ImageDraw, ImageFont
import img2pdf
OUT=sys.argv[1]; SEED=int(sys.argv[2]) if len(sys.argv)>2 else 1; os.makedirs(OUT,exist_ok=True)
FD='/usr/share/fonts/liberation/LiberationSerif-'
def font(s,st='Regular'): return ImageFont.truetype(f'{FD}{st}.ttf',s)
W,H=1100,1600; BODY=31
VOC=("the of and to in a that is was for it with as his on be at by had not are but from or have an they which one you were all her she there would their we him been has when who will no more if out so what up said about than into them can only other time new some could these two may first then do any like my now over such our man me even most made after also did many off before must well back through years much where your way down should because long each just state those people too mister little good world make very year still see own work men day get here old life both between being under three never know same last another while us might great go come since against came right used take himself few house use during without again place around however home found thought went say part once general high upon school every does got united left number course war until always away something fact water less public put think almost hand enough far took head yet better set told nothing night end why find going look asked later knew point next city").split()
def roman(n):
    o=''
    for v,s in ((50,'l'),(40,'xl'),(10,'x'),(9,'ix'),(5,'v'),(4,'iv'),(1,'i')):
        while n>=v: o+=s; n-=v
    return o
class B:
    def __init__(s,seed): s.r=np.random.default_rng(seed); s.pages=[]
    def new(s): s.im=Image.new('L',(W,H),250); s.d=ImageDraw.Draw(s.im); s.y=190; return s
    def text(s,t,x,y,f,anchor='la'): s.d.text((x,y),t,font=f,fill=20,anchor=anchor)
    def para(s,n,mention=None):
        f=font(BODY); ws=[VOC[int(s.r.integers(len(VOC)))] for _ in range(n)]
        if mention: ws[n//2:n//2]=mention.split()
        ws[0]=ws[0].capitalize(); ws[-1]+='.'; x=190
        for w in ws:
            l=s.d.textlength(w+' ',font=f)
            if x+l>W-130:
                x=130; s.y+=44
                if s.y>H-190: return False
            s.text(w,x,s.y,f); x+=l
        s.y+=50; return s.y<H-230
    def fill(s,mention=None):
        while s.para(int(s.r.integers(40,90)),mention): mention=None
    def number(s,t,pos='foot'):
        f=font(BODY)
        if pos=='foot': s.text(t,W//2,H-110,f,'ma')
        elif pos=='right': s.text(t,W-130,95,f,'ra')
        else: s.text(t,130,95,f)
    def running(s,t): s.text(t.upper() if len(t)<30 else t,W//2,95,font(25),'ma')
    def done(s): s.pages.append(s.im)
def heading(b,lab,title,style):
    if style=='caps':
        if lab: b.text(lab.upper(),W//2,b.y+40,font(34),'ma'); b.y+=110
        b.text(title.upper(),W//2,b.y,font(36),'ma'); b.y+=110
    elif style=='big':
        t=f'{lab} {title}'.strip(); f=font(52,'Bold')
        words=t.split(); line=''
        for w in words:
            if b.d.textlength(line+w,font=f)>W-280: b.text(line.strip(),130,b.y,f); b.y+=64; line=''
            line+=w+' '
        b.text(line.strip(),130,b.y,f); b.y+=110
    elif style=='sub':
        b.y+=36; b.text(f'{lab} {title}'.strip(),130,b.y,font(38,'Bold')); b.y+=80
def contents(b,rows,title='Contents',leaders=True,wrap=False,numshow=lambda r:r['num']):
    """rows: dict(level,label,title,num)"""
    b.new(); b.text(title,W//2,150,font(46,'Bold'),'ma'); b.y=270; rects=0
    for r in rows:
        if b.y>H-200: b.done(); b.new(); b.y=170
        f=font(BODY); x=130+55*(r['level']-1); t=f"{r['label']} {r['title']}".strip(); n=numshow(r)
        if b.d.textlength(t,font=f)>W-350-x:
            ws=t.split(); a=''
            while b.d.textlength(a+ws[0],font=f)<W-350-x: a+=ws.pop(0)+' '
            b.text(a.strip(),x,b.y,f); b.y+=44; x+=40; t=' '.join(ws)
        b.text(t,x,b.y,f)
        if n:
            b.text(n,W-130,b.y,f,'ra'); e=x+b.d.textlength(t,font=f)+14; s=W-130-b.d.textlength(n,font=f)-16
            if leaders:
                while s>e: b.text('.',s,b.y,f); s-=13
        b.y+=56 if r['level']>1 else 66
    b.done()
CH=["The River and the Town","Bread and Taxation","A Quarrel over the Mill","The Year of the Flood","Letters from the North","Merchants and their Wives","The Burning of the Bridge","An Unquiet Peace","The Bishop Returns","Winter Quarters","On the Keeping of Accounts","The Last Harvest"]
SU=["Early records","The names of the owners","Prices and wages","Three witnesses","What the clerk wrote","The second journey","Disputes at court","A note on sources","The market place","Weights and measures","Rents and debts","The road to the coast"]
def damage(im,r,amt):
    a=np.asarray(im).astype(np.float32); a=cv2.GaussianBlur(a,(0,0),0.6+amt); a=a+r.normal(0,10+22*amt,a.shape); return Image.fromarray(np.clip(a,0,255).astype(np.uint8))
def book(name,nch=6,front=0,toc='Contents',at='front',subs=True,style='caps',pos='foot',numbering='page',run=True,spread=False,dmg=0,leaders=True,parts=False,misnum=(),shownum=True,intro=False,wrap=False,doi=False,seed=0,chapword='Chapter'):
    b=B(SEED*100+seed); r=b.r; ch=[CH[i] for i in r.permutation(len(CH))[:nch]]; su=[SU[i] for i in r.permutation(len(SU))]
    if wrap: ch=[c+' and of the People who Lived there before the Great War' if i%3==1 else c for i,c in enumerate(ch)]
    rows=[]; plan=[]; si=0
    # plan body pages
    p=1
    if intro: rows.append(dict(level=1,label='',title='Introduction',at=p)); plan.append(('head',rows[-1:],None)); plan.append(('text',None,'Introduction')); p+=2
    for i,c in enumerate(ch):
        if parts and i%3==0:
            rows.append(dict(level=1,label=f'Part {["One","Two","Three"][i//3]}',title='',at=p,nonum=True)); plan.append(('part',rows[-1],None)); p+=1
        base=2 if parts else 1
        rows.append(dict(level=base,label=(f'{chapword} {i+1}' if style=='caps' else f'{i+1}.'),title=c,at=p)); first=[rows[-1]]
        n=int(r.integers(2,4)); 
        plan.append(('head',first,c)); start=p; p+=1
        for k in range(n-1):
            s=None
            if subs: rows.append(dict(level=base+1,label='',title=su[si%12],at=p)); si+=1; s=rows[-1]
            plan.append(('text',s,c)); p+=1
    def num(k):
        if numbering=='folio': return f'{(k+1)//2}{"r" if k%2 else "v"}'
        return str(k)
    for x in rows: x['num']=num(x['at']) if not x.get('nonum') and shownum else ''
    def show(x):
        t=x['num']
        if x['title'] in [rows[j]['title'] for j in misnum if j<len(rows)]: t=t.replace('1','l').replace('0','O') if any(c in t for c in '10') else str(int(t)+7)
        return t
    # front matter
    b.new(); b.text('A HISTORY OF THE VALLEY',W//2,420,font(64,'Bold'),'ma'); b.text('by a Student of the Place',W//2,560,font(36),'ma'); b.text('London 1931',W//2,1300,font(30),'ma'); b.done()
    if at=='front': contents(b,rows,toc,leaders,numshow=show) if toc else None
    fr=[]
    for k in range(front):
        b.new()
        if k==0: fr.append(dict(level=1,label='',title='Preface',idx=len(b.pages))); heading(b,'','Preface',style if style!='sub' else 'big')
        elif run: b.running('Preface')
        b.fill(); b.number(roman(len(b.pages)+1)); b.done()
    off=len(b.pages)
    for k,(kind,x,title) in enumerate(plan,1):
        b.new()
        if kind=='part': b.text(x['label'].upper(),W//2,600,font(60,'Bold'),'ma'); b.done(); continue
        if kind=='head': heading(b,x[0]['label'],x[0]['title'],style)
        else:
            if run: b.running(title if len(title)<45 else title[:40])
            b.para(60)
            if x: heading(b,x['label'],x['title'],'sub')
        b.fill(mention=ch[(k*3)%len(ch)] if k%4==0 else None)
        if numbering=='folio': 
            if k%2: b.number(str((k+1)//2),'right')
        elif kind=='head' and pos!='foot': pass
        else: b.number(num(k),pos if pos=='foot' else ('right' if k%2 else 'left'))
        if doi and k==2:
            b.d.rectangle((0,H-330,W,H-170),fill=250); b.text('See https://example.org/archive/valley.html, and',130,H-320,font(28)); b.text('doi:10.1234/abc.567 (or www.example.com/a_b).',130,H-270,font(28)); b.text('Not links: http://nowhere and 10.5 or a.b',130,H-220,font(28))
        b.done()
    if at=='end': contents(b,rows,toc,leaders,numshow=show)
    truth=[dict(title=f"{x['label']} {x['title']}".strip(),level=x['level'],page=off+x['at']-1) for x in rows]
    fr=[dict(title=x['title'],level=1,page=x['idx']) for x in fr]
    listed=bool(toc)
    ims=b.pages
    if dmg: ims=[damage(i,r,dmg) for i in ims]
    if spread:
        ims=[ims[0]]+ims[1:]
        if len(ims)%2: ims.append(Image.new('L',(W,H),250))
        o=[]
        for a,c in zip(ims[::2],ims[1::2]):
            s=np.hstack([np.asarray(a),np.asarray(c)]).astype(np.float32); x=np.arange(2*W); s*=(1-0.5*np.exp(-((x-W)/30.0)**2))[None,:]; o.append(Image.fromarray(s.astype(np.uint8)))
        ims=o
    data=[]
    for i in ims:
        f=io.BytesIO(); i.save(f,'JPEG',quality=85,dpi=(150,150)); data.append(f.getvalue())
    open(f'{OUT}/{name}.pdf','wb').write(img2pdf.convert(data))
    json.dump(dict(entries=truth,front=fr,listed=listed),open(f'{OUT}/{name}.json','w'),indent=1)
if __name__=='__main__':
    book('contents_plain',seed=1)
    book('contents_roman_front',front=5,intro=True,seed=2,style='big',pos='top')
    book('contents_parts_wrapped',parts=True,wrap=True,seed=3,nch=7,leaders=False)
    book('contents_french_end',toc='Table des matières',at='end',seed=4,chapword='Chapitre')
    book('contents_spreads',spread=True,seed=5,style='big')
    book('contents_folios',numbering='folio',seed=6,run=False)
    book('contents_misprints',misnum=(1,4,7,9),dmg=0.9,seed=7,front=3)
    book('headings_caps',toc=None,seed=8)
    book('headings_big_subs',toc=None,seed=9,style='big',doi=True,pos='top')
    book('headings_damaged',toc=None,seed=10,dmg=0.9)
    book('contents_misprints_mild',misnum=(1,4,7,9),dmg=0.35,seed=13,front=3)
    book('headings_damaged_mild',toc=None,seed=14,dmg=0.35)
    # nothing usable
    b=B(SEED*100+12)
    for _ in range(12): b.new(); b.fill(); b.done()
    d=[]
    for i in b.pages: f=io.BytesIO(); i.save(f,'JPEG',quality=85,dpi=(150,150)); d.append(f.getvalue())
    open(f'{OUT}/nothing.pdf','wb').write(img2pdf.convert(d)); json.dump(dict(entries=[],front=[],listed=False),open(f'{OUT}/nothing.json','w'))
