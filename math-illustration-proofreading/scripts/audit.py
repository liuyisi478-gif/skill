"""本地逐图审校。原件只读。render/batch → put/crop/detail → progress → report。"""
import argparse
import json
import math
import os
import sys
import tempfile
from pathlib import Path
from PIL import Image, ImageOps
from measure import check, ratio, runs
import measure
import ledger

ERRORS=(ValueError,RuntimeError,ImportError,OSError,TypeError,KeyError,OverflowError,Image.DecompressionBombError)

def write(path,text):
    fd,name=tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd,'w',encoding='utf8') as f:
            f.write(text)
        os.replace(name,path)
    finally:
        Path(name).unlink(missing_ok=True)

def save(p,obj):
    write(p,json.dumps(obj,ensure_ascii=False,indent=2,allow_nan=False))

def read(p):
    return json.loads(p.read_text(encoding='utf-8-sig'))

def pixels(size,b):
    check(isinstance(b,(tuple,list)) and len(b)==4 and all(type(x) in (int,float) for x in b),'框需要4个数')
    x,y,r,t=b
    check(0<=x<r<=1000 and 0<=y<t<=1000,'坐标须按整页千分比')
    return tuple(f(v*s/1000) for v,s,f in zip(b,size*2,(math.floor,math.floor,math.ceil,math.ceil)))

def crop(im,b):
    return im.crop(pixels(im.size,b))

def rgb(im):
    if 'A' in im.getbands() or 'transparency' in im.info:
        im=im.convert('RGBA')
        bg=Image.new('RGB',im.size,'white')
        bg.paste(im,mask=im.getchannel('A'))
        return bg
    return im.convert('RGB')

def scan_dpi(page,minimum):
    # Estimate effective resolution from the two image axes, including rotated scans.
    import pypdfium2 as pdf
    dpi=minimum
    try:
        for obj in page.get_objects(filter=[pdf.raw.FPDF_PAGEOBJ_IMAGE],max_depth=1):
            mat=obj.get_matrix()
            w,h=math.hypot(mat.a,mat.b),math.hypot(mat.c,mat.d)
            if min(w,h)>0 and w*h>=page.get_width()*page.get_height()*0.12:
                a,b=obj.get_px_size()
                dpi=max(dpi,math.ceil(72*max(a/w,b/h)-1e-5))
    except Exception as e:
        print('扫描分辨率需核实，细节请放大复查',e,file=sys.stderr)
    return dpi

def pdf_image(page,dpi,box=None):
    sc=dpi/72
    w,h=[math.ceil(s*sc) for s in page.get_size()]
    l,t,r,b=(0,0,w,h) if box is None else pixels((w,h),box)
    check((r-l)*(b-t)<=80000000,'局部太大，请细分框')
    trim=tuple(max(0,x-0.00001)/sc for x in (l,h-b,w-r,t))
    bitmap=page.render(scale=sc,crop=trim,draw_annots=True)
    try:
        return bitmap.to_pil().convert('RGB')
    finally:
        bitmap.close()

def sources(path,dpi):
    with path.open('rb') as f:
        header=f.read(1024)
    check(b'E-SafeNet' not in header[:32],f'{path.name} 受 E-SafeNet 保护，未读取。需要可正常读取的授权原稿或清晰截图')
    if path.suffix.lower()=='.pdf' or b'%PDF-' in header[:32]:
        import pypdfium2 as pdf
        doc=pdf.PdfDocument(str(path))
        try:
            doc.init_forms()
            for i in range(len(doc)):
                page=doc[i]
                try:
                    d=scan_dpi(page,dpi)
                    size=[math.ceil(v*(d/72)) for v in page.get_size()]
                    if math.prod(size)>80000000:
                        # Preserve full resolution by rendering regions from the PDF on demand.
                        preview=pdf_image(page,min(d,72*1800/max(page.get_size())))
                        yield None,d,size,preview
                    else:
                        im=pdf_image(page,d)
                        yield im,d,list(im.size),im.copy()
                finally:
                    page.close()
        finally:
            doc.close()
    else:
        with Image.open(path) as original:
            for i in range(getattr(original,'n_frames',1)):
                original.seek(i)
                im=rgb(ImageOps.exif_transpose(original))
                yield im,None,list(im.size),im.copy()

def render(source,out,dpi=300):
    source=Path(source).resolve(strict=True)
    check(dpi>=300,'PDF 基准至少 300 dpi')
    out=Path(out)
    out.mkdir(parents=True,exist_ok=False)
    rows=[]
    for n,(im,d,size,thumb) in enumerate(sources(source,dpi),1):
        if im is not None:
            im.save(out/f'{n}.png')
        else:
            print(f'{source.name} 第{n}页超大，须用 tiles 或 detail 分区查看原件')
        thumb.thumbnail((1350,1850),Image.Resampling.LANCZOS)
        thumb.save(out/f'{n}-page.png')
        rows.append(dict(page=n,size=size,dpi=d,regional=im is None,inventory=None,reverse=False,items=[]))
    check(rows,'未读取任何页')
    st=source.stat()
    save(out/'source.json',dict(name=source.name,path=str(source),stamp=[st.st_size,st.st_mtime_ns],pages=rows))
    save(out/'review.json',rows)
    print(out,source.name,len(rows),'页')

def load(out):
    src=read(out/'source.json')
    rows=read(out/'review.json')
    st=Path(src['path']).stat()
    check(src['stamp']==[st.st_size,st.st_mtime_ns],f"{src['name']} 原件已变更，重新渲染核查")
    check(isinstance(rows,list) and len(rows)==len(src['pages'])>0,'缺页或重复页')
    for i,(row,base) in enumerate(zip(rows,src['pages']),1):
        check(isinstance(row,dict) and row.get('page')==base['page']==i and
              all(row.get(k)==base[k] for k in ('size','dpi','regional')),f'页序、页号或尺寸异常 {i}')
    return src,rows

def detail(src,out,row,box,dpi=0):
    n=row['page']
    if row['regional'] or dpi:
        import pypdfium2 as pdf
        check(row['dpi'] and (not dpi or dpi>=row['dpi']),'截图请按原像素查看，PDF 放大须不低于原渲染 dpi')
        doc=pdf.PdfDocument(src['path'])
        try:
            doc.init_forms()
            page=doc[n-1]
            try:
                return pdf_image(page,dpi or row['dpi'],box)
            finally:
                page.close()
        finally:
            doc.close()
    with Image.open(out/f'{n}.png') as im:
        check(list(im.size)==row['size'],'原页尺寸异常')
        return crop(im,box)

def boxes(row):
    n=row['page']
    items=row.get('items')
    check(isinstance(items,list) and type(row.get('inventory')) is int and row['inventory']==len(items),f'第{n}页清点数与记录不符')
    unique=set()
    for j,a in enumerate(items,1):
        check(isinstance(a,dict),f'{n}-{j} 需要逐图记录')
        for k in ('fig','context'):
            pixels(row['size'],a.get(k))
        l,t,r,b=a['fig']
        x,y,w,h=a['context']
        check(x<=l and y<=t and r<=w and b<=h,f'{n}-{j} 整题框未含全图')
        marker=(tuple(a['fig']),str(a.get('where','')).strip())
        check(marker not in unique,f'{n}-{j} 位置和图框重复，请核清点数或合并同图多错')
        unique.add(marker)
    return items

def tiles(src,out,row,side):
    """Overlapping native-resolution tiles. Save source pixel bounds for each view."""
    check(512<=side<=4096,'分区边长取 512 至 4096 像素')
    w,h=row['size']
    n=row['page']
    index={}
    def starts(length):
        pos=0
        while True:
            yield pos
            if pos+side>=length:
                break
            pos+=side-side//8
    def split(im):
        for iy,y in enumerate(starts(h),1):
            for ix,x in enumerate(starts(w),1):
                r,b=min(x+side,w),min(y+side,h)
                name=f'{n}-tile-{iy:03}-{ix:03}.png'
                if im is None:
                    box=[x*1000/w,y*1000/h,r*1000/w,b*1000/h]
                    patch=detail(src,out,row,box)
                    index[name]=pixels((w,h),box)
                else:
                    patch=im.crop((x,y,r,b))
                    index[name]=[x,y,r,b]
                patch.save(out/name)
    if row['regional']:
        split(None)
    else:
        with Image.open(out/f'{n}.png') as im:
            check(list(im.size)==row['size'],'原页尺寸异常')
            split(im)
    save(out/f'{n}-tiles.json',index)
    print(f'第{n}页共 {len(index)} 个分区，逐一查看并核边界')

def process(out,report=False,page=None):
    if report:
        return finish([out],None,False)
    src,rows=load(out)
    if page is not None:
        check(1<=page<=len(rows),'页码越界')
        rows=[rows[page-1]]
    for row in rows:
        n=row['page']
        items=boxes(row)
        def generate(im):
            for j,a in enumerate(items,1):
                for k in ('fig','context'):
                    patch=crop(im,a[k]) if im else detail(src,out,row,a[k])
                    patch.save(out/f'{n}-{j}-{k}.png')
        if row['regional']:
            generate(None)
        else:
            with Image.open(out/f'{n}.png') as im:
                check(list(im.size)==row['size'],'原页尺寸异常')
                generate(im)

def expand(outs,pending):
    result=[]
    for o in outs:
        if (o/'batch.json').exists():
            paths=read(o/'batch.json')
            check(paths,'批次为空')
            for k,v in paths.items():
                if not (o/k/'source.json').exists() or not (o/k/'review.json').exists():
                    pending.append((f'{k}《{Path(v).name}》',None,'来源缺失或未读入，请核原件与导入记录'))
                    continue
                check(read(o/k/'source.json')['path']==v,'来源不符')
                result.append(o/k)
        else:
            result.append(o)
    check(len({o.resolve() for o in result})==len(result),'重复目录')
    return result

def finish(outs,target,partial,progress=False):
    data=[]
    pending=[]
    seen=set()
    for index,o in enumerate(expand(outs,pending)):
        src,rows=load(o)
        check(src['path'] not in seen,'重复来源')
        seen.add(src['path'])
        name=src['name']
        label=f'《{name}》'
        if len(outs)>1 or (outs[0]/'batch.json').exists():
            label=f'稿{index+1}'+label
        for row in rows:
            n=row['page']
            try:
                check((o/f'{n}-page.png').is_file(),'缺整页预览')
                if not row['regional']:
                    with Image.open(o/f'{n}.png') as im:
                        check(list(im.size)==row['size'],'原页尺寸异常')
                        im.verify()
                boxes(row)
                entries=ledger.validate(row,index,label)
                data.extend(entries)
            except (ValueError,OSError,KeyError,TypeError) as e:
                pending.append((label,n,str(e)))
    if progress:
        for label,n,why in pending:
            print(label,n,why)
        print('未完成页或来源',len(pending))
        return
    if pending and not partial:
        raise ValueError(f'尚有 {len(pending)} 处未完成，首处 {pending[0]}。运行 progress 逐页查看')
    target=target or outs[0]/'配图校对问题清单.md'
    check(target.suffix.lower()=='.md' and target.resolve() not in {Path(x).resolve() for x in seen},'仅可输出独立 Markdown')
    content=ledger.report(data,pending)
    target.parent.mkdir(parents=True,exist_ok=True)
    write(target,content)
    print(target)

def main(argv):
    if argv and argv[0] in ('runs','ratio','scale','angle','clock','gaps','area','distance','count'):
        return measure.cli(argv)
    ap=argparse.ArgumentParser(description=__doc__)
    cmds=ap.add_subparsers(dest='cmd',required=True)
    for k in ('render','batch','put','detail','tiles','crop','progress','report'):
        p=cmds.add_parser(k)
        if k=='render':
            p.add_argument('source',type=Path)
        if k in ('progress','report'):
            p.add_argument('dirs',type=Path,nargs='+')
            if k=='report':
                p.add_argument('--output',type=Path)
                p.add_argument('--partial',action='store_true')
            continue
        p.add_argument('out',type=Path)
        if k=='batch':
            p.add_argument('files',type=Path,nargs='+')
        if k in ('batch','render','detail'):
            p.add_argument('--dpi',type=int,default=0 if k=='detail' else 300)
        if k=='crop':
            p.add_argument('--page',type=int)
        if k=='tiles':
            p.add_argument('page',type=int)
            p.add_argument('--side',type=int,default=1600)
        if k in ('put','detail'):
            p.add_argument('page',type=int)
            if k=='put':
                p.add_argument('file',type=Path)
            else:
                p.add_argument('box',type=float,nargs=4)
                p.add_argument('name')
    a=ap.parse_args(argv)
    if a.cmd=='render':
        render(a.source,a.out,a.dpi)
    elif a.cmd=='batch':
        files={f's{i:03d}':str(f.resolve(strict=True)) for i,f in enumerate(a.files,1)}
        check(len(set(files.values()))==len(files),'重复来源')
        a.out.mkdir(parents=True,exist_ok=False)
        save(a.out/'batch.json',files)
        failures={}
        for k,f in files.items():
            try:
                render(Path(f),a.out/k,a.dpi)
            except ERRORS as e:
                failures[k]=str(e)
        if failures:
            save(a.out/'failures.json',failures)
            raise ValueError(f'以下来源未能完整读取，其他来源已继续处理：{failures}')
    elif a.cmd=='crop':
        process(a.out,page=a.page)
    elif a.cmd in ('put','detail','tiles'):
        src,rows=load(a.out)
        check(1<=a.page<=len(rows),'页码越界')
        row=rows[a.page-1]
        if a.cmd=='tiles':
            tiles(src,a.out,row,a.side)
        elif a.cmd=='put':
            obj=read(a.file)
            check(isinstance(obj,dict) and set(obj)<=set('items reason inventory reverse print_page section'.split()),'仅提交该页审校字段')
            if set(obj)-{'reverse'}:
                row['reverse']=False
            row.update(obj)
            save(a.out/'review.json',rows)
        else:
            check(a.name.isidentifier(),'局部名称用字母、汉字、数字或下划线，首字符非数字')
            result=detail(src,a.out,row,a.box,a.dpi)
            result.save(a.out/f'{a.page}-detail-{a.name}.png')
            print(result.size)
    else:
        finish(a.dirs,getattr(a,'output',None),getattr(a,'partial',False),a.cmd=='progress')

if __name__=='__main__':
    try:
        main(sys.argv[1:])
    except ERRORS as e:
        sys.exit(f'未完成：{e}')




