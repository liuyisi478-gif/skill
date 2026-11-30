"""Synthetic behavioral tests; no claim of real-book/OCR-engine accuracy."""
import importlib.util
import itertools
import json
from pathlib import Path
import sys
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import pymupdf as fitz

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "toc_check.py"
spec = importlib.util.spec_from_file_location("toc_check", SCRIPT)
toc = importlib.util.module_from_spec(spec)
spec.loader.exec_module(toc)


def q(s):
    return json.dumps(s, ensure_ascii=False)


def row(raw, i=1, parent=toc.NA, kind="lesson", page="10", **kwargs):
    r = dict(id=f"x-{i}", raw=raw, normalized=toc.norm(raw), parent=parent, type=kind,
             order=str(i), toc_page=page, printed_page=page, body_page=page,
             pdf_page=str(i), number=toc.UNKNOWN, doubt="", bbox=[1,2,3,4], source="PDF文本")
    r.update(kwargs)
    return r


def relation(**kw):
    r = dict(id="toc-body", checks=["text", "page", "missing", "extra", "duplicate", "order", "parent", "type"],
             left_page="toc_page", right_page="printed_page", min_similarity=.62, ambiguity_margin=.04)
    r.update(kw)
    return r


class MatchingTests(unittest.TestCase):
    def result(self, left, right, **opts):
        return toc.compare_rows(left, right, relation(**opts))

    def kinds(self, result):
        return [f["kind"] for f in result["suspected"]]

    def test_normal(self):
        self.assertEqual(self.kinds(self.result([row("Angles Lesson")], [row("Angles Lesson")])), [])

    def test_typo_preserves_source(self):
        r = self.result([row("Angles Lesson")], [row("Angels Lesson")])
        self.assertIn("text", self.kinds(r))
        self.assertEqual(r["suspected"][0]["right"]["raw"], "Angels Lesson")
        self.assertTrue(all(f["status"] == "suspected" for f in r["suspected"]))

    def test_page_error(self):
        self.assertIn("page", self.kinds(self.result([row("Angles Lesson")], [row("Angles Lesson", page="12")])) )

    def test_missing_does_not_shift_later(self):
        a = [row(t, i) for i, t in enumerate(["Angles Lesson", "Fraction Basics", "Shapes Lesson"], 1)]
        b = [row("Angles Lesson"), row("Shapes Lesson", 2)]
        r = self.result(a, b)
        self.assertEqual(self.kinds(r), ["missing"])
        self.assertEqual(r["suspected"][0]["left"]["raw"], "Fraction Basics")

    def test_extra_does_not_shift_later(self):
        a = [row("Angles Lesson"), row("Shapes Lesson", 2)]
        b = [row(t, i) for i, t in enumerate(["Angles Lesson", "Fraction Basics", "Shapes Lesson"], 1)]
        self.assertEqual(self.kinds(self.result(a, b)), ["extra"])

    def test_duplicate_and_pairing_ambiguity(self):
        a = [row("Angles Lesson"), row("Angles Lesson", 2)]
        r = self.result(a, [row("Angles Lesson")])
        self.assertIn("duplicate", self.kinds(r))
        self.assertIn("ambiguous", self.kinds(r))

    def test_reordered_titles(self):
        a = [row("Angles Lesson"), row("Shapes Lesson", 2)]
        b = [row("Shapes Lesson"), row("Angles Lesson", 2)]
        self.assertIn("order", self.kinds(self.result(a, b)))
        self.assertNotIn("missing", self.kinds(self.result(a, b)))

    def test_parent_and_type(self):
        r = self.result([row("Angles Lesson", parent="Unit A")], [row("Angles Lesson", parent="Unit B", kind="unit")])
        self.assertEqual(set(self.kinds(r)), {"parent", "type"})

    def test_normal_difference_scoped(self):
        a, b = row("Unit 1: Angles"), row("Unit 1 Angles")
        r = self.result([a], [b], aliases=[[a["raw"], b["raw"]]])
        self.assertEqual(self.kinds(r), [])
        self.assertEqual(r["allowed"][0]["kind"], "text")
        self.assertIn("text", self.kinds(self.result([a], [b])))

    def test_explicit_normal_extra_and_order(self):
        a = [row("Angles Lesson"), row("Shapes Lesson", 2)]
        b = [row("Shapes Lesson"), row("Angles Lesson", 2), row("Answer Appendix", 3)]
        r = self.result(a, b, allowed_extra=["Answer Appendix"],
                        allowed_differences=[dict(left="Angles Lesson", right="Angles Lesson", fields=["order"])])
        self.assertEqual(self.kinds(r), [])
        self.assertEqual({x["kind"] for x in r["allowed"]}, {"extra", "order"})

    def test_raw_difference_not_hidden_by_normalization(self):
        self.assertIn("text", self.kinds(self.result([row("角 的认识")], [row("角的认识")])))

    def test_answer_points_to_body_page(self):
        a, b = row("Angles Lesson", page="27"), row("Angles Lesson", page="5", body_page="27")
        self.assertEqual(self.kinds(self.result([a], [b], left_page="printed_page", right_page="body_page")), [])

    def test_filtered_type_uses_relative_selected_order(self):
        a = [row("Unit A", kind="unit"), row("Angles Lesson", 100)]
        b = [row("Angles Lesson", 1)]
        self.assertEqual(self.kinds(self.result(a, b, types=["lesson"])), [])

    def test_doubt_survives_equal_text(self):
        r = self.result([row("角的认识", doubt="OCR字不清")], [row("角的认识")])
        self.assertIn("uncertain", self.kinds(r))

    def test_unknown_page_not_silently_equal(self):
        r = self.result([row("Angles Lesson", page=toc.UNKNOWN)], [row("Angles Lesson", page=toc.UNKNOWN)])
        self.assertIn("uncertain", self.kinds(r))

    def test_global_assignment_against_bruteforce(self):
        # Non-greedy optimum, including unmatched/rectangular cases.
        for weights in ([[.9, .8], [.85, 0]], [[.5], [.8], [0]], [[], []], [[0, 0]]):
            actual = sum(weights[i][j] for i, j in toc.assignment(weights))
            n, m = len(weights), len(weights[0])
            best = 0
            for choices in itertools.product(range(-1, m), repeat=n):
                chosen = [j for j in choices if j >= 0]
                if len(set(chosen)) == len(chosen):
                    best = max(best, sum(weights[i][j] for i, j in enumerate(choices) if j >= 0))
            self.assertAlmostEqual(actual, best)

    def test_completely_renamed_title_uses_number_and_context(self):
        a=row("我的数学是门卫教的",number="21",parent="专题六",page="42")
        b=row("校园中的图形",number="21",parent="专题六",page="42")
        result=self.result([a],[b])
        self.assertEqual(self.kinds(result),["text"])
        self.assertEqual(result["paired"],1)

    def test_different_numbered_practices_are_not_duplicates(self):
        a=[row("综合练习",1,number="5"),row("综合练习",2,number="9")]
        self.assertEqual(self.kinds(self.result(a,a)),[])

    def test_number_mismatch_is_reported(self):
        result=self.result([row("Angles Lesson",number="6")],[row("Angles Lesson",number="7")],checks=["text","number"])
        self.assertIn("number",self.kinds(result))

    def test_scope_does_not_hide_internal_missing_entry(self):
        a=[row("角的认识",1,number="1"),row("笔算乘法",2,number="2"),row("条形统计图",3,number="28")]
        b=[row("角的认识",1,number="1")]
        result=self.result(a,b,number_range=[1,27],scope_reason="本次正文范围")
        self.assertEqual(result["outside_scope"],{"left":1,"right":0})
        self.assertEqual(self.kinds(result),["missing"])

    def test_unknown_number_is_not_discarded_by_scope(self):
        result=self.result([row("角的认识")],[],number_range=[1,27],scope_reason="本次范围")
        self.assertEqual(result["left_count"],1)
        self.assertEqual(result["outside_scope"]["left"],0)


class StructureTests(unittest.TestCase):
    def entry(self, topic, n, page):
        return row("Title "+str(n),n,parent=topic,kind="文章标题",pdf_page=str(page),number=str(n))

    def heading(self, topic, page):
        return row(topic,kind="专题",pdf_page=str(page))

    def kinds(self,result):
        return [x["kind"] for x in result["questions"]]

    def test_mixed_topic_display_is_a_question_and_retains_occurrences(self):
        rows=[self.heading("专题一",1),self.entry("专题一",1,1),self.entry("专题一",2,3),
              self.heading("专题三",13),self.entry("专题三",7,13),self.heading("专题三",15),self.entry("专题三",8,15),
              self.heading("专题三",17),self.entry("专题三",9,17)]
        result=toc.audit_structure(rows)
        self.assertIn("topic_pattern_mixed",self.kinds(result))
        profile=next(p for p in result["topic_profiles"] if p["topic"]=="专题三")
        self.assertEqual((profile["entries"],profile["occurrences"]),(3,3))
        self.assertEqual(profile["header_pages"],["13","15","17"])
        self.assertTrue(all(q["status"]=="needs_review" for q in result["questions"]))

    def test_different_entry_counts_with_same_policy_are_not_errors(self):
        rows=[self.heading("A",1),self.entry("A",1,1),self.entry("A",2,3),self.heading("B",5),
              self.entry("B",3,5),self.entry("B",4,7),self.entry("B",5,9)]
        self.assertEqual(toc.audit_structure(rows)["questions"],[])

    def test_single_entry_topic_does_not_establish_a_conflicting_policy(self):
        rows=[self.heading("A",1),self.entry("A",1,1),self.heading("B",3),self.entry("B",2,3),
              self.heading("B",5),self.entry("B",3,5)]
        self.assertNotIn("topic_pattern_mixed",self.kinds(toc.audit_structure(rows)))

    def test_two_entries_on_same_page_can_each_have_a_heading(self):
        rows=[self.heading("A",1),self.entry("A",1,1),self.heading("A",1),self.entry("A",2,1)]
        result=toc.audit_structure(rows)
        self.assertEqual(result["topic_profiles"][0]["pattern"],"every_entry")
        self.assertEqual(result["questions"],[])

    def test_running_header_does_not_inflate_topic_count(self):
        running=self.heading("A",2)
        running["role"]="running_header"
        rows=[self.heading("A",1),self.entry("A",1,1),running,self.entry("A",2,3)]
        self.assertEqual(toc.audit_structure(rows)["topic_profiles"][0]["occurrences"],1)

    def test_explicit_topic_policy_checks_even_a_single_multientry_topic(self):
        rows=[self.heading("A",1),self.entry("A",1,1),self.heading("A",3),self.entry("A",2,3)]
        self.assertIn("topic_placement",self.kinds(toc.audit_structure(rows,{"topic_policy":"first_entry_only"})))

    def test_minority_label_is_not_silently_ignored_or_declared_wrong(self):
        rows=[row("Content",i,kind="栏目内容",number=str(i),heading_label="方法技巧" if i==9 else "知识点") for i in range(1,10)]
        result=toc.audit_structure(rows)
        self.assertEqual(len(result["label_distribution"]["知识点"]),8)
        self.assertEqual(result["label_distribution"]["方法技巧"][0]["number"],"9")
        self.assertIn("label_variation",self.kinds(result))
        self.assertEqual(result["questions"][0]["status"],"needs_review")

    def test_missing_visual_label_is_not_assumed_to_be_knowledge(self):
        r=row("折角问题",kind="栏目内容",number="9")
        result=toc.audit_structure([r])
        self.assertIn("label_unread",self.kinds(result))
        self.assertEqual(result["label_distribution"],{})

    def test_equal_content_different_column_labels_is_cross_file_difference(self):
        a=row("折角问题",heading_label="知识点")
        b=row("折角问题",heading_label="方法技巧")
        result=toc.compare_rows([a],[b],relation(checks=["text","label"]))
        self.assertEqual([x["kind"] for x in result["suspected"]],["label"])

    def test_explicit_expected_label_is_applied_without_majority_guess(self):
        r=row("折角问题",kind="栏目内容",heading_label="方法技巧")
        result=toc.audit_structure([r],{"expected_label":"知识点"})
        self.assertIn("label_policy_difference",self.kinds(result))


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix="toc-json-test-")
        self.root=Path(self.temp.name)
        self.paths=[]
        for filename in ("目录.pdf","正文.pdf"):
            path=self.root/filename
            d=fitz.open()
            p=d.new_page()
            p.insert_text((50,70),"Angles Lesson",fontsize=16)
            p.insert_text((50,100),"Shapes Lesson",fontsize=16)
            p.insert_text((50,140),"Ordinary excluded text",fontsize=9)
            p.insert_text((280,815),"10",fontsize=10)
            d.new_page().insert_text((50,100),"No target on this page",fontsize=9)
            d.save(path)
            d.close()
            self.paths.append(path)
        self.rules=self.root/"rules.json"
        self.definition={"version":2,"work_dir":"work","files":[
            {"id":fid,"path":path.name,"role":fid,"printed_page_pattern":r'^(?P<page>\d+)$',
             "rules":[{"type":"lesson","min_size":15}]} for fid,path in zip(("toc","body"),self.paths)],
            "relations":[{"id":"pair","left":"toc","right":"body","checks":["text","page","missing","extra","duplicate","order"],"left_page":"printed_page","right_page":"printed_page"}]}
        toc.save_json(self.rules,self.definition)
        self.c=toc.config(self.rules)

    def tearDown(self):
        self.temp.cleanup()

    def reviewed(self):
        toc.extract(self.c)
        for f in self.c["files"]:
            b=toc.read_json(f["_json"])
            for page in b["pages"].values():
                page.update(reviewed=True,evidence="合成测试模拟本文件页面检查，不是真实人工签认")
            toc.save_json(f["_json"],b)

    def test_json_workflow_preserves_pdf_and_creates_no_reports_or_copies(self):
        before=[toc.file_hash(p) for p in self.paths]
        self.reviewed()
        self.assertTrue(all(r["passed"] for r in toc.check(self.c)))
        result=toc.compare(self.c)
        self.assertEqual(result["relations"][0]["suspected"],[])
        self.assertEqual([toc.file_hash(p) for p in self.paths],before)
        self.assertEqual({p.suffix for p in (self.root/"work").iterdir()},{".json"})
        self.assertFalse(list((self.root/"work").glob("*.pdf")))
        b=toc.read_json(self.c["files"][0]["_json"])
        self.assertNotIn("lines",b["pages"]["1"])
        rows=toc.refresh_records(b)
        self.assertEqual(len(rows),2)
        self.assertEqual((rows[0]["pdf_page"],rows[0]["printed_page"]),("1","10"))
        self.assertEqual(b["pages"]["1"]["records"][0]["normalized"],"AnglesLesson")
        self.assertNotIn("link",rows[0])

    def test_external_process_can_read_json(self):
        self.reviewed()
        script="import json,sys; d=json.load(open(sys.argv[1],encoding='utf-8')); assert len(d['pages'])==2; print('READ_OK')"
        r=subprocess.run([sys.executable,"-X","utf8","-c",script,str(self.c["files"][0]["_json"])],capture_output=True,text=True)
        self.assertEqual(r.returncode,0,r.stderr)
        self.assertIn("READ_OK",r.stdout)

    def test_in_memory_has_same_checks_without_any_internal_files(self):
        books={}
        for f in self.c["files"]:
            b=toc.extract_document(f)
            for p in b["pages"].values():
                p.update(reviewed=True,evidence="测试模拟逐页检查")
            books[f["id"]]=b
        self.assertEqual(toc.compare_books(self.c,books)["relations"][0]["suspected"],[])
        self.assertFalse((self.root/"work").exists())

    def test_missing_review_and_missing_page_block_compare(self):
        toc.extract(self.c)
        self.assertFalse(any(r["passed"] for r in toc.check(self.c)))
        with self.assertRaises(ValueError):
            toc.compare(self.c)
        self.reviewed()
        f=self.c["files"][0]
        b=toc.read_json(f["_json"])
        del b["pages"]["2"]
        toc.save_json(f["_json"],b)
        self.assertFalse(toc.check(self.c)[0]["passed"])

    def test_page_failure_continues_and_only_failed_page_retries(self):
        original=toc.extract_page
        calls=[0]
        def flaky(page,f):
            calls[0]+=1
            if calls[0]==1:
                raise RuntimeError("injected failure")
            return original(page,f)
        with patch.object(toc,"extract_page",side_effect=flaky):
            toc.extract(self.c)
        b=toc.read_json(self.c["files"][0]["_json"])
        self.assertEqual(b["pages"]["1"]["status"],"failed")
        self.assertEqual(b["pages"]["2"]["status"],"extracted")
        with patch.object(toc,"extract_page",wraps=original) as run:
            toc.extract(self.c)
            self.assertEqual(run.call_count,1)

    def test_file_failure_continues_other_source(self):
        self.paths[0].unlink()
        r=toc.extract(self.c)
        self.assertIn("error",r[0])
        self.assertNotIn("error",r[1])

    def test_changed_source_and_rules_reject_stale_data(self):
        self.reviewed()
        f=self.c["files"][0]
        f["_rules_hash"]="different"
        self.assertFalse(toc.check(self.c)[0]["passed"])
        self.c=toc.config(self.rules)
        path=self.paths[0]
        with path.open("ab") as stream:
            stream.write(b"\n% source revision\n")
        self.assertFalse(toc.check(self.c)[0]["passed"])

    def test_relation_change_does_not_force_pdf_reextraction(self):
        self.reviewed()
        self.definition["relations"][0]["checks"]=["text"]
        toc.save_json(self.rules,self.definition)
        c=toc.config(self.rules)
        self.assertTrue(all(r["passed"] for r in toc.check(c)))

    def test_changed_total_does_not_hide_a_trailing_page(self):
        self.reviewed()
        f=self.c["files"][0]
        b=toc.read_json(f["_json"])
        b["total_pages"]=1
        b["wanted"]=[1]
        del b["pages"]["2"]
        toc.save_json(f["_json"],b)
        result=toc.check(self.c)[0]
        self.assertFalse(result["passed"])
        self.assertTrue(any("总页数" in e for e in result["errors"]))

    def test_protected_or_corrupt_json_is_reported(self):
        toc.extract(self.c)
        f=self.c["files"][0]
        f["_json"].write_bytes(b"synthetic E-SafeNet LOCK test marker")
        self.assertFalse(toc.check(self.c)[0]["passed"])
        self.assertIn("error",toc.extract(self.c)[0])

    def test_force_reextracts_from_authorized_source_without_reading_bad_cache(self):
        toc.extract(self.c)
        f=self.c["files"][0]
        f["_json"].write_text("broken write",encoding="utf-8")
        r=toc.extract(self.c,selected="toc",force=True)
        self.assertNotIn("error",r[0])
        self.assertEqual(toc.read_json(f["_json"])["total_pages"],2)

    def test_scan_ocr_stub_needs_visual_correction(self):
        # No OCR engine claim: a blank raster PDF is independently supplemented with a stub.
        f=self.c["files"][0]
        d=fitz.open()
        p=d.new_page()
        p.insert_text((50,70),"Angles Lesson",fontsize=16)
        px=p.get_pixmap()
        image=fitz.open()
        image.new_page().insert_image(p.rect,pixmap=px)
        path=self.root/"scan.pdf"
        image.save(path)
        image.close()
        d.close()
        f["path"]=path
        b=toc.extract_document(f)
        self.assertEqual(b["pages"]["1"]["status"],"needs-review")
        self.assertFalse(toc.check_document(b,f)["passed"])
        page=b["pages"]["1"]
        page.update(status="reviewed",reviewed=True,evidence="测试模拟对原图补录",records=[
            dict(raw="Angels Lesson",type="lesson",bbox=[50,50,200,80],doubt="OCR疑点待确认",source="OCR模拟")])
        self.assertTrue(toc.check_document(b,f)["passed"])
        self.assertTrue(toc.check_document(b,f)["unresolved"])
        page["records"][0].update(raw="Angles Lesson",doubt="",source="视觉修正模拟")
        self.assertFalse(toc.check_document(b,f)["unresolved"])

    def test_batch_continues_and_compare_phase_accepts_dictionary_result(self):
        self.reviewed()
        run=subprocess.run([sys.executable,"-X","utf8",str(SCRIPT.with_name("batch.py")),"compare",
                            str(self.root/"absent.json"),str(self.rules)],capture_output=True,text=True,encoding="utf-8")
        self.assertEqual(run.returncode,2,run.stderr)
        messages=[json.loads(line) for line in run.stdout.splitlines()]
        self.assertTrue(messages[0]["failed"])
        self.assertFalse(messages[1]["failed"])

    def test_multicolumn_layout_is_read_in_column_order(self):
        d=fitz.open()
        p=d.new_page()
        for pos,title in [((40,80),"Unit Alpha"),((40,110),"Angles Lesson"),((330,80),"Unit Beta"),((330,110),"Shapes Lesson")]:
            p.insert_text(pos,title,fontsize=16)
        result=toc.extract_page(p,{"reading_order":"column","column_split":.5,"rules":[{"type":"lesson","min_size":15}]})
        self.assertEqual([r["raw"] for r in result["records"]],["Unit Alpha","Angles Lesson","Unit Beta","Shapes Lesson"])
        d.close()

    def test_unknown_footer_stays_unknown_when_candidates_conflict(self):
        d=fitz.open()
        p=d.new_page()
        p.insert_text((50,80),"Angles Lesson",fontsize=16)
        p.insert_text((180,815),"5",fontsize=10)
        p.insert_text((300,815),"6",fontsize=10)
        result=toc.extract_page(p,self.c["files"][0])
        self.assertEqual(result["records"][0]["printed_page"],toc.UNKNOWN)
        self.assertTrue(result["records"][0]["doubt"])
        d.close()

if __name__=="__main__":
    unittest.main()


