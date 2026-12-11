"""Run using python -B -m unittest discover -s evals -v (PDF fixtures use reportlab)."""

import contextlib
import io
from pathlib import Path
from types import SimpleNamespace
from tempfile import TemporaryDirectory
import sys
import unittest
from zipfile import ZipFile

from docx import Document
from PIL import Image
from reportlab.pdfgen.canvas import Canvas

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from extract import image_units, pdf_units, plan, prepare, read_json, render_pdf, text_units, word_units, write_json
from report import collect, make_report, new_document


class PipelineTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.workspace = self.base / "work"

    def setup_sources(self, *files):
        with contextlib.redirect_stdout(io.StringIO()):
            prepare(SimpleNamespace(workspace=self.workspace, files=files, encoding="utf-8-sig",
                                    scope="所附稿件", chars=9000, blocks=100,
                                    text_pages=12, visual_pages=6))
        return read_json(self.workspace / "manifest.json")

    def checkpoint(self, batch, **units):
        write_json(self.workspace / "reviews" / f"{batch}.json", {"id": batch, "units": units})

    def report_data(self, manifest):
        return collect(self.workspace, manifest)

    def make_text(self):
        path = self.base / "小学 数学正文.txt"
        path.write_text("第5题 在接在厉。第6题 在接在厉。\n\n小明告诉小华，他的书丢了。", encoding="utf-8")
        return path

    def typo(self, **extra):
        return {"level": "confirmed", "category": "字词", "type": "固定词语误写",
                "original": "在接在厉", "suggestion": "再接再厉", "reason": "书写错误",
                "basis": "核对原文", **extra}

    def test_word_order_tables_and_header(self):
        path = self.base / "正文.docx"
        doc = new_document()
        doc.sections[0].header.paragraphs[0].text = "第一节"
        doc.add_heading("第3题", level=1)
        table = doc.add_table(rows=2, cols=2)
        table.cell(1, 0).merge(table.cell(1, 1)).text = "每组人数"
        table.cell(0, 1).add_table(rows=1, cols=1).cell(0, 0).text = "内表"
        doc.add_paragraph("题目解析")
        doc.save(path)
        units = list(word_units(path))
        self.assertEqual([item["text"] for item in units], ["第3题", "内表", "每组人数", "题目解析", "第一节"])
        self.assertIn("第1行第2列", units[1]["location"])
        self.assertIn("第2行第1列", units[2]["location"])
        self.assertNotIn("页", units[3]["location"])

    def test_text_and_markdown_line_positions(self):
        path = self.base / "答 案.md"
        path.write_text("# 答案\n\n1. 还剩12个\n\n![图](plot.png)\n", encoding="utf-8-sig")
        units = list(text_units(path, "utf-8-sig"))
        self.assertEqual([row["location"] for row in units], ["第1行", "第3行", "第5行"])
        self.assertEqual(units[0]["text"], "# 答案")
        self.assertEqual(units[-1]["mode"], "mixed")

    def test_pdf_text_scan_mixed_and_render(self):
        image = self.base / "图.png"
        Image.new("RGB", (60, 40), "white").save(image)
        stream = io.BytesIO()
        pdf = Canvas(stream)
        pdf.drawString(100, 640, "Page text")
        pdf.showPage()
        pdf.drawImage(str(image), 30, 30)
        pdf.showPage()
        pdf.drawImage(str(image), 30, 30)
        pdf.drawString(100, 640, "Figure caption")
        pdf.save()
        stream.seek(0)
        rows = list(pdf_units(stream))
        self.assertEqual([row["mode"] for row in rows], ["text", "visual", "mixed"])
        self.assertIn("Page text", rows[0]["text"])
        self.assertTrue(rows[0]["boxes"])
        self.assertEqual([row["page"] for row in rows], [1, 2, 3])
        output = self.base / "scan-page.png"
        stream.seek(0)
        render_pdf(stream, 1, 2, output)
        with Image.open(output) as rendered:
            self.assertGreater(rendered.width, 900)

    def test_image_frames_and_visual_evidence(self):
        path = self.base / "图注.tiff"
        image = Image.new("RGB", (60, 40), "white")
        image.save(path, save_all=True, append_images=[Image.new("RGB", (60, 40), "black")])
        self.assertEqual(len(list(image_units(path))), 2)
        manifest = self.setup_sources(path)
        self.checkpoint("F01-B001", **{"F01-U00001": {"status": "reviewed"}})
        with self.assertRaisesRegex(ValueError, "须核对"):
            self.report_data(manifest)
        self.checkpoint("F01-B001", **{"F01-U00001": {
            "status": "partial", "visual_checked": True, "note": "右侧图注被遮挡",
            "findings": [self.typo(visual_evidence="我们要在接在厉。", detail="左侧图注")]}})
        cover, findings, _ = self.report_data(manifest)
        self.assertIn("图像第1帧 · 左侧图注", findings[0][3])
        self.assertEqual([item[1] for item in cover[0][1]], ["partial", "pending"])

    def test_report_groups_sorts_and_reopens(self):
        text = self.make_text()
        answer = self.base / "答案.txt"
        answer.write_text("在接在厉", encoding="utf-8")
        manifest = self.setup_sources(text, answer)
        first = self.typo(occurrence=1, detail="第5题")
        second = self.typo(occurrence=2, detail="第6题")
        review = {"level": "review", "category": "语言歧义", "type": "指代歧义",
                  "original": "他的书", "suggestion": "确认书的主人", "reason": "指代未明", "basis": "通读上下文"}
        self.checkpoint("F01-B001", **{"F01-U00001": {
            "status": "reviewed", "findings": [second, first, first]},
            "F01-U00002": {"status": "reviewed", "findings": [review]}})
        self.checkpoint("F02-B001", **{"F02-U00001": {"status": "reviewed", "findings": [self.typo()]}})
        output = self.base / "合成报告.docx"
        with contextlib.redirect_stdout(io.StringIO()):
            make_report(output, manifest, *self.report_data(manifest))
        with ZipFile(output) as archive:
            self.assertIsNone(archive.testzip())
        doc = Document(output)
        self.assertEqual([len(table.rows) for table in doc.tables], [3, 4, 2])
        self.assertIn("第5题", doc.tables[1].cell(1, 1).text)
        self.assertIn("第6题", doc.tables[1].cell(2, 1).text)
        self.assertIn("答案.txt", doc.tables[1].cell(3, 1).text)
        self.assertIn("确认书的主人", doc.tables[2].cell(1, 4).text)

    def test_rejects_wrong_quote_and_ambiguous_occurrence(self):
        manifest = self.setup_sources(self.make_text())
        for candidate in (self.typo(), self.typo(original="再接再厉")):
            self.checkpoint("F01-B001", **{"F01-U00001": {"status": "reviewed", "findings": [candidate]}})
            with self.assertRaisesRegex(ValueError, "原文不匹配"):
                self.report_data(manifest)

    def test_resume_counts_and_rejects_changed_source(self):
        source = self.make_text()
        manifest = self.setup_sources(source)
        self.checkpoint("F01-B001", **{"F01-U00001": {"status": "reviewed"}})
        stream = io.StringIO()
        with contextlib.redirect_stdout(stream):
            plan(SimpleNamespace(workspace=self.workspace))
        self.assertIn('"remaining_or_partial": 1', stream.getvalue())
        with self.assertRaisesRegex(ValueError, "已登记"):
            self.setup_sources(source)
        source.write_text("更新后的稿件", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "已变化"):
            self.report_data(manifest)

    def test_file_error_and_blank_result(self):
        broken = self.base / "加密或破损.docx"
        broken.write_text("invalid zip", encoding="utf-8")
        manifest = self.setup_sources(self.make_text(), broken)
        self.checkpoint("F01-B001", **{"F01-U00001": {"status": "reviewed"},
                                       "F01-U00002": {"status": "excluded", "note": "仅审第1段"}})
        output = self.base / "部分覆盖.docx"
        with contextlib.redirect_stdout(io.StringIO()):
            make_report(output, manifest, *self.report_data(manifest))
        doc = Document(output)
        self.assertTrue(any("本次已完成的审校范围内" in row.text for row in doc.paragraphs))
        self.assertIn("读取失败", doc.tables[-1].cell(2, 3).text)


if __name__ == "__main__":
    unittest.main()
