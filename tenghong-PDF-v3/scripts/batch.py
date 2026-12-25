"""Offline lesson packets, coverage checks and final assembly."""
import sys,re,json,hashlib,argparse
from pathlib import Path
from collections import Counter,defaultdict
import pdfplumber
import build

def read(path):
    return path.read_text('utf-8-sig')
def save(path,obj):
    path.write_text(json.dumps(obj,ensure_ascii=False,indent=2),'utf8')
def dump(path,rows):
    path.write_text(''.join(json.dumps(x,ensure_ascii=False)+'\n' for x in rows),'utf8')
def load(path):
    return json.loads(read(path))
def digest(path):
    with path.open('rb') as f:
        h=hashlib.sha256()
        for chunk in iter(lambda:f.read(1048576),b''):h.update(chunk)
        return h.hexdigest()
def require(ok,msg):
    if not ok:raise ValueError(msg)

def grade(value):
    value=re.sub(r'[*#\x60_:\s：]','',value)
    value=re.sub(r'^(?:[一二三四五\d]+[、.])','',value)
    value=re.sub(r'[（(].*','',value)
    return {'必改':'必改','必须修改':'必改','必改问题':'必改','应改':'应改','应改问题':'应改','建议':'建议','建议改':'建议','建议修改':'建议','待核':'待核','待确认':'待核'}.get(value)

def general(md):
    # Accept simple lists and Markdown tables. Do not guess the role of free prose.
    lines=md.splitlines()
    level=None;records=[];group='校对清单';start=0;i=0;column=None
    def cells(s):
        return [a.strip() for a in re.split(r'(?<!\\)\|',s.strip().strip('|'))]
    def packet(end):
        return dict(chapter=group,items=records,source='\n'.join(lines[start:end]))
    while i<len(lines):
        raw=lines[i];t=raw.strip();i+=1
        if not t:
            column=None
            continue
        if re.fullmatch(r'[-*_]{3,}',t):continue
        h=re.match(r'^#{1,6}\s+(.+)',t)
        if h:
            column=None
            heading=h[1].strip()
            level=grade(heading)
            if not level:
                if records:
                    yield packet(i-1)
                    records=[];start=i-1
                group=heading.strip('* ')
            continue
        if '|' in t and i<len(lines) and '|' in lines[i] and all(re.fullmatch(r':?-{2,}:?',x) for x in cells(lines[i])):
            header=cells(t)
            column=next((j for j,a in enumerate(header) if a.strip('* ') in ('等级','级别','严重程度','优先级','分类','错误等级','修改等级')), -1)
            i+=1;continue
        if column is not None and '|' in t:
            row=cells(t)
            require(len(row)==len(header),f'表格第{i}行列数不一致，请按原文建索引')
            k=grade(row[column]) if column>=0 else level
            records.append(dict(k=k or '未分级',r=' | '.join(f'{a}：{b}' for a,b in zip(header,row))))
            continue
        column=None
        m=re.match(r'^(?:[-+*]\s+|\d+[.)、）]\s*|[（(]\d+[）)]\s*)(.+)',t)
        if m and not raw[0].isspace():
            body=re.sub(r'^\[[ xX]\]\s*','',m[1])
            g=re.match(r'^[*【\[\s]*(必改|应改|建议改|建议|待核)(?=[*：:】\]\s])',body)
            records.append(dict(k=grade(g[1]) if g else level or '未分级',r=t))
        elif m and raw[0].isspace():
            raise ValueError(f'第{i}行含嵌套列表，按层级建索引')
        elif records and raw[0].isspace():
            records[-1]['r']+='\n'+raw
        else:
            raise ValueError(f'第{i}行需结合语境判断，请用 --index 整理完整原文')
    if records:yield packet(i)

def parse(md):
    if re.search(r'(?m)^##\s+Turn\s+\d+\s*$',md) and re.search(r'(?m)^#{2,5}\s*一[、.]',md):
        yield from parse_turns(md)
    else:
        yield from general(md)


def parse_turns(md):
    chunks=re.split(r'(?m)^##\s+Turn\s+\d+[^\n]*$',md)
    if len(chunks)>1:
        require(not re.search(r'(?m)^\s*(?:\d+\.|[-*]\s+\*\*|[|])',chunks[0]),'首课前有未归类内容，须核对')
        chunks=chunks[1:]
    for num,chunk in enumerate(chunks,1):
        parts=re.split(r'(?m)^#{2,5}\s*([一二三四])[、.](.*)$',chunk)
        require(parts[1::3][:3]==list('一二三'),f'课{num} 缺标准分级，改用人工索引')
        title=re.search('篇目：《(.*?)》|——([^》]+)》',parts[0])
        label=re.search(r'P\s*(\d+)\s*[—–~至-]+\s*P?(\d+)',parts[0])
        records=[]
        for k,h,section in zip(['必改','应改','建议'],parts[2::3],parts[3::3]):
            require(k in h,f'课{num} 等级异常 {h}')
            pieces=re.split(r'(?m)^(?:\d+[.、][ \t]*(?:\d+\.)?|[-*] +(?=\*\*))',section)
            expected=re.search(r'(\d+)\s*[处组条]',h)
            if not expected:expected=re.search(k+r'(?:改)?\s*(\d+)\s*[处组条]',parts[0])
            if expected:require(len(pieces)-1==int(expected[1]),f'课{num} {k} 数量与报告不符')
            require(not pieces[0].strip(' \t\n-*无。0'),f'课{num} {k} 有未解析段落')
            for t in pieces[1:]:
                require(t.strip(),f'课{num} 空记录')
                records.append(dict(k=k,r=t.strip()))
        yield dict(chapter=(title[1] or title[2]) if title else f'课{num}',labels=[str(i) for i in range(int(label[1]),int(label[2])+1)] if label else [],items=records,source=chunk.strip())

def prepare(report,folder,index):
    lessons=load(index) if index else list(parse(read(report)))
    require(lessons and not (folder/'manifest.json').exists(),'请使用新的批次目录，避免覆盖已有成果')
    folder.mkdir(parents=True,exist_ok=True)
    manifest={'report':digest(report),'lessons':{}}
    for i,d in enumerate(lessons,1):
        name=f'L{i:03d}'
        require(d['chapter'] and isinstance(d['items'],list),'索引缺篇名或记录')
        for j,item in enumerate(d['items'],1):
            require(item['k'] in ('必改','应改','建议','待核','未分级') and item['r'].strip(),'索引内容无效')
            item['id']=name+f'-{j:03d}'
        path=folder/(name+'.json')
        if 'source' in d:(folder/(name+'.source.md')).write_text(d.pop('source'),'utf8')
        save(path,d)
        manifest['lessons'][name]=digest(path)
        if len(d['items'])>18:
            for off in range(0,len(d['items']),12):
                save(folder/f'{name}.part{off//12+1}.json',d['items'][off:off+12])
        print(name,d['chapter'],d.get('labels'),len(d['items']),dict(Counter(x['k'] for x in d['items'])))
    save(folder/'manifest.json',manifest)

def pages(pdf,folder,answers=None):
    folder.mkdir(parents=True,exist_ok=True)
    count=0
    for source in [pdf]+([answers] if answers else []):
        with pdfplumber.open(source) as doc:
            print('正文' if source==pdf else '答案',count+1,'起，共',len(doc.pages),'页')
            for i,p in enumerate(doc.pages,count+1):
                text=''.join(c['text'] for c in p.chars if p.bbox[0] <= (c['x0']+c['x1'])/2 < p.bbox[2])
                (folder/f'P{i}.txt').write_text(text,'utf8')
                if not text.strip():
                    p.to_image(width=1050,antialias=True,force_mediabox=True).original.convert('RGB').save(folder/f'P{i}.jpg',quality=85)
                print(i,text[:15],text[-9:])
                p.close()
            count+=len(doc.pages)
    (folder/'answers.sha').write_text(digest(answers) if answers else '', 'utf8')
    (folder/'pdf.sha').write_text(digest(pdf),'utf8')

def check(folder,name,manifest):
    src=folder/(name+'.json')
    require(digest(src)==manifest['lessons'][name],name+' 原始索引已变更')
    d=load(src)
    items={a['id']:a for a in d['items']}
    dest=folder/(name+'.review.jsonl')
    rules=load(folder/'exclude.json') if (folder/'exclude.json').exists() else {}
    excluded={k:v for k,v in rules.items() if k.startswith(name+'-')}
    require(set(excluded)<=items.keys(),'排除编号无效')
    require(dest.exists(),name+' 缺复核结果')
    found=set();rows=[];pending=[];groups={}
    for n,t in enumerate(read(dest).splitlines(),1):
        if not t.strip():continue
        x=json.loads(t)
        ids=x['id'].split(',')
        require(ids and all(k in items for k in ids),f'{name} 第{n}行来源编号无效')
        found.update(ids)
        for k in ids:
            if k in excluded:
                require(len(ids)==1,'排除项须独立保留原文和位置')
                require(isinstance(excluded[k],str) and excluded[k].strip(),'排除项须注明用户依据')
                x.update(verdict='不用改',action='保留',m='按本稿约定不处理',reason=excluded[k],evidence='用户约定：'+excluded[k])
        if x.get('verdict')=='不用改' and not any(k in excluded for k in ids):
            require(not re.match('用户约定[：:]',x.get('evidence','')),'按约定排除须有 exclude.json 对应编号')
        sources=[items[k] for k in ids]
        x.update(chapter=d['chapter'],k=min((a['k'] for a in sources),key=['必改','应改','建议','待核','未分级'].index),
                 r='\n'.join(a['id']+' · '+a['k']+' '+a['r'] for a in sources))
        if x.get('unplaced'):
            require(isinstance(x['unplaced'],str) and len(x['unplaced'].strip())>=3,'写明未定位原因')
            pending.append(x);continue
        if x['verdict']=='不用改':
            require(len(ids)==1,'不用改逐条给出反证，不能用一个理由批量否决')
        if x['k']=='未分级' and x['verdict']=='修改':
            require(x.get('priority') in ('必改','应改','建议'),'未分级的修改项须补充复核等级 '+x['id'])
            x['k']=x['priority'];x['inferred']=True
        if x.get('link'):x['link']=name+'-'+str(x['link'])
        if x.get('topic'):require(isinstance(x['topic'],str) and x['topic'].strip() and isinstance(x.get('rule'),str) and x['rule'].strip(),'跨课主题缺统一口径')
        m=x['m'].strip()
        require(not re.fullmatch(r'(?:建议|请|应|需要)?(?:核实|优化|调整|统一|修改|核对|注意)(?:原文|表述|格式|拼音|标点|算理|位置|措辞|用词|排版|字距|体例|答案色号|改法|前后一致|一下)?[。！]?',m),'空泛改法 '+x['id'])
        require(not any(build.norm(m)==build.norm(a['r'].replace('**','').replace(chr(96),'')) for a in sources),'不得照抄清单 '+x['id'])
        if x.get('link'):
            signature=(x['verdict'],x['k'],x['action'],x['m'])
            require(groups.setdefault(x['link'],signature)==signature,'同组改法或结论不同，请拆组 '+x['id'])
        rows.append(x)
    require(found==items.keys(),name+' 漏项 '+','.join(sorted(items.keys()-found)))
    path=folder/(name+'.checked.jsonl')
    dump(path,rows)
    list(build.records(path))
    print(name,'来源',len(items),'位置',len(rows),'待查',len(pending))
    return rows,pending

def combine(folder,pdf=None,out=None,preview=None,report_path=None,answers=None):
    manifest=load(folder/'manifest.json')
    rows=[];pending=[];topics=defaultdict(list);seen={};labels={}
    if (folder/'exclude.json').exists():
        require(all(k.split('-')[0] in manifest['lessons'] for k in load(folder/'exclude.json')),'排除项课号错误')
    for name in manifest['lessons']:
        batch,missing=check(folder,name,manifest)
        pending.extend(missing)
        for x in batch:
            if x['label']:
                require(labels.setdefault(x['page'],x['label'])==x['label'],'同页印刷页码冲突')
            if x.get('topic'):topics[x['topic']].append([x['id'],x['rule'],x['focus'],x['m']])
            if x['action']=='替换':
                key=(x['page'],build.norm(x['o']),str(x.get('xy')),build.norm(x['focus']))
                require(seen.setdefault(key,x['m'])==x['m'],'同位置替换冲突 '+x['id'])
            rows.append(x)
    save(folder/'topics.json',topics)
    coverage=defaultdict(list)
    for n,row in enumerate(rows,1):
        for k in row['id'].split(','):coverage[k].append([n,row['verdict'],row['page']])
    for row in pending:
        for k in row['id'].split(','):coverage[k].append([None,'待查',None])
    save(folder/'coverage.json',coverage)
    print('来源编号',len(coverage),'多位置或拆分',sum(len(a)>1 for a in coverage.values()))
    save(folder/'unplaced.json',pending)
    # Cross-lesson grouping is opt-in, and restricted to identical operations.
    for x in rows:
        if x.get('group'):
            require(x.get('topic'),'同类组需声明主题和口径')
            x['link']='global-'+json.dumps([x['group'],x['topic'],x['k'],x['verdict'],x['action'],x['focus'],x['m']],ensure_ascii=False)
    conflicts=[k for k,a in topics.items() if len({r[1] for r in a})>1]
    require(not conflicts,'跨课口径不一致，核对 topics.json 中的 '+str(conflicts))
    path=folder/'merged.jsonl'
    dump(path,rows)
    list(build.records(path))
    if pdf:
        require(digest(report_path)==manifest['report'],'原报告变更，需重新建索引')
        require(read(folder/'pdf.sha')==digest(pdf),'PDF 与提取页不一致')
        expected=read(folder/'answers.sha') if (folder/'answers.sha').exists() else ''
        require(expected==(digest(answers) if answers else ''),'答案 PDF 与 pages 阶段不一致')
        pairs=load(folder/'pairs.json') if (folder/'pairs.json').exists() else []
        require(isinstance(pairs,list) and (answers or not pairs),'双稿对应表需与 --answers 一起使用')
        require(out.resolve()!=pdf.resolve() and out.suffix.lower()=='.html','输出须为独立 HTML')
        report=out.with_name(out.stem+'·待查.md')
        if pending:report.write_text('\n\n'.join('## '+x['id']+' '+x['chapter']+'\n\n'+x['unplaced']+'\n\n'+x['r'] for x in pending),'utf8')
        if rows:build.build(pdf,path,out,preview,len(coverage),len({k for t in pending for k in t["id"].split(",")}),len(manifest["lessons"]),answers,pairs)
        else:print('没有可定位条目，不生成 HTML')
    print('总位置',len(rows),'待查',len(pending),'跨课主题',len(topics))

if __name__=='__main__':
    cli=argparse.ArgumentParser()
    sub=cli.add_subparsers(dest='cmd',required=True)
    for cmd in ['prepare','pages','check','audit','finish']:
        p=sub.add_parser(cmd)
        p.add_argument('folder',type=Path)
        if cmd=='prepare':
            p.add_argument('report',type=Path);p.add_argument('--index',type=Path)
        if cmd in ['pages','finish']:
            p.add_argument('pdf',type=Path)
            p.add_argument('--answers',type=Path)
        if cmd=='check':p.add_argument('name')
        if cmd=='finish':p.add_argument('report',type=Path);p.add_argument('out',type=Path);p.add_argument('--preview',type=Path)
    a=cli.parse_args()
    if a.cmd=='prepare':prepare(a.report,a.folder,a.index)
    if a.cmd=='pages':pages(a.pdf,a.folder,a.answers)
    if a.cmd=='check':check(a.folder,a.name,load(a.folder/'manifest.json'))
    if a.cmd=='audit':combine(a.folder)
    if a.cmd=='finish':combine(a.folder,a.pdf,a.out,a.preview,a.report,a.answers)
