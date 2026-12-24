"""Compare proposals with the known answers. python3 toc_check.py INDIR CLEANEDDIR [-v]"""
import sys, os, json, difflib
sys.path.insert(0,os.path.join(os.path.dirname(os.path.abspath(__file__)),'..'))
import toc
from pagenum import plain
A,B=sys.argv[1:3]; V='-v' in sys.argv; T=[0]*7
print(f"{'book':28s} true right level wrong-page garbled extra missed | confidence of wrong/extra")
for f in sorted(os.listdir(A)):
    if not f.endswith('.pdf') or not os.path.exists(f'{B}/{f}'): continue
    t=json.load(open(f'{A}/{f[:-4]}.json')); got=toc.propose(f'{B}/{f}'); used=set(); right=lev=wp=garb=0; bad=[]; want=t['entries']+([] if t['listed'] else t['front'])
    for w in want:
        best=max(((difflib.SequenceMatcher(None,plain(w['title']),plain(e['title'])).ratio(),k) for k,e in enumerate(got['entries']) if k not in used),default=(0,None))
        if best[0]<0.6: bad.append(('missed',w['title'],w['page']+1,'')); continue
        e=got['entries'][best[1]]; used.add(best[1])
        if e['page']!=w['page']: wp+=1; bad.append(('page',w['title'],w['page']+1,f"got {e['page'] is not None and e['page']+1} {e['sure']} {e['why']}"))
        elif best[0]<0.9: garb+=1; bad.append(('garbled',w['title'],w['page']+1,e['title']+' '+e['sure'])); 
        else: right+=1
        lev+=e['level']==w['level']
    ex=[e for k,e in enumerate(got['entries']) if k not in used]
    ex=[e for e in ex if not any(difflib.SequenceMatcher(None,plain(x['title']),plain(e['title'])).ratio()>.8 for x in t['front'])]
    miss=sum(b[0]=='missed' for b in bad)
    for i,v in enumerate((len(want),right,lev,wp,garb,len(ex),miss)): T[i]+=v
    s=[b[3].split()[2] if b[0]=='page' and len(b[3].split())>2 else '' for b in bad if b[0]=='page']+[e['sure'] for e in ex]
    print(f"{f[:-4]:28s} {len(want):4d} {right:5d} {lev:5d} {wp:10d} {garb:7d} {len(ex):5d} {miss:6d} | {got['how']} {s} {'links '+str([l['uri'] for l in got['links']]) if got['links'] else ''}")
    if V:
        for b in bad: print('      ',*b)
        for e in ex: print('       extra',e['title'][:70],e['page'] is not None and e['page']+1,e['sure'],e['why'])
print('TOTAL true %d right %d level %d wrong page %d garbled %d extra %d missed %d'%tuple(T))
