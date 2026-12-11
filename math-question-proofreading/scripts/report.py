"""Generate an editable, coverage-aware Word review report."""

import argparse
from collections import Counter
from io import BytesIO
from pathlib import Path
from tempfile import NamedTemporaryFile
from zipfile import ZipFile

from extract import read_json
from questions import (ISOLATION, MODES, ROLE_NAMES, load_review, local_file, phase_state,
                       read_blind, required, solution_record)

SYNC = "修改后须同步核对题干、答案、解析及相关插图。"
PHASE_LABELS = {"checked": "已核验", "missing": "未找到匹配材料", "uncertain": "对应或结论待复核",
                "unreadable": "无法识别", "pending": "尚未核验", "not_supplied": "未提供",
                "not_applicable": "不适用", "skipped": "快速模式未逐步审核"}
COMPONENTS = {"知识", "题干", "选项", "题图", "表格", "答案", "解析", "关联"}


def new_document():
    import docx
    from docx.opc.exceptions import PackageNotFoundError

    try:
        return docx.Document()
    except PackageNotFoundError:
        template = Path(docx.__file__).parent / "templates" / "default-docx-template"
        if not (template / "[Content_Types].xml").is_file():
            raise ValueError("python-docx 空白模板不可用，请使用安装完整的 Python 环境")
        stream = BytesIO()
        with ZipFile(stream, "w") as archive:
            for member in sorted(template.rglob("*")):
                if member.is_file():
                    archive.write(member, member.relative_to(template).as_posix())
        stream.seek(0)
        return docx.Document(stream)


def collect(task, roster):
    review = load_review(task)
    registered = {item["id"] for item in roster["questions"]}
    if review.keys() - registered:
        raise ValueError("复核记录含未登记的题目标识")
    stats = Counter()
    isolation = Counter()
    phase_counts = {key: Counter() for key in ROLE_NAMES}
    gaps = [(row["location"], row["reason"]) for row in roster["gaps"]]
    findings = []
    for row in roster["questions"]:
        uid = row["id"]
        blind = read_blind(task, uid)
        baseline = solution_record(task, uid, blind)
        audit = review.get(uid, {})
        phases = {role: phase_state(task, roster, uid, audit, role) for role in ROLE_NAMES}
        linkage = audit.get("linkage", "pending")
        if linkage not in {"checked", "pending", "uncertain", "not_applicable"}:
            raise ValueError(f"{uid} 关联核对状态无效")
        if linkage == "uncertain":
            required(audit.get("linkage_note"), "关联核对中的疑点")
        stats["question" if row["kind"] != "知识点" else "knowledge"] += 1
        notes = []
        if baseline is None:
            notes.append("尚未封存题干审核及独立验证结果")
        else:
            isolation[baseline["isolation"]] += 1
            if baseline["outcome"] == "unclear" or baseline["graph"] == "unclear":
                notes.append(f"独立结论或图文未完成：{baseline['basis']}")
        if blind["recognition"] == "unclear":
            notes.append(row["note"])
        for role, state in phases.items():
            phase_counts[role][state] += 1
            if state not in {"checked", "not_supplied", "not_applicable", "skipped"}:
                label = f"原{ROLE_NAMES[role]}{PHASE_LABELS[state]}"
                notes.append(f"{label} {audit.get(f'{role}_note', '')}".strip())
        if linkage not in {"checked", "not_applicable"}:
            notes.append(audit.get("linkage_note") or "题干、图表及现有答案解析的关联核对尚未完成")
        if notes:
            gaps.append((row["location"], "；".join(dict.fromkeys(notes))))
        else:
            stats["complete_knowledge" if row["kind"] == "知识点" else "complete_question"] += 1
        seen = {}
        if audit.get("findings") and baseline is None:
            raise ValueError(f"{uid} 须先保存题干审核及独立验证结论")
        for entry in audit.get("findings", []):
            if entry.get("level") not in {"confirmed", "review"} or entry.get("component") not in COMPONENTS:
                raise ValueError(f"{uid} 的差错类别或级别无效")
            for field in ("type", "location", "original", "reason", "basis", "suggestion", "root"):
                required(entry.get(field), field)
            if type(entry.get("sync")) is not bool:
                raise ValueError(f"{uid} 须明确修改是否影响关联内容")
            if entry["level"] == "confirmed" and entry.get("source_checked") is not True:
                raise ValueError(f"{uid} 明确差错须回核原稿")
            role = {"答案": "answer", "解析": "solution"}.get(entry["component"])
            if role and entry["level"] == "confirmed" and phases[role] != "checked":
                raise ValueError(f"{uid} 的{entry['component']}差错须基于已正确配对并核验的原材料")
            root = entry["root"]
            if root in seen:
                if seen[root] != entry:
                    raise ValueError(f"{uid} 同一根因须合并原稿证据和结论")
                continue
            seen[root] = entry
            picture = local_file(task, entry["picture"]) if entry.get("picture") else None
            findings.append((entry, picture))
    for role, label in ROLE_NAMES.items():
        path = task / "matched" / f"{role}-unmatched.json"
        if path.exists():
            gaps.extend((location, f"{label}未找到可确认的对应正文")
                        for location in dict.fromkeys(read_json(path)))
    return stats, isolation, phase_counts, gaps, findings


def add_math(paragraph, tree):
    from docx.oxml import OxmlElement

    def node(container, item):
        if isinstance(item, str):
            run = OxmlElement("m:r")
            token = OxmlElement("m:t")
            token.text = item
            run.append(token)
            container.append(run)
        elif isinstance(item, list):
            for part in item:
                node(container, part)
        elif isinstance(item, dict) and len(item) == 1:
            name, items = next(iter(item.items()))
            structures = {"frac": ("f", ("num", "den")), "pow": ("sSup", ("e", "sup")),
                          "sub": ("sSub", ("e", "sub")), "rad": ("rad", ("deg", "e"))}
            if name not in structures or not isinstance(items, list) or len(items) != 2:
                raise ValueError("数学公式节点须为 frac、pow、sub 或 rad 的两个参数")
            tag, slots = structures[name]
            structure = OxmlElement(f"m:{tag}")
            if name == "rad" and not items[0]:
                from docx.oxml.ns import qn

                properties = OxmlElement("m:radPr")
                hidden = OxmlElement("m:degHide")
                hidden.set(qn("m:val"), "1")
                properties.append(hidden)
                structure.append(properties)
            for slot, part in zip(slots, items):
                element = OxmlElement(f"m:{slot}")
                node(element, part)
                structure.append(element)
            container.append(structure)
        else:
            raise ValueError("无法生成该数学公式")

    math = OxmlElement("m:oMath")
    node(math, tree)
    paragraph._p.append(math)


def build_document(roster, stats, isolation, phase_counts, gaps, findings):
    from docx.enum.section import WD_ORIENT
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Cm, Pt, RGBColor

    document = new_document()
    document.core_properties.title = "题目校对报告"
    section = document.sections[0]
    section.orientation = WD_ORIENT.LANDSCAPE
    section.page_width, section.page_height = Cm(29.7), Cm(21)
    section.left_margin = section.right_margin = Cm(1.6)
    section.top_margin = section.bottom_margin = Cm(1.65)
    for name in ("Normal", "Title", "Heading 1"):
        style = document.styles[name]
        style.font.name = "Microsoft YaHei"
        style.element.get_or_add_rPr().rFonts.set(qn("w:eastAsia"), "微软雅黑")
    document.styles["Normal"].font.size = Pt(10.5)
    document.styles["Normal"].paragraph_format.space_after = Pt(4)
    document.styles["Title"].font.size = Pt(24)
    document.styles["Heading 1"].font.size = Pt(15)

    def table(headers, rows, widths):
        grid = document.add_table(rows=1, cols=len(headers))
        grid.style = "Table Grid"
        grid.autofit = False
        grid.rows[0]._tr.get_or_add_trPr().append(OxmlElement("w:tblHeader"))
        for column, width in zip(grid.columns, widths):
            column.width = Cm(width)
        for index, values in enumerate([headers, *rows]):
            row = grid.add_row() if index else grid.rows[0]
            for cell, width, value in zip(row.cells, widths, values):
                cell.width = Cm(width)
                paragraph = cell.paragraphs[0]
                paragraph.paragraph_format.space_before = Pt(3)
                paragraph.paragraph_format.space_after = Pt(3)
                if isinstance(value, tuple):
                    text, math = value
                    paragraph.add_run(text)
                    add_math(cell.add_paragraph(), math)
                else:
                    paragraph.add_run(value)
                if not index:
                    shade = OxmlElement("w:shd")
                    shade.set(qn("w:fill"), "E8EFF6")
                    cell._tc.get_or_add_tcPr().append(shade)
                    paragraph.runs[0].bold = True
                    paragraph.runs[0].font.color.rgb = RGBColor.from_string("203A56")

    confirmed = [(item, pic) for item, pic in findings if item["level"] == "confirmed"]
    review = [(item, pic) for item, pic in findings if item["level"] == "review"]
    document.add_heading("题目校对报告", 0)
    document.add_paragraph("稿件　" + "；".join(roster["sources"]))
    document.add_paragraph(f"校对范围　{roster['scope']}　　模式　{MODES[roster['mode']]}")
    total, done = stats["question"], stats["complete_question"]
    document.add_paragraph(f"识别题目 {total} 道　　实际完成 {done} 道　　尚未完成 {total - done} 道")
    if stats["knowledge"]:
        document.add_paragraph(f"非题目知识段 {stats['knowledge']} 处，完成 {stats['complete_knowledge']} 处")
    document.add_paragraph(f"明确差错 {len(confirmed)} 处　　待人工复核 {len(review)} 处")
    document.add_paragraph("；".join(
        f"原{label}：{'已提供' if roster['materials'][role] else '未提供'}"
        + "（" + "、".join(f"{PHASE_LABELS[state]} {count}" for state, count in phase_counts[role].items()) + "）"
        for role, label in ROLE_NAMES.items()
    ))
    if isolation:
        document.add_paragraph("独立验证的信息隔离方式　" + "；".join(
            f"{ISOLATION[state]} {count} 单元" for state, count in isolation.items()))
    if roster["mode"] == "quick":
        document.add_paragraph("本次为快速校对。图文优先核查明显冲突，原解析未逐步审核。")

    def suggestion(item):
        text = item["suggestion"]
        return f"{text}\n{SYNC}" if item["sync"] and SYNC not in text else text

    photos = []

    def figure_reference(item, picture, index, group):
        if picture is None:
            return item["original"]
        label = f"{group}{index}"
        photos.append((label, item["location"], picture))
        return f"{item['original']}〔见原图 {label}〕"

    document.add_heading("明确差错", 1)
    if confirmed:
        rows = []
        for index, (item, picture) in enumerate(confirmed, 1):
            proof = f"{item['reason']}\n{item['basis']}"
            if item.get("math"):
                proof = (proof, item["math"])
            rows.append((str(index), item["location"], item["type"],
                         figure_reference(item, picture, index, "差错"), proof, suggestion(item)))
        table(("序号", "差错位置", "差错类型", "原稿内容", "问题说明及验证依据", "修改建议"),
              rows, (1.3, 4.8, 3, 5.2, 6.6, 5.5))
    elif done or stats["complete_knowledge"]:
        document.add_paragraph("在本次已完成的审校范围内，未发现明确的数学差错。")
    else:
        document.add_paragraph("目前没有完成的校对单元，暂无法得出明确差错结论。")
    document.add_heading("待人工复核", 1)
    if review:
        table(("序号", "问题位置", "原稿内容", "存在疑点", "已完成的验证", "复核建议"),
              [(str(i), item["location"], figure_reference(item, picture, i, "复核"), item["reason"],
                (item["basis"], item["math"]) if item.get("math") else item["basis"], suggestion(item))
               for i, (item, picture) in enumerate(review, 1)], (1.3, 4.8, 5.1, 4.8, 5.0, 5.4))
    else:
        document.add_paragraph("无已登记待人工复核项。")
    if gaps:
        document.add_heading("未完成事项与识别异常", 1)
        table(("原稿位置", "状态与原因"), gaps, (8, 18.4))
    if photos:
        document.add_heading("原图局部证据", 1)
        for label, location, picture in photos:
            document.add_paragraph(f"{label}　{location}")
            document.add_picture(str(picture), width=Cm(12))
    return document


def save_document(document, output):
    from docx import Document

    output.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(suffix=".tmp", dir=output.parent, delete=False) as handle:
        temporary = Path(handle.name)
    try:
        document.save(temporary)
        with ZipFile(temporary) as archive:
            if archive.testzip():
                raise ValueError("Word 压缩包损坏")
        Document(temporary)
        temporary.replace(output)
    finally:
        temporary.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("workspace", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    try:
        task = args.workspace
        roster = read_json(task / "roster.json")
        output = args.output.resolve()
        if output.suffix.lower() != ".docx" or any(
            output == Path(path).resolve() for path in roster["protected_files"]
        ):
            raise ValueError("报告应为独立 DOCX 文件，不能覆盖原稿")
        save_document(build_document(roster, *collect(task, roster)), output)
        print(output)
    except Exception as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
