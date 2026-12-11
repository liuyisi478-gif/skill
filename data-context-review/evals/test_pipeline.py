"""Exercise evidence, extraction and reporting without depending on a live website."""

from copy import deepcopy
from datetime import date
import io
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import sys
import unittest
from zipfile import ZipFile

from docx import Document
from docx.opc.constants import RELATIONSHIP_TYPE
from PIL import Image
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen.canvas import Canvas

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from extract import pdf_units, prepare, read_json, render_pdf, word_units, write_json
from facts import cache_status, get_record, key_for, put, validate
from report import SYNC_NOTE, build_document, collect, new_document, quote_positions


NOW = date(2026, 12, 11)


def mock_fact(**changes):
    record = {
        "claim": {"object": "测试设施", "kind": "真实数据", "metric": "长度", "assertion": "15",
                  "period": "2026年", "region": "测试地", "scope": "全长", "unit": "米", "dynamic": False},
        "result": "contradicted", "original": "测试设施的全长为15米。",
        "conclusion": "测试夹具设定的档案值为10米。", "checked": NOW.isoformat(),
        "sources": [{"title": "虚构档案（自动测试）", "publisher": "测试夹具",
                     "issued": "2026", "locator": "表1第2行", "evidence": "全长10米。",
                     "url": "https://example.org/archive#table-1", "opened": True, "tier": "primary"}],
    }
    record.update(changes)
    return record


def finding(**changes):
    row = {"level": "confirmed", "category": "真实数据", "type": "全长有误", "original": "全长为15米",
           "suggestion": "按对应档案修正数值", "reason": "档案的同口径值是10米",
           "basis": "已比对同年同口径的来源", "affects_problem": True}
    row.update(changes)
    return row


class PipelineTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.workspace = self.base / "task"
        self.cache = self.workspace / "facts"

    def manuscript(self, text="第1题　测试设施的全长为15米。\n\n第2题　测试设施的全长为15米。"):
        file = self.base / "稿件.md"
        file.write_text(text, encoding="utf-8")
        prepare(SimpleNamespace(workspace=self.workspace, files=[file], encoding="utf-8-sig",
                                scope="题干和参考阅读", chars=9000, blocks=100,
                                text_pages=12, visual_pages=6))
        return read_json(self.workspace / "manifest.json")

    def review(self, *entries):
        batch = "F01-B001"
        units = {f"F01-U{index:05}": result for index, result in enumerate(entries, 1)}
        write_json(self.workspace / "reviews" / f"{batch}.json", {"id": batch, "units": units})

    def test_scope_and_time_in_cache_key(self):
        claim = mock_fact()["claim"]
        baseline = key_for(claim)
        self.assertEqual(baseline, key_for(dict(claim, object=" 测试设施 ")))
        for field, value in {"scope": "桥面", "region": "另一地", "period": "2020年",
                             "unit": "千米", "assertion": "1.5", "dynamic": True}.items():
            self.assertNotEqual(baseline, key_for(dict(claim, **{field: value})), field)

    def test_cache_is_reused_until_expiry(self):
        record = mock_fact(valid_until="2026-12-11")
        record["claim"]["dynamic"] = True
        key = put(self.cache, record)
        saved = get_record(self.cache, key)
        self.assertEqual(cache_status(saved, NOW), "reusable")
        self.assertEqual(cache_status(saved, date(2026, 12, 12)), "stale")
        self.assertEqual(cache_status(saved, date(2026, 12, 10)), "stale")
        self.assertEqual(cache_status(get_record(self.cache, "0" * 64), NOW), "missing")

    def test_rejects_search_snippets_and_unreliable_conclusions(self):
        record = mock_fact()
        unopen = deepcopy(record)
        unopen["sources"][0]["opened"] = False
        with self.assertRaisesRegex(ValueError, "检查资料原文"):
            validate(unopen)
        record["sources"][0]["tier"] = "lead"
        with self.assertRaisesRegex(ValueError, "可靠资料"):
            validate(record)
        record["sources"] = []
        record["result"] = "unchecked"
        key = put(self.cache, record)
        self.assertEqual(cache_status(get_record(self.cache, key), NOW), "unresolved")

    def test_unversioned_current_evidence_and_older_writes_are_rejected(self):
        record = mock_fact()
        record["claim"]["dynamic"] = True
        with self.assertRaisesRegex(ValueError, "有效复查日期"):
            validate(record)
        put(self.cache, mock_fact())
        with self.assertRaisesRegex(ValueError, "更新"):
            put(self.cache, mock_fact(checked="2026-12-10"))

    def test_word_has_exact_tables_alert_and_clickable_source(self):
        manifest = self.manuscript()
        key = put(self.cache, mock_fact())
        row = finding(fact_key=key)
        self.review({"status": "reviewed", "findings": [row, row]},
                    {"status": "reviewed", "findings": [row]})
        data = collect(self.workspace, manifest, self.cache, NOW)
        document = build_document(manifest, *data)
        buffer = io.BytesIO()
        document.save(buffer)
        buffer.seek(0)
        with ZipFile(buffer) as archive:
            self.assertIsNone(archive.testzip())
        doc = Document(buffer)
        self.assertEqual([len(table.rows) for table in doc.tables], [2, 3])
        self.assertIn("第1行", doc.tables[1].cell(1, 1).text)
        self.assertIn("第3行", doc.tables[1].cell(2, 1).text)
        self.assertIn(SYNC_NOTE, doc.tables[1].cell(1, 5).text)
        self.assertIn("资料1", doc.tables[1].cell(2, 6).text)
        urls = [rel.target_ref for rel in doc.part.rels.values() if rel.reltype == RELATIONSHIP_TYPE.HYPERLINK]
        self.assertEqual(urls, ["https://example.org/archive#table-1"])

    def test_confirmed_fact_without_contradictory_verified_source_fails(self):
        manifest = self.manuscript()
        self.review({"status": "reviewed", "findings": [finding()]})
        with self.assertRaisesRegex(ValueError, "缺少资料"):
            collect(self.workspace, manifest, self.cache, NOW)
        key = put(self.cache, mock_fact(result="supported"))
        self.review({"status": "reviewed", "findings": [finding(fact_key=key)]})
        with self.assertRaisesRegex(ValueError, "未证实矛盾"):
            collect(self.workspace, manifest, self.cache, NOW)

    def test_missing_sources_are_separate_from_manuscript_coverage(self):
        manifest = self.manuscript()
        key = put(self.cache, mock_fact(result="unchecked", sources=[], conclusion="无联网条件"))
        self.review({"status": "reviewed", "findings": [
            finding(level="review", unfinished=True, fact_key=key, basis="无法联网且无本地来源")]})
        doc = build_document(manifest, *collect(self.workspace, manifest, self.cache, NOW))
        self.assertTrue(any("未完成事实核查 1 处" in p.text for p in doc.paragraphs))
        self.assertTrue(any("尚有覆盖缺口 1 个单元" in p.text for p in doc.paragraphs))
        self.assertTrue(any("在本次已完成的审校范围内" in p.text for p in doc.paragraphs))
        self.assertIn("无法联网", doc.tables[-1].cell(1, 2).text)

    def test_decimal_and_unit_variants_do_not_count_as_a_quote(self):
        for original, evidence in [("15千克", "1.5千克"), ("5千克", "1.5千克"),
                                   ("5米", "15米"), ("50米", "50千米"), ("15", "1 5")]:
            self.assertEqual(quote_positions(original, evidence), [])
        self.assertEqual(quote_positions("约1.5\n千克", "约1.5 千克"), [0])

    def test_visual_data_requires_original_page_evidence(self):
        path = self.base / "截图.png"
        Image.new("RGB", (80, 40), "white").save(path)
        prepare(SimpleNamespace(workspace=self.workspace, files=[path], encoding="utf-8-sig",
                                scope="图注", chars=9000, blocks=100, text_pages=12, visual_pages=6))
        manifest = read_json(self.workspace / "manifest.json")
        candidate = finding(category="生活数据", original="15千克", detail="图注第1行",
                            visual_evidence="原图：约1.5千克")
        self.review({"status": "reviewed", "visual_checked": True, "findings": [candidate]})
        with self.assertRaisesRegex(ValueError, "原页转录"):
            collect(self.workspace, manifest, self.cache, NOW)

    def test_word_and_pdf_structure_and_render(self):
        doc = new_document()
        doc.add_heading("数据资料", 1)
        doc.add_table(rows=1, cols=1).cell(0, 0).text = "约1.5千克"
        word = io.BytesIO()
        doc.save(word)
        nodes = list(word_units(word))
        self.assertEqual(nodes[1]["text"], "约1.5千克")
        self.assertIn("第1行第1列", nodes[1]["location"])
        buffer = io.BytesIO()
        pdf = Canvas(buffer)
        pdf.drawString(100, 640, "About 1.5 kg in 2026")
        pdf.showPage()
        image = ImageReader(Image.new("RGB", (60, 40), "white"))
        pdf.drawImage(image, 30, 30)
        pdf.showPage()
        pdf.drawImage(image, 30, 30)
        pdf.drawString(100, 640, "mixed")
        pdf.save()
        rows = list(pdf_units(buffer))
        self.assertEqual([r["mode"] for r in rows], ["text", "visual", "mixed"])
        self.assertEqual([r["page"] for r in rows], [1, 2, 3])
        self.assertIn("1.5 kg", rows[0]["text"])
        self.assertTrue(rows[0]["boxes"])
        image_out = io.BytesIO()
        render_pdf(buffer, 1, 1.5, image_out)
        self.assertGreater(Image.open(image_out).width, 400)


if __name__ == "__main__":
    unittest.main()
