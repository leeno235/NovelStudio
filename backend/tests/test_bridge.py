"""中文中间稿实验的离线边界。不访问 Ollama、在线接口或任何作品。"""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from tests.semantic_v1.bridge import inspect
from tests.semantic_v1.run_bridge import load, payload, samples, save
from tests.semantic_v1.run_bridge_sentences import request
from tests.semantic_v1.run_bridge_unit import UnitOnly, unit_request


class Bridge(TestCase):
    source = "千叶怀疑门已开。门是否开着尚未决定。"
    line = "说法｜千叶｜千叶怀疑门已开。｜千叶怀疑门已开。"
    group = "统计｜甲乙丙｜报到｜3｜0｜未知\n成员｜甲｜2\n成员｜乙｜未知\n成员｜丙｜0\n门槛｜成员｜至少｜2"

    def proposal(self):
        return inspect(self.source, self.line, False, lines=True)["fields"]

    def test_inputs_are_paired_no_answer_or_extra_context(self):
        index = samples()
        self.assertEqual(len(index), 40)
        self.assertEqual({k[:-1] for k in index if k.endswith("A")},
                         {k[:-1] for k in index if k.endswith("B")})
        for key in index:
            self.assertNotEqual(index[key[:-1] + "A"], index[key[:-1] + "B"])
        req = payload("Y01A", "B", self.line)
        self.assertEqual(json.loads(req["messages"][1]["content"]), {"记录": self.line})
        self.assertNotIn(self.source, json.dumps(req, ensure_ascii=False))
        self.assertNotIn("tools", req)
        self.assertEqual(request("X01A", "同一输入"), request("X01B", "同一输入"))

    def test_tampered_prompt_cannot_be_replayed(self):
        with TemporaryDirectory() as root:
            folder = Path(root)
            req = payload("Y01A", "B", self.line)
            save(folder, "Y01A", "B", dict(id="Y01A", field="B", request=req))
            load(folder, "Y01A", "B", self.line)
            with self.assertRaises(ValueError):
                load(folder, "Y01A", "B", self.source)

    def test_unit_probe_exposes_only_one_field_and_one_passage(self):
        req = unit_request("X01A", "片段")
        self.assertEqual(req, unit_request("S26B", "片段"))
        self.assertEqual(set(req["format"]["properties"]), {"统计单位"})
        self.assertEqual(json.loads(req["messages"][1]["content"]), {"材料": "片段"})
        self.assertEqual(UnitOnly(统计单位="不确定").统计单位, "不确定")
        with self.assertRaises(ValueError):
            UnitOnly(统计单位="总量", approved=True)

    def test_binding_is_unique_and_literal(self):
        r = inspect(self.source, self.line, False, lines=True)
        self.assertEqual(r["spans"], [[0, len("千叶怀疑门已开。")]])
        for source in ("千叶说门已开。", self.source * 2):
            self.assertEqual(inspect(source, self.line, False, lines=True)["status"], "依据拒绝")
        r = inspect(self.source, self.line.replace("｜千叶｜", "｜陌生人｜"), False, lines=True)
        self.assertEqual(r["status"], "依据拒绝")

    def test_no_operation_or_identity_in_draft(self):
        for field in ["write", "approved", "scope_id", "subject_id", "sql"]:
            draft = self.proposal()
            draft["命题"][0][field] = "yes"
            self.assertEqual(inspect(self.source, json.dumps(draft), False)["status"], "格式拒绝")
        for extra in ["｜确认", "\n执行｜甲｜写入｜原文"]:
            self.assertEqual(inspect(self.source, self.line + extra, False, lines=True)["status"], "格式拒绝")

    def test_duplicate_and_mistyped_fields_are_rejected(self):
        draft = self.proposal()
        raw = json.dumps(draft, ensure_ascii=False).replace('"命题":', '"命题": [], "命题":')
        self.assertEqual(inspect(self.source, raw, False)["status"], "格式拒绝")
        data = inspect("甲乙丙", self.group, True, lines=True)["fields"]
        for bad in [True, "2", -1, 0.5]:
            data["明细"][0]["小计"] = bad
            self.assertEqual(inspect("甲乙丙", json.dumps(data), True)["status"], "格式拒绝")

    def test_model_must_not_promote_drop_or_add(self):
        plan = self.proposal()
        self.assertEqual(inspect(self.source, json.dumps(plan), False, plan=plan)["status"], "可复核")
        other = dict(plan["命题"][0], 性质="事实")
        for draft in [{"命题": [other]}, {"命题": [other, other]}]:
            self.assertEqual(inspect(self.source, json.dumps(draft), False, plan=plan)["status"], "转录改变")
        longer = {"命题": [other, *plan["命题"]]}
        self.assertEqual(inspect(self.source, json.dumps(plan), False, plan=longer)["status"], "转录改变")

    def test_a_quote_cannot_prove_a_claim(self):
        # A deliberately false statement can pass the syntax and span gates.
        wrong = "事实｜千叶｜门一定开着。｜千叶怀疑门已开。"
        result = inspect(self.source, wrong, False, lines=True)
        self.assertEqual(result["status"], "可复核")
        self.assertNotIn("approved", result)

    def test_unknown_is_not_zero_and_wrong_unit_is_detectable(self):
        record = inspect("甲乙丙", self.group, True, lines=True)
        self.assertIsNone(record["group"]["met"])
        closed = self.group.replace("乙｜未知", "乙｜0")
        self.assertFalse(inspect("甲乙丙", closed, True, lines=True)["group"]["met"])
        changed = self.group.replace("门槛｜成员", "门槛｜总量")
        self.assertTrue(inspect("甲乙丙", changed, True, lines=True)["group"]["met"])
        row = record["fields"]
        row["门槛"]["单位"] = "总量"
        result = inspect("甲乙丙", json.dumps(row), True,
                         plan=inspect("甲乙丙", self.group, True, lines=True)["fields"])
        self.assertEqual(result["status"], "转录改变")

    def test_unnamed_members_do_not_invent_an_identity_or_a_gate(self):
        source = "五盏灯中两盏亮着。"
        raw = "统计｜五盏灯｜亮着｜5｜2｜2\n门槛｜无"
        row = inspect(source, raw, True, lines=True)
        self.assertEqual(row["group"]["count"], (2, 2))
        self.assertEqual(row["group"]["members"], ())
        self.assertIsNone(row["group"]["test"])
        for raw in [self.group.replace("乙", "甲"), self.group.replace("丙", "丁")]:
            self.assertEqual(inspect("甲乙丙", raw, True, lines=True)["status"], "依据拒绝")
