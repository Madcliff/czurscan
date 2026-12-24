import os, re, sys
src=open(os.path.join(os.path.dirname(os.path.abspath(__file__)),'nav_make.py')).read(); cut=src.index('P=[page(')
exec(src[:src.index('def rot(im')]+src[src.index('def rot(im'):src.index('P=[page(')])
P=[page(s,f'Heading number {s}') for s in range(1,5)]
def bend(im,bx,A):
    """open-book curve: rows shift down by a sine across the width, then perspective on a desk"""
    a=np.array(im); h,w=a.shape[:2]; pad=int(A)+10; Y,X=np.mgrid[0:h+pad,0:w].astype(np.float32); off=lambda x:A*np.sin(np.pi*x/w)
    out=cv2.remap(a,X,Y-off(X).astype(np.float32),cv2.INTER_CUBIC,borderMode=cv2.BORDER_CONSTANT,borderValue=(70,50,40))
    dst=np.float32([[230,190],[1290,230],[1260,1880],[190,1840]]); H,W=out.shape[:2]; M=cv2.getPerspectiveTransform(np.float32([[0,0],[W,0],[W,H],[0,H]]),dst)
    desk=np.full((2100,1500,3),(70,50,40),np.uint8); pic=cv2.warpPerspective(out,M,(1500,2100),dst=desk,borderMode=cv2.BORDER_TRANSPARENT)
    b2={k:(b[0],b[1]+off(b[0])*0+min(off(b[0]),off(b[2])),b[2],b[3]+max(off(b[0]),off(b[2]))) for k,b in bx.items()}
    return Image.fromarray(pic),tr(b2,M)
for A in (25,60): build(f'curved{A}',[bend(im,bx,A) for im,bx in P])
build('rot180',[(im.rotate(180),{k:(im.size[0]-b[2],im.size[1]-b[3],im.size[0]-b[0],im.size[1]-b[1]) for k,b in bx.items()}) for im,bx in P],rotate=180)
build('rot270',[(im.rotate(-90,expand=True),{k:(im.size[1]-b[3],b[0],im.size[1]-b[1],b[2]) for k,b in bx.items()}) for im,bx in P],rotate=270)
def off(pdf):
    for p in pdf.pages:
        p.obj.MediaBox=Array([-50,-30,float(p.mediabox[2])-50,float(p.mediabox[3])-30]); p.obj.Contents=pdf.make_stream(b'q 1 0 0 1 -50 -30 cm '+p.obj.Contents.read_bytes()+b' Q')
        for a in p.Annots: a.Rect=Array([float(v)-d for v,d in zip(a.Rect,(50,30,50,30))])
build('offset',P,extra=off,outline=False)
# light desk around one page; and a page with a slice of its neighbour
def desk(v,extra=None):
    o=[]
    for im,bx in P[:2]:
        c=Image.fromarray(np.clip(np.random.default_rng(1).normal(v,6,(2000,1600,3)),0,255).astype(np.uint8)); c.paste(im,(250,200)); 
        ImageDraw.Draw(c).rectangle((249,199,250+im.size[0],200+im.size[1]),outline=(120,120,120),width=3); o.append((c,{k:(b[0]+250,b[1]+200,b[2]+250,b[3]+200) for k,b in bx.items()}))
    return o
build('desk_light',desk(225)); build('desk_mid',desk(150))
