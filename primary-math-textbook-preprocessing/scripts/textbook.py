"""Local PDF preparation, page checkpoints, and lossless unit assembly."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import NamedTemporaryFile


BLOCK = re.compile(r"^@@ ([a-z][a-z0-9-]*)[ \t]*$", re.M)
SLOT = re.compile(r"^\{\{p([1-9]\d*)\.([a-z][a-z0-9-]*)\}\}[ \t]*$", re.M)
VERSION = 1


def digest(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def atomic(path, content, *, exclusive=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as file:
        temporary = Path(file.name)
        file.write(content.encode("utf-8"))
    try:
        if exclusive:
            if os.name == "nt":
                temporary.rename(path)
            else:
                os.link(temporary, path)
        else:
            temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def read(path):
    return path.read_text(encoding="utf-8-sig")


def save_json(path, value):
    atomic(path, json.dumps(value, ensure_ascii=False, indent=2) + "\n")


def pdf_reader(path):
    from pypdf import PdfReader

    reader = PdfReader(path, strict=False)
    if reader.is_encrypted:
        raise ValueError("PDF 已加密，请提供可正常读取的授权副本")
    return reader


def load_state(root):
    state = json.loads(read(root / "state.json"))
    if state["schema"] != VERSION:
        raise ValueError("缓存格式版本不同，请使用独立工作目录")
    return state


def init(args):
    source = args.pdf.absolute()
    fingerprint = digest(source)
    state_path = args.job / "state.json"
    if state_path.exists():
        state = load_state(args.job)
        if state["sha256"] != fingerprint or Path(state["source"]) != source:
            raise ValueError("PDF 路径或内容有变化，请另建工作目录")
    else:
        reader = pdf_reader(source)
        state = {"schema": VERSION, "source": str(source), "sha256": fingerprint,
                 "count": len(reader.pages), "pages": {}, "outputs": {}}
        save_json(state_path, state)
    print(f"PDF 共 {state['count']} 页 | {state['source']}")


def source_path(state):
    source = Path(state["source"])
    if digest(source) != state["sha256"]:
        raise ValueError("原始 PDF 已变化，请另建工作目录")
    return source


def page_range(value, count):
    match = re.fullmatch(r"([1-9]\d*)(?:-([1-9]\d*))?", value)
    if not match:
        raise ValueError("页序须为正整数或闭区间，例如 4 或 4-6")
    first, last = int(match[1]), int(match[2] or match[1])
    if not first <= last <= count:
        raise ValueError("PDF 物理页序超出范围")
    return range(first, last + 1)


def prepare(args):
    state = load_state(args.job)
    pdf = source_path(state)
    reader = pdf_reader(pdf)
    for number in page_range(args.pages, state["count"]):
        directory = args.job / f"p{number:04}"
        directory.mkdir(parents=True, exist_ok=True)
        page = directory / f"source-{args.dpi}.png"
        if not page.is_file():
            prefix = directory / f".render-{args.dpi}"
            subprocess.run([
                args.renderer, "-f", str(number), "-l", str(number), "-r",
                str(args.dpi), "-singlefile", "-png", str(pdf), str(prefix)
            ], check=True)
            prefix.with_suffix(".png").replace(page)
        entry = state["pages"].setdefault(str(number), {})
        if "text_layer" not in entry:
            try:
                extracted = reader.pages[number - 1].extract_text() or ""
            except Exception as exc:
                extracted = ""
                entry["text_extraction_error"] = str(exc)
            entry["text_layer"] = "有待视觉核验" if extracted.strip() else "无可用文字"
            atomic(directory / "text.txt", extracted)
        save_json(args.job / "state.json", state)
        print(f"p{number} | {entry['text_layer']} | {page}")


def blocks(path):
    content = read(path)
    matches = list(BLOCK.finditer(content))
    if not matches or content[:matches[0].start()].strip():
        raise ValueError(f"{path} 缺少有效的 @@ block-id")
    result = {}
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(content)
        fragment = content[match.end():end].strip("\n")
        if not fragment.strip() or match[1] in result:
            raise ValueError(f"{path} 存在空白或重复区块 {match[1]}")
        result[match[1]] = fragment
    return result


def checkpoint(args):
    state = load_state(args.job)
    source_path(state)
    number = next(iter(page_range(str(args.page), state["count"])))
    entry = state["pages"].get(str(number))
    if entry is None:
        raise ValueError("请先运行 prepare 渲染本页")
    stage_path = args.job / f"p{number:04}" / "transcription.md"
    fragments = blocks(stage_path)
    entry["printed"] = args.printed
    entry["issues"] = args.issue
    entry["blocks"] = list(fragments)
    entry["checkpoint_sha256"] = digest(stage_path)
    entry["reviewed"] = args.reviewed
    save_json(args.job / "state.json", state)
    print(f"p{number} | {'已核验' if args.reviewed else '待核验'} | {len(fragments)} 区块")


def verified(job, number, entry):
    transcription = job / f"p{number:04}" / "transcription.md"
    return (
        transcription.is_file() and entry.get("reviewed")
        and entry.get("checkpoint_sha256") == digest(transcription)
    )


def status(args):
    state = load_state(args.job)
    source_path(state)
    for n in page_range(args.pages or f"1-{state['count']}", state["count"]):
        entry = state["pages"].get(str(n), {})
        if not entry:
            label = "未处理"
        elif verified(args.job, n, entry):
            label = "已核验"
        elif (args.job / f"p{n:04}" / "transcription.md").exists():
            label = "待核验"
        else:
            label = "已提取"
        print(f"p{n} | 印刷页 {entry.get('printed', '未登记')} | {label}"
              f" | {'存在识别异常' if entry.get('issues') else ''}")
    for path, result in state["outputs"].items():
        output = Path(path)
        if result["sha256"] is None:
            plan = Path(result["plan"])
            current = plan.is_file() and digest(plan) == result["plan_sha256"]
            current = current and all(
                verified(args.job, int(n), state["pages"].get(n, {}))
                and state["pages"][str(n)]["checkpoint_sha256"] == fingerprint
                for n, fingerprint in result["transcripts"].items()
            )
            print(f"{result['pages']} | {'已完成结构化' if current else '组稿待复验'} | {plan}")
            continue
        valid = output.is_file() and digest(output) == result["sha256"]
        print(f"{result['pages']} | {'已生成最终文件' if valid else '交付文件已变更或缺失'} | {path}")


def validate_markdown(content):
    headings = [line for line in content.splitlines() if re.match(r"^#{1,6} ", line)]
    if not headings or not headings[0].startswith("# ") or sum(
        line.startswith("# ") for line in headings
    ) != 1:
        raise ValueError("成品必须有且仅有一个单元一级标题")
    previous = 0
    for heading in headings:
        level = heading.index(" ")
        if level > 5 or level > previous + 1:
            raise ValueError(f"标题层级错误：{heading}")
        previous = level
    for section in ("单元基本信息", "单元知识点索引（AI整理）",
                    "单元教学内容与呈现范围（AI整理）", "识别异常与待复核内容"):
        if f"## {section}" not in headings:
            raise ValueError(f"缺少栏目：{section}")
    if [line for line in headings if line.startswith("## ")][-1] != "## 识别异常与待复核内容":
        raise ValueError("异常记录须是最后一个二级栏目")


def assemble(args):
    state = load_state(args.job)
    source_path(state)
    available = {}
    issues = []
    transcripts = {}
    for n in page_range(args.pages, state["count"]):
        entry = state["pages"].get(str(n), {})
        if not verified(args.job, n, entry):
            raise ValueError(f"PDF p{n} 未核验或转录已变更")
        transcripts[str(n)] = entry["checkpoint_sha256"]
        for identifier, content in blocks(args.job / f"p{n:04}" / "transcription.md").items():
            available[(n, identifier)] = content
        printed = entry['printed']
        location = '印刷页码未核实' if printed in ('未标', '未标注', '未核实', '未知', '印刷页码未核实') else f'印刷页 {printed}'
        issues.extend(f'- {location}｜{item}'
                      for item in entry["issues"])
    template = read(args.plan)
    used = set()

    def insert(match):
        key = int(match[1]), match[2]
        if key not in available or key in used:
            raise ValueError(f"区块不存在或重复引用：{match[0]}")
        used.add(key)
        return available[key]

    content = SLOT.sub(insert, template)
    if used != available.keys():
        raise ValueError(f"组稿遗漏区块：{sorted(available.keys() - used)}")
    issue_lines = list(re.finditer(r"^\{\{issues\}\}$", content, re.M))
    if len(issue_lines) != 1 or content.rfind("\n## 识别异常与待复核内容\n") > issue_lines[0].start():
        raise ValueError("异常栏目需要且仅需要一行 {{issues}}")
    content = re.sub(r"^\{\{issues\}\}$",
                     lambda _: "\n".join(issues) or "本次处理未发现需要记录的识别异常。",
                     content, flags=re.M)
    if re.search(r"\{\{(?:p\d+\.|issues\}\})", content):
        raise ValueError("成品存在未替换的组稿标记")
    validate_markdown(content)
    output = args.output.resolve()
    if not re.fullmatch(r"小学数学(?:_[^_]+){4,5}\.md", output.name):
        raise ValueError("请使用 小学数学_版本_年级册次_单元序号_单元名称.md")
    if output.is_relative_to(args.job.resolve()):
        raise ValueError("正式成品应位于缓存目录之外")
    if output.exists():
        raise FileExistsError(f"正式文件已经存在：{output}")
    if not args.check_only:
        atomic(output, content.rstrip() + "\n", exclusive=True)
    state["outputs"][str(output)] = {
        "pages": args.pages, "plan": str(args.plan.absolute()),
        "plan_sha256": digest(args.plan), "transcripts": transcripts,
        "sha256": None if args.check_only else digest(output),
    }
    save_json(args.job / "state.json", state)
    action = "结构检查通过" if args.check_only else "已生成"
    print(f"{action} {output} | {len(used)} 个核验区块")


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--job", type=Path, required=True, help="独立缓存目录")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("init").add_argument("pdf", type=Path)
    prep = commands.add_parser("prepare")
    prep.add_argument("pages")
    prep.add_argument("--dpi", type=int, choices=range(72, 801), metavar="72..800", default=170)
    prep.add_argument("--renderer", default="pdftoppm")
    save = commands.add_parser("checkpoint")
    save.add_argument("page", type=int)
    save.add_argument("--printed", required=True)
    save.add_argument("--reviewed", action="store_true")
    save.add_argument("--issue", action="append", default=[])
    commands.add_parser("status").add_argument("pages", nargs="?")
    build = commands.add_parser("assemble")
    build.add_argument("pages")
    build.add_argument("plan", type=Path)
    build.add_argument("output", type=Path)
    build.add_argument("--check-only", action="store_true")
    args = parser.parse_args()
    try:
        {"init": init, "prepare": prepare, "checkpoint": checkpoint,
         "status": status, "assemble": assemble}[args.command](args)
    except (OSError, ImportError, ValueError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"{type(exc).__name__}: {exc}\n")


if __name__ == "__main__":
    main()
