"""Prepare question-only packets, seal solving checkpoints and match later materials."""

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path
import re
from shutil import copyfile

from extract import digest, read_json, write_json

MODES = {"quick": "快速校对", "standard": "标准校对", "deep": "深度校对"}
ISOLATION = {"fresh": "仅接收题目材料的独立上下文", "staged": "同一会话按顺序读取", "exposed": "此前已接触答案或解析"}
OUTCOMES = {"unique", "multiple", "no_solution", "insufficient", "ambiguous", "open", "knowledge", "unclear"}
ROLE_NAMES = {"answer": "答案", "solution": "解析"}
PHASE_DONE = {"checked", "missing", "uncertain", "unreadable", "not_supplied", "not_applicable"}
BODY_FIELDS = {"set", "section", "number", "location", "kind", "stem", "options", "parts", "table",
               "shared", "figures", "recognition", "note", "batch_size"}
ANSWER_HEADING = re.compile(r"^\s*(?:#{1,6}\s+)?(?:【(?:参考答案|答案|解析|答案解析)】|"
                           r"(?:参考答案|答案与解析|答案解析)(?=\s|[:：]|$)|(?:答案|解析)\s*[:：])", re.M)
SECTION = re.compile(r"^\s*(?:#{1,6}\s+(.+)|([一二三四五六七八九十]+[、．.]\s*.+))\s*$")
QUESTION = re.compile(r"^\s*(?:#{1,6}\s+)?(?:第\s*(\d+)\s*题\s*[:：、．.]?|"
                      r"(\d+)[、．.]\s+(?=\S)|(\d+)[、．](?=\S))\s*")


def required(value, label):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"缺少{label}")
    return value


def key(row):
    return tuple(required(row.get(field), field).strip() for field in ("set", "section", "number"))


def checksum(value):
    payload = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return sha256(payload.encode("utf-8")).hexdigest()


def local_file(root, path):
    root = root.resolve()
    target = (root / path).resolve()
    if not target.is_relative_to(root) or not target.is_file():
        raise ValueError(f"资料路径不在工作目录内或文件不存在：{path}")
    return target


def stage_figure(record, base, target):
    from PIL import Image

    source = local_file(base, required(record.get("path"), "图像路径"))
    with Image.open(source) as image:
        image.load()
        pixels = image.convert("RGB")
        pixels.info.clear()
        pixels.save(target, format="PNG")
    return {"path": f"figures/{target.name}", "sha256": digest(target),
            "location": required(record.get("location"), "题图原稿位置")}


def register(task, intake):
    if (task / "roster.json").exists():
        raise ValueError("已登记。源稿或识别改变时，用新任务目录重做受影响题目。")
    data = read_json(intake)
    scope = required(data.get("scope"), "校对范围")
    mode = data.get("mode", "standard")
    if mode not in MODES:
        raise ValueError("未知校对模式")
    materials = data.get("materials", {})
    if any(type(materials.get(role)) is not bool for role in ROLE_NAMES):
        raise ValueError("materials 须说明是否提供答案与解析")
    shared = data.get("shared", {})
    entries = []
    seen = set()
    figures = task / "blind" / "figures"
    for ordinal, raw in enumerate(data["questions"], 1):
        if raw.keys() - BODY_FIELDS:
            raise ValueError("题目输入含未允许字段，答案解析必须另存")
        identity = key(raw)
        if identity in seen:
            raise ValueError(f"重复题目标识，请区分卷、栏目或题号：{identity}")
        seen.add(identity)
        stem = required(raw.get("stem"), "题干或知识段")
        location = required(raw.get("location"), "原稿位置")
        kind = required(raw.get("kind"), "题型")
        lists = {name: raw.get(name, {}) for name in ("options", "parts")}
        for mapping in lists.values():
            if not isinstance(mapping, dict) or any(not isinstance(v, str) for v in mapping.values()):
                raise ValueError("options 和 parts 须是标签到原文的映射")
        materials_text = [required(shared[name], "共享材料") for name in raw.get("shared", [])]
        table = raw.get("table", "")
        if not isinstance(table, str):
            raise ValueError("table 须为带行列关系的文本")
        content = [stem, table, *materials_text, *(v for m in lists.values() for v in m.values())]
        if any(ANSWER_HEADING.search(chunk) for chunk in content):
            raise ValueError(f"{location} 检出疑似答案解析标题，请先分离资料")
        recognition = raw.get("recognition")
        if recognition not in {"verified", "unclear"}:
            raise ValueError(f"{location} 须标记识别状态")
        if recognition == "unclear":
            required(raw.get("note"), "识别异常说明")
        uid = f"Q{ordinal:05}"
        images = []
        for index, record in enumerate(raw.get("figures", []), 1):
            figures.mkdir(parents=True, exist_ok=True)
            images.append(stage_figure(record, intake.parent, figures / f"{uid}-{index:02}.png"))
        blind = {"id": uid, "location": location, "kind": kind, "stem": stem, **lists, "table": table,
                 "shared": materials_text, "figures": images, "recognition": recognition}
        limit = raw.get("batch_size", 8)
        if type(limit) is not int or limit < 1:
            raise ValueError("batch_size 须为正整数")
        entries.append({"id": uid, "key": list(identity), "location": location, "kind": kind,
                        "note": raw.get("note", ""), "batch_size": limit})
        write_json(task / "blind" / f"{uid}.json", blind)
    if not entries and not data.get("gaps"):
        raise ValueError("没有题目、知识段或已登记缺口")
    roster = {"mode": mode, "scope": scope, "questions": entries, "materials": materials,
              "gaps": data.get("gaps", []), "sources": data.get("sources", []),
              "protected_files": data.get("protected_files", [])}
    write_json(task / "roster.json", roster)
    return roster


def read_blind(task, uid):
    if not isinstance(uid, str) or not re.fullmatch(r"Q\d{5,}", uid):
        raise ValueError("题目标识无效")
    row = read_json(task / "blind" / f"{uid}.json")
    for figure in row["figures"]:
        if digest(local_file(task / "blind", figure["path"])) != figure["sha256"]:
            raise ValueError(f"{uid} 的题图已改变")
    return row


def select(roster, ids):
    entries = [entry for entry in roster["questions"] if not ids or entry["id"] in ids]
    if ids and set(ids) != {row["id"] for row in entries}:
        raise ValueError("有未登记的题目标识")
    return entries


def pack(task, ids):
    result = []
    for item in select(read_json(task / "roster.json"), ids):
        row = read_blind(task, item["id"])
        result.append(dict(row, input_sha256=checksum(row)))
    return result


def solution_record(task, uid, blind=None):
    path = task / "solved" / f"{uid}.json"
    if not path.exists():
        return None
    blind = blind if blind is not None else read_blind(task, uid)
    row = read_json(path)
    if row["input_sha256"] != checksum(blind):
        raise ValueError(f"{uid} 的已登记独立结果与目前题包不一致")
    return row


def seal(task, rows):
    roster = read_json(task / "roster.json")
    ids = [row.get("id") for row in rows]
    if not ids or len(set(ids)) != len(ids):
        raise ValueError("封存批次为空或含重复题号")
    select(roster, ids)
    stored = []
    for row in rows:
        uid = row["id"]
        blind = read_blind(task, uid)
        if row.get("input_sha256") != checksum(blind):
            raise ValueError(f"{uid} 提交内容不对应本次纯题包")
        if row.get("isolation") not in ISOLATION or row.get("outcome") not in OUTCOMES:
            raise ValueError(f"{uid} 隔离状态或独立结论类型无效")
        if row.get("graph") not in {"checked", "none", "unclear"} or (
            (blind["figures"] or blind["table"]) and row["graph"] == "none"
        ):
            raise ValueError(f"{uid} 须登记题图核对状态")
        required(row.get("stem_check"), "题干成立性或知识审核")
        required(row.get("basis"), "数学依据或暂不能判断的原因")
        if row["outcome"] != "unclear":
            required(row.get("result"), "独立结论")
        if blind["recognition"] == "unclear" and row["outcome"] != "unclear":
            raise ValueError(f"{uid} 识别未确认，先处理识别疑点")
        if roster["mode"] == "deep" and row["outcome"] not in {"unclear", "knowledge"}:
            required(row.get("verification"), "深度模式的第二项核验")
        previous = solution_record(task, uid, blind)
        if previous is not None and previous != row:
            raise ValueError(f"{uid} 的独立记录已封存，后验变化写入复核记录")
        stored.append(row)
    for row in stored:
        write_json(task / "solved" / f"{row['id']}.json", row)


def match(task, role, candidates, ids):
    roster = read_json(task / "roster.json")
    if not roster["materials"][role]:
        raise ValueError(f"任务未登记有原{ROLE_NAMES[role]}")
    if role == "solution" and roster["mode"] == "quick":
        raise ValueError("快速模式不读取原解析")
    items = select(roster, ids)
    assessments = load_review(task)
    for item in items:
        uid = item["id"]
        if solution_record(task, uid) is None:
            raise ValueError(f"{uid} 须先封存独立求解，或明确记录无法求解的原因")
        if role == "solution" and phase_state(task, roster, uid, assessments.get(uid, {}), "answer") == "pending":
            raise ValueError(f"{uid} 须先登记答案核验状态")
    groups = defaultdict(list)
    all_keys = {tuple(item["key"]) for item in roster["questions"]}
    orphans = []
    for candidate in read_json(candidates):
        identity = key(candidate)
        required(candidate.get("text"), "原材料内容")
        required(candidate.get("location"), "原材料位置")
        if identity in all_keys:
            groups[identity].append(candidate)
        else:
            orphans.append(candidate["location"])
    results = []
    for item in items:
        uid = item["id"]
        rows = groups[tuple(item["key"])]
        state = "candidate" if len(rows) == 1 else "missing" if not rows else "ambiguous"
        result = {"id": uid, "state": state, "candidates": rows}
        result["match_sha256"] = checksum(result)
        write_json(task / "matched" / role / f"{uid}.json", result)
        results.append(result)
    write_json(task / "matched" / f"{role}-unmatched.json", orphans)
    return {"items": results, "unmatched_locations": orphans}


def load_review(task):
    path = task / "review.json"
    return read_json(path) if path.exists() else {}


def phase_state(task, roster, uid, review, role):
    if not roster["materials"][role]:
        return "not_supplied"
    if role == "solution" and roster["mode"] == "quick":
        return "skipped"
    result = review.get(role, "pending")
    if result not in PHASE_DONE | {"pending"} or result == "not_supplied":
        raise ValueError(f"{uid} 的原{ROLE_NAMES[role]}核验状态无效")
    if result == "checked":
        path = task / "matched" / role / f"{uid}.json"
        match_record = read_json(path) if path.exists() else {}
        seal = match_record.pop("match_sha256", None)
        if (match_record.get("state") != "candidate" or seal != checksum(match_record)
                or review.get(f"{role}_sha256") != seal):
            raise ValueError(f"{uid} 的原{ROLE_NAMES[role]}未唯一配对、配对已变或缺复核凭据")
    elif result != "pending":
        required(review.get(f"{role}_note"), f"{ROLE_NAMES[role]}缺口或不适用依据")
    return result


def progress(task):
    roster = read_json(task / "roster.json")
    review = load_review(task)
    todo = []
    for item in roster["questions"]:
        uid = item["id"]
        if solution_record(task, uid) is None:
            todo.append(item)
    batches = []
    for item in todo:
        if not batches or len(batches[-1]) >= min([item["batch_size"], *(
            part["batch_size"] for part in batches[-1]
        )]):
            batches.append([])
        batches[-1].append(item)
    return {"registered": len(roster["questions"]), "sealed": len(roster["questions"]) - len(todo),
            "solution_batches": [[item["id"] for item in batch] for batch in batches],
            "review_status": dict(Counter(row.get("linkage", "pending") for row in review.values()))}


def suggest(workspace, set_name, first_section):
    """Find conservative numbered anchors. A reviewer still owns page/formula/figure coverage."""
    output = []
    unassigned = []
    for source in read_json(workspace / "manifest.json")["sources"]:
        section = first_section
        current = None
        for batch in source["batches"]:
            for unit in read_json(workspace / batch["path"])["units"]:
                loc = f"{source['name']} · {unit['location']}"
                if unit["mode"] != "text":
                    unassigned.append({"location": loc, "reason": "原页图文或文件访问需补核"})
                for index, line in enumerate(unit["text"].splitlines(), 1):
                    heading = SECTION.fullmatch(line)
                    if ANSWER_HEADING.match(line):
                        raise ValueError(f"{loc} 检出疑似答案段。只对已拆分的题干范围生成候选。")
                    boundary = QUESTION.match(line)
                    here = f"{loc} · 提取行{index}"
                    if boundary:
                        number = next(part for part in boundary.groups() if part)
                        current = {"set": set_name, "section": section, "number": number,
                                   "location": here, "stem": line[boundary.end():], "end": here}
                        output.append(current)
                    elif heading:
                        section = next(part for part in heading.groups() if part).strip()
                        current = None
                    elif line.strip() and current:
                        current["stem"] += "\n" + line
                        current["end"] = here
                    elif line.strip():
                        unassigned.append({"location": here, "reason": "未归入题目，检查共享材料或知识段"})
    counts = Counter(key(row) for row in output)
    return {"candidates": output, "duplicate_keys": [k for k, n in counts.items() if n > 1],
            "uncertain_regions": unassigned}


def crop(page, coordinates, output):
    from PIL import Image

    if output.resolve() == page.resolve() or output.suffix.lower() != ".png":
        raise ValueError("题图裁切须写入独立 PNG 文件")
    with Image.open(page) as image:
        left, top, right, bottom = coordinates
        if not (0 <= left < right <= image.width and 0 <= top < bottom <= image.height):
            raise ValueError("裁切范围超出原页")
        output.parent.mkdir(parents=True, exist_ok=True)
        image.crop(coordinates).save(output, format="PNG")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("register", "pack", "seal", "match", "status", "suggest"):
        command = sub.add_parser(name)
        command.add_argument("workspace", type=Path)
        if name in {"register", "seal", "match"}:
            command.add_argument("input", type=Path)
        if name in {"pack", "match"}:
            command.add_argument("--ids", nargs="+")
        if name == "match":
            command.add_argument("--role", choices=ROLE_NAMES, required=True)
        if name == "suggest":
            command.add_argument("--set", required=True)
            command.add_argument("--section", default="未标栏目")
    clip = sub.add_parser("crop")
    clip.add_argument("page", type=Path)
    clip.add_argument("output", type=Path)
    clip.add_argument("coordinates", nargs=4, type=int)
    args = parser.parse_args()
    try:
        if args.command == "crop":
            crop(args.page, tuple(args.coordinates), args.output)
            return
        task = args.workspace
        if args.command == "register":
            data = register(task, args.input)
            result = {"registered": len(data["questions"]), "gaps": len(data["gaps"])}
        elif args.command == "pack":
            result = pack(task, args.ids)
        elif args.command == "seal":
            seal(task, read_json(args.input))
            result = {"status": "sealed"}
        elif args.command == "match":
            result = match(task, args.role, args.input, args.ids)
        elif args.command == "suggest":
            result = suggest(task, args.set, args.section)
        else:
            result = progress(task)
        print(json.dumps(result, ensure_ascii=False, indent=2))
    except (ValueError, OSError, KeyError, TypeError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
