"""The candidate representation is tested outside the application entry point."""
from contextlib import closing
from copy import deepcopy
import json
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from pydantic import ValidationError

from backend.app import assist, database, dialogue_model, dialogue_plan, relation_store
from backend.app.relations import InstanceKey
from backend.tests.test_time_review import Isolated
from tests.semantic_v1 import condition_modes as modes


class ConditionModes(unittest.TestCase):
    def setUp(self):
        self.key = InstanceKey(project_id=1, instance_id="a", version=1)
        self.fact = dict(op="fact", text="灯亮")
        self.quote = dict(op="text", text="心意已决", reason="主观")
        self.base = dict(result="邮差通知林场", targets=[2], outcome=dict(source=1, action="通知", value=True))
        self.rule = dict(name="来信", evidence="来信，灯亮或心意已决，邮差通知林场",
                         roles=[dict(name="邮差", role="发出", section="人物", use="participant"),
                                dict(name="林场", role="接收", section="世界观", use="target")])

    def interpret(self, condition, value=True):
        item = dict(self.base, condition=condition, outcome=dict(self.base["outcome"], value=value))
        data = dict(self.rule, effects=[item])
        before = deepcopy(data)
        rule = modes.parse_rule(data)
        self.assertEqual(data, before)
        rule.locate(data["evidence"])
        effect = rule.bind(self.key, "test", [1, 2]).effects[0]
        self.assertIs(effect.outcome.value, value)
        return rule, [effect.evaluate(self.key, evidence) for evidence in (
            {}, {(self.key, "灯亮"): True}, {(self.key, "灯亮"): False})]

    def test_old_mixture_can_hide_a_known_trigger_without_changing_old_records(self):
        original = dict(self.rule, effects=[dict(self.base, when=[self.fact],
                                                condition_text="心意已决", reason="未定")])
        rule = relation_store.Rule.from_proposal(original)
        self.assertIsNone(rule.bind(self.key, "before", [1, 2]).effects[0].evaluate(
            self.key, {(self.key, "灯亮"): True}))
        with self.assertRaises(ValidationError):
            modes.parse_rule(original)
        self.assertEqual(rule, relation_store.Rule.from_proposal(original))

    def test_exactly_one_shape_and_never_guess_missing_or_discard_irrelevant_fields(self):
        for cond in (None, {}, {"kind":"other"}, {"kind":"logic", "when":[]},
                     dict(kind="logic", when=["灯亮"]), dict(kind="logic", when=[self.fact], text="心意已决"),
                     dict(kind="always", unless=[self.fact]), dict(kind="always", reason=None),
                     dict(kind="pending", text="心意已决"), dict(kind="pending", text=" ", reason="不明"),
                     dict(kind="pending", text="心意已决", reason="不明", when=[self.fact])):
            with self.subTest(cond=cond), self.assertRaises(ValidationError):
                modes.parse_rule(dict(self.rule, effects=[dict(self.base, condition=cond)]))
        for extra in ({}, dict(condition=dict(kind="always"), condition_text="心意已决"),
                      dict(condition=dict(kind="always"), when=[]),
                      dict(condition=dict(kind="always"), approved=True)):
            with self.subTest(extra=extra), self.assertRaises(ValidationError):
                modes.parse_rule(dict(self.rule, effects=[dict(self.base, **extra)]))

    def test_no_trigger_only_exception_necessary_and_preserved_stay_different(self):
        for cond, need, triggerless, states in (
            (dict(kind="always"), False, [1], [True]*3),
            (dict(kind="logic", unless=[self.fact]), False, [1], [None, False, True]),
            (dict(kind="logic", only_if=[self.fact]), False, [], [None, None, False]),
            (dict(kind="pending", text="心意已决", reason="主观"), True, [], [None]*3),
            (dict(kind="logic", when=[self.fact]), False, [], [None, True, False])):
            for value in (True, False, None):
                with self.subTest(cond=cond, value=value):
                    rule, actual = self.interpret(cond, value)
                    self.assertEqual(actual, states)
                    self.assertEqual(rule.needs_approval, need)
                    self.assertEqual(rule.triggerless_effects, triggerless)

    def test_nested_quote_is_local_even_with_open_outcome(self):
        for op, states in (("or", [None, True, None]), ("and", [None, None, False])):
            cond = dict(kind="logic", when=[dict(op=op, args=[self.fact, self.quote])])
            rule, actual = self.interpret(cond, None)
            self.assertTrue(rule.needs_approval)
            self.assertEqual(actual, states)

    def test_branch_uses_existing_literal_limits_and_structured_slot_checks(self):
        def parse(cond):
            return modes.parse_rule(dict(self.rule, effects=[dict(self.base, condition=cond)]))
        with self.assertRaises(ValueError):
            parse(dict(kind="pending", text="林中有雪", reason="未知")).locate(self.rule["evidence"])
        with self.assertRaises(ValidationError):
            parse(dict(kind="logic", when=[self.fact] * 17))
        with self.assertRaises(ValueError):
            parse(dict(kind="logic", when=[dict(op=">", slot=3, field="温度", value="8")])).bind(
                self.key, "bad", [1, 2])

    def test_mapping_keeps_result_only_and_independent_role_sets(self):
        data = dict(self.rule, effects=[dict(self.base, condition=dict(kind="always")),
                                       dict(result="邮差通知林场", targets=[2],
                                            condition=dict(kind="logic", only_if=[self.fact]))])
        legacy = modes.parse_rule(data)
        self.assertIsNone(legacy.effects[1].outcome)
        self.assertEqual(legacy.effects[0].when, [])
        self.assertEqual(len(legacy.effects[1].only_if), 1)
        self.assertEqual(legacy.effects[1].targets, [2])
        self.assertFalse(modes.parse_rule(self.rule).effects)

    def test_prompt_is_generic_and_never_edits_the_current_workbench(self):
        before = dialogue_model.INSTRUCTIONS
        self.assertNotIn("condition_text", modes.instructions(before))
        self.assertEqual(dialogue_model.INSTRUCTIONS, before)
        self.assertEqual(modes.instructions(before), modes.instructions(before))
        with self.assertRaises(ValueError):
            modes.instructions("规则指令已更换")


class ModeReview(Isolated):
    def test_reject_bad_sibling_and_preserve_both_approval_types_on_round_trip(self):
        with closing(database.get_connection()) as conn, conn:
            conn.execute("INSERT INTO projects(name,created_at,updated_at) VALUES('测试','','')")
        fact = dict(op="fact", text="钟响")
        quote = dict(op="text", text="心情愉快", reason="心境未知")
        conditions = [
            dict(kind="always"),
            dict(kind="logic", when=[dict(op="or", args=[fact, quote])]),
            dict(kind="pending", text="天气与人情", reason="未定组合"),
        ]
        rule = dict(name="巡回令", evidence="巡回令。乐团通知学校。钟响或心情愉快就邀请学校。"
                    "天气与人情决定是否拜访学校。",
                    roles=[dict(name="乐团", section="世界观", role="发起方", use="participant"),
                           dict(name="学校", section="世界观", role="接收方", use="target")],
                    effects=[dict(result=action+"学校", targets=[2], condition=cond,
                                  outcome=dict(source=1, action=action, value=value))
                             for action, cond, value in zip(("通知", "邀请", "拜访"), conditions,
                                                           (True, True, None), strict=True)])
        bad = deepcopy(rule)
        bad.update(name="旧令", evidence=rule["evidence"].replace("巡回令", "旧令"))
        bad["effects"][0]["condition"]["when"] = [fact]
        payload = dict(primary_task="编排", reply="核对两项", rules=[bad, rule])
        ctx = dict(thread_id="test", view="author", provider="DeepSeek", model="test")
        req = assist.Request(**ctx, turn_id="initial", mode="自动", text=bad["evidence"]+rule["evidence"])
        http = Mock(headers={})
        with patch.object(dialogue_model, "Rule", SimpleNamespace(from_proposal=modes.parse_rule)), \
             patch.object(dialogue_model, "INSTRUCTIONS", modes.instructions(dialogue_model.INSTRUCTIONS)), \
             patch.object(dialogue_model, "chat", return_value={"content": json.dumps(payload)}) as chat:
            draft = assist.assist(1, req, http)
        self.assertEqual(chat.call_count, 1)
        self.assertIn("第 1 条规则", str(draft["questions"]))
        self.assertEqual(len(draft["items"]), 1)
        row = draft["items"][0]
        self.assertTrue(row["requires_condition_approval"])
        self.assertEqual(row["triggerless_effects"], [1])
        ids = [row["id"]]
        selection = dialogue_plan.Selection(**ctx, revision=draft["revision"], selected_item_ids=ids)
        reviewed = dialogue_plan.review(1, draft["task_id"], selection, http)
        args = dict(**selection.model_dump(), review_ref=reviewed["review_ref"])
        for field in ("approved_condition_ids", "approved_triggerless_ids"):
            body = dialogue_plan.Confirmation(**args, **{field: ids})
            self.rejects(dialogue_plan.submit, 1, draft["task_id"], field, body, http)
        with closing(database.get_connection()) as conn:
            self.assertFalse(relation_store.read(conn, 1))
        accepted = dialogue_plan.Confirmation(**args, approved_condition_ids=ids, approved_triggerless_ids=ids)
        dialogue_plan.submit(1, draft["task_id"], "accepted", accepted, http)
        with closing(database.get_connection()) as conn:
            saved, = relation_store.read(conn, 1)
        relation = saved["relation"]
        self.assertEqual(saved["evidence"], rule["evidence"])
        self.assertEqual(relation.evaluate({}), (True, None, None))
        self.assertEqual(relation.evaluate({(relation.key, "钟响"): True}), (True, True, None))
        self.assertIsNone(relation.effects[2].outcome.value)
