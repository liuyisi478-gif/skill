"""Validate checkpoints and evidence references, then write the Word report."""

import argparse
from collections import Counter
from datetime import date
from io import BytesIO
from itertools import groupby
from pathlib import Path
import re
from tempfile import NamedTemporaryFile
from zipfile import ZipFile

from extract import digest, read_json
from facts import cache_status, get_record, read_date

FACT_CATEGORIES = {"名称与真实对象", "历史文化", "真实数据", "科学地理科技", "时效与比较范围"}
CATEGORIES = FACT_CATEGORIES | {"生活数据", "人物与情境", "现实可行性"}
SYNC_NOTE = "修改后须同步核对答案、解析及相关插图。"
STATUSES = {"reviewed", "partial", "pending", "excluded"}
STATUS_NAMES = {"reviewed": "已审", "partial": "部分已审", "pending": "未审",
                "excluded": "按范围排除"}
REQUIRED_FIELDS = ("type", "original", "suggestion", "reason", "basis")


def new_document():
    import docx
    from docx.opc.exceptions import PackageNotFoundError

    try:
        return docx.Document()
    except PackageNotFoundError:
        # Some installed runtimes also ship the unpacked blank template.
        template = Path(docx.__file__).parent / "templates" / "default-docx-template"
        if not (template / "[Content_Types].xml").is_file():
            raise ValueError("python-docx 的空白模板不可用，请使用安装完整的 Python 环境")
        buffer = BytesIO()
        with ZipFile(buffer, "w") as archive:
            for member in sorted(template.rglob("*")):
                if member.is_file():
                    archive.write(member, member.relative_to(template).as_posix())
        buffer.seek(0)
        return docx.Document(buffer)


def compact_layout(value):
    return re.sub(r"\s+", " ", value).strip()


def quote_positions(quote, text):
    # A dropped decimal point, digit or separator must not pass as a layout change.
    quote = compact_layout(quote)
    if not quote:
        return []
    start = r"(?<!\d)(?<!\d[.,，．])" if quote[0].isdigit() else ""
    end = r"(?!\d)(?![.,，．]\d)" if quote[-1].isdigit() else ""
    expression = f"{start}{re.escape(quote)}{end}"
    return [match.start() for match in re.finditer(f"(?={expression})", compact_layout(text))]


def collect(workspace, manifest, cache, as_of):
    cover = []
    findings = []
    cited = {}
    seen = {}
    for source in manifest["sources"]:
        if source["sha256"] and digest(Path(source["path"])) != source["sha256"]:
            raise ValueError(f"{source['name']} 已变化，请基于新稿重新登记")
        source_cover = []
        for batch in source["batches"]:
            checkpoint = workspace / "reviews" / f"{batch['id']}.json"
            saved = read_json(checkpoint) if checkpoint.exists() else {}
            data = {row["id"]: row for row in read_json(workspace / batch["path"])["units"]}
            results = saved.get("units", {})
            if saved and saved.get("id") != batch["id"]:
                raise ValueError(f"{checkpoint.name} 的批次编号不一致")
            if results.keys() - data.keys():
                raise ValueError(f"{checkpoint.name} 含不属于本批的单元")
            for uid, row in data.items():
                result = results.get(uid, {})
                status = result.get("status", "pending")
                reason = result.get("note") or row.get("note")
                source_location = row["location"]
                if status not in STATUSES:
                    raise ValueError(f"{uid} 的审校状态无效")
                if row["mode"] == "error" and status in {"reviewed", "partial"}:
                    raise ValueError(f"{uid} 读取失败，不能计为已审")
                if status in {"partial", "excluded"} and not result.get("note", "").strip():
                    raise ValueError(f"{uid} 须写明部分已审或排除的范围")
                if status == "reviewed" and row["mode"] in {"mixed", "visual"} and result.get("visual_checked") is not True:
                    raise ValueError(f"{uid} 含需查原页的内容，标为已审前须核对")
                source_cover.append((source_location, status, reason))
                for entry in result.get("findings", []):
                    if status not in {"reviewed", "partial"}:
                        raise ValueError(f"{uid} 未审或排除单元不能收录差错")
                    level = entry.get("level")
                    if level not in {"confirmed", "review"} or entry.get("category") not in CATEGORIES:
                        raise ValueError(f"{uid} 的差错级别或类别无效")
                    if any(not isinstance(entry.get(key), str) or not entry[key].strip()
                           for key in REQUIRED_FIELDS):
                        raise ValueError(f"{uid} 缺少差错类型、原文、建议、说明或复核依据")
                    if type(entry.get("affects_problem")) is not bool:
                        raise ValueError(f"{uid} 须标记修改是否影响题干条件")
                    unfinished = entry.get("unfinished", False)
                    if type(unfinished) is not bool or (unfinished and level != "review"):
                        raise ValueError(f"{uid} 未完成核查只可登记为待人工复核")
                    fact_key = entry.get("fact_key")
                    if level == "confirmed" and entry["category"] in FACT_CATEGORIES and not fact_key:
                        raise ValueError(f"{uid} 明确事实差错缺少资料记录")
                    if fact_key:
                        if fact_key not in cited:
                            record = get_record(cache, fact_key)
                            if record is None:
                                raise ValueError(f"{uid} 引用了未保存的事实记录")
                            cited[fact_key] = (record, cache_status(record, as_of))
                        record, state = cited[fact_key]
                        if level == "confirmed" and (state != "reusable" or record["result"] != "contradicted"):
                            raise ValueError(f"{uid} 明确差错所引事实记录未证实矛盾或需要更新")
                        if state != "reusable" and not unfinished:
                            raise ValueError(f"{uid} 所引事实记录尚未完成或已过期，请标记待核查")
                    elif level == "review" and entry["category"] in FACT_CATEGORIES and not unfinished:
                        raise ValueError(f"{uid} 缺少事实证据时须标记未完成核查")
                    detail = entry.get("detail", "").strip()
                    original = compact_layout(entry["original"])
                    evidence = entry.get("visual_evidence")
                    order = entry.get("order", 1)
                    if not isinstance(order, int) or isinstance(order, bool) or order < 1:
                        raise ValueError(f"{uid} 的视觉阅读顺序须为正整数")
                    if evidence:
                        if (result.get("visual_checked") is not True or not detail or
                                not quote_positions(original, evidence)):
                            raise ValueError(f"{uid} 的视觉条目须有原页核对、细定位及可匹配的原页转录")
                        anchor = ("visual", detail, original)
                        position = order
                    else:
                        if row["mode"] == "visual" or (row["mode"] == "mixed" and "page" in row):
                            raise ValueError(f"{uid} 的图像或混合PDF条目须记录原页证据")
                        offsets = quote_positions(original, row["text"])
                        occurrence = entry.get("occurrence", 1 if len(offsets) == 1 else None)
                        if (not isinstance(occurrence, int) or isinstance(occurrence, bool)
                                or not 1 <= occurrence <= len(offsets)):
                            raise ValueError(f"{uid} 的原文不匹配或缺少有效的 occurrence")
                        position = offsets[occurrence - 1]
                        anchor = ("text", position, original)
                        if len(offsets) > 1 and not detail:
                            detail = f"同一原文第{occurrence}处"
                    key = (uid, anchor)
                    if key in seen:
                        if seen[key] != entry:
                            raise ValueError(f"{uid} 同一处的两条结论不一致，请合并复核")
                        continue
                    seen[key] = entry
                    location = " · ".join(part for part in (source["name"], source_location, detail) if part)
                    findings.append((source["id"], uid, position, location, entry))
        cover.append((source["name"], source_cover))
    findings.sort(key=lambda item: item[:3])
    return cover, findings, cited


def build_document(manifest, cover, findings, cited):
    from docx.enum.section import WD_ORIENT
    from docx.opc.constants import RELATIONSHIP_TYPE
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Cm, Pt, RGBColor

    document = new_document()
    document.core_properties.title = "数据与情境审校报告"
    section = document.sections[0]
    section.orientation = WD_ORIENT.LANDSCAPE
    section.page_width, section.page_height = Cm(29.7), Cm(21)
    section.left_margin = section.right_margin = Cm(1.6)
    section.top_margin = section.bottom_margin = Cm(1.65)
    for name in ("Normal", "Title", "Heading 1"):
        style = document.styles[name]
        style.font.name = "Microsoft YaHei"
        style.element.get_or_add_rPr().rFonts.set(qn("w:eastAsia"), "微软雅黑")
    normal = document.styles["Normal"]
    normal.font.size = Pt(10.5)
    normal.paragraph_format.space_after = Pt(5)
    document.styles["Title"].font.size = Pt(24)
    document.styles["Heading 1"].font.size = Pt(15)

    def table(headings, rows, widths):
        grid = document.add_table(rows=1, cols=len(headings))
        grid.style = "Table Grid"
        grid.autofit = False
        grid.rows[0]._tr.get_or_add_trPr().append(OxmlElement("w:tblHeader"))
        for column, width in zip(grid.columns, widths):
            column.width = Cm(width)
        for row_index, values in enumerate([headings, *rows]):
            row = grid.rows[0] if row_index == 0 else grid.add_row()
            for cell, width, value in zip(row.cells, widths, values):
                cell.width = Cm(width)
                paragraph = cell.paragraphs[0]
                paragraph.paragraph_format.space_before = Pt(3)
                paragraph.paragraph_format.space_after = Pt(3)
                run = paragraph.add_run(str(value))
                if not row_index:
                    shade = OxmlElement("w:shd")
                    shade.set(qn("w:fill"), "E8EFF6")
                    cell._tc.get_or_add_tcPr().append(shade)
                    run.bold = True
                    run.font.color.rgb = RGBColor.from_string("203A56")

    confirmed = [(location, row) for _, _, _, location, row in findings if row["level"] == "confirmed"]
    review = [(location, row) for _, _, _, location, row in findings if row["level"] == "review"]
    unresolved = [(i, loc, row["basis"]) for i, (loc, row) in enumerate(review, 1) if row.get("unfinished")]
    numbers = dict.fromkeys(row["fact_key"] for _, _, _, _, row in findings if row.get("fact_key"))
    numbers = {key: index for index, key in enumerate(numbers, 1)}

    def basis(row):
        number = numbers.get(row.get("fact_key"))
        return f"{row['basis']}〔资料{number}〕" if number else row["basis"]

    def suggestion(row):
        value = row["suggestion"]
        return f"{value}\n{SYNC_NOTE}" if row["affects_problem"] and SYNC_NOTE not in value else value

    document.add_heading("数据与情境审校报告", 0)
    document.add_paragraph("稿件　" + "；".join(name for name, _ in cover))
    document.add_paragraph("指定范围　" + manifest["scope"])
    document.add_paragraph(f"明确差错 {len(confirmed)} 处　　待人工复核 {len(review)} 处")
    gaps = sum(status in {"partial", "pending"} for _, items in cover for _, status, _ in items)
    document.add_paragraph(f"未完成事实核查 {len(unresolved)} 处（含于待人工复核）　　尚有覆盖缺口 {gaps} 个单元")
    document.add_heading("实际审校范围与处理量", 1)
    coverage_rows = []
    exceptions = []
    for name, items in cover:
        count = Counter(status for _, status, _ in items)
        counts = "、".join(f"{label} {count[code]}" for code, label in STATUS_NAMES.items())
        locations = []
        for (status, note), group in groupby(items, key=lambda item: item[1:]):
            marks = [location for location, _, _ in group]
            span = marks[0] if len(marks) == 1 else f"{marks[0]} 至 {marks[-1]}（{len(marks)}个单元）"
            if status in {"reviewed", "partial"}:
                locations.append(f"{span}（{STATUS_NAMES[status]}）")
            if status != "reviewed" or note:
                reason = note or ("尚未登记审校结果" if status == "pending" else "见实际审校范围")
                exceptions.append((name, span, STATUS_NAMES[status], reason))
        coverage_rows.append((name, "；".join(locations) or "—", counts))
    document.add_paragraph("按文件登记处理量。PDF 以物理页计，Word、图片及文本以登记的内容块或帧计。")
    if any(Path(source["path"]).suffix.lower() in {".doc", ".docx"} for source in manifest["sources"]):
        document.add_paragraph("Word 的版面页码须以实际页面为准。无法核实页码时按正文块、表格行列等定位。")
    table(("文件", "实际审校位置", "登记单元统计"), coverage_rows, (6.2, 13.2, 7))

    document.add_heading("明确差错", 1)
    if confirmed:
        table(("序号", "差错位置", "差错类型", "原文", "问题说明", "修改建议", "核查依据"),
              [(i, loc, row["type"], row["original"], row["reason"], suggestion(row), basis(row))
               for i, (loc, row) in enumerate(confirmed, 1)], (1.3, 4.2, 2.35, 4.65, 4.45, 5, 4.45))
    elif any(status in {"reviewed", "partial"} for _, items in cover for _, status, _ in items):
        document.add_paragraph("在本次已完成的审校范围内，未发现明确的数据与情境差错。")
    else:
        document.add_paragraph("本次没有完成审校的范围，暂无法给出差错结论。")

    document.add_heading("待人工复核", 1)
    if review:
        table(("序号", "问题位置", "原文", "存在的疑点", "已核查情况", "复核建议"),
              [(i, loc, row["original"], row["reason"], basis(row), suggestion(row))
               for i, (loc, row) in enumerate(review, 1)], (1.4, 4.7, 5.2, 5, 4.8, 5.3))
    else:
        document.add_paragraph("无已登记待人工复核项。")
    if exceptions:
        document.add_heading("识别及处理异常与范围说明", 1)
        table(("文件", "位置", "状态", "说明"), exceptions, (5.5, 7.5, 3.3, 10.1))
    if unresolved:
        document.add_heading("未完成事实核查", 1)
        table(("待复核序号", "涉及位置", "未完成原因"), unresolved, (3, 10.4, 13))
    if numbers:
        document.add_heading("核查资料", 1)
        for key, number in numbers.items():
            record, state = cited[key]
            status = {"reusable": "已核查", "stale": "须重核时效", "unresolved": "未得出定论"}[state]
            document.add_paragraph(f"〔资料{number}〕{record['conclusion']}（{status} · 核查日期 {record['checked']}）")
            for source in record.get("sources", []):
                paragraph = document.add_paragraph(
                    f"{source['title']} · {source['publisher']} · {source['issued']} · {source['locator']}。"
                    f"{source['evidence']} "
                )
                if source.get("url"):
                    link = OxmlElement("w:hyperlink")
                    rid = paragraph.part.relate_to(source["url"], RELATIONSHIP_TYPE.HYPERLINK, is_external=True)
                    link.set(qn("r:id"), rid)
                    run = paragraph.add_run("打开资料")
                    run.font.color.rgb = RGBColor.from_string("175589")
                    run.underline = True
                    link.append(run._r)
                    paragraph._p.append(link)
                else:
                    paragraph.add_run(f"本地出处　{source['local']}")

    return document


def save_report(document, output):
    from docx import Document

    output.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(suffix=".tmp", dir=output.parent, delete=False) as handle:
        temporary = Path(handle.name)
    try:
        document.save(temporary)
        with ZipFile(temporary) as archive:
            if archive.testzip():
                raise ValueError("DOCX 压缩包完整性检查未通过")
        Document(temporary)
        temporary.replace(output)
    finally:
        temporary.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workspace", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--cache", type=Path)
    parser.add_argument("--as-of", type=read_date, default=date.today())
    args = parser.parse_args()
    try:
        manifest = read_json(args.workspace / "manifest.json")
        output = args.output.resolve()
        if output.suffix.lower() != ".docx" or any(
            output == Path(item["path"]) for item in manifest["sources"]
        ):
            raise ValueError("报告须为 DOCX，且不得覆盖原稿")
        cache = args.cache or args.workspace / "facts"
        cover, findings, cited = collect(args.workspace, manifest, cache, args.as_of)
        save_report(build_document(manifest, cover, findings, cited), output)
        counts = Counter(row["level"] for _, _, _, _, row in findings)
        print(f"{output}\n明确差错 {counts['confirmed']} 处，待人工复核 {counts['review']} 处")
    except Exception as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
