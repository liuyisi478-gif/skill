"""Build stable review units. Use page rendering for visual verification."""

import argparse
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path
import re
from tempfile import NamedTemporaryFile


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as handle:
        temporary = Path(handle.name)
        try:
            json.dump(value, handle, ensure_ascii=False, indent=2)
        except Exception:
            handle.close()
            temporary.unlink()
            raise
    try:
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def digest(path):
    checksum = sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            checksum.update(chunk)
    return checksum.hexdigest()


def unit(location, text="", mode="text", **details):
    return {"location": location, "text": text, "mode": mode, **details}


def pdf_units(stream):
    import pypdfium2 as pdfium
    from pypdfium2.raw import FPDF_PAGEOBJ_IMAGE

    with pdfium.PdfDocument(stream) as document:
        for index in range(len(document)):
            location = f"PDF物理第{index + 1}页"
            try:
                with closing(document[index]) as page, closing(page.get_textpage()) as text_page:
                    text = text_page.get_text_range()
                    image_present = any(page.get_objects(filter=[FPDF_PAGEOBJ_IMAGE]))
                    mode = "visual" if not text.strip() else "text"
                    if mode == "text" and (image_present or "\ufffd" in text or "\x00" in text
                                           or re.search(r"[\ue000-\uf8ff]", text)):
                        mode = "mixed"
                    boxes = [text_page.get_rect(n) for n in range(text_page.count_rects())]
                    yield unit(location, text, mode, page=index + 1, boxes=boxes)
            except Exception as error:
                yield unit(location, mode="visual", page=index + 1,
                           note=f"文字层提取异常（{type(error).__name__}）：{error}")


def word_units(path):
    from zipfile import ZipFile
    from docx import Document
    from docx.oxml.ns import qn
    from docx.text.paragraph import Paragraph

    visible_extras = {qn(f"w:{tag}") for tag in (
        "drawing", "pict", "object", "sdt", "ins", "del", "altChunk", "moveFrom", "moveTo",
        "footnoteReference", "endnoteReference", "commentReference", "fldSimple", "instrText",
    )}

    def paragraph_value(node, parent):
        paragraph = Paragraph(node, parent)
        extra = any(child.tag in visible_extras for child in node.iter())
        return paragraph, extra

    def blocks(root, parent, prefix):
        current_heading = ""
        for index, node in enumerate(root, 1):
            if node.tag == qn("w:p"):
                paragraph, extra = paragraph_value(node, parent)
                # Custom styles and printed question numbers are left for visual confirmation.
                if paragraph.style and (
                    paragraph.style.style_id.startswith("Heading")
                    or node.xpath("./w:pPr/w:outlineLvl")
                ):
                    current_heading = paragraph.text.strip()
                if paragraph.text.strip() or extra:
                    heading = f" · {current_heading}" if current_heading else ""
                    yield unit(f"{prefix}第{index}块（段落）{heading}", paragraph.text,
                               "mixed" if extra else "text")
            elif node.tag == qn("w:tbl"):
                table_prefix = f"{prefix}第{index}块（表格）"
                for row_index, row in enumerate(node.findall(qn("w:tr")), 1):
                    col = 1
                    grid_before = row.xpath("./w:trPr/w:gridBefore/@w:val")
                    if grid_before:
                        col += int(grid_before[0])
                    for cell in row.findall(qn("w:tc")):
                        cell_prefix = f"{table_prefix}第{row_index}行第{col}列"
                        yield from blocks(cell, parent, cell_prefix + " · ")
                        span = cell.xpath("./w:tcPr/w:gridSpan/@w:val")
                        col += int(span[0]) if span else 1
                # Rows or cells wrapped in content controls can escape the base traversal.
                extra_rows = any(child.tag not in {
                    qn("w:tblPr"), qn("w:tblGrid"), qn("w:tr")} for child in node)
                extra_cells = any(child.tag not in {
                    qn("w:trPr"), qn("w:tc"), qn("w:tblPrEx")}
                    for row in node.findall(qn("w:tr")) for child in row)
                if extra_rows or extra_cells:
                    yield unit(f"{table_prefix}扩展内容", mode="visual")
            elif node.tag not in {qn("w:sectPr"), qn("w:tcPr")}:
                if any(child.tag in visible_extras | {qn("w:t"), qn("w:tbl")} for child in node.iter()):
                    yield unit(f"{prefix}第{index}块（Word扩展内容）", mode="visual")

    document = Document(path)
    yield from blocks(document.element.body, document, "正文")
    seen = set()
    for index, section in enumerate(document.sections, 1):
        for attribute, title in (
            ("header", "页眉"), ("first_page_header", "首页页眉"), ("even_page_header", "偶数页页眉"),
            ("footer", "页脚"), ("first_page_footer", "首页页脚"), ("even_page_footer", "偶数页页脚"),
        ):
            story = getattr(section, attribute)
            if not story.is_linked_to_previous and story.part.partname not in seen:
                # Defined first/even stories may be inactive. Check against the working view.
                seen.add(story.part.partname)
                label = f"第{index}节{title}（核对是否实际显示）"
                yield from blocks(story._element, story, label)
    with ZipFile(path) as archive:
        names = set(archive.namelist())
    for filename, title in (("footnotes", "脚注"), ("endnotes", "尾注"), ("comments", "批注")):
        if f"word/{filename}.xml" in names:
            yield unit(f"{title}（按任务范围及Word视图核对）", mode="visual")


def text_units(path, encoding):
    lines = path.read_text(encoding=encoding).splitlines()
    start = 0
    for index, line in enumerate([*lines, ""], 1):
        if line.strip():
            start = start or index
        elif start:
            content = "\n".join(lines[start - 1:index - 1])
            location = f"第{start}行" if index - 1 == start else f"第{start}～{index - 1}行"
            images = path.suffix.lower() in {".md", ".markdown"} and bool(
                re.search(r"!\[|<img\b", content, re.IGNORECASE))
            yield unit(location, content, "mixed" if images else "text")
            start = 0


def image_units(path):
    from PIL import Image

    with Image.open(path) as image:
        for index in range(getattr(image, "n_frames", 1)):
            image.seek(index)
            yield unit(f"图像第{index + 1}帧", mode="visual", page=index + 1)


def source_units(path, encoding):
    extension = path.suffix.lower()
    if extension == ".pdf":
        with path.open("rb") as stream:
            yield from pdf_units(stream)
    elif extension == ".docx":
        yield from word_units(path)
    elif extension in {".txt", ".md", ".markdown"}:
        yield from text_units(path, encoding)
    elif extension == ".doc":
        yield unit("旧版Word文件", mode="visual",
                   note="使用有权限的 Word 查看或另存为 DOCX/PDF 后重新登记")
    elif extension in {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".bmp", ".webp", ".gif"}:
        yield from image_units(path)
    else:
        yield unit("文件", mode="error", note=f"未登记的文件格式：{extension}")


def source_batches(units, suffix, args):
    batch = []
    size = 0
    for current in units:
        is_pdf = suffix == ".pdf"
        limit = args.visual_pages if current["mode"] != "text" else args.text_pages
        needs_visual = current["mode"] != "text" or any(item["mode"] != "text" for item in batch)
        if needs_visual:
            limit = min(limit, args.visual_pages)
        too_many_units = len(batch) >= (limit if is_pdf or needs_visual else args.blocks)
        too_much_text = not is_pdf and size + len(current["text"]) > args.chars
        if batch and (too_many_units or too_much_text):
            yield batch
            batch, size = [], 0
        batch.append(current)
        size += len(current["text"])
    if batch:
        yield batch


def prepare(args):
    workspace = args.workspace
    manifest = workspace / "manifest.json"
    if manifest.exists():
        raise ValueError("任务已登记。续跑时读取 manifest.json，换稿或重新分批请使用新的任务目录。")
    sources = []
    for number, item in enumerate(args.files, 1):
        path = item.resolve()
        try:
            checksum = digest(path)
            units = list(source_units(path, args.encoding))
            if digest(path) != checksum:
                raise ValueError("提取期间源文件发生变化")
            if not units:
                units = [unit("文件", mode="visual", note="未提取到可审文字，请检查源文件")]
        except Exception as error:
            checksum = None
            units = [unit("文件", mode="error", note=f"读取失败（{type(error).__name__}）：{error}")]
        source_id = f"F{number:02}"
        summaries = []
        for ordinal, row in enumerate(units, 1):
            row["id"] = f"{source_id}-U{ordinal:05}"
            summaries.append({key: row[key] for key in ("id", "location", "mode", "note") if key in row})
        batches = []
        for batch_index, batch in enumerate(source_batches(units, path.suffix.lower(), args), 1):
            batch_id = f"{source_id}-B{batch_index:03}"
            relative = f"batches/{batch_id}.json"
            write_json(workspace / relative, {"id": batch_id, "units": batch})
            batches.append({"id": batch_id, "path": relative, "units": [row["id"] for row in batch]})
        sources.append({"id": source_id, "name": path.name, "path": str(path), "sha256": checksum,
                        "units": summaries, "batches": batches})
    write_json(manifest, {"scope": args.scope, "sources": sources})
    print(manifest)


def render_pdf(stream, index, scale, output):
    import pypdfium2 as pdfium

    with pdfium.PdfDocument(stream) as document, closing(document[index]) as page:
        with closing(page.render(scale=scale)) as bitmap:
            bitmap.to_pil().save(output, format="PNG")


def render(args):
    sources = read_json(args.workspace / "manifest.json")["sources"]
    source = next((item for item in sources if item["id"] == args.source), None)
    if source is None:
        raise ValueError(f"不存在的文件编号：{args.source}")
    path = Path(source["path"])
    if digest(path) != source["sha256"]:
        raise ValueError("源文件已变化，请重新登记")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    if args.output.suffix.lower() != ".png":
        raise ValueError("请为核验图指定 .png 输出")
    if any(args.output.resolve() == Path(item["path"]) for item in sources):
        raise ValueError("核验图输出路径不能覆盖原稿")
    index = args.page - 1
    if path.suffix.lower() == ".pdf":
        with path.open("rb") as stream:
            render_pdf(stream, index, args.scale, args.output)
    else:
        from PIL import Image, ImageOps

        with Image.open(path) as image:
            image.seek(index)
            ImageOps.exif_transpose(image).convert("RGB").save(args.output)
    print(args.output)


def plan(args):
    manifest = read_json(args.workspace / "manifest.json")
    overview = []
    for source in manifest["sources"]:
        batches = []
        for batch in source["batches"]:
            review = args.workspace / "reviews" / f"{batch['id']}.json"
            units = read_json(review).get("units", {}) if review.exists() else {}
            remaining = sum(units.get(uid, {}).get("status") not in {"reviewed", "excluded"}
                            for uid in batch["units"])
            batches.append({"path": batch["path"], "total": len(batch["units"]),
                            "remaining_or_partial": remaining})
        overview.append({"source": source["id"], "name": source["name"], "batches": batches})
    print(json.dumps({"scope": manifest["scope"], "sources": overview}, ensure_ascii=False, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    setup = commands.add_parser("prepare")
    setup.add_argument("workspace", type=Path)
    setup.add_argument("files", type=Path, nargs="+")
    setup.add_argument("--scope", default="所提供稿件的全部可识别文字（含随附答案解析）")
    setup.add_argument("--encoding", default="utf-8-sig")
    setup.add_argument("--text-pages", default=12, type=int)
    setup.add_argument("--visual-pages", default=6, type=int)
    setup.add_argument("--chars", default=9000, type=int)
    setup.add_argument("--blocks", default=100, type=int)
    preview = commands.add_parser("render")
    preview.add_argument("workspace", type=Path)
    preview.add_argument("source")
    preview.add_argument("page", type=int)
    preview.add_argument("output", type=Path)
    preview.add_argument("--scale", default=2.0, type=float)
    index = commands.add_parser("plan")
    index.add_argument("workspace", type=Path)
    args = parser.parse_args()
    try:
        if args.command == "prepare":
            if min(args.text_pages, args.visual_pages, args.chars, args.blocks) < 1:
                raise ValueError("分批阈值必须大于零")
            prepare(args)
        elif args.command == "render":
            if args.page < 1 or args.scale <= 0:
                raise ValueError("页/帧序号和缩放必须大于零")
            render(args)
        else:
            plan(args)
    except Exception as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
