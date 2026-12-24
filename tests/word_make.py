"""Made-up printed book with italics, running heads, notes at the foot (numbers restart per page) or collected. word_make.py OUT foot|end SEED TEXTFILE (any English prose; then ocr.py OUT)"""
import sys,os,json,re,random
from PIL import Image,ImageDraw,ImageFont,ImageFilter
import numpy as np
OUT,MODE,SEED=sys.argv[1],sys.argv[2],int(sys.argv[3]); R=random.Random(SEED); os.makedirs(OUT+'/pages',exist_ok=True)
FAM={0:'/usr/share/fonts/liberation/LiberationSerif-%s.ttf',1:'/usr/share/fonts/gnu-free/FreeSerif%s.otf'}[SEED%2]
def F(s,it=False,b=False): 
    n=('BoldItalic' if it and b else 'Italic' if it else 'Bold' if b else ('Regular' if SEED%2==0 else '')); return ImageFont.truetype(FAM%n,s)
SRC=open(sys.argv[4]).read(); S=[re.sub(r'\s+',' ',x).strip() for x in re.split(r'(?<=[.?!])\s+',SRC)]; S=[re.sub(r'[\^*@>\[\]"_{}|]|\d+','',x) for x in S if 40<len(x)<260]; S=[re.sub(r'\s+',' ',x).strip() for x in S]
W,H,L,RR=1300,1950,170,170; SZ=34; LH=46; truth=[]; pages=[]
TITLES=['The Clerk of the Peace','On Bridges and Roads','Maimed Soldiers','A Note on Alehouses','The Spring Sessions']
class Pg:
    def __init__(s,no): s.no=no; s.im=Image.new('L',(W,H),248); s.d=ImageDraw.Draw(s.im); s.y=230; s.foot=[]; s.bot=H-200; s.t=[]
notes_end=[]; pno=R.choice([5,41,120]); cur=None; chap=0
def newpage(first=False):
    global cur,pno
    if cur: finish()
    cur=Pg(pno); pno+=1
    if not first: cur.d.text((W//2,130),('THE COUNTY RECORDS' if cur.no%2==0 else TITLES[chap-1].upper()) if chap else 'NOTES',font=F(26),fill=25,anchor='ma'); cur.d.text((L if cur.no%2==0 else W-RR,130),str(cur.no),font=F(28),fill=25,anchor='la' if cur.no%2==0 else 'ra')
    else: cur.d.text((W//2,H-130),str(cur.no),font=F(28),fill=25,anchor='ma')
def finish():
    y=H-190-sum(len(f)*36 for f in cur.foot); 
    for f in cur.foot:
        for ln in f:
            x=L
            for w,it,sup in ln: cur.d.text((x,y-(6 if sup else 0)),w,font=F(18 if sup else 27,it),fill=25); x+=cur.d.textlength(w,font=F(18 if sup else 27,it))+(0 if sup else 7)
            y+=36
    im=cur.im.rotate(R.uniform(-.7,.7),fillcolor=248,resample=Image.BICUBIC).filter(ImageFilter.GaussianBlur(.6)); a=np.array(im).astype(float)+np.random.default_rng(cur.no).normal(0,7,(H,W)); im=Image.fromarray(a.clip(0,255).astype('uint8')); im=im.resize((W*3//2,H*3//2),Image.BICUBIC); im.save(f'{OUT}/pages/{len(pages)+1:04d}_1.jpg',quality=88); pages.append(cur.no)
def layout(ws,size,width,indent):
    lines=[[]]; x=indent
    for w,it,sup in ws:
        l=cur.d.textlength(w,font=F(18 if sup and size<30 else 21 if sup else size,it)); sp=0 if sup else size*.26
        if x+l>width and lines[-1] and not sup: lines.append([]); x=0
        lines[-1].append((w,it,sup)); x+=l+sp
    return lines
def sent(n,ital=.35):
    ws=[]
    for s in R.sample(S,n):
        t=s.split(); a=R.randrange(1,max(2,len(t)-5)); k=R.randrange(1,5) if R.random()<ital else 0
        ws+=[(w,a<=i<a+k,False) for i,w in enumerate(t)]
    return ws
def para(q=False,note=False):
    global cur
    ws=sent(R.randrange(2,5)); nt=None
    if note:
        ends=[i for i,w in enumerate(ws) if w[0][-1] in '.,;']; i=R.choice(ends)
        n=(len(cur.foot)+1) if MODE=='foot' else sum(1 for c,_,_ in notes_end if c==chap)+1
        nt=[('Cf.',False,False)]+sent(1,.8)+[('p.',False,False),(str(R.randrange(3,300))+'.',False,False)]
        ws.insert(i+1,(str(n),False,True))
    left,wid,ind=(L+70,W-L-RR-140,0) if q else (L,W-L-RR,46)
    fl=layout(ws,SZ,wid,ind); fn=layout([(str(n),False,True)]+nt,27,W-L-RR,0) if note and MODE=='foot' else []
    room=(H-240-sum(len(f)*36 for f in cur.foot)-cur.y)
    if (len(fl)*LH+len(fn)*36+30>room): 
        newpage()
        if note and MODE=='foot': ws=[(('1' if s else w),i,s) for w,i,s in ws]; n=1; fl=layout(ws,SZ,wid,ind); fn=layout([('1',False,True)]+nt,27,W-L-RR,0)
    if q: cur.y+=16
    st=cur.no
    for k,ln in enumerate(fl):
        x=left+(ind if k==0 else 0)
        for w,it,sup in ln:
            f=F(21 if sup else SZ,it)
            if sup: x-=SZ*.26
            cur.d.text((x,cur.y-(2 if sup else 0)),w,font=f,fill=25); x+=cur.d.textlength(w,font=f)+SZ*.26
        cur.y+=LH
    if q: cur.y+=16
    if fn: cur.foot.append(fn)
    if note and MODE=='end': notes_end.append((chap,n,nt))
    truth.append(dict(k='q' if q else 'p',page=st,ws=ws)); 
    if note and MODE=='foot': truth.append(dict(k='f',page=st,n=n,ws=nt))
for c in range(3):
    chap=c+1; newpage(True); cur.d.text((W//2,260),TITLES[c],font=F(50,b=True),fill=25,anchor='ma'); cur.y=400; truth.append(dict(k='h',page=cur.no,ws=[(w,False,False) for w in TITLES[c].split()]))
    for j in range(9): para(q=(j==4),note=R.random()<.7 and j!=4)
if MODE=='end':
    chap=0; newpage(True); cur.d.text((W//2,260),'Notes',font=F(50,b=True),fill=25,anchor='ma'); cur.y=380; truth.append(dict(k='h',page=cur.no,ws=[('Notes',False,False)])); last=0
    for c,n,nt in notes_end:
        if c!=last: cur.y+=20; cur.d.text((W//2,cur.y),TITLES[c-1],font=F(34,b=True),fill=25,anchor='ma'); cur.y+=70; last=c
        fl=layout([(str(n)+'.',False,False)]+nt,29,W-L-RR,40)
        if cur.y+len(fl)*38>H-240: newpage()
        for k,ln in enumerate(fl):
            x=L+(40 if k==0 else 0)
            for w,it,_ in ln: cur.d.text((x,cur.y),w,font=F(29,it),fill=25); x+=cur.d.textlength(w,font=F(29,it))+8
            cur.y+=38
        truth.append(dict(k='n',c=c,n=n,page=cur.no,ws=nt))
finish(); json.dump(dict(pages=pages,truth=truth),open(OUT+'/truth.json','w')); print(OUT,len(pages),'pages',sum(t['k'] in 'fn' for t in truth),'notes')
