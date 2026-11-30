"""Coverage, real-case replay, and conservative layout regression tests."""
import importlib.util
import json
from pathlib import Path
import unittest
import pymupdf

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("toc_enhanced", ROOT / "scripts/toc_check.py")
toc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(toc)
FIXTURE = json.loads((Path(__file__).parent / "fixtures/real_cases.json").read_text(encoding="utf-8"))


def record(raw="内容甲", kind="文章标题", number="1", page="10"):
    return dict(raw=raw, normalized=toc.norm(raw), type=kind, parent="专题甲", number=number, order="1",
                toc_page=page, printed_page=page, body_page=toc.NA, pdf_page="1", doubt="", heading_label="知识点")


def relation(checks=None):
    return dict(id="r", left="toc", right="body", checks=checks or ["text", "number", "page"],
                left_page="toc_page", right_page="printed_page")


class CompletionTests(unittest.TestCase):
    def run_check(self, rows=None, checks=None, wanted=None, types=None, add_manifest=True):
        r = relation(checks)
        if types is not None:
            r["types"] = types
        c = dict(files=[{"id":"toc"},{"id":"body"}], relations=[r])
        if add_manifest:
            c["requirements"] = wanted or [{"relation":"r","types":["文章标题"],"checks":["text","number","page"]}]
        rows = rows or {"toc":[record()], "body":[record()]}
        results = [toc.compare_rows(rows["toc"], rows["body"], r)]
        return toc.completion_checklist(c, rows, results, {})

    def test_no_manifest_cannot_claim_all_requested_checks_completed(self):
        result=self.run_check(add_manifest=False)
        self.assertFalse(result["complete"])
        self.assertFalse(result["requirements_declared"])

    def test_disabled_requested_check_is_explicitly_not_checked(self):
        result=self.run_check(checks=["text"])
        states={i["check"]:i["status"] for i in result["items"]}
        self.assertEqual(states,{"text":"checked","number":"not_checked","page":"not_checked"})
        self.assertFalse(result["complete"])

    def test_missing_one_required_type_is_not_hidden_by_another_type(self):
        req=[{"relation":"r","types":["文章标题","栏目内容"],"checks":["text"]}]
        result=self.run_check(wanted=req)
        self.assertEqual([i["status"] for i in result["items"]],["checked","not_extracted"])

    def test_unknown_page_is_not_a_successful_page_check(self):
        rows={"toc":[record(page=toc.UNKNOWN)],"body":[record(page=toc.UNKNOWN)]}
        result=self.run_check(rows=rows)
        item=next(i for i in result["items"] if i["check"]=="page")
        self.assertEqual(item["status"],"unidentified")
        self.assertEqual(item["unidentified_count"],2)

    def test_checked_with_difference_is_still_an_executed_check(self):
        rows={"toc":[record(page="10")],"body":[record(page="11")]}
        result=self.run_check(rows=rows)
        self.assertTrue(result["complete"])
        self.assertEqual(next(i["differences"] for i in result["items"] if i["check"]=="page"),1)

    def test_filtered_required_type_is_not_marked_checked(self):
        result=self.run_check(types=["栏目内容"])
        self.assertTrue(all(i["status"]=="not_checked" for i in result["items"]))

    def test_unmatched_text_is_partial_even_if_missing_check_disabled(self):
        rows={"toc":[record("甲甲甲",number=toc.UNKNOWN)],"body":[record("乙乙乙",number=toc.UNKNOWN)]}
        result=self.run_check(rows=rows,checks=["text"],wanted=[{"relation":"r","types":["文章标题"],"checks":["text"]}])
        self.assertEqual(result["items"][0]["status"],"partially_checked")

    def test_unread_label_remains_unidentified(self):
        a,b=record(kind="栏目内容"),record(kind="栏目内容")
        b["heading_label"]=toc.UNKNOWN
        result=self.run_check(rows={"toc":[a],"body":[b]},checks=["label"],
                              wanted=[{"relation":"r","types":["栏目内容"],"checks":["label"]}])
        self.assertEqual(result["items"][0]["status"],"unidentified")

    def test_empty_internal_structure_statistics_are_not_coverage(self):
        rows={"body":[record(kind="文章标题")]}
        c={"files":[{"id":"body"}],"requirements":[{"file":"body","types":["栏目内容"],"checks":["label_distribution"]}]}
        result=toc.completion_checklist(c,rows,[],{"body":toc.audit_structure(rows["body"])})
        self.assertEqual(result["items"][0]["status"],"not_extracted")


class RealCaseTests(unittest.TestCase):
    def test_real_comparison_cases(self):
        for case in FIXTURE["comparison_cases"]:
            with self.subTest(case=case["name"]):
                a=record(case["left"],number=case["number"],page=case["left_page"])
                b=record(case["right"],number=case["number"],page=case["right_page"])
                a["parent"]=b["parent"]=case["parent"]
                result=toc.compare_rows([a],[b],relation())
                self.assertEqual([x["kind"] for x in result["suspected"]],case["expected"])

    def test_real_topic_frequency_case(self):
        rows=[]
        for group in FIXTURE["topic_case"]:
            for n,p in zip(group["numbers"],group["entry_pages"]):
                r=record(number=str(n)); r.update(parent=group["topic"],pdf_page=str(p)); rows.append(r)
            for p in group["header_pages"]:
                r=record(group["topic"],kind="专题"); r["pdf_page"]=str(p); rows.append(r)
        result=toc.audit_structure(rows)
        self.assertIn("topic_pattern_mixed",[q["kind"] for q in result["questions"]])
        self.assertEqual([p["occurrences"] for p in result["topic_profiles"]],[1,3])

    def test_real_visual_label_distribution_case(self):
        case=FIXTURE["labels_case"]
        rows=[]
        for n in range(1,case["total"]+1):
            r=record(f"栏目内容{n}",kind="栏目内容",number=str(n))
            r["heading_label"]=case["special"] if n in case["special_numbers"] else case["usual"]
            rows.append(r)
        result=toc.audit_structure(rows)
        self.assertEqual(len(result["label_distribution"][case["usual"]]),25)
        self.assertEqual([i["number"] for i in result["label_distribution"][case["special"]]],["9","14"])
        self.assertEqual(result["questions"][0]["status"],"needs_review")

    def test_real_layout_cases_preserve_original_fragments(self):
        for case in FIXTURE["layout_cases"]:
            with self.subTest(case=case["name"]):
                result=toc.assemble_lines(case["lines"],case["width"],case["settings"],case.get("split"))
                self.assertEqual([r["text"] for r in result],case["expected"])
                actual=[(p["text"],tuple(p["bbox"])) for r in result for p in toc.layout_parts(r)]
                expected=[(p["text"],tuple(p["bbox"])) for p in case["lines"]]
                self.assertCountEqual(actual,expected)


class LayoutIntegrationTests(unittest.TestCase):
    def test_same_baseline_number_and_heading_are_extracted_as_one_record(self):
        d=pymupdf.open(); p=d.new_page()
        p.insert_text((50,80),"43",fontsize=12)
        p.insert_text((72,80),"Title",fontsize=12)
        result=toc.extract_page(p,{"rules":[{"type":"文章标题","min_size":11,"number_pattern":r'^(?P<number>\d+)'}]})
        self.assertEqual(len(result["records"]),1)
        self.assertEqual(result["records"][0]["number"],"43")
        self.assertEqual(toc.norm(result["records"][0]["raw"]),"43Title")
        self.assertEqual(''.join(f['text'] for f in result["records"][0]["fragments"]),result["records"][0]["raw"])
        d.close()

    def test_footer_digits_are_combined_before_page_pattern(self):
        d=pymupdf.open(); p=d.new_page()
        p.insert_text((50,80),"Heading",fontsize=16)
        p.insert_text((280,815),"9",fontsize=12)
        p.insert_text((286.6,815),"8",fontsize=12)
        result=toc.extract_page(p,{"printed_page_pattern":r'^(?P<page>\d+)$',"rules":[{"type":"标题","min_size":15}]})
        self.assertEqual(result["printed_page"],"98")
        d.close()

    def test_ambiguous_wrap_is_not_glued(self):
        ls=[{"text":"第1篇甲标题","bbox":[50,50,160,64],"font":"Heading","size":12},
            {"text":"续文甲","bbox":[50,70,90,84],"font":"Heading","size":12},
            {"text":"续文乙","bbox":[54,70,94,84],"font":"Heading","size":12}]
        result=toc.assemble_lines(ls,600,{"merge_wrapped":True,"number_pattern":r'^第(?P<number>\d+)篇'})
        self.assertEqual(len(result),3)
        self.assertIn("layout_doubt",result[0])
        self.assertEqual(len(result[0]["unmerged_candidates"]),2)

    def test_unnumbered_adjacent_headings_are_not_automatically_wrapped(self):
        ls=[{"text":"认识角","bbox":[50,50,100,64],"font":"Heading","size":12},
            {"text":"认识线","bbox":[50,70,100,84],"font":"Heading","size":12}]
        result=toc.assemble_lines(ls,600,{"merge_wrapped":True})
        self.assertEqual(len(result),2)
        self.assertIn("layout_doubt",result[0])

    def test_new_numbered_heading_starts_new_record_even_on_same_baseline(self):
        ls=[{"text":"第1篇甲","bbox":[50,50,100,64],"font":"Heading","size":12},
            {"text":"第2篇乙","bbox":[108,50,158,64],"font":"Heading","size":12}]
        result=toc.assemble_lines(ls,600,{"number_pattern":r'^第(?P<number>\d+)篇'})
        self.assertEqual(len(result),2)


if __name__=="__main__":
    unittest.main()
