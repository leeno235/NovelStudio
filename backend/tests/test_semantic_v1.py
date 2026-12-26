"""V1 只验证固定输入和给定结构。模型联网重述单独运行。"""
from copy import deepcopy
import json
from unittest import TestCase

from backend.app.relations import Relation, find_relations
from tests.semantic_v1.run_model import PROMPT, frozen, prepare


class SemanticV1(TestCase):
    @classmethod
    def setUpClass(cls):
        extra = json.loads(frozen("supplement.json"))
        cls.samples = json.loads(frozen("cases.json")) + extra
        rows = [json.loads(line) for line in frozen("roles.jsonl").splitlines()] + extra
        cls.projections = {row["id"]: row["role_projections"] for row in rows}

    def test_v1_inputs_exclude_expected_answers_and_other_scenes(self):
        self.assertEqual([item["id"] for item in self.samples],
                         [f"S{i:02d}" for i in range(1, 41)])
        jobs = prepare()
        self.assertEqual(len(jobs), 80)
        prompts = {(key, field): text for key, field, text in jobs}
        for row in self.samples:
            with self.subTest(sample=row["id"]):
                self.assertNotEqual(row["scene"], row["variant"])
                for key in ("required", "forbidden", "expected_change"):
                    self.assertTrue(row[key].strip())
                for field in ("scene", "variant"):
                    self.assertEqual(prompts[row["id"], field], PROMPT + row[field])
        self.assertEqual(len(prepare("base")), 60)
        self.assertEqual(len(prepare("supplement")), 20)

    def test_v1_all_supplied_roles_round_trip_without_cross_instance_matches(self):
        self.assertEqual(set(self.projections), {x["id"] for x in self.samples})
        records = []
        roles = []
        for key, projections in self.projections.items():
            self.assertTrue(projections)
            for p in projections:
                payload = p["payload"]
                self.assertTrue(payload["source_ref"].startswith(f"V1/{key}/"))
                unit = Relation.model_validate_json(json.dumps(payload))
                self.assertEqual(unit, Relation.model_validate_json(unit.model_dump_json()))
                records.append(unit)
                for binding in payload["roles"]:
                    self.assertIn(str(binding["entity_id"]), p["labels"])
                    roles.append((unit, binding))
        self.assertEqual(len(records), 42)
        self.assertEqual(len({r.key for r in records}), len(records))
        self.assertEqual(len({r.source_ref for r in records}), len(records))
        for unit, binding in roles:
            with self.subTest(instance=unit.key.instance_id, slot=binding["slot"]):
                query = dict(project_id=unit.key.project_id, key=unit.key,
                             entity_id=binding["entity_id"], role=binding["role"])
                self.assertEqual(find_relations(records, **query), [unit])
                self.assertEqual(find_relations(records, **dict(query, project_id=9999)), [])

    def test_v1_reordering_is_safe_but_rebinding_or_losing_evidence_is_not(self):
        for key, projections in self.projections.items():
            for p in projections:
                with self.subTest(sample=key):
                    payload = p["payload"]
                    approved = Relation.model_validate_json(json.dumps(payload))
                    reordered = deepcopy(payload)
                    reordered["roles"].reverse()
                    self.assertEqual(approved.check_projection(json.dumps(reordered)), approved)
                    wrong = deepcopy(payload)
                    wrong["roles"][0]["entity_id"] += 10000
                    with self.assertRaises(ValueError):
                        approved.check_projection(json.dumps(wrong))
                    with self.assertRaises(ValueError):
                        approved.check_projection(json.dumps(dict(payload, source_ref="other")))
                    if payload["effects"]:
                        with self.assertRaises(ValueError):
                            approved.check_projection(json.dumps(dict(payload, effects=[])))

    def units(self, sample):
        return [Relation.model_validate_json(json.dumps(p["payload"]))
                for p in self.projections[sample]]

    def test_v1_s21_one_trigger_never_selects_the_other_contract(self):
        first, second = self.units("S21")
        self.assertEqual(first.entities("施契者"), second.entities("施契者"))
        self.assertNotEqual(first.entities("受契者"), second.entities("受契者"))
        for a, b in [(first, second), (second, first)]:
            evidence = {(a.key, "本契受契者由生转死"): True}
            self.assertEqual([e.result for e in a.applicable(evidence)], ["疼一次"])
            self.assertFalse(b.applicable(evidence))

    def test_v1_conditions_need_evidence_and_do_not_imply_completed_actions(self):
        limit, = self.units("S04")
        self.assertFalse(limit.applicable({(limit.key, "施术者洁持"): True}))
        fruit, = self.units("S06")
        for term, result in [("受金器敲击", "下落"), ("触土", "钻入土中")]:
            self.assertEqual([e.result for e in fruit.applicable({(fruit.key, term): True})],
                             [result])
        gate, = self.units("S22")
        known = {(gate.key, "守塔人敲钟"): True, (gate.key, "塔内有人值守"): True}
        self.assertFalse(gate.applicable(known))
        known[gate.key, "城门结冰"] = True
        self.assertFalse(gate.applicable(known))
        known[gate.key, "城门结冰"] = False
        self.assertEqual([e.result for e in gate.applicable(known)], ["开启"])
        debt, = self.units("S25")
        selected = debt.applicable({(debt.key, "弟子逾期"): True})
        self.assertEqual([e.result for e in selected], ["负有约定的代偿义务"])
