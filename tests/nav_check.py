import sys,json,subprocess,re,os,pikepdf,html
IN,OUT=sys.argv[1:3]
def words(p):
    x=subprocess.run(['pdftotext','-bbox',p,'-'],capture_output=True,text=True).stdout; pages=[]
    for pg in x.split('<page ')[1:]: pages.append([(tuple(map(float,m[:4])),html.unescape(m[4])) for m in re.findall(r'xMin="([\d.-]+)" yMin="([\d.-]+)" xMax="([\d.-]+)" yMax="([\d.-]+)">(.*?)</word>',pg)])
    return pages
for f in sorted(os.listdir(IN)):
    if not f.endswith('.pdf'): continue
    n=f[:-4]; o=f'{OUT}/{f}'
    if not os.path.exists(o): print(n,'NO OUTPUT'); continue
    truth=json.load(open(f'{IN}/{n}.json')); W=words(o); d=pikepdf.open(o); H=[float(p.mediabox[3]) for p in d.pages]
    ok=bad=0; worst=0; found=[]
    for i,p in enumerate(d.pages):
        for a in p.obj.get('/Annots',[]):
            r=[float(v) for v in a.Rect]; r=(r[0],H[i]-r[3],r[2],H[i]-r[1])
            cx,cy=(r[0]+r[2])/2,(r[1]+r[3])/2
            hit=[(w,b) for b,w in W[i] if b[0]<=cx<=b[2] and b[1]-2<=cy<=b[3]+2]
            t=str(a.A.URI).split('/')[-1] if '/A' in a else None
            found.append((i,t,hit))
            w=hit[0][0].strip('.,') if hit else ''
            if w.startswith('Zeb') and (t is None or t[:6]==w[:6]):
                ok+=1; b=hit[0][1]; worst=max(worst,abs(cx-(b[0]+b[2])/2),abs(cy-(b[1]+b[3])/2))
            else: bad+=1; print('   ?',n,'page',i+1,t,'->',[h[0] for h in hit])
    ol=[]
    def walk(items,l):
        for it in items:
            D=it.destination; s=''
            if D is not None and not isinstance(D,str):
                pi=[q.obj.objgen for q in d.pages].index(D[0].objgen); top=float(D[3]); y=H[pi]-top
                near=[w for b,w in W[pi] if abs((b[1]+b[3])/2-y)<22]; s=f'p{pi+1} y{y:.0f} [{" ".join(near[:4])}]'
            ol.append('  '*l+('-' if it.is_closed else '+')+it.title+' '+s+(' '+str(it.action.URI) if it.action is not None else '')); walk(it.children,l+1)
    with d.open_outline() as o2: walk(o2.root,0)
    print(f'{n}: links truth {len(truth)} ok {ok} other {bad} worst centre offset {worst:.1f} pt; pages {len(d.pages)}; labels {[p.label for p in d.pages]}; title {d.docinfo.get("/Title")} / {d.docinfo.get("/Author")} lang {d.Root.get("/Lang")} pdfa {"GTS_PDFA" in str(d.Root.OutputIntents[0].S) if "/OutputIntents" in d.Root else None}')
    if n in ('plain','spread','nasty','skewed','photo','rotated90','cropped'): print('\n'.join('     '+x for x in ol))
    r=subprocess.run(['qpdf','--check',o],capture_output=True,text=True); 
    if r.returncode: print('   QPDF',r.stdout[-300:],r.stderr[-300:])
    raw=open(o,'rb').read()
    q=subprocess.run(['qpdf','--qdf','--object-streams=disable',o,'-'],capture_output=True).stdout
    for t in (b'/Launch',b'/JavaScript',b'/GoToR',b'file:///',b'/Widget'): 
        if t in q: print('   ACTIVE CONTENT',t)
