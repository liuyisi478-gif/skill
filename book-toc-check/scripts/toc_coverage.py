"""Check requested comparison dimensions independently of whether a diff was found."""
UNKNOWN, NA = "未知", "不适用"
FIELDS = {"text": "raw", "number": "number", "parent": "parent", "type": "type", "label": "heading_label"}
STRUCTURE = {"topic_pattern", "label_distribution"}


def selected(rows, types, relation):
    result = []
    for row in rows:
        if row["type"] not in types:
            continue
        n = str(row.get("number", UNKNOWN))
        bounds = relation.get("number_range")
        if bounds and n.isdigit() and not bounds[0] <= int(n) <= bounds[1]:
            continue
        result.append(row)
    return result


def completion_checklist(config, rows, results, audits):
    requirements = config.get("requirements")
    if not requirements:
        return dict(complete=False, requirements_declared=False, items=[],
                    note="未独立声明用户本次应核对的项目；不能把无差异当作需求已全部覆盖")
    relations = {r["id"]: r for r in config.get("relations", [])}
    outcomes = {r["relation"]: r for r in results}
    items = []
    expanded = [dict(r, types=[kind]) for r in requirements for kind in r.get("types", [])]
    for request in expanded:
        types = request.get("types", [])
        for check in request.get("checks", []):
            item = dict(types=types, check=check, status="not_checked")
            if "file" in request:
                fid = request["file"]
                item["file"] = fid
                audit = audits.get(fid)
                available = [r for r in rows.get(fid, []) if r["type"] in types]
                if not available:
                    item["status"] = "not_extracted"
                    items.append(item)
                    continue
                settings = next((f.get("structure_checks", {}) for f in config.get("files", []) if f["id"] == fid), {})
                audit_types = settings.get("entry_types", ["文章标题"]) if check == "topic_pattern" else settings.get("label_types", ["知识点", "栏目内容"])
                if not set(types) <= set(audit_types):
                    item["detail"] = "要求的记录类型未纳入文件内部结构检查"
                    items.append(item)
                    continue
                if audit and check == "topic_pattern":
                    n = audit["coverage"]["entry_records"]
                    item.update(records=n, status="checked" if n and audit["topic_profiles"] else "not_extracted")
                    if any(q["kind"].startswith("topic_") for q in audit["questions"]):
                        item["status"] = "needs_review"
                elif audit and check == "label_distribution":
                    n = audit["coverage"]["label_records"]
                    item.update(records=n, status="checked" if n else "not_extracted")
                    if audit["label_missing"]:
                        item["status"] = "unidentified"
                    elif any(q["kind"].startswith("label_") for q in audit["questions"]):
                        item["status"] = "needs_review"
                items.append(item)
                continue
            rid = request.get("relation")
            item["relation"] = rid
            rel = relations.get(rid)
            result = outcomes.get(rid)
            if not rel or not result or check not in rel.get("checks", []):
                items.append(item)
                continue
            effective_types = types or sorted({r["type"] for side in (rel["left"], rel["right"]) for r in rows[side]})
            if rel.get("types") and not set(effective_types) <= set(rel["types"]):
                item["detail"] = "要求的记录类型未被核对关系覆盖"
                items.append(item)
                continue
            left = selected(rows[rel["left"]], effective_types, rel)
            right = selected(rows[rel["right"]], effective_types, rel)
            item.update(left_count=len(left), right_count=len(right))
            if not left or not right:
                item["status"] = "not_extracted"
                items.append(item)
                continue
            if check == "page":
                fl, fr = rel.get("left_page", "toc_page"), rel.get("right_page", "printed_page")
            else:
                fl = fr = FIELDS.get(check, "raw")
            # Root parents can legitimately be not applicable; other required fields cannot.
            unknown = sum(r.get(field, UNKNOWN) in (UNKNOWN, "", None) or (r.get(field) == NA and check != "parent")
                          for records, field in ((left, fl), (right, fr)) for r in records)
            item["unidentified_count"] = unknown
            findings = [f for f in result["suspected"] if any(r and r["type"] in effective_types for r in (f["left"], f["right"]))]
            if unknown:
                item["status"] = "unidentified"
            elif any(f["kind"] == "ambiguous" for f in findings):
                item["status"] = "needs_review"
            elif check in FIELDS or check in {"page", "order"}:
                unpaired = result.get("unpaired_left", []) + result.get("unpaired_right", [])
                item["status"] = "partially_checked" if any(r["type"] in effective_types for r in unpaired) else "checked"
            else:
                item["status"] = "checked"
            item["differences"] = sum(f["kind"] == check for f in findings)
            items.append(item)
    return dict(complete=bool(items) and all(i["status"] == "checked" for i in items),
                requirements_declared=True, items=items,
                note="checked表示该项目已执行，不表示没有差异；其他状态须在聊天中说明，needs_review经原页复核后由AI作最终判断")
