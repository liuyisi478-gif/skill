"""Conservative, geometry-based joining of PDF text fragments with source provenance."""
from __future__ import annotations
import re


def parts(line):
    return line.get("fragments", [{k: line[k] for k in ("text", "bbox", "font", "size", "source_bbox") if k in line}])


def combine(a, b):
    merged = dict(a)
    fragments = parts(a) + parts(b)
    merged.update(text=a["text"] + b["text"], fragments=fragments,
                  bbox=[min(a["bbox"][0], b["bbox"][0]), min(a["bbox"][1], b["bbox"][1]),
                        max(a["bbox"][2], b["bbox"][2]), max(a["bbox"][3], b["bbox"][3])],
                  font=";".join(sorted(set(a["font"].split(";")) | set(b["font"].split(";")))),
                  size=max(a["size"], b["size"]))
    hints = [x.get("layout_doubt", "") for x in (a, b) if x.get("layout_doubt")]
    if hints:
        merged["layout_doubt"] = ";".join(dict.fromkeys(hints))
    if a.get("unmerged_candidates") or b.get("unmerged_candidates"):
        merged["unmerged_candidates"] = a.get("unmerged_candidates", []) + b.get("unmerged_candidates", [])
    return merged


def same_lane(a, b, width, split):
    if split is None:
        return True
    # A fragment crossing the gutter is ambiguous; never attach another column to it.
    border = width * split
    lane = lambda x: 0 if x["bbox"][2] <= border else (1 if x["bbox"][0] >= border else -1)
    return lane(a) == lane(b) and lane(a) != -1


def compatible(a, b):
    if abs(a["size"] - b["size"]) > max(a["size"], b["size"]) * .15:
        return False
    numbers = lambda s: bool(re.fullmatch(r"\s*(?:第\s*)?\d+\s*(?:篇|课|节)?\s*", s))
    return bool(set(a["font"].split(";")) & set(b["font"].split(";"))) or numbers(a["text"]) or numbers(b["text"])


def heading_start(text):
    return bool(re.match(r"^\s*(?:第.{1,8}[篇编课节]|\d+\s*[.、])", text))


def assemble_lines(lines, width, settings=None, split=None):
    """Join only local fragments. Uncertain wraps stay separate and get a review hint.

    Horizontal joining is enabled by default; wrapped joining needs a number anchor
    or an explicitly configured continuation pattern. No glyph substitutions occur.
    """
    settings = settings or {}
    work = [dict(x) for x in lines]
    if settings.get("merge_fragments", True):
        work.sort(key=lambda x: ((x["bbox"][1] + x["bbox"][3]) / 2, x["bbox"][0]))
        changed = True
        while changed:
            changed = False
            for i, a in enumerate(work):
                choices = []
                for j, b in enumerate(work):
                    if i == j or b["bbox"][0] <= a["bbox"][0] or not same_lane(a, b, width, split):
                        continue
                    em = max(a["size"], b["size"])
                    gap = b["bbox"][0] - a["bbox"][2]
                    cy = abs((a["bbox"][1] + a["bbox"][3] - b["bbox"][1] - b["bbox"][3]) / 2)
                    if -.15 * em <= gap <= settings.get("max_horizontal_gap_em", 1.5) * em and cy <= .35 * em and compatible(a, b):
                        if heading_start(b["text"]):
                            continue
                        number_pattern = settings.get("number_pattern")
                        if number_pattern and re.search(number_pattern, b["text"]) and not b["text"].strip().isdigit():
                            continue
                        choices.append((gap, j))
                if not choices:
                    continue
                choices.sort()
                if len(choices) > 1 and abs(choices[0][0] - choices[1][0]) < .1 * a["size"]:
                    a["layout_doubt"] = "同一位置存在多个相近文本块，未自动拼接"
                    continue
                j = choices[0][1]
                work[i] = combine(a, work[j])
                del work[j]
                changed = True
                break
    if settings.get("merge_wrapped"):
        work.sort(key=lambda x: (x["bbox"][1], x["bbox"][0]))
        removed = set()
        for i, first in enumerate(work):
            if i in removed:
                continue
            for _ in range(settings.get("max_wrap_lines", 3) - 1):
                candidates = []
                tail = parts(first)[-1]
                for j, nxt in enumerate(work):
                    if j == i or j in removed or not same_lane(first, nxt, width, split) or not compatible(first, nxt):
                        continue
                    em = first["size"]
                    dy = nxt["bbox"][1] - tail["bbox"][1]
                    gap = nxt["bbox"][1] - tail["bbox"][3]
                    if .65 * em <= dy <= 2.2 * em and -.15 * em <= gap <= settings.get("max_vertical_gap_em", .8) * em:
                        if abs(nxt["bbox"][0] - first["bbox"][0]) <= settings.get("max_wrap_indent_em", 2.5) * em:
                            if not heading_start(nxt["text"]):
                                candidates.append((j, nxt))
                if not candidates:
                    break
                number_pattern = settings.get("number_pattern")
                continuation = settings.get("continuation_pattern")
                anchored = bool(number_pattern and re.search(number_pattern, first["text"]))
                candidates = [(j, x) for j, x in candidates if not number_pattern or not re.search(number_pattern, x["text"])]
                if continuation:
                    candidates = [(j, x) for j, x in candidates if re.fullmatch(continuation, x["text"].strip())]
                if not candidates:
                    break
                if len(candidates) != 1 or not (anchored or continuation):
                    first["layout_doubt"] = "可能跨行但缺少唯一可靠的续行依据，需原页确认"
                    first["unmerged_candidates"] = [p for _, x in candidates for p in parts(x)]
                    break
                j, nxt = candidates[0]
                first = combine(first, nxt)
                work[i] = first
                removed.add(j)
        work = [x for i, x in enumerate(work) if i not in removed]
    return work
