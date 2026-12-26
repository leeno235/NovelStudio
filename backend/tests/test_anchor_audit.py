"""实验助手走真实作者首轮、预演和隔离 SQLite。不给模型判据，不调用外部服务。"""
from contextlib import closing
import copy
import json
from unittest.mock import Mock, patch

from backend.app import assist, database, dialogue_model, dialogue_plan
from backend.tests.test_anchored_rules import example
from backend.tests.test_relation_store import split_rule
from backend.tests.test_time_review import Isolated
from tests.semantic_v1.anchor_audit import Audit, MixedProposal, convert
from tests.semantic_v1.anchored_rules import resolve


class RuleAudit(Isolated):
    text = "礼则。乙的积分至少有12点或大门打开，甲不邀请乙。另按客约，甲不邀请乙。"

    def setUp(self):
        super().setUp()
        with closing(database.get_connection()) as db, db:
            db.execute("INSERT INTO projects(name,created_at,updated_at) VALUES('测试','','')")

    def check_preview(self, draft, text, *, numbered=True, derive_uses=False):
        raw = {"primary_task": "录入", "reply": "待核对", **draft}
        before = copy.deepcopy(raw)
        plan, problems = convert(raw, text, derive_uses=derive_uses) if numbered else (raw, {})
        trace = Audit(raw, plan, problems)
        ctx = dict(view="author", thread_id="review", provider="DeepSeek", model="isolated")
        body = assist.Request(text=text, turn_id="one", mode="自动", **ctx)
        http = Mock(headers={})
        with trace.observe(), patch.dict("os.environ", NOVELSTUDIO_OLLAMA_MODEL=""), \
                patch.object(dialogue_model, "chat", return_value={"content": json.dumps(plan)}) as chat:
            initial = assist.assist(1, body, http)
        self.assertEqual(chat.call_count, 1)
        ids = [i["id"] for i in initial["items"] if i["operation"] == "rule"]
        rows = []
        if ids:
            choice = dialogue_plan.Selection(**ctx, revision=initial["revision"], selected_item_ids=ids)
            rows = dialogue_plan.review(1, initial["task_id"], choice, http)["items"]
        records = trace.finish(rows)
        self.assertEqual(before, raw)
        with closing(database.get_connection()) as db:
            for table in ("settings", "entities", "relation_instances", "dialogue_submissions"):
                self.assertEqual(db.execute("SELECT COUNT(*) FROM " + table).fetchone()[0], 0)
        return records, rows, trace

    def test_redundant_source_has_the_same_lineage_as_the_dialogue_proposal(self):
        rule = example()
        rule["roles"][0]["use"] = "source"
        records, rows, _ = self.check_preview(dict(rules=[rule]), self.text)
        self.assertEqual(len(rows), 1)
        self.assertEqual(records[0]["effects"][0]["to"], 1)
        self.assertEqual(rows[0]["rule"]["roles"][0]["use"], "participant")
        self.assertEqual(rule["roles"][0]["use"], "source")

    def test_same_result_in_two_rules_does_not_hide_rejection(self):
        bad = dict(example(), evidence=["s2"])
        other = dict(example(), name="客约", evidence=["s3"])
        other["effects"][0].pop("when")
        rec, rows, _ = self.check_preview(dict(rules=[bad, other]), self.text)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["rule"]["name"], "客约")
        self.assertEqual(rows[0]["triggerless_effects"], [1])
        self.assertEqual(rec[0]["status"], "引用转换拒收")
        self.assertNotIn("to", rec[0]["effects"][0])
        self.assertEqual((rec[1]["preview"], rec[1]["effects"][0]["to"]), (1, 1))

    def test_duplication_is_not_loss_and_cannot_mask_a_changed_truth_value(self):
        r = resolve(example(), self.text)
        rec, rows, trace = self.check_preview(dict(rules=[r, r]), self.text, numbered=False)
        self.assertEqual([x["status"] for x in rec], ["独立候选", "重复候选"])
        self.assertEqual([x["preview"] for x in rec], [1, 1])
        self.assertEqual(len(rows), 1)
        rows[0]["rule"]["effects"][0]["outcome"]["value"] = None
        with self.assertRaises(AssertionError):
            trace.finish(rows)

    def test_legacy_nested_fragment_keeps_its_own_direction_and_provenance(self):
        parent, part = split_rule()
        rec, rows, _ = self.check_preview(dict(rules=[part, parent]), parent["evidence"], numbered=False)
        self.assertEqual(len(rows), 1)
        self.assertEqual([r["status"] for r in rec], ["片段归并", "片段归并"])
        self.assertEqual([r["effects"][0]["to"] for r in rec], [2, 1])
        self.assertEqual(rows[0]["rule"]["effects"][1]["result"], part["effects"][0]["result"])

    def test_no_guessing_when_two_claims_compete_for_the_same_segment(self):
        a = example()
        b = dict(example(), name="客约", evidence=["s2", "s3"])
        rec, rows, _ = self.check_preview(dict(rules=[a, b]), self.text)
        self.assertFalse(rows)
        self.assertTrue(all("选择了同一句" in r["reason"] for r in rec))

    def test_mixed_proposal_still_accounts_for_unprocessed_effects(self):
        bad = dict(example(), evidence=["s5"])
        draft = dict(rules=[example(), bad], facts=[{"value": "甲"}])
        with self.assertRaises(MixedProposal) as stopped:
            convert(draft, self.text)
        first, second = stopped.exception.records
        self.assertEqual(first["status"], "未回放")
        self.assertEqual(second["status"], "引用转换拒收")
        self.assertIn("编号", second["reason"])
        for rec in (first, second):
            self.assertEqual(rec["effects"], [dict(index=1, result="甲不邀请乙")])
            self.assertNotIn("preview", rec)

    def test_read_only_never_produces_candidates(self):
        rec, rows, _ = self.check_preview(dict(read_only=True, rules=[example()]), self.text)
        self.assertFalse(rows)
        self.assertNotIn("preview", rec[0])

    def test_no_source_stays_missing_and_explicit_null_is_retained(self):
        rule = example()
        for actor in rule["roles"]:
            del actor["use"]
        rule["effects"][0].update(result="是否邀请乙还未定", outcome=dict(action="邀请", value=None))
        text = self.text.replace("甲不邀请乙", "甲在场，是否邀请乙还未定", 1)
        rec, rows, _ = self.check_preview(dict(rules=[rule]), text, derive_uses=True)
        outcome = rows[0]["rule"]["effects"][0]["outcome"]
        self.assertIsNone(outcome["value"])
        self.assertNotIn("source", outcome)
        self.assertIn("未填来源", rec[0]["effects"][0]["note"])
