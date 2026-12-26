"""W-008 test-only boundaries. These tests make no provider requests."""
import json
import unittest
from unittest.mock import patch

from backend.app import assist, dialogue_model as dm
from backend.tests import test_relation_store
from tests.semantic_v1 import extraction_roles as x


class ExtractionRoles(unittest.TestCase):
    def setUp(self):
        self.data = {"本次作者原文": "为灰墙新增刻度。", "作者确认的关系规则": [
            {"引用": "关系1", "名称": "刻度", "已确认释义": "长度标记", "释义版本": 1},
            {"引用": "关系2", "名称": "刻度", "已确认释义": "计时标记", "释义版本": 1}]}
        self.plan = dict(entities=["灰墙"], fact_spans=[], rule_spans=["刻度"],
                         matches=[dict(mention="刻度", ref="关系1")])
        self.general = dict(primary_task="编排", reply="请核对", read_only=False, facts=[{"a": 1}])
        self.rules = dict(read_only=False, rules=[{"b": 2}])

    def test_plan_is_grounded_but_never_approves_or_picks_latest(self):
        plan = x.check_plan(self.data, self.plan)
        self.assertEqual(plan["matches"], [{"mention": "刻度", "ref": "关系1"}])
        for change in (dict(entities=["白墙"]), dict(approved=True),
                       dict(matches=[dict(mention="灰墙", ref="关系1")]),
                       dict(matches=[dict(mention="刻度", ref="关系3")]),
                       dict(matches=[dict(mention="刻度", ref="关系1"), dict(mention="刻度", ref="关系2")])):
            with self.subTest(change=change), self.assertRaises(ValueError):
                x.check_plan(self.data, dict(self.plan, **change))

    def test_turn_isolated_and_whole_unchanged(self):
        import json
        raw = "任务\n" + json.dumps(self.data, ensure_ascii=False)
        self.assertEqual(x.prompt(raw, "whole"), raw)
        for job in ("whole", "general", "rules"):
            p = x.prompt(raw, job, self.plan)
            self.assertEqual(p.count(self.data["本次作者原文"]), 1)
            self.assertIn("关系2", p)
            with self.assertRaises(ValueError):
                x.prompt(raw, job, dict(self.plan, reply="偷渡"))

    def test_neither_role_can_overwrite_the_other(self):
        self.assertEqual(x.combine(self.general, self.rules),
                         dict(self.general, rules=self.rules["rules"], questions=[]))
        for a, b in ((dict(self.general, rules=[{}]), self.rules),
                     (self.general, dict(self.rules, facts=[{}])),
                     (self.general, dict(self.rules, approved=True)),
                     (self.general, dict(self.rules, read_only="false")),
                     (self.general, dict(self.rules, read_only=True)),
                     (self.general, dict(self.rules, rules=""))):
            with self.assertRaises(ValueError):
                x.combine(a, b)

    def test_read_only_does_not_disguise_dropped_candidates_as_success(self):
        a = dict(self.general, read_only=True, facts=[])
        b = dict(self.rules, read_only=True, rules=[])
        self.assertTrue(x.combine(a, b)["read_only"])
        with self.assertRaises(ValueError):
            x.combine(self.general, b)
        with self.assertRaises(ValueError):
            x.combine(a, self.rules)

    def test_patch_cannot_change_roles_or_narrow_evidence(self):
        src = "停靠令。当晚禁止靠岸。"
        old = dict(rules=[dict(name="停靠令", evidence="当晚禁止靠岸。", roles=[{}])])
        out = x.patch_one(src, old, "evidence", dict(evidence=src))
        self.assertEqual(out["rules"][0]["roles"], [{}])
        self.assertNotEqual(old["rules"][0]["evidence"], src)
        for bad in (dict(evidence="停靠令"), dict(evidence=src, roles=[]), dict(evidence=src + "明天")):
            with self.assertRaises(ValueError):
                x.patch_one(src, old, "evidence", bad)
        with self.assertRaises(ValueError):
            x.patch_one(src, dict(rules=old["rules"] * 2), "name", dict(name="停靠令"))


class RolePreview(unittest.TestCase):
    """Replay synthetic author turns through the app. No model or user data."""

    def setUp(self):
        self.fx = test_relation_store.RuleStore()
        self.addCleanup(self.fx.doCleanups)
        self.fx.setUp()

    def simulate(self, src, main, specialist):
        response = json.dumps(x.combine(main, specialist), ensure_ascii=False)
        with patch.object(dm, "propose", self.fx.real_propose), patch.object(
            dm, "chat", return_value={"content": response}
        ):
            body = assist.Request(**self.fx.ctx, mode="自动", turn_id="first", text=src)
            return assist.assist(1, body, self.fx.http)

    def test_invalid_rule_does_not_block_an_unrelated_fact(self):
        fact = dict(section="人物", subject="阿丹", attribute="职业", value="陶工",
                    evidence="阿丹的职业是陶工。")
        rule = test_relation_store.rule()
        raw = fact["evidence"] + rule["evidence"]
        rule["evidence"] = rule["evidence"].split("，", 1)[1]
        snap = self.simulate(raw, dict(primary_task="编排", reply="核对", read_only=False,
                                       facts=[fact]), dict(read_only=False, rules=[rule]))
        self.assertEqual([r["value"] for r in snap["items"]], ["陶工"])
        self.assertTrue(snap["questions"])
        self.fx.preview(snap)
        self.assertEqual(self.fx.records(), [])

    def test_existing_name_is_not_a_definition_grant(self):
        for meaning in ("来年寄信", "每月报平安"):
            rule = test_relation_store.rule()
            rule.update(meaning=meaning, evidence=rule["evidence"] + "含义是" + meaning)
            draft = self.fx.send(rule)
            self.fx.commit(draft, definition_edits=[
                dict(item_id=r["id"], definition_ref="new") for r in draft["items"]
                if r.get("requires_definition_choice")])
        rule = test_relation_store.rule(actor="小为", target="叶笛")
        snap = self.simulate(rule["evidence"], dict(primary_task="编排", reply="核对",
                             read_only=False), dict(read_only=False, rules=[rule]))
        self.assertEqual(len(snap["items"]), 1, snap["questions"])
        self.assertFalse(snap["items"][0]["rule"].get("meaning"))
        self.fx.preview(snap)
        self.assertCountEqual([r["meaning"] for r in self.fx.records()], ["来年寄信", "每月报平安"])
