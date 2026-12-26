"""Offline experiment only. No score, other scene or candidate is a verifier input."""
from copy import deepcopy
import json
import unittest

from backend.app.relation_store import Rule
from tests.semantic_v1 import rule_verification as checks, rule_comparison as compare


def example():
    return Rule.model_validate(dict(
        name="院规", evidence="院规。铃响或开窗时，阿青不会通知阿泉和罗姨，停课除外。",
        roles=[dict(name=n, use=u, role="职员", section="人物")
               for n, u in (("阿青", "participant"), ("阿泉", "target"), ("罗姨", "target"))],
        effects=[dict(result="阿青不会通知阿泉和罗姨", targets=[2,3],
                      outcome=dict(source=1, action="通知", value=False),
                      when=[dict(op="or", args=[dict(op="fact", text="铃响"),dict(op="fact", text="开窗")])],
                      unless=[dict(op="fact", text="停课")])]))


class RuleVerification(unittest.TestCase):
    def setUp(self):
        self.rule=example()
        self.base=dict(rule="院规", source="阿青", targets=["罗姨","阿泉"], action="通知", content=None, value=False)
        self.item=dict(**self.base, when=[dict(op="or", args=["开窗","铃响"])], only_if=[], unless=["停课"])
        self.states=[None,False,True,False,True,False,True,False,False]
        self.world=dict(**self.base, states=self.states)

    def flag(self, reading, mode="items", rules=None):
        if rules is None:
            rules=[self.rule]
        return compare.compare(rules, json.dumps({"effects":reading}),mode)["different"]

    def test_blind_inputs_do_not_include_claims_or_expected_results(self):
        before = self.rule.model_dump()
        one = checks.prompt(self.rule.evidence, "items", [self.rule])
        multiple = checks.prompt(self.rule.evidence, "worlds", [self.rule])
        self.assertEqual(one, checks.ITEM + self.rule.evidence)
        payload=json.loads(multiple.removeprefix(checks.WHAT_IF))
        self.assertEqual(set(payload), {"本次作者原文","变量","假设"})
        self.assertEqual(list(payload["变量"].values()), [{"fact":s} for s in ("铃响","开窗","停课")])
        self.assertEqual(len(payload["假设"]),9)
        self.assertEqual(before,self.rule.model_dump())
        self.rule.effects[0].outcome=self.rule.effects[0].outcome.model_copy(update={"value":True})
        self.assertEqual(multiple,checks.prompt(self.rule.evidence, "worlds", [self.rule]))
        with self.assertRaises(ValueError):
            checks.prompt("别的场景", "worlds", [self.rule])

    def test_scope_is_independent_of_negative_conclusion_and_total_order(self):
        self.assertEqual(checks.evaluate_cases([self.rule]),[self.states])
        self.assertFalse(self.flag([self.item]))
        self.assertFalse(self.flag([self.world],"worlds"))
        self.assertFalse(self.flag([dict(self.item, targets=[n]) for n in self.item["targets"]]))
        for field, changed in (("value",True), ("value",None), ("source","阿泉"),
                               ("targets",["阿泉"]), ("content","其他内容"), ("rule","另一个标题")):
            with self.subTest(field=field):
                self.assertTrue(self.flag([{**self.item,field:changed}]))
                self.assertTrue(self.flag([{**self.world,field:changed}],"worlds"))
        self.assertTrue(self.flag([]))

    def test_scope_changes_even_when_three_fields_are_nonempty(self):
        changed=deepcopy(self.item)
        changed["when"][0]["op"]="and"
        self.assertTrue(self.flag([changed]))
        self.assertTrue(self.flag([dict(self.item, unless=[])]))
        states=self.states.copy()
        states[1]=True
        self.assertTrue(self.flag([dict(self.world, states=states)],"worlds"))
        with self.assertRaises(ValueError):
            self.flag([dict(self.world,states=[1]+states[1:])],"worlds")
        with self.assertRaises(ValueError):
            self.flag([dict(self.world,states=states[:-1])],"worlds")
        self.assertFalse(self.flag([self.item]))

    def test_threshold_neighbours_and_unknown_not_replaced_by_false(self):
        data=self.rule.model_dump()
        data["evidence"]="院规。阿青年资达到7年时，阿青不会通知阿泉和罗姨。"
        data["effects"][0].update(when=[dict(op=">=",slot=1,field="年资",value="7",unit="年")],unless=[])
        rule=Rule.model_validate(data)
        self.assertEqual(checks.case_grid(checks.axes_for([rule])),[{},{"1":"6年"},{"1":"7年"},{"1":"8年"}])
        self.assertEqual(checks.evaluate_cases([rule]),[[None,False,True,True]])
        self.assertFalse(self.flag([dict(self.item, when=[dict(op=">=",actor="阿青",field="年资",value=7,unit="年")],
                                        unless=[])],rules=[rule]))
        self.assertTrue(self.flag([dict(self.world, states=[None,False,False,True])],"worlds",[rule]))

    def test_syntax_errors_are_not_a_positive_verification(self):
        for item in ({"value":False}, dict(self.item,value="false"), dict(self.item,targets="阿泉"),
                     dict(self.item,when=[{"op":"bad"}])):
            with self.assertRaises(ValueError):
                self.flag([item])
        with self.assertRaises(ValueError):
            compare.compare([self.rule],"not JSON","items")
        self.assertEqual(checks.case_grid([]),[{}])
        self.assertLessEqual(len(checks.case_grid([{"fact":str(n)} for n in range(12)])),16)
