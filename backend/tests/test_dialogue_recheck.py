import json
import os
import unittest
from contextlib import closing
from unittest.mock import patch
from uuid import uuid4

from fastapi import HTTPException

from backend.app import assist, database, dialogue_model as dm
from backend.tests import test_relation_store as fixtures


class Recheck(unittest.TestCase):
    def setUp(self):
        self.fx = f = fixtures.RuleStore()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.enterContext(patch.dict(os.environ, NOVELSTUDIO_OLLAMA_MODEL=""))
        self.fact = dict(section="人物", subject="顾夕", attribute="爱好", value="围棋",
                         evidence="顾夕她的爱好是围棋")
        self.line = "顾夕的爱好是围棋。"
        self.rule = fixtures.rule()
        self.main = dict(primary_task="编排", reply="请核对", read_only=False, facts=[self.fact], rules=[self.rule])

    def run_turn(self, answer, *, calls=2, text=None, raw=None):
        f = self.fx
        def response(obj):
            return obj if isinstance(obj, Exception) else {"content":json.dumps(obj, ensure_ascii=False)}
        with patch.object(dm, "propose", f.real_propose), patch.object(
            dm, "chat", side_effect=[response(raw or self.main), response(answer)]
        ) as chat:
            req = assist.Request(**f.ctx, mode="自动", turn_id=uuid4().hex,
                                 text=text or self.line+self.rule["evidence"])
            d = assist.assist(1, req, f.http)
            self.assertEqual(chat.call_count, calls)
            if calls == 2:
                prompt = chat.call_args.args[0].messages[0].content
                self.assertNotIn("正史", json.loads(prompt.rsplit("\n",1)[1]))
                self.assertNotIn("作者确认的关系规则", prompt)
        return d

    def test_replace_only_fact_quote_and_retain_unmodified_proposal(self):
        self.rule = fixtures.rule(actor="顾夕")
        self.main["rules"] = [self.rule]
        self.main["withdraw"] = ["nonexistent"]
        snap = self.run_turn(dict(supported=True))
        self.assertEqual([i["operation"] for i in snap["items"]], ["rule", "add"])
        self.assertFalse(snap["questions"])
        self.assertTrue(snap["notices"])
        self.assertEqual(snap["items"][1]["source_refs"][0]["text"], self.line)
        self.fx.preview(snap)
        with closing(database.get_connection()) as c:
            stored = json.loads(c.execute("SELECT snapshot FROM dialogue_turns WHERE task_id=?",
                                          (snap["task_id"],)).fetchone()[0])
            self.assertEqual(stored["raw"]["facts"][0]["evidence"], self.fact["evidence"])
            self.assertEqual(stored["trace"]["literal_review"]["new"], self.line)
            self.assertEqual(c.execute("SELECT COUNT(*) FROM settings").fetchone()[0], 0)
        self.assertEqual(self.fx.records(), [])

    def test_reject_extra_fields_shortened_or_unrelated_text_and_transport_failure(self):
        for reply in (dict(supported=True, operation="end"), dict(supported=True, draft={}),
                      dict(supported=False), dict(supported="true"),
                      dict(text="顾夕的爱好是围棋。明天放假。"), dict(text=self.rule["evidence"]),
                      dict(text="围棋"), dict(text="虚构"), HTTPException(502,"不可用")):
            with self.subTest(reply=reply):
                snap = self.run_turn(reply)
                self.assertEqual([r["operation"] for r in snap["items"]], ["rule"])
                self.assertTrue(snap["questions"])
                self.assertTrue(snap["notices"])

    def test_does_not_retry_clean_read_only_ambiguous_or_incomplete_input(self):
        raw = dict(self.main, facts=[dict(self.fact, evidence=self.line)])
        self.run_turn(None, calls=1, raw=raw)
        self.run_turn(None, calls=1, raw=dict(self.main, read_only=True))
        self.run_turn(None, calls=1, text=self.line*2+self.rule["evidence"])
        self.run_turn(None, calls=1, raw=dict(self.main, facts=[dict(self.fact,value="弓箭")]))
        self.run_turn(None, calls=1, raw=dict(self.main, facts=[dict(self.fact,occurrence=2)]))
        self.run_turn(None, calls=1, raw=dict(self.main, facts=[dict(self.fact,subject="言初",value="木铃")]))

    def test_name_only_when_quotation_is_intact_and_no_prior_definition_selected(self):
        raw = dict(self.main, facts=[], rules=[dict(self.rule, name="编造的名字")])
        snap = self.run_turn(dict(text="归愿"), raw=raw, text=self.rule["evidence"])
        row, = snap["items"]
        self.assertEqual(row["subject"], "归愿")
        self.assertEqual(row["rule"]["evidence"], self.rule["evidence"])
        self.assertEqual([a["name"] for a in row["rule"]["roles"]], ["言初","木铃"])
        self.assertTrue(row["requires_condition_approval"])
        self.assertTrue(snap["notices"])
        missing = self.run_turn(dict(text="言初"), raw=raw, text=self.rule["evidence"])
        self.assertFalse(missing["items"])
        self.assertTrue(missing["questions"])
        raw["rules"][0]["definition_ref"] = "关系2"
        self.run_turn(None, calls=1, raw=raw, text=self.rule["evidence"])

    def test_never_repairs_by_dropping_a_condition_or_inventing_an_operation(self):
        snap = self.run_turn(dict(text=self.line), text="只要天晴，"+self.line+self.rule["evidence"])
        self.assertEqual([r["operation"] for r in snap["items"]], ["rule"])
        self.assertTrue(snap["questions"])

    def test_reference_reviewer_cannot_change_the_meaning_or_choose_by_name(self):
        seed = fixtures.rule()
        seed["meaning"] = "真正放下过去"
        self.fx.commit(self.fx.send(seed))
        draft = fixtures.rule(actor="白岚")
        raw = dict(self.main, facts=[], rules=[draft])
        snap = self.run_turn(dict(definition_ref="关系1"), raw=raw, text=draft["evidence"])
        self.assertEqual(snap["items"][0]["definition"]["meaning"], seed["meaning"])
        for answer in (dict(definition_ref="关系9"), dict(definition_ref=None),
                       dict(definition_ref="关系1", meaning="改写")):
            snap = self.run_turn(answer, raw=raw, text=draft["evidence"])
            self.assertFalse(snap["items"][0].get("definition"))
        draft.update(fixtures.rule(actor="徐纱", condition="归还信物"))
        self.run_turn(None, raw=raw, text=draft["evidence"], calls=1)
        self.assertEqual(len(self.fx.records()), 1)

    def test_old_evidence_can_only_be_replaced_by_the_unique_new_instance(self):
        from backend.tests.test_definition_reuse import link
        f = self.fx
        old = link("小离", "共享记忆")
        f.commit(f.send(old))
        rule = link("常安", definition_ref="关系1")
        text = rule["evidence"].rstrip("。") + "，常安自愿加入。"
        rule["evidence"] = old["evidence"]
        raw = dict(self.main, facts=[], rules=[rule])
        snap = self.run_turn(dict(supported=True), text=text, raw=raw)
        row, = snap["items"]
        self.assertEqual(row["rule"]["evidence"], text)
        self.assertEqual(row["definition"]["evidence"], old["evidence"])
        self.assertEqual(row["rule"]["roles"][0]["name"], "常安")
        self.assertFalse(self.run_turn(dict(supported=False), text=text, raw=raw)["items"])
        self.assertFalse(self.run_turn(None, text=text*2, raw=raw, calls=1)["items"])
        self.assertFalse(self.run_turn(None, text=self.line, raw=raw, calls=1)["items"])
        rule["evidence"] = "星纹。含义是共享记忆。"
        self.assertEqual(self.run_turn(dict(supported=True), text=text, raw=raw)["items"][0]["value"], text)
        f.commit(snap)
        self.assertEqual([r["meaning"] for r in f.records()], ["共享记忆"]*2)
