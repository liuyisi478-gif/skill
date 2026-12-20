import hashlib
import argparse,base64,io,json,re,unicodedata
from pathlib import Path
from collections import Counter
import pdfplumber

def norm(s):
    return ''.join(unicodedata.normalize('NFKC',s).split())

def records(path):
    seen=set()
    for num,line in enumerate(path.read_text('utf-8-sig').splitlines(),1):
        line=line.strip()
        if not line or line.startswith(('#','覆盖：','覆盖:','```','~~~')): continue
        fields=[t.strip() for t in re.sub(r'^[-*]\s+','',line).strip('|').split('|')]
        if fields[0] in ['图号','PDF页','PDF页码','页码'] or re.fullmatch(r'[-: |]+',line):continue
        if not 7<=len(fields)<=11:raise ValueError(f'第{num}行需七列或七列加最多四个扩展字段')
        page,q,k,pos,o,m,r,chapter,label,link,short=fields+['']*(11-len(fields))
        if not label:
            match_label=re.search(r'印刷(?:第|页)?\s*(\d+)',q)
            if match_label:label=match_label[1]
        if k=='确定':k='必改'
        if k=='建议改':k='建议'
        if tuple(fields) in seen:
            print('重复行',num);continue
        seen.add(tuple(fields))
        match=re.fullmatch(r'(?i)(?:PDF\s*|[PAB])?(\d+)',page)
        if not match or k not in ('必改','应改','待核','建议') or not o or not m:raise ValueError(f'第{num}行检查页号、等级、原文、改法')
        xy=None
        if pos not in ('','?','？','-'):
            if not re.fullmatch(r'\d+(?:\.\d+)?%?\s*[,，]\s*\d+(?:\.\d+)?%?',pos):raise ValueError(f'第{num}行坐标格式')
            xy=list(map(float,pos.replace('%','').replace('，',',').split(',')))
            if max(xy)>100:raise ValueError(f'第{num}行坐标超界')
        yield dict(page=int(match[1]),q=q,k=k,xy=xy,o=o,m=m,r=r,line=num,chapter=chapter,label=label,link=link,short=short)

def locate(page,rows):
    text=[];boxes=[]
    for c in page.chars:
        t=norm(c['text'])
        text.append(t);boxes.extend([c]*len(t))
    text=''.join(text)
    for x in rows:
        key=norm(x['o'])
        i=text.find(key)
        if len(key)>=2 and i>=0 and text.find(key,i+1)<0:
            hit=boxes[i:i+len(key)]
            change=norm(x['m'])
            before,sep,after=change.partition('改为')
            if sep and before and key.count(before)==1:
                start=key.index(before)
                hit=hit[start:start+len(before)]
            elif not before and after:
                start=0
                while start<min(len(key),len(after)) and key[start]==after[start]:
                    start+=1
                if start<len(hit):hit=hit[start:]
            c=hit[len(hit)//2]
            same=[b for b in hit if abs(b['top']-c['top'])<max(2,c['height']*.6)]
            left=min(b['x0'] for b in same)
            right=max(b['x1'] for b in same)
            x['width']=round(max(1.2,(right-left)*100/page.width),3)
            x['height']=round(max(.7,c['height']*110/page.height),3)
            px=100*((left+right)/2-page.bbox[0])/page.width
            py=100*((c['top']+c['bottom'])/2-page.bbox[1])/page.height
            if 0<=px<=100 and 0<=py<=100:
                x.update(xy=[round(px,2),round(py,2)],source='原文唯一匹配')
                continue
        x['source']='参考坐标·需核对' if x['xy'] else '仅定位到页'

def build(pdf,md,out,preview=None):
    if out.suffix.lower()!='.html':raise ValueError('输出需为 HTML')
    rows=sorted(records(md),key=lambda x:x['page'])
    if not rows:raise ValueError('没有问题行，请核查记录')
    images={};meta={};names=[];issues={}
    def chapter_index(name):
        if name not in names:names.append(name)
        return names.index(name)
    with pdfplumber.open(pdf) as doc:
        for n,x in enumerate(rows,1):
            p=x['page']
            if not 1<=p<=len(doc.pages):raise ValueError(f"第{x['line']}行页序越界 {p}")
            x.update(n=n,id=f'PDF 第 {p} 页')
        for p in range(1,len(doc.pages)+1):
            page=doc.pages[p-1]
            group=[x for x in rows if x['page']==p]
            if group:locate(page,group)
            labels={x['label'] for x in group if x['label']}
            if len(labels)>1:raise ValueError(f'PDF 第 {p} 页印刷页码冲突')
            title=next((x['chapter'] for x in group if x['chapter']),pdf.stem)
            im=page.to_image(width=1650,antialias=True,force_mediabox=True).original.convert('RGB')
            buf=io.BytesIO();im.save(buf,'JPEG',quality=88)
            if preview:
                preview.mkdir(exist_ok=True,parents=True)
                (preview/f'{p}.jpg').write_bytes(buf.getvalue())
            meta[p]=dict(label=next(iter(labels),''),title=title,size=im.size)
            images[p]='data:image/jpeg;base64,'+base64.b64encode(buf.getvalue()).decode()
            page.close()
    for x in rows:
        if x['source']!='原文唯一匹配':print(x['line'],x['id'],x['source'],x['q'])
    print(len(rows),dict(Counter(x['source'] for x in rows)))
    for x in sorted(rows,key=lambda a:(a['page'],(a['xy'] or [101,101])[1],(a['xy'] or [101,101])[0])):
        name=x['chapter'] or meta[x['page']]['title']
        j=chapter_index(name)
        key=x['link'] or x['line']
        if key not in issues:
            issues[key]=dict(n=len(issues)+1,k=x['k'],h=x['q'],short=x['short'] or (x['m'] if len(x['m'])<=18 else x['m'][:17]+'…'),pts=[],j=j,chapters=[],details=[])
        row=issues[key]
        if row['k']!=x['k']:raise ValueError(f'关联组 {key} 等级冲突')
        if j not in row['chapters']:row['chapters'].append(j)
        row['details'].append([x['q'],x['o'],x['m'],x['r'],x['short'] or row['short']])
        row['pts'].append([x['page'],*(x['xy'] or [None,None]),x['source'],x['o'] if x.get('width') else '',x.get('width',7),x.get('height',4)])
    print(f'批注 {len(issues)} 条，关联位置 {len(rows)} 处')
    digest=hashlib.sha256()
    for file in (pdf,md):
        with file.open('rb') as stream:
            for chunk in iter(lambda:stream.read(1048576),b''):digest.update(chunk)
    data=json.dumps(dict(title=pdf.stem,uid=digest.hexdigest(),images=images,meta=meta,names=names,rows=list(issues.values())),ensure_ascii=False).replace('<','\\u003c')
    template=(Path(__file__).resolve().parents[1]/'assets/review.html').read_text('utf8')
    assert template.count('@@DATA@@')==1
    out.parent.mkdir(exist_ok=True,parents=True)
    out.write_text(template.replace('@@DATA@@',data),encoding='utf8')

if __name__=='__main__':
    parser=argparse.ArgumentParser()
    for arg in ['pdf','md','out']:parser.add_argument(arg,type=Path)
    parser.add_argument('--preview',type=Path)
    build(**vars(parser.parse_args()))
