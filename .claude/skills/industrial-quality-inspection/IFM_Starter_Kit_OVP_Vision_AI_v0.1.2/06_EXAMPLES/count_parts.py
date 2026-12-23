"""Local inspection of a binary PGM (P5) image, without dependencies or network."""
import argparse, json, pathlib

def inspect(raw, threshold=140, area=55):
    if not 0<=threshold<=255 or area<1:raise ValueError('threshold 0..255, area >=1')
    magic,shape,depth,pixels=raw.split(b'\n',3)
    w,h=map(int,shape.split())
    if magic!=b'P5' or depth!=b'255' or min(w,h)<1 or w*h!=len(pixels) or len(pixels)>4000000:
        raise ValueError('8-bit P5, no comments, max 4 MP')
    mask=bytearray(v>=threshold for v in pixels)
    boxes=[]
    for i,active in enumerate(mask):
        if not active:continue
        queue=[i];mask[i]=0
        x0,y0,x1,y1,n=w,h,0,0,0
        while queue:
            j=queue.pop(); y,x=divmod(j,w);n+=1
            x0=min(x,x0);x1=max(x,x1);y0=min(y,y0);y1=max(y,y1)
            for k in (j-1 if x else -1,j+1 if x+1<w else -1,j-w,j+w):
                if 0<=k<len(mask) and mask[k]:
                    mask[k]=0;queue.append(k)
        if n>=area:boxes.append([x0,y0,x1-x0+1,y1-y0+1])
    return dict(source='FILE',algorithm='threshold-4',count=len(boxes),boxes_xywh=boxes)

def trigger(raw, quality, signal):
    if quality!='SIM' or signal is not True:return dict(source='SIM',count=None,status='NO_TRIGGER')
    return {**inspect(raw),'source':'SIM','status':'OK'}

if __name__=='__main__':
    p=argparse.ArgumentParser()
    p.add_argument('image',type=pathlib.Path,nargs='?',default=pathlib.Path(__file__).with_name('sample.pgm'))
    p.add_argument('--threshold',type=int,default=140)
    a=p.parse_args()
    with a.image.open('rb') as f:print(json.dumps(inspect(f.read(4000100),a.threshold)))
