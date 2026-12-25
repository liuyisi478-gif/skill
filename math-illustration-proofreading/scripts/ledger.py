"""逐图证据检查与问题清单排版。"""
from collections import defaultdict
import re
from measure import check

def nonempty(x):
    return isinstance(x,str) and x.strip() not in ('','-','待填','TODO','...','同上')

def text(x):
    s=' '.join(x.split())
    return re.sub(r'([\\*_\[\]<>!\x60])',r'\\\1',s)

def sentence(x):
    x=text(x)
    return x if x.endswith(tuple("。！？；.!?")) else x+'。'

def natural(s):
    return tuple((0,int(x)) if x.isdecimal() else (1,x.lower()) for x in re.findall(r'\d+|\D+',s))

def validate(row,index,label):
    n=row['page']
    check(row.get('reverse') is True,'未反向勾销')
    check(row['items'] or nonempty(row.get('reason')),'缺无图原因')
    printed=row.get('print_page')
    check(printed is None or (type(printed) is int and printed>=0),'印刷页需为非负整数或 null')
    base=f'{label} 文件第{n}页'
    if printed is not None:
        base+=f'（书页{printed}）'
    entries=[]
    for j,a in enumerate(row['items'],1):
        key=f'{n}-{j} '
        for field in ('where','seen','solve','verify','measure','answer','status'):
            check(nonempty(a.get(field)),key+'缺 '+field)
        check(a['seen'].strip()!=a['verify'].strip(),key+'复核须提供不同证据')
        check(a.get('quality') in ('清楚','待核'),key+'需要清晰度结论')
        status=a['status']
        check(status in ('确认','待核','通过'),key+'状态不明')
        check(type(a.get('order')) is list and a['order'] and all(type(x) is int and x>=0 for x in a['order']),key+'缺题序数组')
        if status=='通过':
            check(a['quality']=='清楚' and not any(a.get(k) for k in ('issues','problem','fix','basis')),key+'存疑或含问题不可通过')
            continue
        issues=a.get('issues',[a])
        check(isinstance(issues,list) and issues,key+'缺问题')
        if 'issues' in a:
            check(not any(a.get(k) for k in ('problem','fix','basis','group')),key+'请将全部问题放入 issues，避免丢项')
        states=set()
        for m,i in enumerate(issues):
            check(isinstance(i,dict),key+'问题格式异常')
            st=i.get('status',status)
            states.add(st)
            check(st in ('确认','待核'),key+'问题状态不明')
            for k in ('problem','fix','basis'):
                check(nonempty(i.get(k)),key+'缺 '+k)
            g=i.get('group')
            check(g is None or nonempty(g),key+'合并编号无效')
            loc=base+' '+a['where']
            if i is not a and i.get('where'):
                loc+=' '+i['where']
            seq=(printed if printed is not None else n,tuple(a['order']),index,n,natural(loc),j,m)
            entries.append((seq,st,g,loc,(i['problem'],i['fix'],i['basis'])))
        check(status in states,key+'图与问题状态不符')
        check(a['quality']=='清楚' or '待核' in states,key+'模糊、缺失或歧义必须列待核')
    return entries

def ranges(ns):
    groups=[]
    for n in ns:
        if groups and groups[-1][1]+1==n:
            groups[-1][1]=n
        else:
            groups.append([n,n])
    return '、'.join(str(a) if a==b else f'{a}–{b}' for a,b in groups)

def report(entries,pending):
    lines=['# 配图校对问题清单','']
    if pending:
        lines.extend(['**部分清单**　以下范围尚未核完，未计入本清单。',''])
        left=defaultdict(list)
        for label,n,_ in pending:
            left[label].append(n)
        for label,ns in left.items():
            scope='整份未读入，页数待核' if None in ns else f'文件第{ranges(ns)}页'
            lines.append(f'- {text(label)} {scope}')
        lines.append('')
    merged={}
    for seq,st,g,loc,body in sorted(entries,key=lambda e:e[0]):
        k=g or seq
        if k not in merged:
            merged[k]=(st,body,[])
        old,desc,places=merged[k]
        check((old,desc)==(st,body),f'同一问题 {k} 的状态或改法不一致，先联查')
        if loc not in places:
            places.append(loc)
    if not merged and not pending:
        lines.append('本次未发现明确问题。')
    for st,title in [('确认','确认错误'),('待核','待人工复核')]:
        cards=[]
        for state,(problem,fix,basis),places in merged.values():
            if st==state:
                cards.append(f"- **{text('、'.join(places))}**　{sentence(fix)}（{sentence(problem)}{text(basis).rstrip('。')}）")
        if cards:
            lines.extend(['## '+title,'',*cards,''])
    return '\n'.join(lines).rstrip()+'\n'


