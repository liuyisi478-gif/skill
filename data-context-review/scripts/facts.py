"""Task-local evidence records and exact, date-aware fact reuse."""

import argparse
from datetime import date
from hashlib import sha256
import json
from pathlib import Path
import re
from unicodedata import normalize
from urllib.parse import urlsplit

from extract import read_json, write_json

DIMENSIONS = ("object", "kind", "metric", "assertion", "period", "region", "scope", "unit")
RESULTS = {"supported", "contradicted", "inconclusive", "unchecked"}
DECIDED = {"supported", "contradicted"}


def require_text(record, fields):
    for field in fields:
        if not isinstance(record.get(field), str) or not record[field].strip():
            raise ValueError(f"缺少有效字段 {field}")


def key_for(claim):
    require_text(claim, DIMENSIONS)
    if type(claim.get("dynamic")) is not bool:
        raise ValueError("dynamic 必须是 JSON 布尔值")
    payload = {field: " ".join(normalize("NFC", claim[field]).split()) for field in DIMENSIONS}
    payload["dynamic"] = claim["dynamic"]
    return sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def read_date(value):
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise ValueError("日期应为 YYYY-MM-DD")
    return date.fromisoformat(value)


def validate(record):
    key = key_for(record["claim"])
    require_text(record, ("original", "result", "conclusion", "checked"))
    result = record["result"]
    if result not in RESULTS:
        raise ValueError("未知核查结果")
    checked = read_date(record["checked"])
    if record["claim"]["dynamic"] and result in DECIDED and not record.get("valid_until"):
        raise ValueError("时效性结论需要明确有效复查日期")
    if record.get("valid_until") and read_date(record["valid_until"]) < checked:
        raise ValueError("有效日期早于核查日期")
    sources = record.get("sources", [])
    if not isinstance(sources, list):
        raise ValueError("sources 应为数组")
    for source in sources:
        require_text(source, ("title", "publisher", "issued", "locator", "evidence"))
        if source.get("opened") is not True:
            raise ValueError("必须打开并检查资料原文，摘要只能作为线索")
        if source.get("tier") not in {"primary", "secondary", "lead"}:
            raise ValueError("资料层级应为 primary、secondary 或 lead")
        if source.get("url"):
            link = urlsplit(source["url"])
            if link.scheme not in {"http", "https"} or not link.hostname:
                raise ValueError("资料链接必须是具体的 HTTP(S) 页面")
        else:
            require_text(source, ("local",))
    if result in DECIDED and not any(source["tier"] in {"primary", "secondary"} for source in sources):
        raise ValueError("事实结论至少需要一项实际查阅的可靠资料")
    return key


def put(cache, record):
    key = validate(record)
    target = cache / f"{key}.json"
    if target.exists() and read_date(read_json(target)["checked"]) > read_date(record["checked"]):
        raise ValueError("缓存已有更新的核查记录")
    write_json(target, record)
    return key


def get_record(cache, key):
    if not isinstance(key, str) or not re.fullmatch(r"[0-9a-f]{64}", key):
        raise ValueError("事实缓存标识无效")
    path = cache / f"{key}.json"
    if not path.exists():
        return None
    record = read_json(path)
    if validate(record) != key:
        raise ValueError("事实记录内容与标识不一致")
    return record


def cache_status(record, as_of):
    if record is None:
        return "missing"
    if read_date(record["checked"]) > as_of or (
        record.get("valid_until") and read_date(record["valid_until"]) < as_of
    ):
        return "stale"
    return "reusable" if record["result"] in DECIDED else "unresolved"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("put", "lookup"):
        command = commands.add_parser(name)
        command.add_argument("cache", type=Path)
        command.add_argument("input", type=Path)
        if name == "lookup":
            command.add_argument("--as-of", type=read_date, default=date.today())
    args = parser.parse_args()
    try:
        data = read_json(args.input)
        if args.command == "put":
            print(put(args.cache, data))
        else:
            key = key_for(data)
            record = get_record(args.cache, key)
            print(json.dumps({"key": key, "status": cache_status(record, args.as_of), "record": record},
                             ensure_ascii=False, indent=2))
    except (ValueError, OSError, KeyError, TypeError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
