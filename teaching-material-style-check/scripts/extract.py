"""Native PDF text/geometry, DOCX blocks, and authorized original-page crops."""
from contextlib import closing
import importlib.util
import re
from pathlib import Path

from core import Invalid, digest, fingerprint, require, verify_file, write

WORD_CHUNK = 40
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"}


def doctor():
    return {name: importlib.util.find_spec(name) is not None
            for name in ("pypdfium2", "docx", "PIL")}


def word_blocks(document):
    from docx.oxml.ns import qn
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    # Preserve explicit placeholders for unsupported top-level containers.
    for node in document.element.body:
        if node.tag == qn("w:p"):
            yield Paragraph(node, document)
        elif node.tag == qn("w:tbl"):
            yield Table(node, document)
        elif node.tag != qn("w:sectPr"):
            yield node.tag.rsplit("}", 1)[-1]


def open_pdf(path):
    import pypdfium2 as pdf
    try:
        return pdf.PdfDocument(path)
    except pdf.PdfiumError as exc:
        raise Invalid("PDF 无法正常打开，可能已加密、损坏或格式不符") from exc


def usable_docx(path):
    import docx
    try:
        return docx.Document(path)
    except Exception as exc:
        raise Invalid("Word 无法正常读取，可能已加密、损坏或并非 DOCX") from exc


def inspect(path):
    path = Path(path).resolve()
    suffix = path.suffix.lower()
    kind = {".pdf": "pdf", ".docx": "docx"}.get(suffix)
    if suffix in IMAGE_SUFFIXES:
        kind = "image"
    try:
        sha = fingerprint(path)
    except OSError as exc:
        return {"source_id": "s-" + digest([str(path), None])[:24], "path": str(path),
                "name": path.name, "kind": kind, "sha256": None, "units": None, "error": str(exc)}
    result = {"source_id": "s-" + digest([str(path), sha])[:24], "path": str(path),
              "name": path.name, "kind": kind, "sha256": sha, "units": None}
    try:
        if kind == "pdf":
            with closing(open_pdf(path)) as document:
                result["units"] = len(document)
        elif kind == "docx":
            count = sum(1 for _ in word_blocks(usable_docx(path)))
            result.update(blocks=count, units=(count + WORD_CHUNK - 1) // WORD_CHUNK,
                          chunk=WORD_CHUNK, pagination="logical_blocks")
        elif kind == "image":
            from PIL import Image
            with Image.open(path) as im:
                require(getattr(im, "n_frames", 1) == 1, "请按原始帧拆分多帧图片后再提供")
                im.verify()
            result["units"] = 1
        else:
            raise Invalid("支持 PDF、DOCX 或单帧页面图像")
        require(result["units"] > 0, "没有可供核对的页面或正文块")
        verify_file(path, sha)
    except (Invalid, OSError, ImportError, ValueError, SyntaxError) as exc:
        result.update(units=None, error=str(exc))
    return result


def pdf_rect(box, page_box):
    left, bottom, right, top = box
    x0, y0, x1, y1 = page_box
    return [(left-x0)/(x1-x0), (y1-top)/(y1-y0),
            (right-x0)/(x1-x0), (y1-bottom)/(y1-y0)]


def pdf_fonts(textpage, index):
    import ctypes as ct
    import pypdfium2 as pdf

    flags = ct.c_int()
    get_font = pdf.raw.FPDFText_GetFontInfo
    n = get_font(textpage, index, None, 0, ct.byref(flags))
    name = None
    if n:
        buffer = ct.create_string_buffer(n)
        if get_font(textpage, index, buffer, n, ct.byref(flags)):
            name = buffer.value.decode("utf-8", errors="replace")
    rgba = [ct.c_uint() for _ in range(4)]
    has_color = pdf.raw.FPDFText_GetFillColor(textpage, index, *(ct.byref(x) for x in rgba))
    size = pdf.raw.FPDFText_GetFontSize(textpage, index)
    weight = pdf.raw.FPDFText_GetFontWeight(textpage, index)
    return {
        "font_raw": name, "font_family_hint": re.sub(r"^[A-Z]{6}\+", "", name) if name else None,
        "size_pt": round(size, 4) if size > 0 else None,
        "fill_rgba": [c.value for c in rgba] if has_color else None,
        "font_weight": weight if weight > 0 else None,
        "italic_flag": bool(flags.value & 64) if name else None,
    }


def page_pdf(document, unit):
    import pypdfium2 as pdf
    with closing(document[unit - 1]) as page, closing(page.get_textpage()) as tp:
        width, height = page.get_size()
        box = page.get_bbox()
        rotation = page.get_rotation()
        text = tp.get_text_bounded()  # PDFium native order, reviewed separately.
        chars = []
        for i in range(tp.count_chars()):
            code = pdf.raw.FPDFText_GetUnicode(tp, i)
            glyph = chr(code) if 0 < code <= 0x10FFFF and not 0xD800 <= code <= 0xDFFF else "\ufffd"
            if glyph in "\r\n" or pdf.raw.FPDFText_IsGenerated(tp, i):
                chars.append({"raw": glyph, "generated": True})
                continue
            rect = tp.get_charbox(i)
            chars.append({"raw": glyph,
                          "bbox": pdf_rect(rect, box) if rotation == 0 else None,
                          "pdf_box": rect, "attributes": pdf_fonts(tp, i)})
        spans = []
        for item in chars:
            attrs = item.get("attributes")
            if spans and attrs is not None and spans[-1].get("attributes") == attrs:
                spans[-1]["raw"] += item["raw"]
                spans[-1]["glyph_boxes"].append(item["bbox"])
            elif attrs is not None:
                spans.append({"raw": item["raw"], "attributes": attrs, "glyph_boxes": [item["bbox"]]})
            else:
                spans.append({"raw": item["raw"], "generated": True})
        usable = bool(text.strip()) and "\ufffd" not in text and all(c["raw"] != "\ufffd" for c in chars)
        return {"status": "text" if usable else "visual_required",
                "reason": None if usable else "文字层缺失或含无法解码字符",
                "raw": text, "spans": spans,
                "width_pt": width, "height_pt": height, "rotation": rotation,
                "reading_order": "unverified",
                "object_counts": {"image": sum(1 for _ in page.get_objects(filter=[pdf.raw.FPDF_PAGEOBJ_IMAGE])),
                                  "path": sum(1 for _ in page.get_objects(filter=[pdf.raw.FPDF_PAGEOBJ_PATH]))}}


def style_info(paragraph):
    from docx.oxml.ns import qn
    from lxml import etree

    styles = []
    seen = set()
    style = paragraph.style
    while style is not None and style.style_id not in seen:
        seen.add(style.style_id)
        styles.append({"id": style.style_id, "name": style.name,
                       "pPr": etree.tostring(style.element.pPr, encoding="unicode")
                       if style.element.pPr is not None else None,
                       "rPr": etree.tostring(style.element.rPr, encoding="unicode")
                       if style.element.rPr is not None else None})
        style = style.base_style

    def xml(element):
        return etree.tostring(element, encoding="unicode") if element is not None else None

    runs = []
    for run in paragraph.runs:
        font = run.font
        runs.append({"raw": run.text, "style": run.style.style_id, "font_latin": font.name,
                     "font_size_pt": font.size.pt if font.size else None,
                     "rgb": str(font.color.rgb) if font.color.rgb is not None else None,
                     "theme_color": str(font.color.theme_color) if font.color.theme_color else None,
                     "bold": font.bold, "italic": font.italic, "rPr": xml(run._element.rPr)})
    return {"kind": "paragraph", "raw": paragraph.text,
            "styles": styles, "direct_pPr": xml(paragraph._p.pPr),
            "runs": runs,
            "drawings": len(paragraph._p.xpath(".//w:drawing | .//w:pict")),
            "math": sum(1 for el in paragraph._p.iter() if el.tag == qn("m:oMath")),
            "unsupported_inline": sorted({el.tag.rsplit("}", 1)[-1] for el in paragraph._p
                                          if el.tag not in (qn("w:pPr"), qn("w:r"), qn("w:hyperlink"))})}


def word_data(block):
    from docx.table import Table
    from docx.text.paragraph import Paragraph
    from lxml import etree

    if isinstance(block, Paragraph):
        return style_info(block)
    if isinstance(block, Table):
        cells = []
        for row_index, row in enumerate(block.rows, 1):
            row_cells = []
            for cell in row.cells:
                row_cells.append({"paragraphs": [style_info(p) for p in cell.paragraphs],
                                  "nested_tables": [word_data(t) for t in cell.tables],
                                  "properties": etree.tostring(cell._tc.tcPr, encoding="unicode")
                                  if cell._tc.tcPr is not None else None})
            cells.append({"row": row_index, "cells": row_cells})
        return {"kind": "table", "style": block.style.style_id, "rows": cells,
                "properties": etree.tostring(block._tbl.tblPr, encoding="unicode")}
    return {"kind": "unsupported", "element": block}


def extract(source, units):
    path = source["path"]
    verify_file(path, source["sha256"])
    require(units and len(set(units)) == len(units) and
            all(type(u) is int and 1 <= u <= (source.get("units") or 0) for u in units),
            "提取范围无效或来源不可读")
    results = []
    if source["kind"] == "pdf":
        with closing(open_pdf(path)) as document:
            for unit in units:
                try:
                    data = page_pdf(document, unit)
                except (RuntimeError, OSError, ValueError, IndexError) as exc:
                    data = {"status": "failed", "reason": str(exc)}
                results.append({"unit": unit, **data})
    elif source["kind"] == "image":
        from PIL import Image, ImageOps
        with Image.open(path) as original:
            img = ImageOps.exif_transpose(original)
            results.append({"unit": 1, "status": "visual_required", "reason": "页面图像",
                            "width_px": img.width, "height_px": img.height})
    else:
        from lxml import etree

        document = usable_docx(path)
        blocks = list(word_blocks(document))
        for unit in units:
            lo = (unit - 1) * source["chunk"]
            entries = [{"block": i+1, **word_data(blocks[i])}
                       for i in range(lo, min(len(blocks), lo + source["chunk"]))]
            status = "text" if all(e["kind"] != "unsupported" for e in entries) else "visual_required"
            results.append({"unit": unit, "status": status, "blocks": entries,
                            "reason": None if status == "text" else "含无法自动解析的 Word 容器"})
        sect = []
        for s in document.sections:
            parts = {}
            for attr in ("header", "footer", "first_page_header", "first_page_footer",
                         "even_page_header", "even_page_footer"):
                part = getattr(s, attr)
                # Accessing an undefined part can create one in memory.
                parts[attr] = None if part.is_linked_to_previous else [p.text for p in part.paragraphs]
            sect.append({"section_xml": etree.tostring(s._sectPr, encoding="unicode"), **parts})
        styles = document.styles.element
        extra = {"sections": sect, "styles_xml": etree.tostring(styles, encoding="unicode")}
        verify_file(path, source["sha256"])
        return {"source": source, "units": results, **extra}
    verify_file(path, source["sha256"])
    return {"source": source, "units": results}


def crop(source, loc, scale=2):
    import io
    from PIL import Image, ImageOps

    path = source["path"]
    verify_file(path, source["sha256"])
    if source["kind"] == "pdf":
        with closing(open_pdf(path)) as document, closing(document[loc["unit"] - 1]) as page:
            with closing(page.render(scale=scale)) as bitmap:
                original = bitmap.to_pil().copy()
    elif source["kind"] == "image":
        with Image.open(path) as image:
            original = ImageOps.exif_transpose(image).convert("RGB")
    else:
        raise Invalid("没有经验证的 Word 原页坐标，请提供经授权的原页 PDF 或截图")
    bounds = loc.get("bbox", [0, 0, 1, 1])
    w, h = original.size
    box = tuple(round(a*b) for a, b in zip(bounds, (w,h,w,h)))
    require(box[2] - box[0] >= 2 and box[3] - box[1] >= 2, "截图范围过小")
    output = io.BytesIO()
    original.crop(box).save(output, "PNG")
    verify_file(path, source["sha256"])
    return output.getvalue()
