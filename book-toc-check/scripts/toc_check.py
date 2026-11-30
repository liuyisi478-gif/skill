"""Independent PDF extraction and comparison. Internal JSON only; user results belong in chat."""
from __future__ import annotations
import argparse
from collections import Counter
from difflib import SequenceMatcher
import hashlib
import json
from pathlib import Path
import re
import sys
import unicodedata

if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
from toc_layout import assemble_lines, parts as layout_parts
from toc_coverage import completion_checklist, STRUCTURE

UNKNOWN, NA = "未知", "不适用"
FORMAT = 2
CHECKS = {"text", "number", "page", "missing", "extra", "duplicate", "order", "parent", "type", "label"}

def norm(value):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", value))

def file_hash(path):
    h = hashlib.sha256()
    with open(path, "rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()

def value_hash(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()

def read_json(path):
    try:
        data = Path(path).read_bytes()
        if b"E-SafeNet" in data[:64]:
            raise ValueError("检测到文档保护文件头")
        return json.loads(data.decode("utf-8-sig"))
    except (UnicodeError, json.JSONDecodeError, ValueError) as exc:
        raise ValueError(f"JSON无法正常读取：{path}；{exc}。停止使用此缓存，不关闭或规避保护软件。") from exc

def save_json(path, value):
    # Write an actual JSON file directly; no Markdown stage or other-extension intermediates.
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(value, dict) and value.get("version") == FORMAT and "pages" in value:
        for page in value["pages"].values():
            for record in page.get("records", []):
                record["normalized"] = norm(record["raw"])
    p.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")

def config(path):
    path = Path(path).resolve()
    c = read_json(path)
    if c.get("version") != FORMAT:
        raise ValueError("请使用version=2的JSON配置；旧Markdown/TOML任务需从PDF重新提取")
    c["work_dir"] = (path.parent / c.get("work_dir", "work/toc-check")).resolve()
    ids = set()
    for f in c.get("files", []):
        if not re.fullmatch(r"[A-Za-z0-9_-]+", f["id"]) or f["id"] in ids:
            raise ValueError("文件id必须唯一，且仅使用英文字母、数字、下划线或连字符")
        ids.add(f["id"])
        f["path"] = (path.parent / f["path"]).resolve()
        f["_rules_hash"] = value_hash({k: str(v) if isinstance(v, Path) else v for k, v in f.items() if not k.startswith("_") and k != "structure_checks"})
        f["_json"] = c["work_dir"] / (f["id"] + ".json")
        if f["_json"] == path:
            raise ValueError("配置路径不能与内部记录路径相同")
        for rule in f.get("rules", []):
            if rule.get("level", 1) < 1:
                raise ValueError("level必须为正整数")
            for key in ("pattern", "font_pattern", "toc_page_pattern", "body_page_pattern", "number_pattern", "label_pattern"):
                if key in rule:
                    re.compile(rule[key])
    if len(ids) < 2 or len({f["path"] for f in c["files"]}) != len(ids):
        raise ValueError("至少需要两个不同PDF文件")
    relation_ids = set()
    for r in c.get("relations", []):
        if r["id"] in relation_ids or r["left"] not in ids or r["right"] not in ids or r["left"] == r["right"]:
            raise ValueError("关系id重复或文件对应关系无效")
        relation_ids.add(r["id"])
        if not set(r["checks"]) <= CHECKS:
            raise ValueError("未知核对项目")
        if "number_range" in r:
            lo, hi = r["number_range"]
            if type(lo) is not int or type(hi) is not int or lo > hi or not r.get("scope_reason"):
                raise ValueError("number_range需要整数起止值和scope_reason")
        for key in ("left_page", "right_page"):
            if key in r and r[key] not in {"toc_page", "printed_page", "body_page"}:
                raise ValueError("页码字段无效")
    for request in c.get("requirements", []):
        if (("file" in request) == ("relation" in request) or not isinstance(request.get("types"), list)
                or not request["types"] or not isinstance(request.get("checks"), list) or not request["checks"]):
            raise ValueError("requirements须明确file或relation之一、types及checks")
        allowed = STRUCTURE if "file" in request else CHECKS
        if not set(request["checks"]) <= allowed:
            raise ValueError("requirements含未知核对项目")
    return c

def in_region(box, region, width, height):
    x, y = (box[0] + box[2]) / 2 / width, (box[1] + box[3]) / 2 / height
    return region[0] <= x <= region[2] and region[1] <= y <= region[3]


def pdf_lines(page):
    result = []
    for block in page.get_text("dict")["blocks"]:
        for line in block.get("lines", []):
            spans = line["spans"]
            text = "".join(s["text"] for s in spans)
            if text.strip():
                visible = [s for s in spans if s["text"].strip()]
                box = [min(s["bbox"][0] for s in visible), min(s["bbox"][1] for s in visible),
                       max(s["bbox"][2] for s in visible), max(s["bbox"][3] for s in visible)]
                result.append({"text": text, "bbox": box, "source_bbox": list(line["bbox"]),
                               "size": max(s["size"] for s in visible),
                               "font": ";".join(sorted({s["font"] for s in visible}))})
    return result


def ordered(lines, f, width):
    if f.get("reading_order", "row") == "column":
        split = width * f.get("column_split", 0.5)
        return sorted(lines, key=lambda line: (line["bbox"][0] >= split, line["bbox"][1], line["bbox"][0]))
    return sorted(lines, key=lambda line: (line["bbox"][1], line["bbox"][0]))


def extract_page(page, f):
    lines = ordered(pdf_lines(page), f, page.rect.width)
    split = f.get("column_split", .5) if f.get("reading_order") == "column" else None
    printed = []
    if f.get("printed_page_pattern"):
        footers = [line for line in lines if in_region(line["bbox"], f.get("printed_region", [0, .9, 1, 1]), page.rect.width, page.rect.height)]
        for line in assemble_lines(footers, page.rect.width, {"max_horizontal_gap_em": .7}, split):
            m = re.search(f["printed_page_pattern"], line["text"])
            if m:
                printed.append(m.group("page"))
    printed = sorted(set(printed))
    actual = printed[0] if len(printed) == 1 else UNKNOWN
    records, consumed = [], set()
    for rule in f.get("rules", []):
        region_lines = [line for line in lines if id(line) not in consumed
                        and rule.get("min_size", 0) <= line["size"] <= rule.get("max_size", 1000)
                        and (not rule.get("font_pattern") or re.search(rule["font_pattern"], line["font"])
                             or re.fullmatch(r"\s*(?:第\s*)?\d+\s*(?:篇|课|节)?\s*", line["text"]))
                        and in_region(line["bbox"], rule.get("region", [0, 0, 1, 1]), page.rect.width, page.rect.height)]
        prepared = assemble_lines(region_lines, page.rect.width, rule, split)
        for line in ordered(prepared, f, page.rect.width):
            if not (rule.get("min_size", 0) <= line["size"] <= rule.get("max_size", 1000)):
                continue
            if not in_region(line["bbox"], rule.get("region", [0, 0, 1, 1]), page.rect.width, page.rect.height):
                continue
            if not re.search(rule.get("pattern", ".*"), line["text"]):
                continue
            if rule.get("font_pattern") and not re.search(rule["font_pattern"], line["font"]):
                continue
            if any(re.search(p, line["text"]) for p in rule.get("exclude", [])):
                continue
            raw, toc, body = line["text"], NA, NA
            doubts = [line["layout_doubt"]] if line.get("layout_doubt") else []
            if rule.get("toc_page_pattern"):
                m = re.search(rule["toc_page_pattern"], raw)
                if m:
                    raw, toc = m.group("title"), m.group("page")
                else:
                    toc = UNKNOWN
                    doubts.append("目录标题/页码分隔不明，保留整行")
            if rule.get("body_page_pattern"):
                m = re.search(rule["body_page_pattern"], raw)
                body = m.group("page") if m else UNKNOWN
                if m and "title" in m.groupdict():
                    raw = m.group("title")
            if len(printed) > 1:
                doubts.append("印刷页码多个候选")
            number = UNKNOWN
            if rule.get("number_pattern"):
                match = re.search(rule["number_pattern"], raw)
                if match:
                    number = match.group("number")
                else:
                    doubts.append("篇号/课时号待确认")
            label = UNKNOWN
            if rule.get("label_pattern"):
                label_match = re.search(rule["label_pattern"], line["text"])
                if label_match:
                    label = label_match.group("label")
            records.append({"heading_label": label, "number": number, "raw": raw, "type": rule["type"], "level": rule.get("level", 1),
                            "toc_page": toc, "body_page": body, "printed_page": actual,
                            "bbox": line["bbox"], "source": "PDF文本", "doubt": ";".join(doubts),
                            "fragments": layout_parts(line), "unmerged_candidates": line.get("unmerged_candidates", [])})
            fragment_boxes = {tuple(p["bbox"]) for p in layout_parts(line)}
            consumed.update(id(original) for original in region_lines if tuple(original["bbox"]) in fragment_boxes)
    # Rule priority is preserved, while reading order is independent of rule order.
    if f.get("reading_order") == "column":
        records.sort(key=lambda r: (r["bbox"][0] >= page.rect.width * f.get("column_split", .5), r["bbox"][1], r["bbox"][0]))
    else:
        records.sort(key=lambda r: (r["bbox"][1], r["bbox"][0]))
    text = "".join(x["text"] for x in lines)
    unreliable = not text.strip() or "\ufffd" in text or "\x00" in text
    return {"status": "needs-review" if unreliable else "extracted", "lines": lines,
            "records": records, "has_images": bool(page.get_images()),
            "size": list(page.rect), "printed_page": actual,
            "error": "无可靠文本，需视觉/OCR补充" if unreliable else ""}



def refresh_records(book):
    """Flatten this source's reviewed page records and maintain hierarchy and source positions."""
    rows, stack = [], {}
    for p in book["wanted"]:
        page = book["pages"].get(str(p))
        if page is None:
            continue
        for i, original in enumerate(page["records"], 1):
            r = dict(original)
            level = int(r.get("level", 1))
            for k in list(stack):
                if k >= level:
                    del stack[k]
            parent = r.get("parent", stack[max(stack)] if stack else (NA if level == 1 else UNKNOWN))
            stack[level] = r["raw"]
            r.update(id=f"{book['file_id']}-p{p:04d}-t{i:03d}", normalized=norm(r["raw"]),
                     parent=parent, order=str(len(rows) + 1), pdf_page=str(p))
            for field in ("number", "toc_page", "printed_page", "body_page"):
                default = NA if field in ("toc_page", "body_page") else UNKNOWN
                r[field] = str(r.get(field, page.get("printed_page", UNKNOWN) if field == "printed_page" else default))
            r.setdefault("doubt", "")
            r.setdefault("source", "PDF文本")
            r.setdefault("bbox", [])
            r.setdefault("heading_label", UNKNOWN)
            rows.append(r)
    return rows

def extract_document(f, previous=None):
    """Also usable in memory without writing internal files."""
    import pymupdf
    sha = file_hash(f["path"])
    book = previous if previous and previous.get("source_sha256") == sha and previous.get("rules_sha256") == f["_rules_hash"] else {}
    if book and book.get("version") != FORMAT:
        book = {}
    with pymupdf.open(f["path"]) as doc:
        if doc.needs_pass:
            raise ValueError("PDF需要密码或可正常读取的授权副本")
        wanted = f.get("pages", list(range(1, len(doc) + 1)))
        if len(set(wanted)) != len(wanted) or any(type(p) is not int or not 1 <= p <= len(doc) for p in wanted):
            raise ValueError("处理页重复或越界")
        wanted = sorted(wanted)
        excluded = sorted(set(range(1, len(doc) + 1)) - set(wanted))
        if excluded and not f.get("excluded_reason"):
            raise ValueError("排除页面须说明excluded_reason")
        book.update(version=FORMAT, file_id=f["id"], source_file=str(f["path"]),
                    source_sha256=sha, rules_sha256=f["_rules_hash"], total_pages=len(doc),
                    wanted=wanted, excluded=excluded, excluded_reason=f.get("excluded_reason", ""))
        book.setdefault("pages", {})
        book["pages"] = {k: v for k, v in book["pages"].items() if int(k) in wanted}
        for p in wanted:
            old = book["pages"].get(str(p))
            if old and old["status"] != "failed":
                continue
            try:
                page = extract_page(doc[p - 1], f)
                page["line_count"] = len(page.pop("lines", []))
            except Exception as exc:
                page = dict(status="failed", records=[], error=str(exc), size=list(doc[p-1].rect))
            page.update(reviewed=False, evidence="")
            book["pages"][str(p)] = page
    return book

def extract(c, selected=None, force=False):
    result = []
    for f in c["files"]:
        if selected and f["id"] != selected:
            continue
        try:
            old = read_json(f["_json"]) if f["_json"].exists() and not force else None
            book = extract_document(f, old)
            save_json(f["_json"], book)
            result.append(dict(file=f["id"], **summary(book), internal_json=str(f["_json"])))
        except Exception as exc:
            result.append(dict(file=f["id"], error=str(exc)))
    return result

def summary(book):
    failed = [p for p in book["wanted"] if book["pages"].get(str(p), {}).get("status", "failed") == "failed"]
    pending = [p for p in book["wanted"] if not book["pages"].get(str(p), {}).get("reviewed")]
    return dict(total_pages=book["total_pages"], expected_pages=len(book["wanted"]),
                processed_pages=len(book["wanted"]) - len(failed), failed_pages=failed, pending_review=pending,
                counts=dict(Counter(r["type"] for r in refresh_records(book))))

def check_document(book, f):
    import pymupdf
    errors, doubts = [], []
    if book.get("version") != FORMAT or book.get("file_id") != f["id"]:
        raise ValueError("JSON版本或来源文件id不一致")
    if book.get("source_sha256") != file_hash(f["path"]) or book.get("rules_sha256") != f["_rules_hash"]:
        errors.append("PDF或本文件提取规则已变，需重新独立提取")
    with pymupdf.open(f["path"]) as source:
        actual_total = len(source)
    if book["total_pages"] != actual_total:
        errors.append("记录总页数与原PDF不符")
    expected = sorted(f.get("pages", list(range(1, actual_total + 1))))
    if book.get("wanted") != expected or set(book["pages"]) != {str(p) for p in expected}:
        errors.append("处理页覆盖不完整或与配置不符")
    for p in book["wanted"]:
        page = book["pages"].get(str(p))
        if page is None:
            continue
        if page.get("status") not in {"extracted", "reviewed", "needs-review"}:
            errors.append(f"PDF物理第{p}页未处理成功")
        if not page.get("reviewed") or not page.get("evidence"):
            errors.append(f"PDF物理第{p}页尚未独立检查")
        if page.get("status") == "needs-review":
            errors.append(f"PDF物理第{p}页需视觉补录并改为reviewed状态（无标题也保留records=[]）")
        boxes = set()
        for r in page.get("records", []):
            if not isinstance(r.get("raw"), str) or not r.get("raw") or not r.get("type"):
                errors.append(f"PDF物理第{p}页缺少标题原文或类型")
                continue
            box, size = r.get("bbox", []), page.get("size")
            if box:
                valid = len(box) == 4 and all(isinstance(x, (int, float)) for x in box)
                valid = valid and box[0] < box[2] and box[1] < box[3]
                if valid and size:
                    valid = size[0] <= box[0] < box[2] <= size[2] and size[1] <= box[1] < box[3] <= size[3]
                if not valid or tuple(box) in boxes:
                    errors.append(f"PDF物理第{p}页定位框无效或重复")
                boxes.add(tuple(box))
            elif not r.get("doubt"):
                errors.append(f"PDF物理第{p}页缺少位置且未注明疑点")
            if r.get("doubt") or r["raw"] == UNKNOWN:
                doubts.append(dict(pdf_page=p, raw=r["raw"], doubt=r.get("doubt", "标题未确认")))
    return dict(file=f["id"], passed=not errors, errors=errors, unresolved=doubts, **summary(book))

def check(c):
    result = []
    for f in c["files"]:
        try:
            result.append(check_document(read_json(f["_json"]), f))
        except Exception as exc:
            result.append(dict(file=f["id"], passed=False, errors=[str(exc)]))
    return result

# Keep the familiar command name, without stamps, repeated exports, or viewer tests.
selfcheck = check

def canonical(value, relation):
    v = norm(value)
    # Explicit pair aliases; no punctuation/word deletion beyond the user's pairs.
    for a, b in relation.get("aliases", []):
        if v in (norm(a), norm(b)):
            return norm(a)
    return v


def score(a, b, relation, n, m, i=None, j=None):
    text = SequenceMatcher(None, canonical(a["raw"], relation), canonical(b["raw"], relation), autojunk=False).ratio()
    ap, bp = a[relation.get("left_page", "toc_page")], b[relation.get("right_page", "printed_page")]
    page_equal = ap not in (UNKNOWN, NA) and ap == bp
    parent = canonical(a["parent"], relation) == canonical(b["parent"], relation)
    contextual_parent = parent and a["parent"] not in (UNKNOWN, NA, "")
    same_number = a.get("number", UNKNOWN) not in (UNKNOWN, NA, "") and a.get("number") == b.get("number")
    # Renamed articles can still be paired by independently read number + type + topic/page.
    if same_number and a["type"] == b["type"] and (contextual_parent or page_equal):
        return .90 + .06 * text + .02 * contextual_parent + .02 * page_equal
    if text < relation.get("min_similarity", .62):
        return 0
    ai = i + 1 if i is not None else int(a["order"])
    bj = j + 1 if j is not None else int(b["order"])
    order = 1 - abs(ai / max(n, 1) - bj / max(m, 1))
    value = .68 * text + .12 * parent + .08 * (a["type"] == b["type"]) + .07 * page_equal + .05 * order
    both_numbered = all(r.get("number", UNKNOWN) not in (UNKNOWN, NA, "") for r in (a, b))
    # Distinct real numbers disfavor pairing without suppressing detection of a number typo.
    return value * .8 if both_numbered and not same_number else value


def assignment(weights):
    """Maximum-weight one-to-one assignment, with private unmatched dummy columns.

    Hungarian shortest augmenting path, O(n^2*(m+n)). Zero scores stay unmatched.
    """
    n = len(weights)
    if not n:
        return []
    real_m = len(weights[0])
    m = real_m + n
    u, v, p, way = [0.] * (n + 1), [0.] * (m + 1), [0] * (m + 1), [0] * (m + 1)
    for i in range(1, n + 1):
        p[0], j0 = i, 0
        mins, used = [float("inf")] * (m + 1), [False] * (m + 1)
        while True:
            used[j0] = True
            i0, delta, j1 = p[j0], float("inf"), 0
            for j in range(1, m + 1):
                if not used[j]:
                    weight = weights[i0 - 1][j - 1] if j <= real_m else 0
                    cost = -weight - u[i0] - v[j]
                    if cost < mins[j]:
                        mins[j], way[j] = cost, j0
                    if mins[j] < delta:
                        delta, j1 = mins[j], j
            for j in range(m + 1):
                if used[j]:
                    u[p[j]] += delta
                    v[j] -= delta
                else:
                    mins[j] -= delta
            j0 = j1
            if p[j0] == 0:
                break
        while True:
            j1 = way[j0]
            p[j0], j0 = p[j1], j1
            if not j0:
                break
    return sorted((p[j] - 1, j - 1) for j in range(1, real_m + 1)
                  if p[j] and weights[p[j] - 1][j - 1] > 0)


def compare_rows(left, right, relation):
    types = relation.get("types")
    outside = {"left": 0, "right": 0}
    def selected(rows, side):
        result = []
        bounds = relation.get("number_range")
        for row in rows:
            if types and row["type"] not in types:
                continue
            n = row.get("number", UNKNOWN)
            # Unknown numbers stay visible for review; never silently discard them.
            if bounds and str(n).isdigit() and not bounds[0] <= int(n) <= bounds[1]:
                outside[side] += 1
            else:
                result.append(row)
        return result
    left, right = selected(left, "left"), selected(right, "right")
    weights = [[score(a, b, relation, len(left), len(right), i, j)
                for j, b in enumerate(right)] for i, a in enumerate(left)]
    pairs = assignment(weights)
    checks = relation["checks"]
    findings, allowed = [], []

    def add(kind, a=None, b=None, detail="", permitted=False):
        item = {"kind": kind, "left": a, "right": b, "detail": detail,
                "status": "allowed" if permitted else "suspected"}
        (allowed if permitted else findings).append(item)

    matched_l, matched_r, ambiguous_l, ambiguous_r = set(), set(), set(), set()
    for i, j in pairs:
        a, b, s = left[i], right[j], weights[i][j]
        matched_l.add(i)
        matched_r.add(j)
        alternatives = [weights[i][k] for k in range(len(right)) if k != j]
        alternatives += [weights[k][j] for k in range(len(left)) if k != i]
        ambiguous = bool(alternatives) and s - max(alternatives) < relation.get("ambiguity_margin", .04)
        if ambiguous:
            ambiguous_l.add(i)
            ambiguous_r.add(j)
            add("ambiguous", a, b, "存在相近候选，须结合原页上下文人工确定对应关系")
            continue
        for field, kind in (("raw", "text"), ("parent", "parent"), ("type", "type"), ("number", "number"), ("heading_label", "label")):
            if kind not in checks:
                continue
            if a.get(field, UNKNOWN) == UNKNOWN or b.get(field, UNKNOWN) == UNKNOWN:
                add("uncertain", a, b, field + " 未知")
            elif a[field] != b[field]:
                permitted = kind in {"text", "parent"} and any(
                    a[field] in (x, y) and b[field] in (x, y) for x, y in relation.get("aliases", []))
                permitted |= any(d["left"] == a["raw"] and d["right"] == b["raw"] and kind in d["fields"]
                                 for d in relation.get("allowed_differences", []))
                add(kind, a, b, f"{a[field]} ≠ {b[field]}", permitted)
        if "page" in checks:
            ap, bp = a[relation.get("left_page", "toc_page")], b[relation.get("right_page", "printed_page")]
            if ap in (UNKNOWN, NA) or bp in (UNKNOWN, NA):
                add("uncertain", a, b, f"所需页码未确定：{ap} / {bp}")
            elif ap != bp:
                permitted = any(d["left"] == a["raw"] and d["right"] == b["raw"] and "page" in d["fields"]
                                for d in relation.get("allowed_differences", []))
                add("page", a, b, f"{ap} ≠ {bp}", permitted)
    for i, a in enumerate(left):
        if i not in matched_l and "missing" in checks:
            add("missing", a, detail="右文件未找到可靠对应，需查原页/相邻页", permitted=a["raw"] in relation.get("allowed_missing", []))
    for j, b in enumerate(right):
        if j not in matched_r and "extra" in checks:
            add("extra", b=b, detail="右文件多列或尚未配对，需查原页/相邻页", permitted=b["raw"] in relation.get("allowed_extra", []))
    if "duplicate" in checks:
        for side, rows in (("left", left), ("right", right)):
            groups = {}
            for r in rows:
                groups.setdefault((r["raw"], r["parent"], r["type"], r.get("number", UNKNOWN)), []).append(r)
            for group in groups.values():
                if len(group) > 1:
                    for r in group[1:]:
                        add("duplicate", a=r if side == "left" else None, b=r if side == "right" else None,
                            detail=f"{side} 同层同类型标题重复；须区分原稿重复与合法再现；首条PDF物理第{group[0]['pdf_page']}页")
    if "order" in checks:
        valid = [(i, j) for i, j in pairs if i not in ambiguous_l and j not in ambiguous_r]
        inversions = set()
        for k, (i, j) in enumerate(valid):
            if any(j > jj for _, jj in valid[k + 1:]):
                inversions.add((i, j))
        for i, j in sorted(inversions):
            a, b = left[i], right[j]
            permitted = any(d["left"] == a["raw"] and d["right"] == b["raw"] and "order" in d["fields"]
                            for d in relation.get("allowed_differences", []))
            add("order", a, b, "与后续已配对标题存在顺序倒置", permitted)
    # Recognition doubts remain visible even if both sides happen to contain the same OCR error.
    for side, rows in (("left", left), ("right", right)):
        for r in rows:
            if r["doubt"] or r["raw"] == UNKNOWN:
                add("uncertain", a=r if side == "left" else None, b=r if side == "right" else None,
                    detail=r["doubt"] or "标题未知")
    return {"relation": relation["id"], "left_count": len(left), "right_count": len(right),
            "unpaired_left": [a for i, a in enumerate(left) if i not in matched_l],
            "unpaired_right": [b for j, b in enumerate(right) if j not in matched_r],
            "paired": len(pairs), "outside_scope": outside, "suspected": findings, "allowed": allowed}



def audit_structure(rows, settings=None):
    """Describe within-file repetition and label patterns; deviations are questions, not errors."""
    settings = settings or {}
    topic_types = settings.get("topic_types", ["专题"])
    entry_types = settings.get("entry_types", ["文章标题"])
    label_types = settings.get("label_types", ["知识点", "栏目内容"])
    entries = [r for r in rows if r["type"] in entry_types]
    topics = [r for r in rows if r["type"] in topic_types and r.get("role") != "running_header"]
    groups = {}
    for r in entries:
        if r["parent"] not in (UNKNOWN, NA, ""):
            groups.setdefault(norm(r["parent"]), []).append(r)
    profiles, questions = [], []
    for key, group in groups.items():
        headers = [r for r in topics if norm(r["raw"]) == key]
        pages = [str(r["pdf_page"]) for r in group]
        counter = Counter(str(r["pdf_page"]) for r in headers)
        counts = [counter[p] for p in pages]
        entry_counts = Counter(pages)
        if not headers:
            pattern = "missing"
        elif set(counter) - set(pages):
            pattern = "includes_continuation_pages"
        elif len(group) == 1 and len(headers) == 1:
            pattern = "single_entry"
        elif len(headers) == 1 and str(headers[0]["pdf_page"]) == pages[0]:
            pattern = "first_entry_only"
        elif counter == entry_counts:
            pattern = "every_entry"
        elif any(n > entry_counts[p] for p, n in counter.items()):
            pattern = "repeated_on_same_page"
        else:
            pattern = "partial"
        profile = dict(topic=group[0]["parent"], entries=len(group), occurrences=len(headers),
                       pattern=pattern, entry_pages=pages, header_pages=[r["pdf_page"] for r in headers],
                       entry_numbers=[r.get("number", UNKNOWN) for r in group])
        profiles.append(profile)
        policy = settings.get("topic_policy", "infer")
        abnormal = pattern in {"missing", "repeated_on_same_page", "includes_continuation_pages", "partial"}
        if policy == "first_entry_only":
            abnormal = pattern not in {"first_entry_only", "single_entry"}
        elif policy == "every_entry":
            abnormal = pattern not in {"every_entry", "single_entry"}
        if abnormal:
            questions.append(dict(kind="topic_placement", status="needs_review", profile=profile,
                                  detail="专题标头出现位置/频次需确认；不能仅按总次数直接判错"))
    comparable = [p for p in profiles if p["entries"] > 1]
    modes = {p["pattern"] for p in comparable if p["pattern"] in {"first_entry_only", "every_entry"}}
    if settings.get("topic_policy", "infer") == "infer" and len(modes) > 1:
        questions.append(dict(kind="topic_pattern_mixed", status="needs_review", profiles=comparable,
                              detail="同文件混用专题首篇显示与每篇显示；单篇专题不用于推断规律，需编辑确认统一规则"))
    labelled = [r for r in rows if r["type"] in label_types]
    missing, distribution = [], {}
    for r in labelled:
        label = r.get("heading_label", UNKNOWN)
        item = dict(number=r.get("number", UNKNOWN), pdf_page=r["pdf_page"], raw=r["raw"])
        if label in (UNKNOWN, NA, ""):
            missing.append(item)
        else:
            distribution.setdefault(label, []).append(item)
    if missing:
        questions.append(dict(kind="label_unread", status="needs_review", items=missing,
                              detail="栏目标签未独立识别，须查看原页；不能将所有内容默认归成知识点"))
    expected = settings.get("expected_label")
    if expected:
        unexpected = {k: v for k, v in distribution.items() if k != expected}
        if unexpected:
            questions.append(dict(kind="label_policy_difference", status="needs_review", expected=expected, variants=unexpected,
                                  detail="与指定栏目标签不同；回查原页并按用户规则判断"))
    elif len(distribution) > 1:
        questions.append(dict(kind="label_variation", status="needs_review", variants=distribution,
                              detail="存在不同栏目标签，应核对目录图例/分类；少数标签不自动等于错误"))
    return dict(topic_profiles=profiles, label_distribution=distribution, label_missing=missing, questions=questions,
                coverage=dict(entry_records=len(entries), topic_header_records=len(topics), label_records=len(labelled)))


def compare_books(c, books):
    rows = {}
    coverage = []
    for f in c["files"]:
        report = check_document(books[f["id"]], f)
        coverage.append(report)
        if not report["passed"]:
            raise ValueError(f"{f['id']}尚未完成独立提取检查：" + "；".join(report["errors"]))
        rows[f["id"]] = refresh_records(books[f["id"]])
    results = [compare_rows(rows[r["left"]], rows[r["right"]], r) for r in c.get("relations", [])]
    audits = {f["id"]: audit_structure(rows[f["id"]], f.get("structure_checks")) for f in c["files"]}
    checklist = completion_checklist(c, rows, results, audits)
    return dict(coverage=coverage, relations=results, within_file=audits, checklist=checklist,
                note="仅为疑似差异。回查原PDF后在聊天中报告确认项与待核验项；定位仅用文件名和页码。")

def compare(c):
    return compare_books(c, {f["id"]: read_json(f["_json"]) for f in c["files"]})

def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("command", choices=["extract", "check", "selfcheck", "compare", "inspect", "render", "ocr"])
    p.add_argument("config")
    p.add_argument("--file")
    p.add_argument("--page", type=int)
    p.add_argument("--force", action="store_true")
    p.add_argument("--lang", default="chi_sim+eng")
    a = p.parse_args(argv)
    c = config(a.config)
    if a.file and a.file not in {f["id"] for f in c["files"]}:
        raise ValueError("未知文件id")
    if a.command == "extract":
        result = extract(c, a.file, a.force)
    elif a.command in {"check", "selfcheck"}:
        result = check(c)
    elif a.command == "compare":
        result = compare(c)
    else:
        import pymupdf
        if not a.file or not a.page:
            raise ValueError("需要--file和从1开始的PDF物理页码--page")
        f = next(f for f in c["files"] if f["id"] == a.file)
        with pymupdf.open(f["path"]) as doc:
            if not 1 <= a.page <= len(doc):
                raise ValueError("PDF物理页码越界")
            page = doc[a.page - 1]
            if a.command == "inspect":
                result = dict(pdf_page=a.page, size=list(page.rect), lines=pdf_lines(page), image_count=len(page.get_images()))
            elif a.command == "render":
                image = c["work_dir"] / f"{a.file}-p{a.page:04d}.png"
                image.parent.mkdir(parents=True, exist_ok=True)
                page.get_pixmap(matrix=pymupdf.Matrix(2, 2)).save(image)
                result = dict(image=str(image))
            else:
                tp = page.get_textpage_ocr(language=a.lang, dpi=200, full=True)
                result = dict(pdf_page=a.page, ocr=page.get_text(textpage=tp), note="对照原页后再更新本文件记录，不能借另一PDF猜字")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if isinstance(result, list) and any("error" in r or r.get("passed") is False for r in result):
        return 2
    return 0

if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(2)
