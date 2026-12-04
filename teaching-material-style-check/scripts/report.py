"""Generate the final document from a sealed verification snapshot."""
import io
from itertools import groupby
from pathlib import Path
import re
from zipfile import ZipFile

from check import collect
from core import CHECKS, Invalid, digest, location_label, lock, record, require, sources_index, write
from extract import crop


STATUS = {"pending": "未核对", "checked": "已核对", "not_applicable": "不适用",
          "uncovered": "样稿未覆盖", "failed": "失败", "needs_review": "待复核"}


def build_document(task, snapshot):
    from docx import Document
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Cm, Pt, RGBColor
    from PIL import Image

    doc = Document()
    sec = doc.sections[0]
    sec.page_width, sec.page_height = Cm(21), Cm(29.7)
    sec.left_margin = sec.right_margin = Cm(2.2)
    sec.top_margin, sec.bottom_margin = Cm(2.0), Cm(2.0)
    for name, font, size in (("Normal", "宋体", 11), ("Title", "黑体", 19),
                             ("Heading 1", "黑体", 14), ("Heading 2", "黑体", 11)):
        style = doc.styles[name]
        style.font.name = font
        style.font.size = Pt(size)
        style.font.color.rgb = RGBColor.from_string("171717")
        fonts = style.element.get_or_add_rPr().rFonts
        for attr in ("asciiTheme", "hAnsiTheme", "eastAsiaTheme", "csTheme"):
            fonts.attrib.pop(qn("w:" + attr), None)
        fonts.set(qn("w:eastAsia"), font)
        style.paragraph_format.space_after = Pt(5)
    doc.styles["Normal"].paragraph_format.line_spacing = 1.15
    for name in ("Title", "Heading 1", "Heading 2"):
        doc.styles[name].paragraph_format.keep_with_next = True
    footer = sec.footer.paragraphs[0]
    footer.alignment = 1
    number = OxmlElement("w:fldSimple")
    number.set(qn("w:instr"), "PAGE")
    footer._p.append(number)

    actual_sources = sources_index(task["sources"])
    standard_sources = sources_index(snapshot["sample_sources"])
    cov = snapshot["coverage"]
    rows = snapshot["report_rows"]
    confirmed = [r for r in rows if r["review"]["outcome"] == "confirmed_difference"]
    uncertain = [r for r in rows if r["review"]["outcome"] != "confirmed_difference"]
    require(len({r["candidate"]["candidate_id"] for r in rows}) == len(rows), "报告差异重复")

    def line(label, value, *, keep=False, marked=False):
        p = doc.add_paragraph()
        p.paragraph_format.keep_with_next = keep
        p.paragraph_format.keep_together = True
        p.add_run(label + "　").bold = True
        r = p.add_run(value)
        if marked:
            r.bold = True
            r.font.color.rgb = RGBColor.from_string("9C2323")
        return p

    def ranges(numbers):
        parts = []
        for _, group in groupby(enumerate(sorted(set(numbers))), lambda a: a[1] - a[0]):
            seq = [n for _, n in group]
            parts.append(str(seq[0]) if len(seq) == 1 else f"{seq[0]}～{seq[-1]}")
        return "、".join(parts)

    def evidence_row(c, decision):
        if not (c["check"].startswith(("V", "G"))):
            return
        try:
            require(bool(decision.get("crops")), "复核未提供可用的两侧裁剪区域")
            left, right = decision["crops"]["sample"], decision["crops"]["manuscript"]
            images = [crop(standard_sources[left["source_id"]], left),
                      crop(actual_sources[right["source_id"]], right)]
        except (Invalid, OSError, ImportError, RuntimeError, ValueError) as exc:
            line("截图说明", f"采用原页定位和文字说明。{exc}")
            return
        table = doc.add_table(rows=1, cols=2)
        table.autofit = False
        row = table.rows[0]
        row._tr.get_or_add_trPr().append(OxmlElement("w:cantSplit"))
        for i, (cell, title, data) in enumerate(zip(row.cells, ("标准样稿", "正式稿件"), images)):
            loc, index = (left, standard_sources) if i == 0 else (right, actual_sources)
            caption = cell.paragraphs[0]
            caption.paragraph_format.keep_with_next = True
            caption.add_run(title + "　").bold = True
            caption.add_run(location_label(loc, index))
            with Image.open(io.BytesIO(data)) as image:
                width, height = image.size
            display_width = min(7.7, 6.0 * width / height)
            cell.add_paragraph().add_run().add_picture(io.BytesIO(data), width=Cm(display_width))

    def add_finding(i, row):
        c, decision = row["candidate"], row["review"]
        locs = "、".join(dict.fromkeys(location_label(p, actual_sources) for p in [c["loc"], *c["related"]]))
        doc.add_heading(f"{i}. {CHECKS[c['check']]}  {locs}", level=2)
        if c["evidence"]:
            evidence = "；".join(f"{location_label(e, standard_sources)}  {e['excerpt']}" for e in c["evidence"])
            standard = c["standard"].rstrip()
            if not standard.endswith(("。", "！", "？", ".", "!", "?")):
                standard += "。"
            line("标准样稿", f"{standard}{evidence}", keep=True)
        else:
            line("样稿依据", "可核实的同类样稿证据不足。", keep=True)
        line("稿件实际", c["actual"], keep=True, marked=True)
        line("差异说明" if decision["outcome"] == "confirmed_difference" else "待确认原因",
             decision["reason"])
        evidence_row(c, decision)

    doc.add_heading("教辅体例核对报告", 0)
    doc.add_heading("一、核对基本信息", 1)
    line("图书名称", task["book_name"])
    line("标准样稿", f"本册基准 v{task['revision']}。" + "、".join(s["name"] for s in standard_sources.values()))
    for source_id, source in standard_sources.items():
        studied = [row["unit"] for row in snapshot["sample_coverage"]
                   if row["source_id"] == source_id and row["state"] in {"observed", "partial"}]
        if studied:
            label = {"pdf": "PDF 页", "docx": "Word 结构块组", "image": "截图"}[source["kind"]]
            line("样稿学习范围", f"{source['name']} {label} {ranges(studied)}")
    rule_pages = {}
    for row in rows:
        for e in row["candidate"]["evidence"]:
            if standard_sources[e["source_id"]]["kind"] == "pdf":
                rule_pages.setdefault(e["source_id"], []).append(e["unit"])
    if rule_pages:
        line("差异引用的样稿页", "；".join(f"{standard_sources[k]['name']} PDF 第{ranges(v)}页"
                                          for k, v in rule_pages.items()))
    line("待核对稿件", "、".join(s["name"] for s in actual_sources.values()))
    line("核对日期", task["day"])
    for source_id, s in actual_sources.items():
        pages = [unit for b in task["batches"] for src, unit in b["units"] if src == source_id]
        if s["kind"] == "pdf" and pages:
            where = f"PDF 第{ranges(pages)}页"
        elif s["kind"] == "docx" and pages:
            where = f"正文块 {ranges([i for u in pages for i in range((u-1)*s['chunk']+1, min(u*s['chunk'],s['blocks'])+1)])}"
        else:
            where = "截图 1" if pages else "无法确定范围"
        line("核对范围", f"{s['name']}  {where}")
    line("选定核对项目", "、".join(f"{code} {CHECKS[code]}" for code in task["checks"]))
    line("核对发现", f"已确认差异 {len(confirmed)} 处，待人工确认 {len(uncertain)} 处。"
         f"已确认差异涉及 {len({r['candidate']['check'] for r in confirmed})} 类检查项目。")

    doc.add_heading("二、已确认的体例差异", 1)
    if not confirmed:
        doc.add_paragraph("在已完成核对的范围内，未发现体例差异。" if cov["matrix"]["checked"] else
                          "尚无已完成的适用核对项，本次未形成已确认差异。")
    for i, row in enumerate(confirmed, 1):
        add_finding(i, row)
    doc.add_heading("三、待人工确认事项", 1)
    if not uncertain:
        doc.add_paragraph("本次没有形成需人工确认的差异记录。")
    for i, row in enumerate(uncertain, len(confirmed) + 1):
        add_finding(i, row)
    doc.add_heading("四、核对覆盖说明", 1)
    line("原页回查", f"PDF 页或截图 {cov['reviewed_page_units']} / {cov['selected_page_units']}。"
         f"Word 结构块组 {cov['reviewed_word_groups']} / {cov['selected_word_groups']}。"
         f"确认的空白单元 {cov['blank_units']}。")
    if cov["executed_checks"]:
        line("有完成记录的项目", "、".join(f"{c} {CHECKS[c]}" for c in cov["executed_checks"]))
    line("覆盖统计", "、".join(f"{STATUS[s]} {n} 项" for s, n in cov["matrix"].items()))
    if snapshot.get("partial_reason"):
        line("未完成原因", snapshot["partial_reason"])
    for item in cov["unreadable_files"]:
        line("稿件无法读取", f"{item['name']}  {item['reason']}")
    for s in standard_sources.values():
        if not s["units"]:
            line("样稿无法读取", f"{s['name']}  {s.get('error')}")
    groups = {}
    for item in cov["limitations"]:
        key = (item["check"], item["state"], item["reason"])
        groups.setdefault(key, []).append(item["loc"])
    for (code, state, reason), locs in groups.items():
        by_source = {}
        for loc in locs:
            by_source.setdefault(loc["source_id"], []).append(loc)
        parts = []
        for source_id, group in by_source.items():
            s = actual_sources[source_id]
            units = ranges([loc["unit"] for loc in group])
            label = {"pdf": "PDF 页", "docx": "Word 结构块组", "image": "截图"}[s["kind"]]
            parts.append(f"{s['name']} {label} {units}")
        line((f"{code} {CHECKS[code]}　" if code else "") + STATUS[state],
             f"{'、'.join(parts)}。{reason}")
    if cov["selected_word_groups"]:
        doc.add_paragraph("Word 原稿使用正文块定位。需要页码或视觉定位时，以提供的原页 PDF 或截图为准。")
    return doc, {"confirmed": len(confirmed), "needs_confirmation": len(uncertain), "coverage": cov}


def export(directory, task, output):
    from docx import Document

    with lock(directory / ".lock"):
        snapshot = record(directory / "verification.json")
        seal = {k: v for k, v in snapshot.items() if k not in {"seal", "schema_version"}}
        require(digest(seal) == snapshot["seal"] and snapshot["task_hash"] == digest(task),
                "复核结果校验失败")
        state = collect(directory, task)
        require(snapshot["batch_hashes"] == state["batch_hashes"], "批次已更新，请重新完成二次复核")
        doc, summary = build_document(task, snapshot)
        buffer = io.BytesIO()
        doc.save(buffer)
        native = buffer.getvalue()
        with ZipFile(io.BytesIO(native)) as pkg:
            require(pkg.testzip() is None, "Word 包文件校验失败")
        reopened = Document(io.BytesIO(native))
        issues = [p.text for p in reopened.paragraphs if p.style.name == "Heading 2"]
        require([int(p.split(".", 1)[0]) for p in issues] == list(range(1, len(snapshot["report_rows"]) + 1)),
                "Word 报告序号校验失败")
        require(len(issues) == summary["confirmed"] + summary["needs_confirmation"], "Word 差异数量校验失败")
        output = Path(output) if output else directory / "outputs"
        output.mkdir(parents=True, exist_ok=True)
        title = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "-", task["book_name"]).strip(" .")[:96] or "教辅"
        base = f"{title}-体例核对报告-{task['day'].replace('-', '')}"
        # Exclusive creation avoids overwriting even where multiple tasks share an output directory.
        for version in range(1, 10000):
            path = output / (f"{base}.docx" if version == 1 else f"{base}-v{version}.docx")
            try:
                handle = path.open("xb")
            except FileExistsError:
                continue
            with handle:
                handle.write(native)
            break
        else:
            raise Invalid("无法为报告分配未使用的文件名")
        try:
            saved = path.read_bytes()
            if saved == native:
                saved_check = "文件回读一致，内存 Word 包和段落校验通过"
            else:
                saved_check = "保存后文件与内存包不同，可能已自动加密。保存前 Word 包校验通过"
        except OSError:
            saved_check = "保存后文件无法回读，保存前 Word 包校验通过"
        result = {"path": str(path.resolve()), "validation": saved_check,
                  "layout_validation": "请在可用的本机分页渲染器中检查生成的报告", **summary}
        write(directory / "last-report.json", {**result, "verification_seal": snapshot["seal"]})
        return result
