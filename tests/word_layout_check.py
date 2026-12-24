"""Compare the structure found by wordout.build with the made-up book. print_check.py BOOK"""
import sys,json,re,collections,difflib; import os; sys.path.insert(0,os.path.join(os.path.dirname(os.path.abspath(__file__)),'..')); import wordout
B=sys.argv[1]; T=json.load(open(B+'/truth.json')); V='-v' in sys.argv
paras,f=wordout.build(B); N=lambda t:re.sub(r'\W','',t).lower()
allp=paras+list(f['foot'].values())
def txt(p): return ' '.join(w.t for w in p.ws if not(w.mark and w.mark[0]=='page'))
C=collections.Counter()
# headings, notes
hs=[N(txt(p)) for p in paras if p.kind=='h']; th=[N(''.join(w[0] for w in t['ws'])) for t in T['truth'] if t['k']=='h']; sub=[N(''.join(w[0] for w in t['ws'])) for t in T['truth'] if t['k']=='h']
C['heads_true']=len(th); C['heads_found']=sum(h in hs for h in th); C['heads_extra']=sum(h not in th for h in hs)
if V: print('extra heads',[h[:40] for h in hs if h not in th])
# marks: note text by link
links=[]
for p in paras:
    for k,w in enumerate(p.ws):
        if w.mark and w.mark[0]=='note': links.append((N(''.join(v.t for v in p.ws[max(0,k-4):k+1]))[-14:],w.mark))
want=[]; notes={}
for t in T['truth']:
    if t['k'] in 'fn': notes[(t.get('c') or t['page'],t['n'])]=N(''.join(w[0] for w in t['ws']))
chap=0
for t in T['truth']:
    if t['k']=='h': chap+=1
    if t['k']=='p':
        for k,(w,i,s) in enumerate(t['ws']):
            if s: want.append((N(''.join(x[0] for x in t['ws'][max(0,k-4):k]))[-14:],int(w),notes[(t['page'] if any(x['k']=='f' for x in T['truth']) else chap,int(w))]))
C['marks']=len(want); usedl=set()
for a,n,tx in want:
    hit=next((q for q,(b,m) in enumerate(links) if q not in usedl and difflib.SequenceMatcher(None,a,b).ratio()>.8),None)
    if hit is None: C['mark_missing']+=1; V and print('missing',a,n); continue
    usedl.add(hit); m=links[hit][1]
    if m[1]==n and m[3] is not None and difflib.SequenceMatcher(None,N(txt(m[3])),tx).ratio()>.85: C['right_sure' if m[4] else 'right_flagged']+=1
    else: C['wrong_sure' if m[4] else 'wrong_flagged']+=1; V and print('wrong',a,n,m[1],m[4],txt(m[3])[:50] if m[3] else None)
C['extra_links_sure']=sum(q not in usedl and l[1][4] for q,l in enumerate(links)); C['extra_flagged']=sum(q not in usedl and not l[1][4] for q,l in enumerate(links))
if V: print('extra',[l for q,l in enumerate(links) if q not in usedl][:5]); print([x for x in f['notes']][:12])
# paragraphs
tp=[N(''.join(w[0] for w in t['ws'] if not w[2])) for t in T['truth'] if t['k'] in 'pq']; kinds=[t['k'] for t in T['truth'] if t['k'] in 'pq']
bp=[N(re.sub(r'\d','',txt(p))) for p in paras if p.kind in 'pqb']; bk=[p.kind for p in paras if p.kind in 'pqb']
C['paras']=len(tp); 
for t,k in zip(tp,kinds):
    q=max(range(len(bp)),key=lambda j:difflib.SequenceMatcher(None,re.sub(r'\d','',t)[:300],bp[j][:300]).quick_ratio()) ; ok=difflib.SequenceMatcher(None,re.sub(r'\d','',t),bp[q]).ratio()>.95
    C['paras_right']+=ok; 
    if k=='q': C['quotes']+=1; C['quotes_right']+=ok and bk[q]=='q'
    if V and not ok: print('para',t[:40],'|',bp[q][:40])
C['paras_out']=len(bp)
# italics word by word
def seq(ps,tr): 
    return [(N(w[0]),bool(w[1]),None) for t in ps for w in t['ws'] if not w[2] and N(w[0])] if tr else [(N(w.t),w.it,w.it_doubt) for p in ps for w in p.ws if N(w.t) and not(w.mark and w.mark[0]=='page')]
for ks,name in (('pq','text'),('fn','notes')):
    a=seq([t for t in T['truth'] if t['k'] in ks],1); b=seq([p for p in allp if p.kind in ks+('b' if ks=='pq' else '')],0)
    for i,j,n in difflib.SequenceMatcher(None,[x[0] for x in a],[x[0] for x in b],autojunk=False).get_matching_blocks():
        for k in range(n):
            x,y=a[i+k],b[j+k]; C[f'it_{name}_true']+=x[1]; C[f'it_{name}_hit']+=x[1] and y[1]; C[f'it_{name}_false_sure']+=(not x[1]) and y[1] and not y[2]; C[f'it_{name}_false_flagged']+=(not x[1]) and y[1] and bool(y[2]); C[f'it_{name}_missed']+=x[1] and not y[1]; C['words']+=1
C['pages_right']=sum(l==str(p) for l,p in zip(f['labels'],T['pages'])); C['pages']=len(T['pages']); C['typed']=f['typed']
print(B,dict(C))
