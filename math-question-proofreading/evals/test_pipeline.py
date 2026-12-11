"""Exercise the source, isolation, arithmetic, and reporting contracts."""

from collections import Counter
from copy import deepcopy
from fractions import Fraction
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import sys
import unittest
from zipfile import ZipFile

from docx import Document
from PIL import Image
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen.canvas import Canvas

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from extract import pdf_units, prepare, read_json, render_pdf, word_units, write_json
from questions import crop, match, pack, progress, register, seal, suggest
from report import SYNC, build_document, collect, new_document
from verify import equal, exact


def question(**changes):
    row = {"set": "甲卷", "section": "一、计算", "number": "1", "loc": "甲卷第1题"}
    row["location"] = row.pop("loc")
    row.update(kind="计算", stem="求 1÷2。", recognition="verified")
    return dict(row, **changes)


def solving(row, **changes):
    data = {k: row[k] for k in ("id", "input_sha256")}
    data.update(isolation="staged", stem_check="题干成立", graph="none",
                result="1/2", outcome="unique", basis="1÷2＝1/2。")
    return dict(data, **changes)


def assessment(**changes):
    row = {"level": "confirmed", "component": "答案", "type": "答案错误", "location": "答案第1题",
           "original": "3/4", "reason": "运算结果不符", "basis": "1÷2＝1/2。",
           "suggestion": "改为1/2。", "root": "答案数值", "source_checked": True, "sync": True,
           "math": [[{"frac": ["1", "2"]}, "=", "0.5"]]}
    return dict(row, **changes)


class PipelineTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.task = self.base / "task"

    def body(self, rows=None, answer=True, solution=True, mode="standard", task=None):
        file = self.base / "body.json"
        write_json(file, {"mode": mode, "scope": "合成资料", "sources": ["甲卷"],
                          "materials": {"answer": answer, "solution": solution},
                          "shared": {"共同": "阅读材料：按表找条件。"},
                          "questions": rows or [question()]})
        return register(task or self.task, file)

    def candidate(self, text="3/4", **changes):
        row = {"set": "甲卷", "section": "一、计算", "number": "1", "location": "答案第1题",
               "text": text}
        return dict(row, **changes)

    def materials(self, *rows):
        path = self.base / "original.json"
        write_json(path, list(rows))
        return path

    def answer_check(self, value="3/4"):
        result = match(self.task, "answer", self.materials(self.candidate(value)), None)["items"][0]
        return {"answer": "checked", "answer_sha256": result["match_sha256"]}

    def test_exact_equivalence_and_dimension(self):
        self.assertEqual(exact("(1/3＋1/6)×50％"), Fraction(1, 4))
        self.assertTrue(equal("1/2", "0.5"))
        self.assertTrue(equal("１", "100", "米", "厘米"))
        self.assertFalse(equal("1", "1", "平方米", "米"))
        self.assertFalse(equal("3×5", "20"))
        self.assertFalse(equal("8+7", "14"))
        self.assertFalse(equal("14-4", "11"))
        with self.assertRaises(ValueError):
            exact("abs(-1)")

    def test_three_answer_variants_keep_same_pure_packet(self):
        packets = []
        results = []
        for index, original in enumerate(("1/2", "99/100", None)):
            task = self.base / f"case{index}"
            self.body(task=task, answer=original is not None, solution=False)
            pure = pack(task, None)
            packets.append(pure)
            results.append(exact("1÷2"))
            if original:
                source = self.materials(self.candidate(original))
                with self.assertRaisesRegex(ValueError, "先封存"):
                    match(task, "answer", source, None)
            seal(task, [solving(pure[0], result=str(results[-1]))])
            if original:
                matched = match(task, "answer", source, None)["items"][0]
                self.assertEqual(matched["candidates"][0]["text"], original)
        self.assertEqual(packets[0], packets[1])
        self.assertEqual(packets[0], packets[2])
        self.assertEqual(results, [Fraction(1, 2)] * 3)

    def test_reject_answer_fields_and_headings(self):
        with self.assertRaisesRegex(ValueError, "未允许字段"):
            self.body([question(answer="3/4")])
        with self.assertRaisesRegex(ValueError, "答案解析标题"):
            self.body([question(stem="求1÷2。\n答案：3/4")])

    def test_seal_is_not_overwritten_and_validates_question_digest(self):
        self.body()
        row = pack(self.task, None)[0]
        with self.assertRaisesRegex(ValueError, "不对应"):
            seal(self.task, [solving(row, input_sha256="fake")])
        seal(self.task, [solving(row)])
        with self.assertRaisesRegex(ValueError, "已封存"):
            seal(self.task, [solving(row, result="3/4")])
        self.assertEqual(progress(self.task)["sealed"], 1)

    def test_section_matching_and_ambiguities(self):
        self.body([question(), question(set="乙卷", location="乙卷第1题")])
        seal(self.task, [solving(row) for row in pack(self.task, None)])
        source = self.materials(self.candidate("α"), self.candidate("β"), self.candidate("γ", set="乙卷"),
                                self.candidate("未归属", number="9", location="答案第9题"))
        matches = match(self.task, "answer", source, None)
        self.assertEqual([row["state"] for row in matches["items"]], ["ambiguous", "candidate"])
        self.assertEqual(matches["items"][1]["candidates"][0]["text"], "γ")
        self.assertEqual(matches["unmatched_locations"], ["答案第9题"])

    def test_solution_gate_and_changed_answer_candidate(self):
        self.body()
        seal(self.task, [solving(pack(self.task, None)[0])])
        with self.assertRaisesRegex(ValueError, "先登记答案"):
            match(self.task, "solution", self.materials(self.candidate("过程")), None)
        first_check = self.answer_check()
        write_json(self.task / "review.json", {"Q00001": first_check})
        self.assertEqual(match(self.task, "solution",
                               self.materials(self.candidate("过程")), None)["items"][0]["state"], "candidate")
        self.answer_check("1/2")
        with self.assertRaisesRegex(ValueError, "配对已变"):
            collect(self.task, read_json(self.task / "roster.json"))

    def test_report_reopens_omml_and_keeps_answer_solution_distinct(self):
        roster = self.body()
        seal(self.task, [solving(pack(self.task, None)[0])])
        audit = self.answer_check()
        write_json(self.task / "review.json", {"Q00001": audit})
        result = match(self.task, "solution", self.materials(self.candidate("1÷2=3/4")), None)["items"][0]
        step = assessment(component="解析", type="等式错误", location="解析第1题第1步", original="1÷2=3/4",
                          root="解析等式", sync=False)
        audit.update(solution="checked", solution_sha256=result["match_sha256"], linkage="checked",
                     findings=[assessment(), assessment(), step])
        write_json(self.task / "review.json", {"Q00001": audit})
        review_data = collect(self.task, roster)
        self.assertEqual(review_data[0]["complete_question"], 1)
        document = build_document(roster, *review_data)
        buffer = BytesIO()
        document.save(buffer)
        buffer.seek(0)
        with ZipFile(buffer) as archive:
            self.assertIsNone(archive.testzip())
            markup = archive.read("word/document.xml")
            self.assertEqual(markup.count(b"<m:oMath>"), 2)
            self.assertIn(b"<m:f>", markup)
        reopened = Document(buffer)
        self.assertEqual(len(reopened.tables[0].rows), 3)
        self.assertIn(SYNC, reopened.tables[0].cell(1, 5).text)
        self.assertIn("等式错误", reopened.tables[0].cell(2, 2).text)

    def test_quick_deep_and_missing_data(self):
        quick = self.body(answer=False, solution=True, mode="quick")
        seal(self.task, [solving(pack(self.task, None)[0])])
        with self.assertRaisesRegex(ValueError, "快速模式"):
            match(self.task, "solution", self.materials(self.candidate()), None)
        write_json(self.task / "review.json", {"Q00001": {"linkage": "checked"}})
        result = collect(self.task, quick)
        self.assertEqual(result[2]["answer"], Counter(not_supplied=1))
        self.assertEqual(result[2]["solution"], Counter(skipped=1))
        deep = self.base / "deep"
        self.body(answer=False, solution=False, mode="deep", task=deep)
        problem = pack(deep, None)[0]
        with self.assertRaisesRegex(ValueError, "第二项核验"):
            seal(deep, [solving(problem)])
        seal(deep, [solving(problem, verification="1/2×2＝1")])

    def test_original_crop_hash_and_incomplete_status(self):
        full = self.base / "full.png"
        region = self.base / "region.png"
        Image.new("RGB", (80, 50), "white").save(full)
        crop(full, (10, 5, 70, 45), region)
        roster = self.body([question(figures=[{"path": "region.png", "location": "原页右上 (10,5,70,45)"}],
                                     recognition="unclear", note="分母模糊")], answer=False, solution=False)
        row = pack(self.task, None)[0]
        with self.assertRaisesRegex(ValueError, "图核对状态"):
            seal(self.task, [solving(row)])
        seal(self.task, [solving(row, graph="unclear", outcome="unclear", basis="分母尚不能辨认")])
        result = collect(self.task, roster)
        self.assertEqual(result[0]["complete_question"], 0)
        self.assertIn("分母模糊", result[3][0][1])
        image_file = self.task / "blind" / row["figures"][0]["path"]
        Image.new("RGB", (60, 40), "red").save(image_file)
        with self.assertRaisesRegex(ValueError, "题图已改变"):
            pack(self.task, None)

    def test_suggest_retains_continuation_and_shared_context_needs_check(self):
        file = self.base / "简卷.md"
        file.write_text("# 一、选择题\n共用材料\n\n### 第1题 求1÷2。\n\n(1) 说明你的理由。\n\n2. 下一题",
                        encoding="utf-8")
        extract = self.base / "extract"
        prepare(SimpleNamespace(workspace=extract, files=[file], encoding="utf-8-sig", scope="正文",
                                chars=9000, blocks=1, text_pages=12, visual_pages=6))
        result = suggest(extract, "甲卷", "一、选择题")
        self.assertEqual([row["number"] for row in result["candidates"]], ["1", "2"])
        self.assertIn("说明你的理由", result["candidates"][0]["stem"])
        self.assertTrue(result["uncertain_regions"])

    def test_word_pdf_extraction_and_render(self):
        word = BytesIO()
        doc = new_document()
        doc.add_paragraph("第1题")
        doc.add_table(rows=1, cols=1).cell(0, 0).text = "图表数据"
        doc.save(word)
        self.assertEqual([row["text"] for row in word_units(word)], ["第1题", "图表数据"])
        pdf_bytes = BytesIO()
        pdf = Canvas(pdf_bytes)
        pdf.drawString(100, 650, "1/3")
        pdf.showPage()
        pdf.drawImage(ImageReader(Image.new("RGB", (60, 40), "white")), 10, 10)
        pdf.save()
        self.assertEqual([row["mode"] for row in pdf_units(pdf_bytes)], ["text", "visual"])
        picture = BytesIO()
        render_pdf(pdf_bytes, 1, 1.0, picture)
        self.assertGreater(Image.open(picture).height, 500)


if __name__ == "__main__":
    unittest.main()
