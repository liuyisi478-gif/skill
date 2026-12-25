"""在本地复测已定位的图。所有结果均为观测量，不自动判错。"""
import argparse,math
import numpy as np
from PIL import Image

def check(ok,msg):
    if not ok: raise ValueError(msg)
def runs(path,axis,start,end,threshold=160):
    # 窄带内按列或行找连续墨迹，可用于刻度、柱顶、线段端点
    with Image.open(path) as im:
        a=np.asarray(im.convert('L'))
    check(0<=threshold<=255,'阈值越界')
    check(axis in ('x','y'),'x/y')
    if axis=='y':a=a.T
    check(0<=start<end<=len(a),'带宽越界')
    ink=(a[start:end]<threshold).mean(axis=0)>=0.5
    edges=np.flatnonzero(np.diff(np.r_[0,ink,0])).reshape(-1,2)
    mid=[(int(l+r)-1)/2 for l,r in edges]
    print('起止像素(含端点)',[(int(l),int(r-1)) for l,r in edges], '中心',mid,'中心距',np.diff(mid).tolist())
    return mid

def ratio(u,v,target,e):
    check(all(map(math.isfinite,(u,v,target,e))),"非有限数")
    check(u>e>=0 and v>e and target>0,'端点不清或数据不合理')
    lo,hi=(u-e)/(v+e),(u+e)/(v-e)
    return (lo,hi,not lo<=target<=hi)
    
def components(path,threshold,minimum,invert=False):
    """Run-length connected components, 8-neighborhood. Coordinates inclusive."""
    check(0<=threshold<=255 and minimum>0,"检查灰度和最小面积")
    with Image.open(path) as im:
        pixels=np.asarray(im.convert('L'))
    prev=[]
    parent=[]
    spans=[]
    def find(k):
        while parent[k]!=k:
            parent[k]=parent[parent[k]]
            k=parent[k]
        return k
    for y,row in enumerate(pixels):
        mask=row>=threshold if invert else row<threshold
        edges=np.flatnonzero(np.diff(np.r_[0,mask,0])).reshape(-1,2)
        cur=[]
        j=0
        for a,b in edges.tolist():
            n=len(parent)
            parent.append(n)
            spans.append((a,y,b-1))
            cur.append((a,b,n))
            while j<len(prev) and prev[j][1]<a:
                j+=1
            k=j
            while k<len(prev) and prev[k][0]<=b:
                parent[find(prev[k][2])]=n
                k+=1
        prev=cur
    groups={}
    for i,(x,y,r) in enumerate(spans):
        key=find(i)
        l,t,h,_,area=groups.get(key,(x,y,r,y,0))
        groups[key]=(min(l,x),t,max(h,r),y,area+r-x+1)
    return [v for v in groups.values() if v[-1]>=minimum]

def calculate(mode,v):
    check(all(map(math.isfinite,v)),'非有限数')
    if mode=='ratio':
        return '比值下界、上界、是否超界（仅为疑点）',ratio(*v)
    if mode=='distance':
        return '长度',math.dist(v[:2],v[2:])
    if mode=='angle':
        x,y,a,b,r,t=v
        u,w=x-a,y-b
        s,h=r-a,t-b
        check((u or w) and (s or h),'顶点和端点重合')
        return '夹角度数',math.degrees(math.atan2(abs(u*h-w*s),u*s+w*h))
    if mode=='clock':
        a,b,x,y=v
        check(x!=a or y!=b,'指针长度为零')
        return '从12起顺时针度数',math.degrees(math.atan2(x-a,b-y))%360
    if mode=='scale':
        p,q,r,s,*obs=v
        check(p!=r and q!=s and obs,'需要两个不同标值、对应位置和待读位置')
        return '线性换算值',[q+(t-p)*(s-q)/(r-p) for t in obs]
    if mode=='gaps':
        check(len(v)>=3,'至少三个刻度位置')
        d=np.diff(v)
        check(np.all(d>0) or np.all(d<0),'刻度须按同一方向排列')
        return '各间距、均距、最大偏离均距', (np.abs(d).tolist(),float(abs(d.mean())),float(max(abs(d-d.mean()))))
    if mode=='area':
        check(len(v)>=6 and len(v)%2==0,'至少三个顺序顶点')
        pts=list(zip(v[::2],v[1::2]))
        return '简单多边形面积',abs(sum(x*b-a*y for (x,y),(a,b) in zip(pts,pts[1:]+pts[:1])))/2
    raise ValueError('未知测量')

def cli(argv=None):
    ap=argparse.ArgumentParser(description=__doc__)
    cmds=ap.add_subparsers(dest='cmd',required=True)
    for k,n in dict(ratio=4,distance=4,angle=6,clock=4,scale='+',gaps='+',area='+').items():
        p=cmds.add_parser(k)
        p.add_argument('numbers',nargs=n,type=float)
    p=cmds.add_parser('runs')
    p.add_argument('image')
    p.add_argument('axis',choices=('x','y'))
    p.add_argument('start',type=int)
    p.add_argument('end',type=int)
    p.add_argument('threshold',type=int,nargs='?',default=160)
    p=cmds.add_parser('count')
    p.add_argument('image')
    p.add_argument('threshold',type=int)
    p.add_argument('min_pixels',type=int)
    p.add_argument('--invert',action='store_true')
    a=ap.parse_args(argv)
    try:
        if a.cmd=='runs':
            runs(a.image,a.axis,a.start,a.end,a.threshold)
        elif a.cmd=='count':
            groups=components(a.image,a.threshold,a.min_pixels,a.invert)
            print('连通区域数（需核对粘连、空洞、文字）',len(groups),'边界框及墨迹面积',groups)
        else:
            print(*calculate(a.cmd,a.numbers))
    except (ValueError,OSError,OverflowError) as e:
        ap.error(str(e))

if __name__=='__main__':
    cli()

