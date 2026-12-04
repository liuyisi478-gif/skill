"""Entry point used by the Codex skill. Run with Python 3.10 or newer."""
import argparse
import json
from pathlib import Path
import sys

from check import check_batch, collect, extract_batch, load_task, review, start, summaries
from core import CHECKS, Invalid, lock, require, staging, write
from extract import crop, doctor, extract, inspect
from reference import create, learn, load_ref, project
from report import export
from workflow import compact_draft, prepare


def parser():
    p = argparse.ArgumentParser(description="教辅体例核对")
    p.add_argument("--root", type=Path, help="经授权的持久工作数据目录")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("doctor")
    inspect_cmd = sub.add_parser("inspect")
    inspect_cmd.add_argument("files", nargs="+")
    for name in ("extract", "crop"):
        command = sub.add_parser(name)
        command.add_argument("file")
        command.add_argument("--output", required=True)
        if name == "extract":
            command.add_argument("--units", nargs="+", type=int, required=True)
        else:
            command.add_argument("--unit", type=int, required=True)
            command.add_argument("--bbox", nargs=4, type=float)
    sub.add_parser("books")
    for name in ("init", "show", "learn", "start", "extract-batch", "check-batch",
                 "prepare", "status", "candidates", "review", "report"):
        command = sub.add_parser(name)
        command.add_argument("book")
        if name in {"start", "extract-batch", "check-batch", "prepare", "status", "candidates", "review", "report"}:
            command.add_argument("task")
        if name == "init":
            command.add_argument("name")
        if name in {"show", "start"}:
            command.add_argument("--revision", type=int)
        if name in {"learn", "check-batch", "review"}:
            command.add_argument("--draft", required=True, type=Path)
        if name in {"extract-batch", "check-batch"}:
            command.add_argument("batch")
        if name in {"learn", "start"}:
            command.add_argument("files", nargs="*" if name == "learn" else "+")
        if name == "learn":
            command.add_argument("--expect-revision", required=True, type=int)
        if name == "start":
            command.add_argument("--day", required=True)
            command.add_argument("--checks", nargs="+", default=list(CHECKS), metavar="CODE")
            command.add_argument("--batch-size", type=int, default=15)
            command.add_argument("--plan", type=Path)
        if name == "check-batch":
            command.add_argument("--replace", action="store_true")
        if name == "prepare":
            command.add_argument("--batch", action="append", default=[])
        if name == "status":
            command.add_argument("--compact", action="store_true")
        if name in {"candidates", "report"}:
            command.add_argument("--output")
    return p


def dispatch(args):
    if args.cmd == "doctor":
        return {"python": sys.version, "libraries": doctor(), "checks": CHECKS}
    if args.cmd == "inspect":
        return {"sources": [inspect(f) for f in args.files]}
    if args.cmd in {"extract", "crop"}:
        source = inspect(args.file)
        target = Path(args.output).resolve()
        require(str(target) != source["path"], "提取输出不能覆盖来源")
        if args.cmd == "extract":
            require(target.suffix.lower() == ".json", "提取输出须为 JSON 文件")
            write(target, extract(source, args.units))
        else:
            bounds = args.bbox
            require(source.get("units") and 1 <= args.unit <= source["units"], "截图单元超出范围")
            require(bounds is None or (all(0 <= x <= 1 for x in bounds)
                                       and bounds[0] < bounds[2] and bounds[1] < bounds[3]), "截图范围无效")
            require(target.suffix.lower() == ".png", "原页裁剪输出须为 PNG")
            location = {"unit": args.unit, **({"bbox": bounds} if bounds else {})}
            data = crop(source, location)
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("xb") as handle:
                handle.write(data)
        return {"path": str(target)}
    require(args.root is not None, "请提供 --root 持久工作目录")
    root = args.root.resolve()
    if args.cmd == "books":
        return {"books": [project(root, p.parent.name) for p in sorted((root/"books").glob("*/project.json"))]}
    if args.cmd == "init":
        return create(root, args.book, args.name)
    if args.cmd == "show":
        return load_ref(root, args.book, args.revision)
    if args.cmd == "learn":
        data = learn(root, args.book, staging(args.draft), args.files, args.expect_revision)
        return {"book_id": data["book_id"], "revision": data["revision"],
                "elements": len(data["elements"]), "rules": len(data["rules"]),
                "issues": [{"rule_id": r["rule_id"], "check": r["check"], "status": r["status"]}
                           for r in data["rules"] if r["status"] in {"conflicting", "inferred"}],
                "coverage": data["coverage"], "sources": data["sources"]}
    if args.cmd == "start":
        plan = staging(args.plan) if args.plan else {}
        return start(root, args.book, args.task, args.files, selected=args.checks, batch_size=args.batch_size,
                     revision=args.revision, day=args.day, range_spec=plan.get("range"), plan=plan.get("groups"))
    directory, task, primary, rules, sample_sources = load_task(root, args.book, args.task,
                                                                for_report=args.cmd == "report")
    if args.cmd == "extract-batch":
        with lock(directory / ".lock"):
            return {"path": str(extract_batch(directory, task, args.batch))}
    if args.cmd == "check-batch":
        draft = staging(args.draft)
        if "pages" in draft:
            require(not {"audit", "elements", "observations"} & draft.keys(), "简式与完整批次格式不可混用")
            draft = compact_draft(directory, task, rules, args.batch, draft)
        data = check_batch(directory, task, rules, args.batch, draft, replace=args.replace)
        return {"batch": args.batch, "candidates": len(data["candidates"]),
                "checkpoint": str(directory / "batches" / f"{args.batch}.json")}
    if args.cmd == "prepare":
        return prepare(directory, task, rules, args.batch)
    if args.cmd == "status":
        state = collect(directory, task)
        coverage = summaries(task, state)
        if args.compact:
            coverage.pop("limitations")
        return {"revision": task["revision"], "pending_batches": state["pending_batches"],
                "coverage": coverage, "candidate_count": len(state["candidates"])}
    if args.cmd == "candidates":
        data = collect(directory, task)
        if args.output:
            target = Path(args.output).resolve()
            require(target.suffix.lower() == ".json", "候选输出须为 JSON 文件")
            write(target, data)
            return {"path": str(target), "candidate_count": len(data["candidates"])}
        return data
    if args.cmd == "review":
        data = review(directory, task, primary, sample_sources, staging(args.draft))
        return {"verification": str(directory / "verification.json"), "findings": len(data["report_rows"]),
                "coverage": data["coverage"]}
    if args.cmd == "report":
        return export(directory, task, args.output)
    raise Invalid("未识别的命令")


def main():
    try:
        data = dispatch(parser().parse_args())
        print(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False))
        return 0
    except (Invalid, ValueError, OSError, KeyError, TypeError, AttributeError, ImportError, RuntimeError,
            OverflowError, IndexError) as exc:
        print(json.dumps({"error": str(exc), "type": type(exc).__name__}, ensure_ascii=False), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
