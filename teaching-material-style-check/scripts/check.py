"""Pinned tasks, batch checkpoints, conservative comparisons, and review gates."""
from pathlib import Path
import re

from core import (
    CHECKS, COVERAGE, OUTCOMES, SCOPED, array, checks, digest, ident, location_label,
    locator, lock, obj, record, require, scope, sources_index, timestamp, unique,
    unit_key, validate_tree, verify_files, word, write,
)
from extract import extract, inspect
from reference import book_path, date_value, effective_reference, load_ref, matches, project, select_rule


def task_path(root, book_id, task_id):
    return book_path(root, book_id) / "tasks" / ident(task_id)


def load_task(root, book_id, task_id, *, for_report=False):
    directory = task_path(root, book_id, task_id)
    task = record(directory / "task.json")
    require(task["book_id"] == book_id and task["task_id"] == task_id, "任务标识损坏")
    primary = load_ref(root, book_id, task["revision"])
    require(digest(primary) == task["reference_hash"], "任务绑定的样稿基准已损坏")
    rules, sample_sources = effective_reference(root, primary)
    if not for_report:
        verify_files([s for s in [*task["sources"], *sample_sources.values()] if s.get("units")])
    return directory, task, primary, rules, sample_sources


def start(root, book_id, task_id, paths, *, selected, batch_size, revision, day, range_spec=None, plan=None):
    project(root, book_id)
    directory = task_path(root, book_id, task_id)
    primary = load_ref(root, book_id, revision)
    require(1 <= batch_size <= 100, "批次大小必须在 1～100")
    day = date_value(day)
    docs = list(sources_index([inspect(path) for path in paths]).values())
    require(docs, "请提供正式稿件")
    rules, sample_sources = effective_reference(root, primary)
    verify_files([s for s in sample_sources.values() if s.get("units")])
    sources = sources_index(docs)
    requests = obj(range_spec or {}, "范围")
    require(requests.keys() <= sources.keys(), "范围含未知文件 ID")
    selected_units = []
    for src in docs:
        source_id = src["source_id"]
        units = requests.get(source_id, list(range(1, (src.get("units") or 0) + 1)))
        array(units, "页码")
        require(len(set(units)) == len(units) and all(type(u) is int and 1 <= u <= (src["units"] or 0)
                                                    for u in units), "超出稿件范围或页码重复")
        require(units or source_id not in requests, "指定范围不能为空")
        selected_units.extend([[source_id, u] for u in sorted(units)])
    if plan is not None:
        groups = array(plan, "批次计划")
        require(all(isinstance(g, list) and g for g in groups)
                and [row for group in groups for row in group] == selected_units,
                "批次计划必须按文件与页码顺序恰好覆盖任务范围")
    else:
        groups = [selected_units[i:i+batch_size] for i in range(0, len(selected_units), batch_size)]
    groups = [{"batch_id": f"b-{i:04d}", "units": group} for i, group in enumerate(groups, 1)]
    data = {"book_id": book_id, "task_id": task_id, "book_name": primary["book_name"],
            "revision": primary["revision"], "reference_hash": digest(primary),
            "checks": checks(selected), "sources": docs, "batches": groups,
            "day": day, "created_at": timestamp()}
    with lock(directory / ".lock"):
        require(not (directory / "task.json").exists(), "任务 ID 已使用")
        write(directory / "task.json", data)
    return data


def batch_info(task, batch_id):
    return unique(task["batches"], "batch_id")[batch_id]


def key_set(units):
    return {unit_key(src, page) for src, page in units}


def extract_batch(directory, task, batch_id):
    batch = batch_info(task, batch_id)
    sources = sources_index(task["sources"])
    groups = {}
    for src, unit in batch["units"]:
        groups.setdefault(src, []).append(unit)
    path = directory / "extraction" / f"{batch_id}.json"
    results = []
    for src, units in groups.items():
        source = sources[src]
        try:
            results.append(extract(source, units))
        except (OSError, ValueError, ImportError, RuntimeError) as exc:
            results.append({"source": source,
                            "units": [{"unit": u, "status": "failed", "reason": str(exc)} for u in units]})
    write(path, {"task_hash": digest(task), "batch_id": batch_id, "sources": results})
    return path


def compute_violation(rule, observation):
    value, expected, operator = observation.get("value"), rule["expected"], rule["op"]
    if value is None:
        return None
    if operator == "equals":
        return not same(value, expected)
    if operator == "one_of":
        return not any(same(value, item) for item in expected)
    if operator == "pattern":
        return re.fullmatch(expected, value) is None if isinstance(value, str) else None
    if operator == "tolerance":
        return abs(value - expected) > rule["tolerance"] if type(value) in (int, float) else None
    if operator == "number_start":
        return value != expected if type(value) is int else None
    if not isinstance(value, list):
        return None
    if operator == "required":
        return any(item not in value for item in expected)
    if operator == "unexpected":
        return any(item not in expected for item in value)
    if operator == "unique":
        return len({digest(item) for item in value}) != len(value)
    if operator == "relative_order":
        require(len(set(expected)) == len(expected), "样稿相对顺序应使用唯一的功能槽位")
        positions = [expected.index(item) for item in value if item in expected]
        return positions != sorted(positions)
    if operator == "number_step":
        if len(value) != 2 or not all(type(item) is int for item in value):
            return None
        return value[1] - value[0] != expected
    return None


def same(left, right):
    return digest(left) == digest(right)


def validate_observation(obs, elements, codes, sources, selection):
    require(obs.get("check") in codes and word(obs.get("field")), "观察项超出核对项目或缺少 field")
    require(obs.get("element_id") in elements, "观察项引用未知元素")
    require("value" in obs and word(obs.get("actual")), "观察项须记录原文或实际体例及 value")
    require(obs.get("confidence") in {"high", "medium", "low"}, "观察项可靠性无效")
    require(word(obs.get("basis")), "观察项须说明同类匹配依据")
    require(type(obs.get("ambiguous")) is bool, "观察项须记录匹配有无歧义")
    for loc in array(obs.get("related", []), "关联定位"):
        locator(loc, sources, selection)


def evaluate(obs, element, rules):
    code, field, context = obs["check"], obs["field"], element["scope"]
    rule = select_rule(rules, code, field, context)
    evidence = rule["evidence"] if rule else []
    mapping = {"manuscript_element_id": element["element_id"],
               "sample_element_ids": list(dict.fromkeys(e["element_id"] for e in evidence if "element_id" in e)),
               "rule_id": rule["rule_id"] if rule else None, "origin": rule["origin"] if rule else None,
               "origin_revision": rule["origin_revision"] if rule else None,
               "basis": obs["basis"], "scope": context,
               "confidence": obs["confidence"], "ambiguous": obs["ambiguous"]}
    if rule is None or rule["status"] == "uncovered" or rule["type"] == "unknown":
        return "uncovered", mapping, None
    if rule["type"] == "variable":
        return "not_applicable", mapping, None
    if any(matches(ex["scope"], context) and ("value" not in ex or same(ex["value"], obs["value"]))
           for ex in rule["exceptions"]):
        return "checked", mapping, None
    partial = (code in SCOPED and obs.get("complete_scope") is not True
               or rule["op"] == "number_start" and obs.get("complete_scope") is not True)
    if partial:
        return "needs_review", mapping, None
    if rule["op"] == "number_step":
        # A pair is valid only after reviewing the immediate predecessor and no reset.
        if (obs.get("adjacent_same_scope") is not True or not obs.get("related")
                or not word(obs.get("continuity_basis"))):
            return "needs_review", mapping, None
    if rule["op"] == "number_start" and not word(obs.get("reset_basis")):
        return "needs_review", mapping, None
    exact_visual = (code in {"V01", "V02", "V03", "V05"}
                    and (field in {"font", "font_size", "color", "size_pt", "font_name", "rgb"}
                         or rule["op"] == "tolerance" or rule.get("property_class") == "exact"))
    if exact_visual and obs.get("property_basis") not in {"document", "verified_render_attributes"}:
        return "needs_review", mapping, None
    violates = compute_violation(rule, obs)
    strong = (rule["status"] == "confirmed" and code != "C04"
              and element["confidence"] == obs["confidence"] == "high" and not obs["ambiguous"])
    if rule["status"] == "conflicting":
        if violates is not True and obs.get("report_uncertainty") is not True:
            return "uncovered", mapping, None
        violates = True
    if violates is not True:
        if violates is None or obs["confidence"] == "low" or obs["ambiguous"]:
            return "needs_review", mapping, None
        return "checked", mapping, None
    candidate = {
        "candidate_id": "d-" + digest([mapping["origin"], mapping["rule_id"], code, field,
                                       element["loc"], obs["value"], obs.get("related", [])])[:24],
        "check": code, "field": field, "rule_status": rule["status"], "mapping": mapping,
        "loc": element["loc"], "related": obs.get("related", []), "evidence": evidence,
        "standard": rule["description"], "actual": obs["actual"], "eligible": strong,
        "comparison": {"op": rule["op"], "expected": rule["expected"], "value": obs["value"]},
    }
    return "needs_review", mapping, candidate


def check_batch(directory, task, rules, batch_id, draft, *, replace=False):
    info = batch_info(task, batch_id)
    task_hash = digest(task)
    raw = record(directory / "extraction" / f"{batch_id}.json")
    require(raw["task_hash"] == task_hash and raw["batch_id"] == batch_id, "提取数据不属于该任务批次")
    extraction_hash = digest(raw)
    require(draft.get("extraction_hash", extraction_hash) == extraction_hash, "批次草稿引用的提取结果已更新")
    own = key_set(info["units"])
    raw_units = {unit_key(row["source"]["source_id"], unit["unit"]): unit
                 for row in raw["sources"] for unit in row["units"]}
    require(set(raw_units) == own, "提取文件的页码清单不完整")
    selection = key_set([unit for batch in task["batches"] for unit in batch["units"]])
    sources = sources_index(task["sources"])
    elements = validate_tree(draft.get("elements", []), sources, selected=selection)
    element_index = unique(elements, "element_id")
    observations = unique(draft.get("observations", []), "observation_id")
    mapping = []
    matrix = {}
    candidates = {}
    for obs in observations.values():
        validate_observation(obs, element_index, task["checks"], sources, selection)
        element = element_index[obs["element_id"]]
        loc = element["loc"]
        unit = unit_key(loc["source_id"], loc["unit"])
        require(unit in own, "观察项锚点必须属于当前批次，关联位置可跨批")
        status, match, difference = evaluate(obs, element, rules)
        mapping.append({"observation_id": obs["observation_id"], **match})
        matrix.setdefault((unit, obs["check"]), []).append({"observation_id": obs["observation_id"],
                                                            "state": status,
                                                            "candidate_id": difference["candidate_id"] if difference else None})
        if difference:
            candidates[difference["candidate_id"]] = difference

    # Independent inventory is keyed by every planned unit and check, including zero observations.
    require(word(draft.get("context")), "请记录章节、续排、编号边界及阅读顺序")
    audit = {}
    for page in array(draft.get("audit"), "独立页面回查"):
        loc = obj(page.get("loc"), "页面定位")
        locator(loc, sources, own)
        unit = unit_key(loc["source_id"], loc["unit"])
        require(unit not in audit, f"重复的页面回查 {unit}")
        require(page.get("page_state") in {"reviewed", "blank", "failed", "pending"}
                and word(page.get("page_note")), "请记录逐页回查结果和原因")
        ready = page["page_state"] in {"reviewed", "blank"}
        if ready:
            require(word(page.get("method")) and page.get("reading_order_checked") is True,
                    "完成页面回查必须说明回源方式及确认阅读顺序")
            if raw_units[unit]["status"] != "text":
                require(page.get("visual_checked") is True, "无可信文本时须回查原页图像")
        statuses = obj(page.get("checks"), "页面覆盖矩阵")
        require(set(statuses) == set(task["checks"]), "页面覆盖矩阵须列出全部选中的核对项目")
        for code, entry in statuses.items():
            obj(entry, "项目覆盖")
            state = entry.get("state")
            require(state in COVERAGE and word(entry.get("reason")), "核对项目须注明状态和依据")
            has_standard = any(r["check"] == code and r["status"] in {"confirmed", "inferred"}
                               and r["type"] in {"fixed", "conditional"} for r in rules)
            if state == "checked":
                require(ready and has_standard, "页面未回查或缺少样稿规则，不能标为已核对")
                usable = any(x["state"] in {"checked", "needs_review"} for x in matrix.get((unit, code), [])
                             if x["candidate_id"] or x["state"] == "checked")
                if not usable:
                    contexts = array(entry.get("manual_scopes", []), "人工核对对象")
                    require(contexts and all(manual_scope_verified(c, rules, code) for c in contexts),
                            "已核对项目缺少可用观察或明确人工核对对象")
            unresolved = [x for x in matrix.get((unit, code), [])
                          if x["state"] in {"pending", "failed", "uncovered", "needs_review"}
                          and x["candidate_id"] is None]
            if state == "checked" and unresolved:
                require(word(entry.get("resolved_observations")) and entry.get("manual_scopes"),
                        "有未解决的观察项，须补查并记录具体适用对象或标为待复核")
                require(all(manual_scope_verified(c, rules, code) for c in entry["manual_scopes"]),
                        "补查对象缺少适用规则")
            if not ready:
                require(state in {"pending", "failed", "needs_review"}, "页面无法回查时不能声明完成或不适用")
        audit[unit] = page
    require(own == audit.keys(), "独立回查须覆盖每个计划页或 Word 结构块组")

    data = {"task_hash": task_hash, "batch_id": batch_id, "extraction_hash": extraction_hash,
            "context": draft["context"], "elements": elements, "observations": list(observations.values()),
            "mapping": mapping, "audit": audit, "candidates": list(candidates.values()),
            "object_coverage": [{"unit": unit, "check": code, **item}
                                for (unit, code), rows in matrix.items() for item in rows]}
    path = directory / "batches" / f"{batch_id}.json"
    with lock(directory / ".lock"):
        require(digest(record(directory / "extraction" / f"{batch_id}.json")) == extraction_hash,
                "提交期间提取结果已更新，请重新回查")
        if path.exists():
            old = record(path)
            content = {"schema_version": 1, **data}
            if old == content:
                return old
            require(replace, "批次已有检查点，复查后请明确替换该批次")
        write(path, data)
    return data


def manual_scope_verified(item, rules, code):
    obj(item, "人工核对对象")
    field = item.get("field")
    require(word(field) and word(item.get("evidence")), "人工核对对象须有 field 和原始依据")
    rule = select_rule(rules, code, field, scope(item.get("scope")))
    return bool(rule and rule["status"] in {"confirmed", "inferred"}
                and rule["type"] in {"fixed", "conditional"})


def collect(directory, task):
    batches, pending, candidates, audit = {}, [], {}, {}
    for info in task["batches"]:
        batch_id = info["batch_id"]
        path = directory / "batches" / f"{batch_id}.json"
        if not path.exists():
            pending.append(batch_id)
            continue
        data = record(path)
        require(data["task_hash"] == digest(task) and data["batch_id"] == batch_id,
                f"无效的批次检查点 {batch_id}")
        raw = record(directory / "extraction" / f"{batch_id}.json")
        require(data["extraction_hash"] == digest(raw), f"提取结果已更新，请重新核对批次 {batch_id}")
        require(key_set(info["units"]) == data["audit"].keys(), f"检查点覆盖不完整 {batch_id}")
        batches[batch_id] = digest(data)
        audit.update(data["audit"])
        for candidate in data["candidates"]:
            code = candidate["candidate_id"]
            require(code not in candidates or candidates[code] == candidate, f"差异 ID 冲突 {code}")
            candidates[code] = candidate
    return {"batch_hashes": batches, "pending_batches": pending,
            "candidates": candidates, "audit": audit}


def review(directory, task, primary, sample_sources, draft):
    path = directory / "verification.json"
    with lock(directory / ".lock"):
        state = collect(directory, task)
        sources = sources_index(task["sources"])
        selected = key_set([unit for batch in task["batches"] for unit in batch["units"]])
        decisions = unique(draft.get("decisions"), "candidate_id")
        require(decisions.keys() == state["candidates"].keys(), "全部初步差异须逐条二次复核")
        require(draft.get("batch_hashes") == state["batch_hashes"], "复核基于旧批次，请重新取得候选")
        pending = state["pending_batches"] or any(
            page["page_state"] == "pending" or any(item["state"] == "pending" for item in page["checks"].values())
            for page in state["audit"].values())
        require(not pending or word(draft.get("partial_reason")),
                "有缺失批次或待处理页面、项目，请继续处理，或说明不能完成的具体原因")
        for candidate_id, decision in decisions.items():
            c = state["candidates"][candidate_id]
            require(decision.get("outcome") in OUTCOMES and word(decision.get("reason")),
                    f"复核须写明结论和事实依据 {candidate_id}")
            require(type(decision.get("sample_reopened")) is bool and
                    type(decision.get("manuscript_reopened")) is bool and
                    word(decision.get("checks_note")),
                    "二次复核须说明回查两侧情况，以及匹配、例外、跨页、视觉及重复检查")
            if decision["outcome"] == "confirmed_difference":
                require(c["eligible"] and decision["sample_reopened"] and decision["manuscript_reopened"],
                        f"规则、匹配或回查证据不足，不能确认差异 {candidate_id}")
                page = state["audit"][unit_key(c["loc"]["source_id"], c["loc"]["unit"])]
                require(page["page_state"] == "reviewed", "未完成回页不能确认差异")
            if decision["outcome"] in {"false_positive", "allowed_variation"}:
                require(decision["manuscript_reopened"], "排除差异须回查正式稿件")
            crops = decision.get("crops")
            if crops:
                require(c["check"][0] in "VG", "仅视觉项目使用并排截图")
                ref = locator(crops["sample"], sample_sources)
                act = locator(crops["manuscript"], sources, selected)
                require("bbox" in ref and "bbox" in act, "原始局部截图须提供坐标范围")
                require(any((ref["source_id"], ref["unit"]) == (e["source_id"], e["unit"])
                            for e in c["evidence"]), "样稿截图必须对应候选依据")
                require(any((act["source_id"], act["unit"]) == (e["source_id"], e["unit"])
                            for e in [c["loc"], *c["related"]]), "稿件截图必须对应候选位置")
        report_rows = []
        for candidate_id, c in state["candidates"].items():
            item = decisions[candidate_id]
            if item["outcome"] in {"confirmed_difference", "needs_confirmation", "insufficient_evidence"}:
                report_rows.append({"candidate": c, "review": item})
        order = {s["source_id"]: i for i, s in enumerate(task["sources"])}
        def sortkey(row):
            loc = row["candidate"]["loc"]
            return (order[loc["source_id"]], loc["unit"], loc.get("block", 0),
                    loc.get("bbox", [0, 0])[1], loc.get("bbox", [0])[0], row["candidate"]["check"])
        report_rows.sort(key=sortkey)
        snapshot = {
            "task_hash": digest(task), "batch_hashes": state["batch_hashes"],
            "pending_batches": state["pending_batches"], "partial_reason": draft.get("partial_reason"),
            "decisions": list(decisions.values()), "report_rows": report_rows,
            "coverage": summaries(task, state, decisions),
            "sample_sources": list(sample_sources.values()), "reference_note": primary["note"],
            "sample_coverage": primary["coverage"],
        }
        snapshot["seal"] = digest(snapshot)
        write(path, snapshot)
        return snapshot


def summaries(task, state, decisions=None):
    decisions = decisions or {}
    counts = {status: 0 for status in sorted(COVERAGE)}
    code_counts = {code: dict(counts) for code in task["checks"]}
    detail = []
    handled = set()
    page_counts = {"selected_page_units": 0, "reviewed_page_units": 0,
                   "selected_word_groups": 0, "reviewed_word_groups": 0, "blank_units": 0}
    sources = sources_index(task["sources"])
    issue_by_cell = {}
    for c in state["candidates"].values():
        if c["candidate_id"] not in decisions or decisions[c["candidate_id"]]["outcome"] in {
                "needs_confirmation", "insufficient_evidence"}:
            loc = c["loc"]
            issue_by_cell[unit_key(loc["source_id"], loc["unit"]), c["check"]] = True
    for batch in task["batches"]:
        for source_id, unit in batch["units"]:
            uid = unit_key(source_id, unit)
            page = state["audit"].get(uid)
            suffix = "word_groups" if sources[source_id]["kind"] == "docx" else "page_units"
            page_counts["selected_" + suffix] += 1
            if page and page["page_state"] in {"reviewed", "blank"}:
                page_counts["reviewed_" + suffix] += 1
                if page["page_state"] == "blank":
                    page_counts["blank_units"] += 1
            loc = page["loc"] if page else {"source_id": source_id, "unit": unit, "detail": "未取得页面检查点"}
            if not page and suffix == "word_groups":
                loc["block"] = (unit - 1) * sources[source_id]["chunk"] + 1
            for code in task["checks"]:
                item = page["checks"][code] if page else {"state": "pending", "reason": "缺失批次"}
                status = item["state"]
                if (uid, code) in issue_by_cell and status in {"checked", "not_applicable"}:
                    status = "needs_review"
                counts[status] += 1
                code_counts[code][status] += 1
                if status == "checked":
                    handled.add(code)
                elif status != "not_applicable":
                    reason = ("存在未解决的候选差异" if status != item["state"] else item["reason"])
                    detail.append({"loc": loc, "check": code, "state": status, "reason": reason})
            if not page or page["page_state"] in {"failed", "pending"}:
                detail.append({"loc": loc, "check": None,
                               "state": "failed" if page and page["page_state"] == "failed" else "pending",
                               "reason": page["page_note"] if page else "缺失批次"})
    return {**page_counts, "matrix": counts, "by_check": code_counts, "limitations": detail,
            "executed_checks": sorted(handled),
            "unreadable_files": [{"name": s["name"], "reason": s.get("error", "没有可读取内容")}
                                 for s in task["sources"] if not s.get("units")]}
