"""W-008 样本复测。先用独立构造的输入核对计算，真实模型另跑。"""
import json
import operator
from itertools import product
from unittest import TestCase

from backend.app.semantic_reading import CountGroup, QuantityReading, Reading
from tests.semantic_v1.check_counts import EXPECTED, matches
from tests.semantic_v1.run_model import frozen
from tests.semantic_v1.run_structured import INSTRUCTION, QUANTITIES, SINGLE, inspect, jobs


def group(**values):
    return CountGroup.model_validate_json(json.dumps(dict(
        {"refs": [1], "scope": "本次演奏", "predicate": "已登台"}, **values)))


class SemanticReadingTest(TestCase):
    def test_same_inputs_in_isolation_and_no_label_or_answer(self):
        rows = json.loads(frozen("cases.json")) + json.loads(frozen("supplement.json"))
        expected = [(r["id"], f, INSTRUCTION + r[f]) for f in ("scene", "variant") for r in rows]
        self.assertEqual(jobs(), expected)
        self.assertEqual(len(expected), 80)
        for prefix in (QUANTITIES, SINGLE):
            self.assertEqual(jobs(prefix),
                             [(k, f, prefix + text[len(INSTRUCTION):]) for k, f, text in expected])
            self.assertEqual(len(jobs(prefix, controls=True)), 8)
        for row in rows:
            for field in ("id", "required", "forbidden", "expected_change"):
                self.assertNotIn(row[field], INSTRUCTION)

    def test_count_distinct_members_not_actions_and_change_one_condition(self):
        first = [["笛手", True, 2], ["琴手", False, 0], ["鼓手", False, 0]]
        for rows in (first, first[::-1], first + [first[0]]):
            data = group(total=3, members=rows, test=["成员", "至少", 2])
            self.assertEqual(data.evaluate().count, (1, 1))
            self.assertEqual(data.evaluate().amount, (2, 2))
            self.assertIs(data.evaluate().met, False)
        self.assertIs(group(total=3, members=first, test=["总量", "至少", 2]).evaluate().met, True)
        second = [first[0], ["琴手", True, 1], first[2]]
        self.assertIs(group(total=3, members=second, test=["成员", "至少", 2]).evaluate().met, True)

    def test_unknown_names_and_missing_information_are_not_negative_evidence(self):
        result = group(total=3000, members=[["清", True, None], ["和", True, None]],
                       test=["成员", "恰好", 2]).evaluate()
        self.assertEqual(result.count, (2, 3000))
        self.assertIsNone(result.met)
        self.assertEqual(result.amount, (0, None))
        unknown = group(members=[["青", True, 1]], test=["成员", "至少", 2]).evaluate()
        self.assertEqual(unknown.count, (1, None))
        self.assertIsNone(unknown.met)
        self.assertIs(group(bounds=[2, None], test=["成员", "至少", 2]).evaluate().met, True)

    def test_partial_and_universal_statements_do_not_invent_individuals(self):
        self.assertEqual(group(total=4, bounds=[1, None]).evaluate().count, (1, 4))
        self.assertEqual(group(total=4, bounds=[4, 4]).evaluate().count, (4, 4))
        some = group(total=4, members=[["一席", True, 1]], bounds=[1, 3],
                     test=["成员", "至多", 3]).evaluate()
        self.assertEqual(some.count, (1, 3))
        self.assertIs(some.met, True)
        self.assertIs(group(total=2, members=[["夏", False, 0]],
                            test=["成员", "恰好", 2]).evaluate().met, False)
        self.assertIs(group(total=2, members=[["海", True, 1], ["夏", None, None]],
                            test=["成员", "至少", 2]).evaluate().met, None)

    def test_invalid_or_conflicting_evidence_cannot_silently_be_counted(self):
        for values in (dict(total=0, members=[["舟", True, 1]]),
                       dict(members=[["舟", True, 1], ["舟", False, 0]]),
                       dict(bounds=[0, 1], members=[["舟", True, 1], ["水", True, 1]]),
                       dict(total=3, bounds=[4, None]), dict(bounds=[2, 1]),
                       dict(total=True), dict(total=-1), dict(refs=[]),
                       dict(test=["成员", "execute", 1]), dict(sql="1")):
            with self.subTest(values=values), self.assertRaises(ValueError):
                group(**values)

    def test_three_valued_thresholds_agree_with_all_possible_completions(self):
        for flags in product((True, False, None), repeat=3):
            possible = [sum(assignment) for assignment in product((True, False), repeat=3)
                        if all(f is None or f == v for f, v in zip(flags, assignment))]
            members = [[str(i), f, None] for i, f in enumerate(flags)]
            for op, check in (("至少", operator.ge), ("至多", operator.le), ("恰好", operator.eq)):
                for n in range(5):
                    result = group(total=3, members=members, test=["成员", op, n]).evaluate()
                    answers = {check(value, n) for value in possible}
                    self.assertIs(result.met, answers.pop() if len(answers) == 1 else None)

    def test_nested_object_is_local_and_the_source_is_verifiable(self):
        source = "宁和风结伴。雨说自己见过此事。"
        a = dict(kind="事实", text="宁与风同行", quote="宁和风结伴", roles=[["同行者", "风"]])
        b = dict(kind="说法", text="雨称见过两人同行", quote="雨说自己见过此事",
                 roles=[["说话者", "雨"], ["内容", 1]])
        def parse(units, groups=()):
            return Reading.parse(source, json.dumps(dict(units=units, groups=groups)))
        read = parse([a, b])
        self.assertEqual(read.units[1].roles[1][1], 1)
        self.assertEqual(Reading.parse(source, read.model_dump_json()), read)
        for bad in (dict(b, quote="雨确实见过"), dict(b, roles=[["内容", 2]]),
                    dict(b, roles=[["内容", 0]]), dict(b, roles=[["内容", 3]])):
            with self.assertRaises(ValueError):
                parse([a, bad])
        with self.assertRaises(ValueError):
            parse([a], [dict(refs=[2], scope="本次", predicate="结伴")])

    def test_count_each_contributor_once_without_asking_for_a_second_verdict(self):
        source = "木屋、竹屋各有一盏灯。木屋的灯亮了两次，竹屋的灯一直没亮。"
        proposal = dict(scope="两屋", predicate="灯亮", quote=source, total=2,
                        members=[["木屋", 2], ["竹屋", 0]], test=["成员", "至少", 2])

        def parse(**changes):
            answer = json.dumps({"groups": [dict(proposal, **changes)]})
            return QuantityReading.parse(source, answer).counts()[0].evaluate()

        self.assertEqual(parse(), ((1, 1), (2, 2), False))
        self.assertEqual(parse(test=["总量", "至少", 2]), ((1, 1), (2, 2), True))
        self.assertEqual(parse(members=[["木屋", 2], ["竹屋", None]]),
                         ((1, 2), (2, None), None))
        self.assertEqual(parse(members=[["木屋", "有"], ["竹屋", 0]]),
                         ((1, 1), (1, None), False))
        for bad in (dict(quote="不存在的片段"), dict(members=[["木屋", -1]]),
                    dict(members=[["石屋", 1]]), dict(members=[["竹屋", True]]),
                    dict(members=[["木屋", 2], ["木屋", 0]]), dict(met=True)):
            with self.assertRaises(ValueError):
                parse(**bad)

    def test_replay_checks_input_and_returns_computed_not_suggested_threshold(self):
        job = ("local", "scene", QUANTITIES + "碧、岚同行。")
        proposal = dict(scope="今天", predicate="同行", quote="碧、岚同行", total=2,
                        members=[["碧", "有"], ["岚", "有"]], test=["成员", "至少", 2])
        record = dict(id=job[0], field=job[1], request=dict(messages=[
            {"role": "user", "content": job[2]}]), answer=json.dumps({"groups": [proposal]}))
        self.assertIs(inspect(job, record)["groups"][0]["met"], True)
        with self.assertRaises(ValueError):
            inspect(job, dict(record, request={"messages": []}))
        self.assertIn("error", inspect(job, dict(record, answer="{}")))

    def test_reference_counts_with_frozen_sources_do_not_depend_on_llm(self):
        # Independently specified evidence and expected outcomes. Never sent to the model.
        sources = {key + ("A" if f == "scene" else "B"): msg[len(SINGLE):]
                   for ctrl in (False, True) for key, f, msg in jobs(SINGLE, ctrl)}
        for key, total, data, bounds, test, count, amount, met in EXPECTED:
            with self.subTest(key=key):
                source = sources[key]
                draft = dict(scope="本次", predicate="符合", quote=source, total=total,
                             members=list(data.items()), bounds=bounds or [0, None], test=test)
                reading = QuantityReading.parse(source, json.dumps({"groups": [draft]}))
                result = reading.counts()[0].evaluate()
                self.assertEqual(result.count, count)
                if amount is not None:
                    self.assertEqual(result.amount, amount)
                self.assertIs(result.met, met)

    def test_offline_comparison_rejects_same_total_with_wrong_people_or_unit(self):
        reference = next(row for row in EXPECTED if row[0] == "S26B")
        sample = group(total=3, members=[["甲", True, 2], ["乙", True, 1], ["丙", False, 0]],
                       test=["成员", "至少", 2])
        row = dict(sample.model_dump(), **sample.evaluate()._asdict())
        self.assertTrue(matches(reference, row))
        self.assertFalse(matches(reference, dict(row, test=("总量", "至少", 2))))
        self.assertFalse(matches(reference, dict(row, members=[("乙", True, 2), ("甲", True, 1),
                                                                ("丙", False, 0)])))
