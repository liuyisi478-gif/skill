"""Immutable book references, incremental learning and explicitly pinned series reuse."""
from datetime import date
from pathlib import Path
import re

from core import (
    CHECKS, OPERATORS, Invalid, array, digest, ident, locator, lock, obj,
    record, require, scope, sources_index, timestamp, validate_tree, verify_files, word, write,
)
from extract import inspect


def book_path(root, book_id):
    return Path(root) / "books" / ident(book_id)


def project(root, book_id):
    data = record(book_path(root, book_id) / "project.json")
    require(data["book_id"] == book_id and word(data["name"]), "图书项目标识损坏")
    return data


def create(root, book_id, name):
    require(word(name), "请提供图书名称")
    path = book_path(root, book_id)
    with lock(path / ".lock"):
        require(not (path / "project.json").exists(), "图书项目已存在")
        data = {"book_id": book_id, "name": name, "created_at": timestamp()}
        write(path / "project.json", data)
    return data


def revisions(root, book_id):
    path = book_path(root, book_id) / "reference"
    return sorted(int(p.stem) for p in path.glob("*.json") if re.fullmatch(r"[0-9]{8}", p.stem))


def ref_path(root, book_id, revision):
    require(type(revision) is int and revision > 0, "无效基准版本")
    return book_path(root, book_id) / "reference" / f"{revision:08}.json"


def load_ref(root, book_id, revision=None):
    project(root, book_id)
    if revision is None:
        all_revs = revisions(root, book_id)
        require(bool(all_revs), "该图书还未保存标准样稿基准")
        revision = all_revs[-1]
    data = record(ref_path(root, book_id, revision))
    require(data["book_id"] == book_id and data["revision"] == revision, "基准版本或项目标识损坏")
    return data


def signature(rule):
    return digest([rule["check"], rule["field"], rule["scope"]])


def expectation(rule):
    return [rule["op"], rule["expected"]]


def validate_rule(rule, sources, elements):
    obj(rule, "规则")
    require(rule.get("check") in CHECKS and word(rule.get("field")), "规则须包含 check 和 field")
    selector = scope(rule.get("scope"))
    require(selector and ({"page_type", "function", "question_type", "visual_type", "column_role",
                           "chapter_type", "part"} & selector.keys()), "规则须指定同类对象范围")
    require(rule.get("type") in {"fixed", "conditional", "variable", "unknown"}, "体例属性无效")
    require(rule.get("status") in {"confirmed", "inferred", "uncovered", "conflicting"}, "规则状态无效")
    require(rule.get("strength") in {"high", "medium", "low", "unknown"}, "证据充分程度无效")
    require(rule.get("authority") in {"sample", "user"}, "规则须注明 sample 或 user")
    if rule["authority"] == "user":
        require(word(rule.get("authority_note")), "用户规则须记录用户原始要求或确认摘要")
    require(word(rule.get("description")), "请填写供编辑阅读的标准体例说明")
    require(rule.get("level") is None or type(rule["level"]) is int, "规则层级无效")
    require(rule.get("order") is None or type(rule["order"]) is int, "规则顺序无效")
    if rule["type"] == "conditional":
        require(word(rule.get("condition")), "条件规则须说明前提并写入 scope")
    require(isinstance(rule.get("dynamic", []), list), "dynamic 须为数组")
    evidence = array(rule.get("evidence"), "样稿依据")
    require(evidence or rule["status"] == "uncovered", "规则必须有可回查的样稿依据")
    for e in evidence:
        locator(e, sources)
        require(word(e.get("excerpt")), "样稿定位须含原文或可见证据 excerpt")
        if "element_id" in e:
            require(e["element_id"] in elements, "样稿依据包含未知元素")
            el_loc = elements[e["element_id"]]["loc"]
            require((e["source_id"], e["unit"]) == (el_loc["source_id"], el_loc["unit"]),
                    "样稿元素与证据来源或页面不一致")
    count = len({digest([e["source_id"], e["unit"], e.get("block"), e.get("bbox"), e["detail"]])
                 for e in evidence})
    applicable = rule.get("applicable_observations")
    require(applicable is None or type(applicable) is int and applicable >= count, "样稿适用观察次数无效")
    if rule["status"] == "confirmed" and rule["authority"] == "sample":
        require(rule["strength"] == "high" and count >= 2 and word(rule.get("confirmation_basis")),
                "由样稿确立的明确规则需要充分、独立的观察和确认理由")
    if rule["check"] == "C04":
        require(rule["status"] != "confirmed", "新增栏目只能产生待确认事项")
    op, value = rule.get("op"), rule.get("expected")
    require(op in OPERATORS, "规则比较操作无效")
    if op in {"one_of", "relative_order", "required", "unexpected"}:
        require(isinstance(value, list) and bool(value), f"{op} 的 expected 必须为非空数组")
    if op == "pattern":
        require(word(value), "pattern 须为完整匹配表达式")
        re.compile(value)
    if op == "unique":
        require(value is None, "unique 的 expected 须为 null")
    if op in {"number_step", "number_start"}:
        require(type(value) is int and (op == "number_start" or value > 0), "编号递进或起始值无效")
    if op == "tolerance":
        require(type(value) in (int, float) and type(rule.get("tolerance")) in (int, float)
                and rule["tolerance"] >= 0 and word(rule.get("calibration")),
                "容差规则必须记录实测依据、数值和非负容差")
    if op == "equals" and rule["status"] in {"confirmed", "inferred"}:
        require(value is not None, "没有可用于比较的样稿属性")
    for allowed in array(rule.get("exceptions"), "允许变化"):
        obj(allowed, "允许变化")
        scope(allowed.get("scope"))
        require(word(allowed.get("reason")), "允许变化须说明依据")
        require("value" in allowed or bool(allowed["scope"]), "无条件豁免必须明确取值")
    require("observed" not in rule or rule["observed"] == count, "观察数与证据不符")
    return dict(rule, observed=count)


def learn(root, book_id, draft, paths, expected_revision):
    info = project(root, book_id)
    directory = book_path(root, book_id)
    with lock(directory / ".lock"):
        revs = revisions(root, book_id)
        rev = revs[-1] if revs else 0
        require(expected_revision == rev, f"基准已更新到 v{rev}，请重新比较增量")
        require(word(draft.get("note")), "基准修订须记录说明")
        require(draft.get("sample_intent") in {"standard_sample", "user_rule_confirmation"},
                "须记录用户明确指定的样稿用途或规则确认")
        previous = load_ref(root, book_id, rev) if rev else {}
        sources = sources_index(previous.get("sources", []))
        changed = {}
        for path in paths:
            source = inspect(path)
            old = next((x for x in sources.values() if x["path"] == source["path"] and
                        x["source_id"] != source["source_id"]), None)
            if old:
                require(old["source_id"] in draft.get("retire_sources", []),
                        f"同路径样稿已改变 {source['path']}，请核对新原页并显式停用旧来源")
            sources[source["source_id"]] = source
            changed[source["source_id"]] = source
        retired = set(array(draft.get("retire_sources", []), "停用样稿"))
        require(retired <= sources.keys() and not (retired & changed.keys()), "待停用样稿无效")
        for source_id in retired:
            del sources[source_id]
        require(sources, "基准须登记至少一个样稿来源")
        readable = [s for s in sources.values() if s["units"]]
        verify_files(readable)
        inherited = [e for e in previous.get("elements", []) if e["loc"]["source_id"] not in retired]
        updates = validate_tree(draft.get("elements", []), sources, existing=inherited)
        all_elements = {e["element_id"]: e for e in [*inherited, *updates]}
        validate_tree(list(all_elements.values()), sources)
        rules = {}
        for rule in previous.get("rules", []):
            rule = dict(rule)
            original = rule["evidence"]
            rule["evidence"] = [e for e in original if e["source_id"] not in retired
                                and (not e.get("element_id") or e["element_id"] in all_elements)]
            # Downgrade conservatively when any of the original support disappears.
            if len(rule["evidence"]) != len(original):
                rule.pop("observed", None)
                rule.update(status="inferred" if rule["evidence"] else "uncovered",
                            strength="low" if rule["evidence"] else "unknown")
            rule = validate_rule(rule, sources, all_elements)
            rules[rule["rule_id"]] = rule
        for data in array(draft.get("rules", []), "新增规则"):
            rule = validate_rule(data, sources, all_elements)
            key = signature(rule)
            rule["rule_id"] = "r-" + key[:24]
            prior = rules.get(rule["rule_id"])
            if prior:
                if "conflict_variants" in prior and rule["authority"] != "user":
                    rule = dict(prior, evidence=dedup_evidence([*prior["evidence"], *rule["evidence"]]))
                elif expectation(prior) != expectation(rule) and rule["authority"] != "user":
                    evidence = dedup_evidence([*prior["evidence"], *rule["evidence"]])
                    if prior["authority"] == "user":
                        rule = dict(prior, conflicting_sample=evidence)
                    else:
                        rule = dict(prior, status="conflicting", evidence=evidence,
                                    conflict_variants=[expectation(prior), expectation(rule)])
                elif rule["authority"] != "user" and prior["status"] != "uncovered":
                    evidence = dedup_evidence([*prior["evidence"], *rule["evidence"]])
                    allowed = merge_rows(prior["exceptions"], rule["exceptions"])
                    effective = prior if prior["authority"] == "user" or (
                        prior["status"] == "confirmed" and rule["status"] != "confirmed") else rule
                    rule = dict(effective, evidence=evidence, exceptions=allowed)
            rule.pop("observed", None)
            if rule.get("applicable_observations") is not None:
                # A draft's count may describe only the added batch.
                rule["applicable_observations"] = max(rule["applicable_observations"], len(rule["evidence"]))
            rules[rule["rule_id"]] = validate_rule(rule, sources, all_elements)

        by_unit = {f'{e["source_id"]}:{e["unit"]}': e for e in previous.get("coverage", [])
                   if e["source_id"] not in retired}
        for row in array(draft.get("coverage", []), "样稿覆盖"):
            locator(row, sources)
            require(row.get("state") in {"observed", "partial", "failed"} and word(row.get("note")),
                    "样稿须记录实际覆盖状态及说明")
            by_unit[f'{row["source_id"]}:{row["unit"]}'] = row
        shared = previous.get("series", [])
        if "series" in draft:
            require(word(draft.get("series_authorization")), "复用系列规则须记录用户授权")
            shared = []
            seen_books = {book_id}
            for pin in array(draft["series"], "系列基准"):
                pin_id = pin["book_id"]
                require(pin_id not in seen_books, "不能重复引用系列基准或引用本书")
                seen_books.add(pin_id)
                pinned = load_ref(root, pin_id, pin["revision"])
                codes = array(pin.get("checks"), "系列项目")
                require(bool(codes) and all(c in CHECKS for c in codes), "系列基准须明确项目范围")
                shared.append({"book_id": pin_id, "revision": pinned["revision"], "hash": digest(pinned),
                               "checks": codes, "scope": scope(pin.get("scope", {})),
                               "authorization": draft["series_authorization"]})
        data = {"book_id": book_id, "book_name": info["name"], "revision": rev + 1,
                "previous_revision": rev or None, "updated_at": timestamp(), "note": draft["note"],
                "sources": list(sources.values()), "elements": list(all_elements.values()),
                "rules": list(rules.values()), "coverage": list(by_unit.values()), "series": shared}
        write(ref_path(root, book_id, rev + 1), data)
        return data


def merge_rows(left, right):
    return list({digest(r): r for r in [*left, *right]}.values())


def dedup_evidence(evidence):
    return list({(e["source_id"], e["unit"], e.get("block"), tuple(e.get("bbox", [])), e["detail"]):
                 e for e in evidence}.values())


def effective_reference(root, primary):
    """Series references are explicit, immutable, scoped and single-hop."""
    rules = [dict(r, origin=primary["book_id"], origin_revision=primary["revision"], priority=1)
             for r in primary["rules"]]
    sources = sources_index(primary["sources"])
    for pin in primary["series"]:
        other = load_ref(root, pin["book_id"], pin["revision"])
        require(digest(other) == pin["hash"], "系列基准版本内容已变化")
        for rule in other["rules"]:
            if rule["check"] not in pin["checks"]:
                continue
            if any(k in rule["scope"] and rule["scope"][k] != v for k, v in pin["scope"].items()):
                continue
            rules.append(dict(rule, scope={**rule["scope"], **pin["scope"]}, priority=0,
                              origin=other["book_id"], origin_revision=other["revision"]))
            sources.update(sources_index(other["sources"]))
    return rules, sources


def matches(selector, scope_value):
    return all(scope_value.get(k) == v for k, v in selector.items())


def select_rule(rules, check, field, scope_value):
    applicable = [r for r in rules if r["check"] == check and r["field"] == field
                  and matches(r["scope"], scope_value)]
    if not applicable:
        return None
    # Local scope overrides shared scope, including local unknowns and exceptions.
    # Within a book, a more specific scope overrides a more general rule.
    ranks = [(r["priority"], len(r["scope"]), r["authority"] == "user") for r in applicable]
    strongest = [r for r, score in zip(applicable, ranks) if score == max(ranks)]
    if len(strongest) > 1:
        variants = {(r["status"], r["type"], digest([expectation(r), r["exceptions"],
                                                    r.get("tolerance")])) for r in strongest}
        if len(variants) > 1:
            return dict(strongest[0], status="conflicting",
                        evidence=dedup_evidence([e for r in strongest for e in r["evidence"]]))
    return strongest[0]


def date_value(value):
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError as exc:
        raise Invalid("请传入使用用户当地日期的 YYYY-MM-DD") from exc
