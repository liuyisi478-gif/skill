"""Local JSON storage, identities and validation shared by the command line."""
import hashlib
import json
import math
import os
import re
import tempfile
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

VERSION = 1
DIMENSIONS = {
    "page_type", "chapter_type", "column_role", "function", "level",
    "question_type", "number_scope", "visual_type", "part", "context",
}
COVERAGE = {"pending", "checked", "not_applicable", "uncovered", "failed", "needs_review"}
OUTCOMES = {
    "confirmed_difference", "needs_confirmation", "false_positive",
    "insufficient_evidence", "allowed_variation",
}
CHECKS = {
    "C01":"栏目名称", "C02":"栏目顺序", "C03":"栏目缺失", "C04":"新增栏目",
    "C05":"栏目重复", "C06":"栏目层级", "C07":"栏目内部结构",
    "T01":"标题命名", "T02":"标题层级", "T03":"标题编号", "T04":"题号格式",
    "T05":"编号连续性", "T06":"编号重置", "T07":"例题编号", "T08":"分题编号", "T09":"跨页编号",
    "Q01":"题型体例", "Q02":"作答要求", "Q03":"选项标识", "Q04":"选项排列",
    "Q05":"填空形式", "Q06":"判断题作答标识", "Q07":"答题区域", "Q08":"答案编号及排列",
    "Q09":"答案解析标识", "Q10":"答案解析编排", "Q11":"解答呈现", "Q12":"题型组成",
    "V01":"标题字体", "V02":"标题字号", "V03":"正文字体字号", "V04":"文字样式",
    "V05":"文字颜色", "V06":"栏目框样式", "V07":"缩进与对齐", "V08":"间距",
    "V09":"页眉页脚页码", "V10":"版心分栏布局", "V11":"同类视觉样式",
    "G01":"图表标题", "G02":"图中标注", "G03":"图中单位及说明", "G04":"标注位置与布局",
    "G05":"插图线条和箭头", "G06":"表格边框底色", "G07":"表头与对齐",
    "G08":"表格文字数字单位", "G09":"统计图标记", "G10":"图文关系",
}
SCOPED = {"C02", "C03", "C04", "C05", "C07", "Q12"}
OPERATORS = {
    "equals", "one_of", "pattern", "relative_order", "required", "unexpected",
    "unique", "tolerance", "number_step", "number_start",
}


class Invalid(ValueError):
    pass


def require(condition, message):
    if not condition:
        raise Invalid(message)


def word(value):
    return isinstance(value, str) and bool(value.strip())


def ident(value):
    require(isinstance(value, str) and re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,79}", value)
            and value.lower() not in {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)),
                                      *(f"lpt{i}" for i in range(1, 10))}, f"无效 ID {value!r}")
    return value


def array(value, label):
    require(isinstance(value, list), f"{label} 必须为数组")
    return value


def obj(value, label):
    require(isinstance(value, dict), f"{label} 必须为对象")
    return value


def unique(rows, key):
    result = {}
    for row in array(rows, key):
        name = obj(row, key).get(key)
        ident(name)
        require(name not in result, f"{key} 重复 {name}")
        result[name] = row
    return result


def checks(values):
    values = array(values, "检查项目")
    require(bool(values) and all(v in CHECKS for v in values), "未选检查项目或项目编号无效")
    return list(dict.fromkeys(values))


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False,
                      indent=2).encode("utf-8")


def digest(value):
    return hashlib.sha256(encoded(value)).hexdigest()


def fingerprint(path):
    sha = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            sha.update(chunk)
    return sha.hexdigest()


def read(path):
    def pairs(items):
        result = dict(items)
        require(len(result) == len(items), f"JSON 中有重复键 {path}")
        return result

    def reject(value):
        raise Invalid(f"不支持的 JSON 数值 {value}")

    with Path(path).open(encoding="utf-8") as handle:
        return json.load(handle, object_pairs_hook=pairs, parse_constant=reject)


def record(path):
    value = obj(read(path), str(path))
    require(type(value.get("schema_version")) is int and value["schema_version"] == VERSION,
            f"数据版本不可用 {path}")
    return value


def staging(path):
    return record(path)


def atomic(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".style-")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def write(path, value):
    atomic(path, encoded({"schema_version": VERSION, **value}) + b"\n")


@contextmanager
def lock(path):
    """OS lock is released if Codex/Python terminates. The empty lock file is harmless."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as handle:
        try:
            if os.name == "nt":
                import msvcrt
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise Invalid("同一数据目录正在写入，请稍后重试") from exc
        yield


def timestamp():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def scope(value):
    obj(value, "scope")
    require(set(value) <= DIMENSIONS, f"未知匹配维度 {set(value) - DIMENSIONS}")
    require(all(word(v) or type(v) is int for v in value.values()), "匹配维度须为文字或整数")
    return value


def unit_key(source_id, unit):
    return f"{source_id}:{unit}"


def sources_index(sources):
    return unique(sources, "source_id")


def verify_files(sources):
    for source in sources:
        verify_file(source["path"], source["sha256"])


def verify_file(path, expected):
    if fingerprint(path) == expected:
        return
    # A second ordinary read handles transient mismatches in managed file environments.
    time.sleep(0.15)
    require(fingerprint(path) == expected,
            f"来源发生变化 {path}，请重新提取并创建任务或样稿版本")


def locator(loc, sources, selected=None):
    obj(loc, "原始定位")
    source_id = loc.get("source_id")
    require(source_id in sources, f"来源不存在 {source_id}")
    source = sources[source_id]
    unit = loc.get("unit")
    require(type(unit) is int and 1 <= unit <= (source.get("units") or 0), f"无效单元 {loc}")
    require(selected is None or unit_key(source_id, unit) in selected,
            f"定位超出本任务范围 {loc}")
    printed = loc.get("printed_page")
    require(printed is None or word(printed), "印刷页码须为文字，未知时省略")
    if source["kind"] == "docx":
        block = loc.get("block")
        low = (unit - 1) * source["chunk"] + 1
        require(type(block) is int and low <= block <= min(source["blocks"], low + source["chunk"] - 1),
                f"Word 定位须包含对应的正文块编号 {loc}")
    if "bbox" in loc:
        box = loc["bbox"]
        require(isinstance(box, list) and len(box) == 4
                and all(type(v) in (int, float) and math.isfinite(v) and 0 <= v <= 1 for v in box)
                and box[0] < box[2] and box[1] < box[3], f"无效归一化坐标 {box}")
    require(word(loc.get("detail")), f"定位须含具体位置 detail {loc}")
    return loc


def validate_tree(rows, sources, *, existing=(), selected=None):
    index = unique(rows, "element_id")
    combined = {**{e["element_id"]: e for e in existing}, **index}
    for element in index.values():
        locator(element.get("loc"), sources, selected)
        require(word(element.get("kind")) and isinstance(element.get("raw"), str), "元素须包含 kind 和 raw")
        scope(element.get("scope"))
        require(word(element.get("method")) and element.get("confidence") in {"high", "medium", "low"},
                "元素须记录提取方式及可信度")
        require(element.get("order") is None or type(element["order"]) is int, "order 须为整数")
        seen = {element["element_id"]}
        node = element
        while node.get("parent_id") is not None:
            parent = node["parent_id"]
            require(parent in combined and parent not in seen, f"上级元素缺失或成环 {parent}")
            seen.add(parent)
            node = combined[parent]
    return list(index.values())


def location_label(loc, sources):
    src = sources[loc["source_id"]]
    if src["kind"] == "pdf":
        where = f"PDF 第{loc['unit']}页"
    elif src["kind"] == "image":
        where = "截图 1"
    else:
        where = f"正文块 {loc.get('block', '未知')}"
    if loc.get("printed_page"):
        where += f"（印刷页 {loc['printed_page']}）"
    return f"{src['name']} {where} {loc['detail']}"
