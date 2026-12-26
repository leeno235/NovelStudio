"""R01–R05. The expected roles and effects are independent of the model under test."""
import json
from copy import deepcopy
from itertools import permutations
from unittest import TestCase

from backend.app.relations import Relation, find_relations


def role(slot, name, entity, use="participant"):
    return dict(slot=slot, role=name, entity_id=entity, use=use)


def record(*roles, instance="rel:1", name="照应", project=1):
    return dict(key=dict(project_id=project, instance_id=instance, version=1),
                name=name, source_ref="passage:" + instance, roles=list(roles))


def effect(row, slot, result, **guards):
    return dict(targets=[dict(instance=row["key"].copy(), slot=slot)], result=result, **guards)


def parse(row):
    return Relation.model_validate_json(json.dumps(row, ensure_ascii=False))


class RelationContract(TestCase):
    def test_r01_original_claim_needs_no_invented_roles_or_classification(self):
        row = record(role("a", "一方", 9), role("b", "另一方", 7), name="霁纹")
        original = {"passage:rel:1": "这两人之间有霁纹。"}
        relation = parse(row)
        self.assertEqual(relation.name, "霁纹")
        self.assertEqual(original[relation.source_ref], "这两人之间有霁纹。")
        self.assertEqual({r.entity_id for r in relation.roles}, {7, 9})
        self.assertEqual(relation.effects, ())
        self.assertEqual(Relation.model_validate_json(relation.model_dump_json()), relation)
        for extra in ({"event": "起誓"}, {"symmetric": True}, {"grants": [7]}):
            with self.assertRaises(ValueError):
                parse({**row, **extra})

    def test_r02_checked_read_rejects_detached_or_changed_clauses(self):
        row = record(role("a", "发起方", 3), role("b", "受方", 4, "target"))
        row["effects"] = [effect(row, "b", "可进入", when=["信号出现"],
                                 only_if=["守卫在场"], unless=["通道封闭"])]
        approved = parse(row)
        self.assertEqual(approved.check_projection(json.dumps(row)), approved)
        for field in ("when", "only_if", "unless", "targets", "result"):
            altered = deepcopy(row)
            del altered["effects"][0][field]
            with self.subTest(omitted=field), self.assertRaises(ValueError):
                approved.check_projection(json.dumps(altered))
        for field, value in (("result", "已经进入"), ("occurred", True), ("when", [" "])):
            altered = deepcopy(row)
            altered["effects"][0][field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                approved.check_projection(json.dumps(altered))
        self.assertFalse(approved.applicable({(approved.key, "守卫在场"): True}))
        known = {(approved.key, "信号出现"): True, (approved.key, "守卫在场"): True}
        self.assertFalse(approved.applicable(known))  # no evidence about the exception
        known[approved.key, "通道封闭"] = True
        self.assertFalse(approved.applicable(known))
        known[approved.key, "通道封闭"] = False
        self.assertEqual([a.result for a in approved.applicable(known)], ["可进入"])
        del row["effects"][0]["when"]
        self.assertFalse(parse(row).applicable(known))  # necessity alone is insufficient

    def test_r03_roles_not_names_or_order_determine_direction(self):
        for name, left, right in (("持有", "持有人", "物件"), ("委任", "委任人", "受任人"),
                                  ("迭环", "北", "南")):
            for a, b in permutations((41, 87)):
                for roles in permutations((role("x", left, a), role("y", right, b, "target"))):
                    with self.subTest(name=name, roles=roles):
                        unit = parse(record(*roles, name=name))
                        self.assertEqual(unit.entities(left), (a,))
                        self.assertEqual(unit.entities(right), (b,))
                        for entity, label in ((a, left), (b, right)):
                            found = find_relations([unit], project_id=1, entity_id=entity, role=label)
                            self.assertEqual(found, [unit])
                            self.assertIs(found[0], unit)
                        self.assertFalse(find_relations([unit], project_id=1, entity_id=b, role=left))

    def test_r04_one_entity_can_participate_and_receive_without_affecting_witness(self):
        row = record(role("p", "启动者", 5), role("u", "接收者", 5, "target"),
                     role("v", "接收者", 7, "target"), role("w", "旁听者", 8, "observer"))
        row["effects"] = [effect(row, "u", "听到回声", when=["响铃"]),
                          effect(row, "v", "看到灯光", when=["开门"])]
        unit = parse(row)
        self.assertEqual(set(unit.entities("接收者")), {5, 7})
        self.assertEqual(find_relations([unit], project_id=1, entity_id=5), [unit])
        self.assertEqual({r.use for r in unit.roles if r.entity_id == 5}, {"participant", "target"})
        for condition, slot, result in (("响铃", "u", "听到回声"), ("开门", "v", "看到灯光")):
            match, = unit.applicable({(unit.key, condition): True})
            self.assertEqual((match.targets[0].slot, match.result), (slot, result))
        for wrong in ("w", "p", "missing"):
            with self.subTest(target=wrong), self.assertRaises(ValueError):
                parse({**row, "effects": [effect(row, wrong, "无效")]})
        for duplicate in (role("w", "其他人", 10), role("z", "接收者", 7, "target")):
            with self.assertRaises(ValueError):
                parse({**row, "roles": row["roles"] + [duplicate]})

    def test_r05_shared_object_never_splices_instances_projects_or_versions(self):
        def instance(instance_id, other, witness, project=1, version=1):
            row = record(role("x", "一方", 3), role("y", "另一方", other, "target"),
                         role("z", "见证", witness, "observer"), instance=instance_id, project=project)
            row["key"]["version"] = version
            row["effects"] = [effect(row, "y", "消隐", when=["涨潮"])]
            return row

        a = instance("rel:1", 4, 5)
        b = instance("rel:2", 6, 7)
        c = instance("rel:1", 8, 9, project=2)
        first, second, foreign = map(parse, (a, b, c))
        rows = [first, second, foreign]
        found = find_relations(rows, project_id=1, entity_id=3)
        self.assertEqual({(r.entities("另一方"), r.entities("见证")) for r in found},
                         {((4,), (5,)), ((6,), (7,))})
        self.assertEqual(find_relations(rows, project_id=1, entity_id=3, key=second.key), [second])
        self.assertFalse(find_relations(rows, project_id=1, entity_id=3, key=foreign.key))
        for other in (b, c, instance("rel:1", 4, 5, version=2)):
            with self.assertRaises(ValueError):
                parse({**a, "effects": other["effects"]})
            self.assertFalse(first.applicable({(parse(other).key, "涨潮"): True}))
        with self.assertRaises(ValueError):
            first.check_projection(json.dumps({**a, "roles": b["roles"]}))

    def test_r04_reordering_keeps_grouped_targets_and_changing_one_does_not(self):
        row = record(role("a", "成员", 10, "target"), role("b", "成员", 12, "target"))
        shared = effect(row, "a", "可访问", when=["启用", "未过期"])
        shared["targets"].append(dict(instance=row["key"], slot="b"))
        row["effects"] = [shared, effect(row, "b", "可编辑", when=["获准"])]
        approved = parse(row)
        reordered = deepcopy(row)
        reordered["roles"].reverse()
        reordered["effects"][0]["targets"].reverse()
        reordered["effects"][0]["when"].reverse()
        reordered["effects"].reverse()
        self.assertEqual(approved.check_projection(json.dumps(reordered)), approved)
        reordered["effects"][0]["targets"][0]["slot"] = "a"
        with self.assertRaises(ValueError):
            approved.check_projection(json.dumps(reordered))
        self.assertFalse(approved.applicable({(approved.key, "启用"): True}))
        both, = approved.applicable({(approved.key, "启用"): True, (approved.key, "未过期"): True})
        self.assertEqual({target.slot for target in both.targets}, {"a", "b"})
