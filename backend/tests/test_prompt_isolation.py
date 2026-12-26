"""只在本机检查模型请求的内容和边界，不使用密钥或外部服务。"""
from contextlib import redirect_stdout
from dataclasses import replace
from io import StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tests.semantic_v1 import calibration_cases as cases
from tests.semantic_v1 import run_calibration, run_model
from tests.semantic_v1.replay_instructions import replay_instructions
from backend.app import dialogue_model as dm
from tests.semantic_v1.run_structured import INSTRUCTION, jobs


class PromptIsolation(unittest.TestCase):
    def test_offline_replay_never_uses_an_unrecognized_instruction(self):
        original = dm.INSTRUCTIONS
        with replay_instructions(original + "\n{}"):
            self.assertEqual(dm.INSTRUCTIONS, original)
        with self.assertRaises(ValueError), replay_instructions(original + "附加示范\n{}"):
            self.fail("不得复用未识别的版本")
        self.assertEqual(dm.INSTRUCTIONS, original)

    def test_simulations_use_generic_instructions_and_only_the_current_turn(self):
        dev, prompts = cases.materials()
        base = INSTRUCTION.removesuffix("片段\n")
        self.assertEqual(prompts, {"A": INSTRUCTION, "B": base + cases.HINT + "片段\n"})
        for k, case in (dev | cases.HOLDOUT | cases.SWAPS).items():
            for prefix in prompts.values():
                for named in (False, True) if case.roster else (False,):
                    sent = cases.prompt(prefix, case, named)
                    self.assertTrue(sent.endswith("片段\n" + case.text))
                    if not named:
                        self.assertEqual(sent, prefix + case.text)
                    # 修改评分依据不应影响模拟用户输入或可见名册。
                    other = replace(case, actors=("另一项预期",), check="禁止外发的判据")
                    self.assertEqual(sent, cases.prompt(prefix, other, named))
                    self.assertNotIn(case.check, sent)
                    run_model.check_turn((k, "scene", sent))

    def test_no_background_examples_or_answers_reach_transport(self):
        first, second = json.loads(run_model.frozen("cases.json"))[:2]
        valid = run_model.PROMPT + first["scene"]
        bad = [second["scene"] + valid, first["variant"] + valid, valid + first["scene"],
               *[first[key] + valid for key in ("required", "forbidden", "expected_change")]]
        with patch.object(run_model, "HTTPConnection") as http:
            for provider in ("DeepSeek", "Ollama"):
                for message in bad:
                    with self.subTest(provider=provider), self.assertRaises(ValueError):
                        run_model.call((first["id"], "scene", message), provider)
            http.assert_not_called()

    def test_single_turn_including_overlapping_variants_remains_allowed(self):
        for job in run_model.prepare() + jobs():
            run_model.check_turn(job)

    def test_preflight_rejects_whole_batch_before_first_send(self):
        first, second = run_model.prepare()[:2]
        mixed = (*first[:2], first[2] + second[2])
        with TemporaryDirectory() as tmp, patch.object(run_calibration, "call") as send:
            with self.assertRaises(ValueError):
                run_calibration.batch(Path(tmp), [first, mixed], replay=False)
            send.assert_not_called()
            self.assertEqual(list(Path(tmp).iterdir()), [])

    def test_simulated_requests_and_offline_replay_have_separate_paths(self):
        dev, prompts = cases.materials()
        all_cases = dev | cases.HOLDOUT | cases.SWAPS

        def simulate(job, provider):
            key, group, content = job
            named = group[1:2] == "1"
            case = all_cases[key]
            self.assertEqual(content, cases.prompt(prompts[group[0]], case, named))
            body = dict(model="deepseek-chat", provider=provider, messages=[dict(role="user", content=content)])
            answer = dict(units=[dict(kind="未定", text="离线替身", quote=case.text, roles=[])], groups=[])
            return dict(id=key, field=group, route="/api/chat", request=body, answer=json.dumps(answer))

        with TemporaryDirectory() as tmp, redirect_stdout(StringIO()), \
                patch.object(run_model, "HTTPConnection", side_effect=AssertionError("不得联网")):
            folder = Path(tmp)
            with patch.object(run_calibration, "call", side_effect=simulate) as send:
                run_calibration.run_round(folder, replay=False)
                self.assertTrue(send.called)
            plan = json.loads((folder / "plan.json").read_text(encoding="utf-8"))
            self.assertEqual(plan["training"], [])
            self.assertEqual(plan["prompts"], prompts)
            with patch.object(run_calibration, "call", side_effect=AssertionError("回放不得发起请求")):
                run_calibration.run_round(folder, replay=True)
