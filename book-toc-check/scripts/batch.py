"""Run one deterministic phase across independent book configurations; continue on failure."""
import argparse
import json
import toc_check


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("phase", choices=["extract", "check", "selfcheck", "compare"])
    p.add_argument("configs", nargs="+")
    args = p.parse_args()
    failures = 0
    for path in args.configs:
        try:
            c = toc_check.config(path)
            result = getattr(toc_check, args.phase)(c)
            failed = isinstance(result, list) and any("error" in r or r.get("passed") is False for r in result)
            failures += failed
            print(json.dumps({"config": path, "failed": failed, "result": result}, ensure_ascii=False))
        except Exception as exc:
            failures += 1
            print(json.dumps({"config": path, "failed": True, "error": str(exc)}, ensure_ascii=False))
    return 2 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
