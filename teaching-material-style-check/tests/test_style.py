"""Program gates plus an end-to-end synthetic task through fresh CLI processes."""
import json
from contextlib import closing
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

from fixtures import ROWS, NEXT, create, row_bbox

SKILL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL / "scripts"))
from check import compute_violation, evaluate
from core import Invalid, lock, read, record, validate_tree
from extract import inspect, page_pdf

# Manually transcribed comparison values for the deterministic benchmark.
# Independent vision and semantic discovery are evaluated separately.
CASES = [
    ("name", 1, "C01", "equals", "Worked example", "Worked illustration"),
    ("order", 1, "C02", "relative_order", ["warm","example","practice"], ["practice","warm","example"]),
    ("missing", 1, "C03", "required", ["check"], ["warm","example"]),
    ("repeat", 1, "C05", "unique", None, ["example","practice","practice"]),
    ("title-level", 1, "T02", "equals", 3, 2),
    ("jump", 1, "T05", "number_step", 1, [2,4]),
    ("duplicate", 1, "T05", "number_step", 1, [2,2]),
    ("reversed", 1, "T05", "number_step", 1, [2,1]),
    ("example", 1, "T07", "pattern", r"Example [0-9]+", "Example (1)"),
    ("sub", 1, "T08", "pattern", r"\([0-9]+\)", "[2]"),
    ("options", 1, "Q03", "pattern", r"[A-Z]\.", "A)"),
    ("first", 2, "T09", "number_step", 1, [9,11]),
    ("reset", 2, "T06", "number_start", 1, 3),
    ("answer", 2, "Q10", "equals", "inline", "next-line"),
    ("font", 2, "V01", "equals", "Helvetica", "Times-Roman"),
    ("size", 2, "V02", "tolerance", 11, 16),
    ("color", 2, "V05", "equals", [36,55,89,255], [184,64,64,255]),
    ("figure", 2, "G02", "equals", "unit after quantity", "unit absent"),
    ("table", 2, "G06", "equals", "thin border", "heavy border"),
    ("new", 2, "C04", "unexpected", ["warm","practice"], ["warm","practice","extension"]),
]
NO_CHANGE = [
    ("content", 2, "T01", "pattern", r"Topic: .+", "Topic: fractions and a longer problem stem"),
    ("continued", 2, "C01", "equals", "Practice (continued)", "Practice (continued)"),
    ("other-count", 2, "Q04", "one_of", ["one row","two rows"], "two rows"),
    ("scaled", 2, "V08", "tolerance", 1.5, 1.49),
    ("option-length", 2, "Q02", "equals", "choose one", "choose one"),
    ("normal-sequence", 2, "T05", "number_step", 1, [5,6]),
]


def write_json(path, payload):
    path.write_text(json.dumps({"schema_version": 1, **payload}, ensure_ascii=False), encoding="utf-8")
    return path


def loc(src, page, key, **extra):
    return {"source_id": src["source_id"], "unit": page, "detail": key, **extra}


def excerpt(page, key, manuscript=False):
    for row in (ROWS if page == 1 else NEXT):
        if row[0] == key:
            return row[2 if manuscript else 1]
    return key


def layout(page, key, name):
    try:
        box = row_bbox(page, key)
    except StopIteration:
        box = None
    return loc(name, page, key, **({"bbox": box} if box else {}))


class StyleTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        keep = os.environ.get("STYLE_TEST_ARTIFACTS")
        cls.temp = tempfile.TemporaryDirectory() if not keep else None
        cls.base = Path(keep).resolve() if keep else Path(cls.temp.name)
        cls.base.mkdir(parents=True, exist_ok=True)
        cls.paths = create(cls.base / "sources")
        cls.reference = inspect(cls.paths["ref"])
        cls.manuscript = inspect(cls.paths["ms"])
        cls.root = cls.base / "workspace"
        cls.task_path = cls.root / "books/test-book/tasks/run-1"

    @classmethod
    def tearDownClass(cls):
        if cls.temp:
            cls.temp.cleanup()

    def cli(self, *args, error=None):
        cmd = [sys.executable, "-B", "-X", "utf8", str(SKILL / "scripts/style_check.py"),
               "--root", str(self.root), *map(str, args)]
        result = subprocess.run(cmd, capture_output=True, encoding="utf-8")
        if error:
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertIn(error, result.stderr)
            return None
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def rule(self, case, **extra):
        key,page,code,op,expected,_ = case
        e = {**layout(page, key, self.reference), "excerpt": excerpt(page,key)}
        rule = {"check": code, "field": key,
                "scope": {"page_type":"practice", "function":key},
                "op": op, "expected": expected, "description": f"标准样稿 {e['excerpt']}。",
                "type": "fixed", "status": "inferred" if code == "C04" else "confirmed",
                "authority": "user", "authority_note": "合成测试的明确项目规则",
                "strength": "high", "evidence": [e], "exceptions": []}
        if op == "tolerance":
            rule.update(tolerance=0.05, calibration="合成文档已知测量范围")
        rule.update(extra)
        return rule

    def batch(self, page, selected):
        observations, elements = [], []
        for key, p, code, op, expected, actual in [*CASES, *NO_CHANGE]:
            if p != page:
                continue
            elem = {"element_id": key, "kind": "feature", "parent_id": None,
                    "loc": layout(page, key, self.manuscript), "raw": excerpt(page,key,True),
                    "scope": {"page_type":"practice","function":key},
                    "method": "pdf_text_and_visual", "confidence": "high"}
            obs = {"observation_id": "o-"+key,"element_id": key, "check": code, "field": key,
                   "value": actual, "actual": excerpt(page,key,True), "confidence":"high",
                   "ambiguous":False, "basis":"同页功能及相同栏目角色", "complete_scope":True}
            if op == "number_step":
                obs.update(adjacent_same_scope=True, continuity_basis="回查栏目内实际相邻题号",
                           related=[layout(1, "last", self.manuscript)
                                    if key == "first" else loc(self.manuscript,page,f"{key} 前一小题")])
            if op == "number_start":
                obs["reset_basis"] = "新练习栏目起点"
            if code.startswith("V"):
                obs["property_basis"] = "document"
            elements.append(elem)
            observations.append(obs)
        used = {o["check"] for o in observations}
        audit = {"loc":loc(self.manuscript,page,"原页"), "page_state":"reviewed",
                 "page_note":"原页独立清点了栏目、标题、题号、答案和图表",
                 "method":"page_recheck", "reading_order_checked":True,
                 "checks": {code: {"state":"checked" if code in used else "not_applicable",
                                   "reason":"逐项比对原页适用对象" if code in used else "本页无对应对象"}
                            for code in selected}}
        return {"context":"同一课时跨两页；第二页首题接第一页；第二页另有新栏目重置",
                "elements": elements, "observations":observations, "audit":[audit]}

    def test_01_inputs(self):
        import pypdfium2 as pdf
        data = self.cli("inspect", *self.paths.values(), self.base/"missing.pdf")["sources"]
        index = {e["name"]: e for e in data}
        self.assertEqual(index["standard.pdf"]["units"], 2)
        self.assertEqual(index["sample-page1.png"]["units"], 1)
        self.assertEqual(index["sample-page2.png"]["units"], 1)
        self.assertIsNotNone(index["encrypted.pdf"]["error"])
        self.assertIsNotNone(index["unreadable.docx"]["error"])
        self.assertIsNotNone(index["missing.pdf"]["error"])
        p = self.base/"extract.json"
        self.cli("extract", self.paths["ref"], "--units", 1, 2, "--output", p)
        out = record(p)
        self.assertIn("Worked example", out["units"][0]["raw"])
        self.assertTrue(any(s.get("attributes",{}).get("size_pt") == 11
                            for s in out["units"][0]["spans"]))
        self.cli("extract", self.paths["scan"], "--units", 1, "--output", p)
        self.assertEqual(record(p)["units"][0]["status"], "visual_required")
        self.cli("extract", self.paths["word"], "--units", 1, "--output", p)
        out = record(p)
        self.assertEqual([b["kind"] for b in out["units"][0]["blocks"]], ["paragraph","paragraph","table"])
        self.assertIn("Analysis follows", out["units"][0]["blocks"][1]["raw"])
        self.assertIn("Heading1", out["units"][0]["blocks"][0]["styles"][0]["id"])
        self.cli("crop", self.paths["scan"], "--unit", 1, "--bbox", *row_bbox(1,"name"),
                 "--output", self.base/"from-scan.png")
        with closing(pdf.PdfDocument(self.paths["ms"])) as pdfdoc:
            page = page_pdf(pdfdoc, 2)
        for attr, value in (("font_raw","Times-Roman"),("size_pt",16),("fill_rgba",[184,64,64,255])):
            self.assertTrue(any(s.get("attributes",{}).get(attr) == value for s in page["spans"]),
                            (attr, value))

    def test_02_pipeline(self):
        started = time.perf_counter()
        selected = list(dict.fromkeys(c[2] for c in [*CASES,*NO_CHANGE]))
        self.cli("init","test-book","合成数学教辅")
        base = write_json(self.base/"learn.json", {
            "sample_intent":"standard_sample", "note":"合成文字层样稿",
            "rules":[self.rule(c) for c in [*CASES,*NO_CHANGE]],
            "coverage":[{**loc(self.reference,p,"原页"),"state":"observed","note":"已读"} for p in (1,2)]})
        self.assertEqual(self.cli("learn","test-book",self.paths["ref"],"--draft",base,"--expect-revision",0)["revision"],1)
        self.assertEqual(len(self.cli("show","test-book")["rules"]), len(CASES)+len(NO_CHANGE))
        images = [inspect(self.paths[k]) for k in ("image1","image2","scan","word")]
        incremental = write_json(self.base/"add.json", {
            "sample_intent":"standard_sample", "note":"增量截图、扫描和答案",
            "coverage":[{**loc(s,1,"样稿", **({"block":1} if s["kind"]=="docx" else {})),
                         "state":"observed","note":"回查真实样稿"} for s in images]})
        self.cli("learn","test-book",*(s["path"] for s in images),"--draft",incremental,"--expect-revision",1)
        self.assertEqual(len(self.cli("show","test-book")["sources"]),5)
        self.cli("start","test-book","run-1",self.paths["ms"],"--revision",1,
                 "--day","2026-12-04","--batch-size",1,"--checks",*selected)
        for page in (1,2):
            batch_id=f"b-{page:04}"
            self.cli("extract-batch","test-book","run-1",batch_id)
            draft=write_json(self.base/f"page{page}.json",self.batch(page,selected))
            self.cli("check-batch","test-book","run-1",batch_id,"--draft",draft)
            if page == 1:
                status=self.cli("status","test-book","run-1")
                self.assertEqual(status["pending_batches"],["b-0002"])
                self.assertEqual(status["coverage"]["reviewed_page_units"],1)
                self.cli("check-batch","test-book","run-1",batch_id,"--draft",draft)
        found=self.cli("candidates","test-book","run-1")
        expected={(c[0],c[1]) for c in CASES}
        predicted={(c["field"],c["loc"]["unit"]) for c in found["candidates"].values()}
        self.assertSetEqual(predicted,expected)
        decisions=[]
        for cid,c in found["candidates"].items():
            decision={"candidate_id":cid,"outcome":"confirmed_difference" if c["eligible"] else "needs_confirmation",
                      "reason":f"逐页回查  {c['standard']}  稿件显示 {c['actual']}",
                      "sample_reopened":True, "manuscript_reopened":True,
                      "checks_note":"已比对两侧原页及同类适用范围，排除不同内容、分页和截图缩放。"}
            if c["check"] == "G06":
                decision["crops"]={"sample":c["evidence"][0],"manuscript":c["loc"]}
            decisions.append(decision)
        rev=write_json(self.base/"review.json",{"batch_hashes":found["batch_hashes"],"decisions":decisions})
        incomplete=write_json(self.base/"incomplete.json",{"batch_hashes":found["batch_hashes"],"decisions":decisions[:-1]})
        self.cli("review","test-book","run-1","--draft",incomplete,error="逐条二次复核")
        self.cli("review","test-book","run-1","--draft",rev)
        blocked_output = self.base / "occupied-output"
        blocked_output.write_text("occupied", encoding="utf-8")
        self.cli("report","test-book","run-1","--output",blocked_output,error="FileExistsError")
        self.assertTrue((self.task_path/"verification.json").is_file())
        report=self.cli("report","test-book","run-1")
        self.assertEqual(report["confirmed"],len(CASES)-1)
        self.assertEqual(report["needs_confirmation"],1)
        from zipfile import ZipFile
        from docx import Document
        with ZipFile(report["path"]) as package:
            self.assertIsNone(package.testzip())
            self.assertEqual(sum(n.startswith("word/media/") for n in package.namelist()),2)
        document = Document(report["path"])
        self.assertEqual(len(document.inline_shapes),2)
        self.assertTrue(all("。。" not in p.text for p in document.paragraphs))
        original=self.paths["ms"].read_bytes()
        try:
            self.paths["ms"].write_bytes(original+b"\nchanged")
            self.cli("status","test-book","run-1",error="来源发生变化")
            report2=self.cli("report","test-book","run-1")
            self.assertNotEqual(report["path"],report2["path"])
        finally:
            self.paths["ms"].write_bytes(original)
        self.cli("init","another-edition","同系列另册")
        series=write_json(self.base/"series.json",{
            "sample_intent":"standard_sample","note":"本册确认例外并锁定系列基准",
            "series":[{"book_id":"test-book","revision":1,"checks":["C01","Q03"],"scope":{"page_type":"practice"}}],
            "series_authorization":"用户允许合成测试复用这些项目",
            "rules":[self.rule(CASES[0],expected="Worked illustration")]})
        self.cli("learn","another-edition", self.paths["ref"],"--draft",series,"--expect-revision",0)
        self.assertEqual(len(self.cli("books")["books"]),2)
        from reference import effective_reference, load_ref, select_rule
        effective,_=effective_reference(self.root,load_ref(self.root,"another-edition"))
        self.assertEqual(select_rule(effective,"C01","name",{"page_type":"practice","function":"name"})["expected"],
                         "Worked illustration")
        self.assertEqual(select_rule(effective,"Q03","options",{"page_type":"practice","function":"options"})["origin"],
                         "test-book")
        coverage=report["coverage"]
        metrics={"planted":len(expected),"found":len(expected & predicted),"missed":len(expected-predicted),
                 "false_positives":len(predicted-expected),"recall":len(expected&predicted)/len(expected),
                 "precision":len(expected&predicted)/len(predicted),"elapsed_seconds":round(time.perf_counter()-started,2),
                 "coverage":coverage["matrix"],
                 "page_coverage":[coverage["reviewed_page_units"],coverage["selected_page_units"]],
                 "checked_applicable_cells":[coverage["matrix"]["checked"],
                                            sum(n for s,n in coverage["matrix"].items() if s != "not_applicable")],
                 "report":report["path"]}
        write_json(self.base/"metrics.json",metrics)
        print("METRICS", json.dumps(metrics,ensure_ascii=False))

    def test_03_guards(self):
        context={"page_type":"practice","function":"missing"}
        element={"element_id":"z","scope":context,"loc":loc(self.manuscript,1,"anchor"),"confidence":"high"}
        rule=dict(self.rule(CASES[2]),priority=1,origin="test",origin_revision=1,rule_id="r1")
        observation={"check":"C03","field":"missing","value":[],"confidence":"high","basis":"同类栏目",
                     "ambiguous":False,"actual":"片段只有标题"}
        self.assertEqual(evaluate(observation,element,[rule])[0],"needs_review")
        observation.update(complete_scope=True,ambiguous=True)
        self.assertFalse(evaluate(observation,element,[rule])[2]["eligible"])
        observation["ambiguous"]=False
        self.assertTrue(evaluate(observation,element,[rule])[2]["eligible"])
        self.assertEqual(evaluate(observation,element,[dict(rule,status="conflicting")])[2]["rule_status"],
                         "conflicting")
        self.assertIsNone(evaluate(observation,element,[dict(rule,type="variable")])[2])
        self.assertIsNone(evaluate(observation,element,[dict(rule,scope={"page_type":"exam"})])[2])
        self.assertIsNone(evaluate(observation,element,[dict(rule,exceptions=[{"scope":context}])])[2])
        self.assertFalse(compute_violation(self.rule(CASES[2]),{"value":["warm","check"]}))
        bad=self.base/"duplicate-keys.json"
        bad.write_text('{"schema_version":1,"schema_version":2}',encoding="utf-8")
        with self.assertRaisesRegex(Invalid,"重复键"):
            read(bad)
        with self.assertRaisesRegex(Invalid,"上级元素"):
            validate_tree([{"element_id":"e","kind":"column","raw":"标题","scope":context,
                            "method":"vision","confidence":"high","loc":element["loc"],"parent_id":"e"}],
                          {self.manuscript["source_id"]: self.manuscript})
        with lock(self.base/"lock-test"):
            with self.assertRaises(Invalid):
                with lock(self.base/"lock-test"):
                    self.fail("同一锁不能同时持有")

    def test_04_failure_and_no_findings(self):
        self.cli("init","failure","异常分支样本")
        draft=write_json(self.base/"failure-learn.json", {
            "sample_intent":"standard_sample", "note":"验证不可读范围",
            "rules":[self.rule(CASES[0])]})
        self.cli("learn","failure",self.paths["ref"],"--draft",draft,"--expect-revision",0)
        self.cli("start","failure","bad-pages", self.paths["scan"], self.paths["encrypted"],
                 "--day","2026-12-04","--checks","C01")
        self.cli("extract-batch","failure","bad-pages","b-0001")
        scan=inspect(self.paths["scan"])
        batch={"context":"扫描图像未能回查，当前批次保留未核对原因",
               "elements":[], "observations":[],
               "audit":[{"loc":loc(scan,1,"扫描页"),"page_state":"failed","page_note":"视觉能力不可用",
                         "checks":{"C01":{"state":"failed","reason":"无可用文字层与视觉能力"}}}]}
        path=write_json(self.base/"failure-batch.json",batch)
        self.cli("check-batch","failure","bad-pages","b-0001","--draft",path)
        inventory=self.cli("candidates","failure","bad-pages")
        verification=write_json(self.base/"failure-review.json",{
            "batch_hashes":inventory["batch_hashes"],"decisions":[]})
        self.cli("review","failure","bad-pages","--draft",verification)
        result=self.cli("report","failure","bad-pages")
        from docx import Document
        texts="\n".join(p.text for p in Document(result["path"]).paragraphs)
        self.assertIn("尚无已完成的适用核对项",texts)
        self.assertIn("encrypted.pdf",texts)
        self.assertEqual(result["coverage"]["matrix"]["failed"],1)
        location=self.root/"books/failure/tasks/bad-pages/batches/b-0001.json"
        data=location.read_bytes()
        location.write_bytes(b"{")
        self.cli("status","failure","bad-pages",error="JSONDecodeError")
        location.write_bytes(data)
        location.unlink()
        self.assertEqual(self.cli("status","failure","bad-pages")["pending_batches"],["b-0001"])
        self.cli("report","failure","bad-pages",error="批次")

        self.cli("start","failure","clean", self.paths["ref"],"--day","2026-12-04","--checks","C01")
        self.cli("extract-batch","failure","clean","b-0001")
        pages=[{"loc":loc(self.reference,p,"已读栏目"),"page_state":"reviewed","page_note":"逐页清点同类栏目",
                "reading_order_checked":True,"method":"rendered_page",
                "checks":{"C01":{"state":"checked","reason":"同类栏目原文一致",
                                 "manual_scopes":[{"scope":{"page_type":"practice","function":"name"},
                                                   "field":"name","evidence":"第一栏原文 Worked example"}]}}}
               for p in (1,2)]
        clean=write_json(self.base/"clean-batch.json",{"context":"两个样页的题型和栏目均已回查",
                         "elements":[],"observations":[],"audit":pages})
        self.cli("check-batch","failure","clean","b-0001","--draft",clean)
        inventory=self.cli("candidates","failure","clean")
        verification=write_json(self.base/"clean-review.json",{
            "batch_hashes":inventory["batch_hashes"],"decisions":[]})
        self.cli("review","failure","clean","--draft",verification)
        report=self.cli("report","failure","clean")
        self.assertEqual(report["confirmed"],0)
        texts="\n".join(p.text for p in Document(report["path"]).paragraphs)
        self.assertIn("在已完成核对的范围内，未发现体例差异。",texts)

    def test_05_prepare_resume_and_close_a_hundred_pages(self):
        from reportlab.pdfgen import canvas

        sources = []
        for number, total in enumerate((52, 48), 1):
            path = self.base / f"long-{number}.pdf"
            pdf = canvas.Canvas(str(path), invariant=1)
            for page in range(1, total + 1):
                pdf.drawString(36, 780, "Worked illustration" if page == 17 else "Worked example")
                pdf.drawString(36, 730, "This paragraph discusses the heading Worked example.")
                pdf.drawString(36, 32, str(page))
                pdf.showPage()
            pdf.save()
            sources.append(path)

        self.cli("init", "long", "长稿流程验收")
        learning = write_json(self.base / "long-learning.json", {
            "sample_intent": "standard_sample", "note": "标题规则合成样本",
            "rules": [self.rule(CASES[0], authority="sample", status="inferred")],
        })
        self.cli("learn", "long", self.paths["ref"], "--draft", learning, "--expect-revision", 0)
        self.cli("start", "long", "body", *sources, "--day", "2026-12-04",
                 "--batch-size", 10, "--checks", "C01", "T03")
        initial = self.cli("prepare", "long", "body")
        self.assertEqual(sum(p["pages"] for p in initial["packets"]), 100)
        self.assertEqual(sum(p["title_suggestions"] for p in initial["packets"]), 98)
        self.assertEqual(initial["reviewed_pages"], 0)
        self.assertEqual(initial["rule_counts"]["T03"], {"confirmed": 0, "inferred": 0})
        resumed = self.cli("prepare", "long", "body")
        self.assertTrue(all(p["reused_extraction"] for p in resumed["packets"]))

        def page_record(page):
            loc = page["loc"]
            result = {**loc, "state": "reviewed", "note": "测试按原页角色复点栏目及阅读顺序",
                      "method": "fixture", "reading_order_checked": True, "checked": ["C01"]}
            if page["suggestions"]:
                result["accept"] = [page["suggestions"][0]["id"]]
            else:
                result["observations"] = [{
                    "check": "C01", "field": "name", "scope": {"page_type": "practice", "function": "name"},
                    "detail": "上方独立栏目标题", "actual": "Worked illustration",
                    "value": "Worked illustration", "basis": "同用途的上方独立栏目",
                }]
            return result

        first = None
        for batch in resumed["packets"]:
            raw = record(Path(batch["packet"]))
            pages = [page_record(page) for page in raw["pages"]]
            draft = {"extraction_hash": raw["extraction_hash"], "context": "两份稿件各自核对原页", "pages": pages}
            if first is None:
                first = (batch["batch"], draft)
                stale = write_json(self.base / "stale-prepared.json", {**draft, "extraction_hash": "outdated"})
                self.cli("check-batch", "long", "body", batch["batch"], "--draft", stale, error="旧提取")
                pending = {**pages[0], "checked": [], "accept": []}
                draft = {**draft, "pages": [pending, *pages[1:]]}
            self.cli("check-batch", "long", "body", batch["batch"],
                     "--draft", write_json(self.base / "long-batch.json", draft))

        state = self.cli("prepare", "long", "body")
        self.assertEqual(state["pending_batches"], [])
        self.assertEqual(state["batches_with_pending_items"], [first[0]])
        self.assertEqual(state["reviewed_pages"], 100)
        self.assertEqual(state["coverage"]["uncovered"], 100)
        self.assertEqual(state["coverage"]["pending"], 1)
        self.cli("check-batch", "long", "body", first[0],
                 "--draft", write_json(self.base / "long-first.json", first[1]), "--replace")
        state = self.cli("prepare", "long", "body")
        self.assertEqual(state["next"], "review")
        draft_path = Path(state["review_draft"])
        decisions = record(draft_path)
        self.assertEqual(len(decisions["candidates"]), 2)
        for item in decisions["decisions"]:
            item.update(outcome="needs_confirmation", reason="实际异文，样稿规则尚属推断",
                        sample_reopened=True, manuscript_reopened=True,
                        checks_note="比较了两份稿件各自第17页的同用途标题")
        write_json(draft_path, decisions)
        self.assertEqual(self.cli("prepare", "long", "body")["review_draft"], str(draft_path))
        self.assertEqual(record(draft_path)["decisions"][0]["outcome"], "needs_confirmation")
        self.cli("review", "long", "body", "--draft", draft_path)
        self.assertEqual(self.cli("prepare", "long", "body")["next"], "report")
        report = self.cli("report", "long", "body")
        self.assertEqual(report["needs_confirmation"], 2)
        self.assertEqual(report["coverage"]["reviewed_page_units"], 100)
        self.assertEqual(report["coverage"]["matrix"]["uncovered"], 100)
        self.assertEqual(self.cli("prepare", "long", "body")["report"], report["path"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
