"""Prepare resumable audit packets and expand compact page observations."""
import re
import unicodedata
from pathlib import Path

from check import batch_info, collect, extract_batch, key_set, summaries
from core import array, digest, lock, obj, record, require, unit_key, word, write
from reference import select_rule


def usable(rule):
    return rule["status"] in {"inferred", "confirmed"} and rule["type"] in {"fixed", "conditional"}


def search_form(text):
    # Width and whitespace help locate lines only. Keep actual comparison values separate.
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text))


def packet_path(directory, batch_id):
    return directory / "prepared" / f"{batch_id}.json"


def raw_batch(directory, task, batch_id):
    path = directory / "extraction" / f"{batch_id}.json"
    raw = record(path)
    require(raw["task_hash"] == digest(task) and raw["batch_id"] == batch_id,
            "提取结果与当前任务不符")
    actual = [(row["source"]["source_id"], unit["unit"])
              for row in raw["sources"] for unit in row["units"]]
    expected = batch_info(task, batch_id)["units"]
    require(len(actual) == len(expected) and key_set(actual) == key_set(expected),
            f"提取结果缺页或页码重复 {batch_id}")
    return raw


def make_packet(task, rules, raw):
    applicable = [r for r in rules if r["check"] in task["checks"] and usable(r)]
    titles = {}
    for rule in applicable:
        if rule["check"] == "C01" and rule["op"] == "equals" and word(rule["expected"]):
            titles.setdefault(search_form(rule["expected"]), []).append(rule)
    pages = []
    for row in raw["sources"]:
        source = row["source"]
        for unit in row["units"]:
            loc = {"source_id": source["source_id"], "unit": unit["unit"], "detail": "原页"}
            if source["kind"] == "docx":
                loc["block"] = (unit["unit"] - 1) * source["chunk"] + 1
            page = {"loc": loc, "name": source["name"], "status": unit["status"],
                    "reason": unit.get("reason"), "suggestions": []}
            if source["kind"] == "pdf":
                page["text"] = unit.get("raw", "")
            if source["kind"] == "docx":
                page["blocks"] = [
                    {"block": b["block"], "kind": b["kind"], "text": b.get("raw")}
                    for b in unit.get("blocks", [])]
            if source["kind"] == "pdf" and unit["status"] == "text":
                for number, line in enumerate(page["text"].splitlines(), 1):
                    for rule in titles.get(search_form(line), []):
                        anchor = {**loc, "detail": f"栏目候选，文字层第{number}行"}
                        sid = "h-" + digest([anchor, rule["origin"], rule["rule_id"]])[:24]
                        actual = line.strip()
                        page["suggestions"].append({
                            "id": sid, "loc": anchor, "rule_id": rule["rule_id"], "check": rule["check"],
                            "field": rule["field"], "scope": rule["scope"], "raw": actual,
                            "expected": rule["expected"], "literal_match": actual == rule["expected"],
                        })
            pages.append(page)
    return {"task_hash": digest(task), "batch_id": raw["batch_id"], "extraction_hash": digest(raw),
            "checks": task["checks"], "pages": pages}


def prepare(directory, task, rules, batch_ids=()):
    """Keep checkpoints intact and regenerate working packets from pinned extractions."""
    with lock(directory / ".lock"):
        state = collect(directory, task)
        unfinished = []
        for info in task["batches"]:
            if info["batch_id"] not in state["batch_hashes"]:
                continue
            if any(page_pending(state["audit"][unit_key(src, unit)]) for src, unit in info["units"]):
                unfinished.append(info["batch_id"])
        requested = list(dict.fromkeys(batch_ids)) if batch_ids else [
            *state["pending_batches"], *unfinished]
        for batch_id in requested:
            batch_info(task, batch_id)
        packets = []
        for batch_id in requested:
            path = directory / "extraction" / f"{batch_id}.json"
            existing = path.exists()
            if not existing:
                extract_batch(directory, task, batch_id)
            raw = raw_batch(directory, task, batch_id)
            packet = make_packet(task, rules, raw)
            target = packet_path(directory, batch_id)
            write(target, packet)
            draft = target.with_name(f"{batch_id}-draft-{packet['extraction_hash'][:12]}.json")
            if not draft.exists():
                write(draft, {"extraction_hash": packet["extraction_hash"], "context": "",
                              "pages": [{**page["loc"], "state": "pending", "note": "尚未回查"}
                                        for page in packet["pages"]]})
            packets.append({"batch": batch_id, "packet": str(target), "reused_extraction": existing,
                            "draft": str(draft), "has_checkpoint": batch_id in state["batch_hashes"],
                            "pages": len(packet["pages"]),
                            "visual_or_failed": sum(p["status"] != "text" for p in packet["pages"]),
                            "title_suggestions": sum(len(p["suggestions"]) for p in packet["pages"])})
        coverage = summaries(task, state)
        result = {
            "revision": task["revision"], "pending_batches": state["pending_batches"],
            "submitted_batches": len(state["batch_hashes"]), "selected_pages": coverage["selected_page_units"],
            "reviewed_pages": coverage["reviewed_page_units"],
            "selected_word_groups": coverage["selected_word_groups"],
            "reviewed_word_groups": coverage["reviewed_word_groups"],
            "coverage": coverage["matrix"], "unreadable_files": coverage["unreadable_files"],
            "candidate_count": len(state["candidates"]), "packets": packets,
            "rule_counts": {
                code: {status: sum(r["check"] == code and r["status"] == status and usable(r) for r in rules)
                       for status in ("confirmed", "inferred")}
                for code in task["checks"]},
        }
        if state["pending_batches"] or unfinished:
            return {**result, "next": "check-batch", "batches_with_pending_items": unfinished}
        snapshot = directory / "verification.json"
        if snapshot.exists():
            verification = record(snapshot)
            if verification["batch_hashes"] == state["batch_hashes"]:
                last_report = directory / "last-report.json"
                if last_report.exists():
                    saved = record(last_report)
                    if saved.get("verification_seal") == verification["seal"] and Path(saved["path"]).is_file():
                        return {**result, "next": "done", "report": saved["path"]}
                return {**result, "next": "report"}
        draft = directory / "prepared" / ("review-" + digest(state["batch_hashes"])[:16] + ".json")
        if not draft.exists():
            write(draft, {"batch_hashes": state["batch_hashes"],
                          "candidates": list(state["candidates"].values()),
                          "decisions": [{"candidate_id": cid, "outcome": None, "reason": "",
                                         "sample_reopened": False, "manuscript_reopened": False,
                                         "checks_note": ""} for cid in state["candidates"]]})
        return {**result, "next": "review", "review_draft": str(draft)}


def page_pending(page):
    return page["page_state"] == "pending" or any(
        entry["state"] == "pending" for entry in page["checks"].values())


def compact_draft(directory, task, rules, batch_id, draft):
    raw = raw_batch(directory, task, batch_id)
    packet = make_packet(task, rules, raw)
    require(draft.get("extraction_hash") == packet["extraction_hash"],
            "页面记录基于旧提取，请重新取得批次工作单")
    pages = {unit_key(p["loc"]["source_id"], p["loc"]["unit"]): p for p in packet["pages"]}
    audits, elements, observations = {}, [], []
    supported = {r["check"] for r in rules if usable(r)}
    for page in array(draft.get("pages"), "逐页核对"):
        obj(page, "简式页面")
        pid = unit_key(page.get("source_id"), page.get("unit"))
        require(pid in pages and pid not in audits, f"实际页不在批次内或重复 {pid}")
        prepared = pages[pid]
        state, note = page.get("state"), page.get("note")
        ready = state in {"reviewed", "blank"}
        suggestions = {h["id"]: h for h in prepared["suggestions"]}
        recorded = []
        for item in array(page.get("accept", []), "已回查的栏目定位"):
            data = {"id": item} if isinstance(item, str) else obj(item, "栏目定位")
            hit_id = data.get("id")
            require(ready and hit_id in suggestions, "只能在已回查的同页采纳栏目定位")
            hit = suggestions[hit_id]
            require(hit["literal_match"] or word(data.get("actual")),
                    "检索值存在规范化变化，请填写原页实见标题 actual")
            actual = data.get("actual", hit["raw"])
            recorded.append({
                "check": hit["check"], "field": hit["field"], "scope": data.get("scope", hit["scope"]),
                "actual": actual, "value": actual,
                "detail": data.get("detail", hit["loc"]["detail"]),
                "basis": "回查原页栏目角色与样稿适用范围",
            })
        recorded.extend(array(page.get("observations", []), "补录观察"))
        checked = array(page.get("checked", []), "已核对项目")
        overrides = obj(page.get("checks", {}), "单页覆盖状态")
        require((set(checked) | overrides.keys()) <= set(task["checks"]), "页面项目超出本次范围")
        require(not (set(checked) & overrides.keys()), "同一项目只能填写一次覆盖状态")
        loc = {**prepared["loc"]}
        if "printed_page" in page:
            loc["printed_page"] = page["printed_page"]
        checks = {
            code: {"state": ("checked" if code in checked else "failed" if state == "failed"
                             else "uncovered" if ready and code not in supported else "pending"),
                   "reason": (note if code in checked or state == "failed"
                              else "样稿缺少可用规则" if ready and code not in supported
                              else "此项目尚待逐页核对或说明适用性")}
            for code in task["checks"]
        }
        checks.update(overrides)
        audits[pid] = {"loc": loc, "page_state": state, "page_note": note,
                       "method": page.get("method"), "reading_order_checked": page.get("reading_order_checked"),
                       "visual_checked": page.get("visual_checked"), "checks": checks}
        require(ready or not recorded, "未回查的页面不能提交观察")
        for item in recorded:
            obj(item, "观察项")
            require(word(item.get("actual")) and word(item.get("detail")) and word(item.get("basis")),
                    "观察须提供原文、位置及匹配依据")
            require("value" in item, "观察须记录用于比较的值，无法确认时填 null")
            check, field, context = item.get("check"), item.get("field"), obj(item.get("scope"), "观察范围")
            require(check in task["checks"] and word(field), "观察不在本次核对范围或缺少 field")
            anchor = {**loc, "detail": item["detail"]}
            anchor.update({k: item[k] for k in ("bbox", "block") if k in item})
            element_id = "e-" + digest([anchor, check, field, context, item["actual"]])[:24]
            confidence = item.get("confidence", "medium")
            elements.append({"element_id": element_id, "kind": item.get("kind", "feature"),
                             "loc": anchor, "raw": item["actual"], "scope": context,
                             "method": page.get("method"), "confidence": confidence})
            rule = select_rule(rules, check, field, context)
            value = item.get("value")
            observations.append({
                **item, "observation_id": "o-" + element_id[2:], "element_id": element_id,
                "value": value, "confidence": confidence,
                "ambiguous": item.get("ambiguous", rule is None or rule["status"] == "conflicting"),
            })
    require(pages.keys() == audits.keys(), "简式批次须填写每个计划原页，未完成时使用 pending")
    return {"context": draft.get("context"), "extraction_hash": packet["extraction_hash"],
            "elements": elements, "observations": observations, "audit": list(audits.values())}
