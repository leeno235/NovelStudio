"""仅验证本机对照实验，不更改作者工作台的线上协议。"""
import copy
import json
import unittest

from tests.semantic_v1 import anchored_rules as lab
from tests.semantic_v1 import compiled_roles
from backend.app import dialogue_model, relation_store


def actor(name, use):
    return {"name": name, "role": "角色", "section": "人物", "use": use}


def example():
    return dict(name="礼则", evidence=["s1", "s2"],
                roles=[actor("甲", "participant"), actor("乙", "target")],
                effects=[dict(result="甲不邀请乙", targets=["乙"],
                              outcome=dict(source="甲", action="邀请", value=False),
                              when=[dict(op="or", args=[
                                  dict(op=">=", slot="乙", field="积分", value="12", unit="点"),
                                  dict(op="fact", text="大门打开")])])])


class AnchoredRules(unittest.TestCase):
    text = "礼则。乙的积分至少有12点或大门打开，甲不邀请乙。另有一件事。"

    def test_segment_ids_are_lossless_and_scoped_to_the_turn(self):
        raw = "书名。\r\n  甲是‘谁？’乙。\n 终句  "
        self.assertEqual("".join(lab.segments(raw).values()), raw)
        self.assertEqual(lab.segments(self.text)["s3"], "另有一件事。")
        data = {"本次作者原文": self.text}
        query = lab.request(data)
        self.assertEqual(json.loads(query.splitlines()[-1])["本次作者原文"], lab.segments(self.text))
        self.assertEqual(data["本次作者原文"], self.text)
        self.assertNotIn("礼则", query.rsplit("\n", 1)[0])
        self.assertNotIn("s1", dialogue_model.INSTRUCTIONS)

    def test_literal_references_including_nested_conditions_survive_role_permutation(self):
        for reverse in (False, True):
            item = example()
            if reverse:
                item["roles"].reverse()
            old = copy.deepcopy(item)
            converted = lab.resolve(item, self.text)
            self.assertEqual(old, item)
            rule = relation_store.Rule.model_validate(converted)
            self.assertEqual(rule.locate(self.text), 0)
            self.assertNotIn("另有", rule.evidence)
            c = rule.effects[0]
            self.assertIs(c.outcome.value, False)
            self.assertEqual(c.outcome.source, 2 if reverse else 1)
            self.assertEqual(c.targets, [1 if reverse else 2])
            self.assertEqual(c.when[0].args[0].slot, c.targets[0])

    def test_no_guessing_or_expanding_missing_ambiguous_and_invalid_names(self):
        for bad in (["s2"], ["s1", "s3"], ["s1", "s1"], ["s2", "s1"], ["s1", "s4"], [1], [], "s1"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                lab.resolve(dict(example(), evidence=bad), self.text)
        for name in ("同义名字", "甲 ", 1, True, None):
            obj = example()
            obj["effects"][0]["targets"] = [name]
            with self.subTest(bad=name), self.assertRaises(ValueError):
                lab.resolve(obj, self.text)
        obj = example()
        obj["roles"].append(actor("甲", "target"))
        with self.assertRaises(ValueError):
            lab.resolve(obj, self.text)
        with self.assertRaises(ValueError):
            lab.resolve(example(), self.text * 2)

    def test_unresolved_source_is_not_inferred_and_explicit_unknown_is_preserved(self):
        item = example()
        item['effects'][0]['outcome'] = dict(action="邀请", value=None)
        rule = lab.resolve(item, self.text)
        self.assertEqual(rule['effects'][0]['outcome'], dict(action="邀请", value=None))
        self.assertNotIn('source', rule['effects'][0]['outcome'])

    def test_derive_use_only_from_explicit_targets_and_keep_observer_independent(self):
        raw = example()
        for role in raw["roles"]:
            del role["use"]
        raw["roles"].append(dict(name="丙", role="证人", section="人物", observer=True))
        raw["effects"].append(dict(result="乙回访甲", targets=["甲"],
                                   outcome=dict(source="乙", action="回访", value=True)))
        converted = compiled_roles.derive(raw)
        self.assertEqual([r["use"] for r in converted["roles"]], ["target", "target", "observer"])
        self.assertNotIn("use", raw["roles"][0])
        for bad in ({"source": "丙"}, {"targets": ["丙"]}, {"targets": []}, {"targets": ["丁"]}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                test = copy.deepcopy(raw)
                c = test["effects"][0]
                (c["outcome"] if "source" in bad else c).update(bad)
                compiled_roles.derive(test)

    def test_unknown_role_labels_and_repeated_claims_cannot_override_observers(self):
        item = example()
        with self.assertRaises(ValueError):
            compiled_roles.derive(item)
        for x in item["roles"]:
            del x["use"]
        item["roles"][0]["observer"] = "false"
        with self.assertRaises(ValueError):
            compiled_roles.derive(item)
