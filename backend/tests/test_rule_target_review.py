"""Author adjustments are limited to one item and one effect in a signed rehearsal."""
from contextlib import closing
from copy import deepcopy
import json
import sqlite3
from unittest.mock import Mock, patch
from uuid import uuid4

from fastapi import HTTPException
from pydantic import ValidationError

from backend.app import assist, database, dialogue_model as dm, dialogue_plan as dp, relation_store as store
from backend.tests.test_time_review import Isolated


def signal():
    return dict(name="引航约定", evidence="引航约定规定，雾起时，灯楼向西港和河湾播送航讯，灯楼不向西港播送潮报。巡员仅旁观。",
        roles=[dict(name=name, section="世界观", role=role, use=use) for name, role, use in [
            ("灯楼", "发报处", "participant"), ("西港", "口岸", "target"),
            ("河湾", "口岸", "participant"), ("巡员", "见证", "observer")]],
        effects=[dict(result=text, targets=[2], when=[dict(op="fact", text="雾起")],
                      outcome=dict(action="播送", content=content, source=1, value=value))
                 for text, content, value in [("灯楼向西港和河湾播送航讯", "航讯", True), ("灯楼不向西港播送潮报", "潮报", False)]])


class TargetReview(Isolated):
    def setUp(self):
        super().setUp()
        self.http = Mock(headers={})
        self.ctx = dict(thread_id="trial", provider="DeepSeek", model="test", view="author")
        with closing(database.get_connection()) as db, db:
            db.execute("INSERT INTO projects(name,created_at,updated_at) VALUES('隔离测试','','')")

    def send(self, *rules, text=None, resume=None, **proposal):
        answer = dict(primary_task="编排", reply="请核对", rules=list(rules), **proposal)
        previous = dict(task_id=resume["task_id"], base_revision=resume["revision"]) if resume else {}
        req = assist.Request(**self.ctx, turn_id=uuid4().hex, mode="编排",
                             text=text or "".join(r["evidence"] for r in rules), **previous)
        with patch.object(dm, "chat", return_value={"content": json.dumps(answer)}):
            draft = assist.assist(1, req, self.http)
        self.task = draft["task_id"]
        self.ids = [i["id"] for i in draft["items"]]
        self.base = dict(self.ctx, revision=draft["revision"], selected_item_ids=self.ids)
        return draft

    def edit(self, targets, **kwargs):
        return dict(item_id=self.ids[0], effect=1, targets=targets, **kwargs)

    def review(self, edits, **extra):
        body = dp.Selection(**{**self.base, "target_edits": edits, **extra})
        return dp.review(1, self.task, body, self.http)

    def save_review(self, preview, edits, **extra):
        body = dp.Confirmation(**self.base, target_edits=edits, review_ref=preview["review_ref"], **extra)
        return dp.submit(1, self.task, "accept", body, self.http)

    def snapshot(self):
        with closing(database.get_connection()) as db:
            return json.loads(db.execute("SELECT snapshot FROM dialogue_turns WHERE task_id=? AND revision=1",
                                         (self.task,)).fetchone()[0])

    def test_add_recipient_keeps_one_effect_in_review_receipt_and_new_author_context(self):
        draft = self.send(signal())
        edits = [self.edit([2, 3])]
        preview = self.review(edits)
        row, = preview["items"]
        expected = deepcopy(draft["items"][0]["rule"])
        expected["effects"][0]["targets"] = [2, 3]
        expected["roles"][2]["use"] = "target"
        self.assertEqual(row["rule"], expected)
        self.assertIn("河湾", "".join(row["rule_notes"]))
        self.assertEqual(self.review([])["items"], draft["items"])
        for replacement in ([], [self.edit([3])]):
            with self.assertRaises(HTTPException):
                self.save_review(preview, replacement)
        with closing(database.get_connection()) as db:
            self.assertFalse(store.read(db, 1))
            self.assertEqual(db.execute("SELECT count(*) FROM entities").fetchone()[0], 0)
        receipt = self.save_review(preview, edits)
        self.assertEqual(receipt, self.save_review(preview, edits))
        with closing(database.get_connection()) as db:
            saved, = store.for_model(db, 1)
            self.assertEqual([e["targets"] for e in saved["作用"]], [["2", "3"], ["2"]])
            self.assertEqual([e["outcome"]["value"] for e in saved["作用"]], [True, False])
            self.assertEqual([e["outcome"]["source"] for e in saved["作用"]], [1, 1])
            self.assertEqual(saved["原文"], signal()["evidence"])
            self.assertEqual(db.execute("SELECT count(*) FROM settings").fetchone()[0], 0)
            stored, = store.read(db, 1)
            relation = stored["relation"]
            self.assertEqual(relation.evaluate({(relation.key, "雾起"): True}), (True, True))
            self.assertEqual(relation.evaluate({(relation.key, "雾起"): False}), (False, False))

    def test_retarget_implicit_recipient_resets_unused_role_and_keeps_manual_approval(self):
        rule = signal()
        rule["effects"] = [dict(rule["effects"][0], targets=[])]
        self.send(rule)
        edits = [self.edit([3])]
        preview = self.review(edits, preserve_rule_ids=self.ids)
        changed = preview["items"][0]["rule"]
        self.assertEqual([r["use"] for r in changed["roles"]], ["participant", "participant", "target", "observer"])
        self.assertEqual(changed["effects"][0]["condition_text"], rule["evidence"])
        with self.assertRaises(HTTPException):
            self.save_review(preview, edits, preserve_rule_ids=self.ids)
        self.save_review(preview, edits, preserve_rule_ids=self.ids, approved_condition_ids=self.ids)

    def test_failed_execution_can_only_retry_the_approved_edit(self):
        self.send(signal())
        edits = [self.edit([2, 3])]
        preview = self.review(edits)
        real_write = store.write

        def fail_commit(conn, pid, snap, row, submission):
            result = real_write(conn, pid, snap, row, submission)
            if submission == "accept":
                raise sqlite3.OperationalError("simulated outage")
            return result

        with patch.object(store, "write", fail_commit), self.assertRaises(HTTPException) as caught:
            self.save_review(preview, edits)
        self.assertEqual(caught.exception.status_code, 503)
        with closing(database.get_connection()) as db:
            self.assertFalse(store.read(db, 1))
            self.assertEqual(db.execute("SELECT count(*) FROM entities").fetchone()[0], 0)
        with self.assertRaisesRegex(HTTPException, "已绑定其他内容"):
            self.save_review(preview, [self.edit([3])])
        self.save_review(preview, edits)
        with closing(database.get_connection()) as db:
            self.assertEqual(store.for_model(db, 1)[0]["作用"][0]["targets"], ["2", "3"])

    def test_only_bound_selected_slots_are_editable(self):
        self.send(signal())
        one = self.edit([2, 3])
        for edits in [[one, one], [dict(one, effect=3)], [dict(one, item_id="other")],
                      *[[self.edit(slots)] for slots in [[], [True], [2, 2], [4], [5], ["3"]]],
                      [dict(one, outcome={})], [dict(one, omit_repeated_content=True)]]:
            with self.subTest(edits=edits), self.assertRaises((HTTPException, ValidationError)) as caught:
                self.review(edits)
            if isinstance(caught.exception, HTTPException):
                self.assertEqual(caught.exception.status_code, 409)
        with self.assertRaises(HTTPException):
            self.review([one], selected_item_ids=["other"])
        # A legacy missing pointer cannot be silently legitimised by a target edit.
        snap = self.snapshot()
        snap["items"][0]["rule"]["effects"][0]["targets"] = []
        with self.assertRaises(HTTPException):
            dp.Selection(**self.base, target_edits=[one]).effective_snapshot(snap)

    def test_new_overlap_is_a_conflict_even_if_asking_to_keep_original_text(self):
        rule = signal()
        rule["evidence"] = rule["evidence"].replace("潮报", "航讯")
        rule["effects"][0]["targets"] = [3]
        rule["roles"][2]["use"] = "target"
        other = rule["effects"][1]
        other["result"] = other["result"].replace("潮报", "航讯")
        other["outcome"]["content"] = "航讯"
        self.send(rule)
        for keep in ([], self.ids):
            with self.assertRaisesRegex(HTTPException, "冲突"):
                self.review([self.edit([2, 3])], preserve_rule_ids=keep)

    def test_repeated_role_in_trigger_and_outcome_requires_explicit_content_choice(self):
        rule = signal()
        rule["evidence"] = "引航约定规定，西港鸣笛时灯楼提醒西港。河湾和巡员未离开。"
        rule["effects"] = [dict(result="西港鸣笛时灯楼提醒西港", targets=[2], when=[dict(op="fact", text="西港鸣笛")],
                                outcome=dict(source=1, action="提醒", content="西港", value=True))]
        self.send(rule)
        self.assertEqual(self.review([])["items"][0]["rule"]["effects"][0]["outcome"]["content"], "西港")
        with self.assertRaises(HTTPException):
            self.review([self.edit([3], omit_repeated_content=True)])
        edits = [self.edit([2], omit_repeated_content=True)]
        preview = self.review(edits)
        self.assertNotIn("content", preview["items"][0]["rule"]["effects"][0]["outcome"])
        self.save_review(preview, edits)
        with closing(database.get_connection()) as db:
            self.assertNotIn("content", store.for_model(db, 1)[0]["作用"][0]["outcome"])

    def test_only_fresh_unambiguous_source_alias_is_explained_and_raw_preserved(self):
        rule = signal()
        rule["roles"][0]["use"] = "source"
        draft = self.send(rule)
        self.assertEqual(len(draft["items"]), 1, draft["questions"])
        item, = draft["items"]
        self.assertEqual(item["rule"]["roles"][0]["use"], "participant")
        self.assertIn("灯楼", "".join(item["rule_notes"]))
        self.assertEqual(self.snapshot()["raw"]["rules"][0], rule)
        self.assertNotIn("raw", draft)
        self.assertEqual(self.review([])["items"][0]["rule"]["effects"][0]["outcome"]["source"], 1)
        with self.assertRaises(ValidationError):
            store.Rule.model_validate(rule)

    def test_unsupported_alias_or_ambiguous_source_keeps_independent_rule(self):
        for case in ("no_source", "same_name", "also_target", "unknown", "observer"):
            rule = signal()
            rule["roles"][0]["use"] = "source"
            if case == "no_source":
                for effect in rule["effects"]:
                    effect["outcome"].pop("source")
            elif case == "same_name":
                rule["roles"][2]["name"] = "灯楼"
            elif case == "also_target":
                rule["effects"][1]["targets"] = [1]
            else:
                rule["roles"][0]["use"] = case
            other = dict(name="海防", evidence="海防仅涉及石岛。", roles=[
                dict(name="石岛", role="区域", section="世界观", use="participant")])
            with self.subTest(case=case):
                d = self.send(rule, other)
                self.assertEqual([r["subject"] for r in d["items"]], ["海防"])
                self.assertIn("灯楼向西港和河湾播送航讯", str(d["questions"]))

    def test_missing_name_in_excerpt_is_distinct_from_missing_name_in_message(self):
        rule = signal()
        text = rule["evidence"]
        rule["evidence"] = text.split("，", 1)[1]
        rejected = self.send(rule, text=text)
        self.assertEqual(rejected["items"], [])
        msg = str(rejected["questions"])
        for phrase in ["引航约定", "引文", "灯楼向西港和河湾播送航讯", "灯楼不向西港播送潮报"]:
            self.assertIn(phrase, msg)
        self.assertNotIn("未出现在原文中", msg)
        absent = self.send(rule)
        self.assertNotIn("引航约定", str(absent["questions"]))
        self.assertIn("未出现在", str(absent["questions"]))

    def test_single_adjacent_heading_needs_separate_confirmation_and_preserves_original(self):
        rule = signal()
        rule["evidence"] = rule["evidence"].split("，", 1)[1]
        text = "请记录以下规定《引航约定》。\n" + rule["evidence"]
        draft = self.send(rule, text=text)
        self.assertEqual(len(draft["items"]), 1, draft["questions"])
        edits = [self.edit([2, 3])]
        preview = self.review(edits)
        row, = preview["items"]
        self.assertEqual(row["model_excerpt"], rule["evidence"])
        self.assertEqual(row["rule"]["evidence"], text)
        self.assertEqual(self.snapshot()["raw"]["rules"][0]["evidence"], rule["evidence"])
        for approvals in ([], ["other"], self.ids * 2):
            with self.assertRaisesRegex(HTTPException, "名称"):
                self.save_review(preview, edits, approved_quote_ids=approvals)
        with closing(database.get_connection()) as db:
            self.assertFalse(store.read(db, 1))
        self.save_review(preview, edits, approved_quote_ids=self.ids)
        with closing(database.get_connection()) as db:
            stored, = store.read(db, 1)
            self.assertEqual(stored["evidence"], text)
            self.assertEqual(stored["quote_start"], 0)
            self.assertEqual(len(stored["relation"].effects[0].targets), 2)

    def test_no_cross_clause_or_duplicate_title_or_borrowed_condition(self):
        rule = signal()
        rule["evidence"] = rule["evidence"].split("，", 1)[1]
        for title in ("引航约定。另一条规则。", "引航约定。引航约定。", "引航约定终止。"):
            with self.subTest(title=title):
                self.assertFalse(self.send(rule, text=title+rule["evidence"])["items"])
        other = dict(name="远方", evidence="远方只有哨塔。", roles=[
            dict(name="哨塔", role="记录者", section="世界观", use="participant")])
        d = self.send(other, rule, text=other["evidence"]+"引航约定。"+rule["evidence"])
        self.assertEqual([r["subject"] for r in d["items"]], ["远方"])
        rule["effects"][0]["when"] = [dict(op="fact", text="夜半")]
        self.assertFalse(self.send(rule, text="夜半，引航约定。"+rule["evidence"])["items"])

    def test_title_review_is_not_available_on_followup_read_only_or_mixed_proposals(self):
        rule = signal()
        rule["evidence"] = rule["evidence"].split("，", 1)[1]
        text = "引航约定。" + rule["evidence"]
        self.assertFalse(self.send(rule, text=text, read_only=True)["items"])
        self.assertFalse(self.send(rule, text=text, withdraw=["unknown"])["items"])
        prior = self.send(rule, text=rule["evidence"])
        self.assertEqual(prior["status"], "active")
        self.assertFalse(self.send(rule, text=text, resume=prior)["items"])

    def test_quote_approval_does_not_replace_triggerless_approval(self):
        rule = signal()
        rule["evidence"] = rule["evidence"].split("，", 1)[1]
        rule["effects"][0]["when"] = []
        self.send(rule, text="引航约定。" + rule["evidence"])
        preview = self.review([])
        with self.assertRaisesRegex(HTTPException, "触发条件"):
            self.save_review(preview, [], approved_quote_ids=self.ids)
        with self.assertRaisesRegex(HTTPException, "名称"):
            self.save_review(preview, [], approved_triggerless_ids=self.ids)
        self.save_review(preview, [], approved_quote_ids=self.ids, approved_triggerless_ids=self.ids)

    def test_rejected_raw_rule_never_quotes_an_invented_result_as_author_evidence(self):
        rule = signal()
        rule["roles"][0]["use"] = "invalid"
        rule["effects"][1]["result"] = "不属于作者的文字"
        draft = self.send(rule)
        self.assertNotIn("不属于作者的文字", str(draft["questions"]))
        self.assertIn(rule["effects"][0]["result"], str(draft["questions"]))

    def test_one_condition_already_supports_two_recipients_without_author_edits(self):
        rule = signal()
        rule["roles"][2]["use"] = "target"
        rule["effects"] = [dict(rule["effects"][0], targets=[2, 3])]
        self.send(rule)
        preview = self.review([])
        self.save_review(preview, [])
        with closing(database.get_connection()) as db:
            effect, = store.for_model(db, 1)[0]["作用"]
            self.assertEqual(effect["targets"], ["2", "3"])
            self.assertEqual(effect["when"], rule["effects"][0]["when"])
