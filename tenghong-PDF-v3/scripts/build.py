import hashlib
from contextlib import ExitStack
import argparse,base64,io,json,re,unicodedata
from pathlib import Path
from collections import Counter
import pdfplumber

def norm(s):
    return ''.join(unicodedata.normalize('NFKC',s).split())

def records(path):
    seen=set()
    for num,line in enumerate(path.read_text('utf-8-sig').splitlines(),1):
        if not line.strip():continue
        def check(ok,msg):
            if not ok:raise ValueError(f'第{num}行 {msg}')
        d=json.loads(line)
        check(isinstance(d,dict),'每行需一个复核对象')
        for field in 'id q k o m r chapter verdict action focus reason'.split():
            check(isinstance(d.get(field),str) and d[field].strip(),f'缺少 {field}')
        check(isinstance(d.get('label'),str),'label 需为字符串')
        check(type(d.get('page')) is int and d['page']>0,'PDF 页序须为正整数')
        d['k']={'确定':'必改','建议改':'建议'}.get(d['k'],d['k'])
        check(d['k'] in ('必改','应改','建议','待核','未分级'),'原等级无效')
        v=d['verdict']
        check(v in ('修改','待核','不用改'),'未复核')
        check(d['action'] in ('替换','删除','插入','排版','补图','核实','保留'),'动作无效')
        check((v=='待核')==(d['action']=='核实') and (v=='不用改')==(d['action']=='保留'),'结论和动作冲突')
        for f,limit in [('focus',36),('m',56),('reason',48),('q',38)]:
            check(len(d[f])<=limit and '\n' not in d[f],f'{f}过长，请提炼或拆项')
        check(d['m']!=d['r'] and d['m'] not in ('请核对','建议修改','调整措辞','统一格式','核实','待核','同上'),'改法须具体')
        if v=='修改':
            check(d['m']!=d['focus'] and not re.search('建议改为|应改为|请核对|原文为|修改建议|问题描述',d['m']),'请直接给出定稿或具体操作')
        if v=='不用改':
            evidence=d.get('evidence','')
            check(isinstance(evidence,str) and 8<=len(evidence.strip())<=100,'不用改须给出可回查的具体证据')
            check(re.match(r'^(原稿|复算|上下文|规范|用户约定)[：:].{4,}',evidence),'证据须标明来源和核对结果')
            check(not re.fullmatch(r'(?:不影响理解|读起来通顺|没有必要|无需修改|原文正确|也可以|不影响阅读|可改可不改)[。！]?',re.split('[：:]',evidence,1)[-1].strip()),'缺少具体证据')
            if d['k'] in ('必改','应改') and not evidence.startswith('用户约定：'):
                check(len(evidence)>=12 and re.split('[：:]',evidence,1)[-1].strip()!=d['reason'].strip(),'必改或应改须单列具体反证')
        xy=d.get('xy')
        check(xy is None or (isinstance(xy,list) and len(xy)==2 and all(type(n) in (float,int) and 0<=n<=100 for n in xy)),'坐标应为百分数数组或 null')
        link=('group',str(d['link'])) if d.get('link') else ('line',num)
        key=(link,d['page'],d['o'],str(xy),d['m'],d['focus'])
        check(key not in seen,'同组重复位置')
        seen.add(key)
        yield dict(d,xy=xy,line=num,link=link,short=d['m'],origin=d['id'])


def locate(page,rows):
    # Keep the original stream for Latin text and formulas. Remove only
    # phonetic letters aligned above a preceding Han character in the second.
    streams=[[],[]]
    anchor=None
    for c in page.chars:
        cx=(c['x0']+c['x1'])/2
        cy=(c['top']+c['bottom'])/2
        if not (page.bbox[0]<=cx<page.bbox[2] and page.bbox[1]<=cy<page.bbox[3]):continue
        for ch in norm(c['text']):
            streams[0].append((ch,c))
            if anchor and re.fullmatch('[a-zA-ZÀ-ǿɑɡ\u0300-\u036f]',ch):
                ax,ay,h=anchor
                if abs(cx-ax)<1.65*h and .35*h<ay-cy<2*h and c['height']<.95*h:continue
            streams[1].append((ch,c))
            anchor=(cx,cy,c['height']) if '\u3400'<=ch<='\u9fff' else None
    indexes=[(''.join(t for t,_ in s),[c for _,c in s]) for s in streams]
    def rect(line):
        left=min(c['x0'] for c in line)
        right=max(c['x1'] for c in line)
        c=line[len(line)//2]
        return [round(100*((left+right)/2-page.bbox[0])/page.width,2),
                round(100*((c['top']+c['bottom'])/2-page.bbox[1])/page.height,2),
                round(max(1.2,(right-left)*100/page.width),3),
                round(max(.7,c['height']*110/page.height),3)]
    for x in rows:
        x['source']='参考坐标·需核对' if x['xy'] else '仅定位到页'
        key=norm(x['o'])
        if len(key)<2:continue
        mode=int(bool(re.search('[\u3400-\u9fff]',key)) and not re.search('[a-zA-ZÀ-ǿɑɡ]',key))
        text,boxes=indexes[mode]
        matches=[m.start() for m in re.finditer('(?='+re.escape(key)+')',text)]
        if not matches:continue
        def distance(i):
            return min(((r[0]-x['xy'][0])**2+(r[1]-x['xy'][1])**2)**.5
                       for r in (rect([c]) for c in boxes[i:i+len(key)]))
        if x['xy']:
            hits=[i for i in matches if distance(i)<3]
            if len(hits)!=1:continue
            i=hits[0]
        elif len(matches)==1:i=matches[0]
        else:continue
        hit=boxes[i:i+len(key)]
        focus=norm(x['focus'])
        if focus and key.count(focus)==1:
            start=key.index(focus)
            hit=hit[start:start+len(focus)]
        lines=[]
        for c in hit:
            if not lines or abs(c['top']-lines[-1][0]['top'])>max(2,c['height']*.6):
                lines.append([])
            lines[-1].append(c)
        areas=[rect(line) for line in lines]
        if not all(0<=r[0]<=100 and 0<=r[1]<=100 for r in areas):continue
        source='原文唯一匹配' if len(matches)==1 else '参考坐标·重复原文需核对'
        x.update(xy=areas[0][:2],width=areas[0][2],height=areas[0][3],extra=areas[1:],source=source)


def build(pdf,md,out,preview=None,source_count=None,unplaced=0,lessons=None,answers=None,pairs=None):
    if out.suffix.lower()!='.html':raise ValueError('输出需为 HTML')
    rows=sorted(records(md),key=lambda x:x['page'])
    if not rows:raise ValueError('没有问题行，请核查记录')
    images={};meta={};names=[];issues={}
    def chapter_index(name):
        if name not in names:names.append(name)
        return names.index(name)
    with ExitStack() as stack:
        all_pages=list(stack.enter_context(pdfplumber.open(pdf)).pages)
        split=len(all_pages) if answers else 0
        if answers:
            all_pages.extend(stack.enter_context(pdfplumber.open(answers)).pages)
            if not split or len(all_pages)==split:raise ValueError('正文和答案均需至少一页')
        keys=set()
        for pair in pairs or []:
            if not isinstance(pair,dict):raise ValueError('对应项必须是对象')
            key=pair.get('key')
            if not isinstance(key,str) or not key.strip() or key in keys:raise ValueError('对应表缺少唯一 key')
            keys.add(key)
            for side,lo,hi in [('body',1,split),('answer',split+1,len(all_pages))]:
                pt=pair.get(side)
                if not (isinstance(pt,list) and len(pt)==3 and type(pt[0]) is int and lo<=pt[0]<=hi
                        and all(type(n) in (int,float) and 0<=n<=100 for n in pt[1:])):
                    raise ValueError(f'正文答案对应坐标无效 {side} {pt}')
        for n,x in enumerate(rows,1):
            if x.get('pair') and x['pair'] not in keys:raise ValueError(f"未找到对应题目 {x['pair']}")
            p=x['page']
            if not 1<=p<=len(all_pages):raise ValueError(f"第{x['line']}行页序越界 {p}")
            x.update(n=n,id=f'PDF 第 {p} 页')
        for p in range(1,len(all_pages)+1):
            page=all_pages[p-1]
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
    if preview:
        (preview/'定位复查.json').write_text(json.dumps([[x['origin'],x['page'],x['source'],x['xy'],x['q']] for x in rows if x['source']!='原文唯一匹配' or x.get('extra')],ensure_ascii=False),'utf8')
    print(len(rows),dict(Counter(x['source'] for x in rows)))
    for x in sorted(rows,key=lambda a:(a['page'],(a['xy'] or [101,101])[1],(a['xy'] or [101,101])[0])):
        name=x['chapter'] or meta[x['page']]['title']
        j=chapter_index(name)
        key=x['link'] or x['line']
        if key not in issues:
            issues[key]=dict(n=len(issues)+1,verdict=x['verdict'],k=x['k'],h=x['q'],short=x['short'] or (x['m'] if len(x['m'])<=18 else x['m'][:17]+'…'),pts=[],j=j,chapters=[],details=[])
        row=issues[key]
        if row['k']!=x['k'] or row['verdict']!=x['verdict']:raise ValueError(f'关联组 {key} 等级冲突')
        if j not in row['chapters']:row['chapters'].append(j)
        row.setdefault('pairKeys',[]).append(x.get('pair'))
        row.setdefault('chaptersByPoint',[]).append(j)
        row['details'].append([x['q'],x['o'],x['m'],x['r'],x['short'],x['focus'],x['action'],x['reason'],x['origin'],x.get('evidence',''),x.get('inferred',False)])
        row['pts'].append([x['page'],*(x['xy'] or [None,None]),x['source'],x['o'] if x.get('width') else '',x.get('width',7),x.get('height',4),x.get('extra',[])])
    print('复核结果',dict(Counter(r['verdict'] for r in issues.values())))
    print(f'批注 {len(issues)} 条，关联位置 {len(rows)} 处')
    print('修改等级',dict(Counter(r['k'] for r in issues.values() if r['verdict']=='修改')))
    digest=hashlib.sha256()
    for file in [pdf,md]+([answers] if answers else []):
        with file.open('rb') as stream:
            for chunk in iter(lambda:stream.read(1048576),b''):digest.update(chunk)
    stats=dict(original=source_count if source_count is not None else len({k for x in rows for k in x['origin'].split(',')}),lessons=lessons or len(names),unplaced=unplaced,locations=len(rows),pageOnly=sum(x['xy'] is None for x in rows),cards=len(issues),decisions=dict(Counter(r['verdict'] for r in issues.values())),protected=sum(r['verdict']=='不用改' and r['k'] in ('必改','应改') for r in issues.values()))
    print('复核统计',stats)
    data=json.dumps(dict(split=split,pairs=pairs or [],stats=stats,title=pdf.stem,uid=digest.hexdigest(),images=images,meta=meta,names=names,rows=list(issues.values())),ensure_ascii=False).replace('<','\\u003c')
    template=(Path(__file__).resolve().parents[1]/'assets/review.html').read_text('utf8')
    assert template.count('@@DATA@@')==1
    out.parent.mkdir(exist_ok=True,parents=True)
    out.write_text(template.replace('@@DATA@@',data),encoding='utf8')

if __name__=='__main__':
    parser=argparse.ArgumentParser()
    for arg in ['pdf','md','out']:parser.add_argument(arg,type=Path)
    parser.add_argument('--preview',type=Path)
    build(**vars(parser.parse_args()))

