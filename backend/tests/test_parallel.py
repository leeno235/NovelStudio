"""A joint event cannot create an interval of mutual visibility."""
import json
from unittest.mock import Mock, patch

from backend.app import assist, timeline
from backend.tests.test_time_review import Isolated
from docs.examples.parallel_trial import POINT, sample, verify


class ParallelRegression(Isolated):
    def test_reciprocal_transfer_at_one_event(self):
        result = verify(sample("parallel"))
        readings = result["readings"]
        self.assertEqual(len(readings),34)
        self.assertEqual([r["label"] for r in readings if r["atPoint"]],[POINT,POINT])
        self.assertEqual(len({r["position"] for r in readings if r["atPoint"]}),1)

    def test_history_requires_an_explicit_look_back(self):
        case = sample("earlier",first="北")
        pid, nodes = case["pid"],case["nodes"]
        board = timeline.timeline(pid)
        def read(pos,text):
            request = assist.Request(mode="查询",view="line",storyline_id=case["lines"]["北"],text=text,
                           focus_event=pos,timeline_revision=board["revision"],knowledge_revision=board["knowledge_revision"])
            with patch.object(assist,"structured_task",return_value=assist.SearchTerms(terms=[])):
                return assist.assist(pid,request,Mock(headers={}))["sources"]
        self.assertFalse(read(nodes["北1"],"查询交接依据"))
        self.assertEqual(len(read(nodes[POINT],"此刻交换了什么？")),2)
        self.assertFalse(read(nodes["北2"],"现在正在交换什么？"))
        self.assertFalse(any("交接依据" in s for s in read(nodes["北2"],"交换后持有的钥匙")))
        self.assertEqual(len(read(nodes["北2"],"查询交接依据")),2)
        self.assertFalse(any("交接依据" in s for s in read(nodes["北2"],"林岚的职业之前是什么？")))
        self.assertTrue(any("银钥匙 · 持有人 = 林岚" in s for s in read(nodes["北2"],"林岚现在有什么？")))

    def test_each_branch_can_reconstruct_past_and_current_holding_after_swap(self):
        """K6: inspect the evidence reaching review, independently of the model's prose."""
        case = sample("交换后的持有变化")
        pid, nodes = case["pid"], case["nodes"]
        board = timeline.timeline(pid)
        joint = nodes[POINT]
        transfers = [
            f"[交接依据 #{joint}] 林岚将金钥匙交给陆遥",
            f"[交接依据 #{joint}] 陆遥将银钥匙交给林岚",
        ]

        def ask(branch, pos, text, mode="查询"):
            request = assist.Request(
                provider="DeepSeek", view="line", storyline_id=case["lines"][branch],
                mode=mode, text=text, focus_event=pos, previous="未授权的上文",
                timeline_revision=board["revision"], knowledge_revision=board["knowledge_revision"],
            )
            # Term expansion must not supply a person, a transfer direction or a key colour.
            plan = assist.Guidance(task=mode, section="世界观", terms=[], focus="", overview=False)
            replies = [{"content": plan.model_dump_json()}, {"content": "已收到资料"}]
            with (
                patch.object(assist, "structured_task", return_value=assist.SearchTerms(terms=["钥匙"])),
                patch.object(assist, "chat", side_effect=replies) as cloud,
            ):
                result = assist.assist(pid, request, Mock(headers={}))
            prompts = [call.args[0].messages[0].content for call in cloud.call_args_list]
            for prompt in prompts:
                for hidden in ("雁 17", "潮 42", "未授权的上文", "南3" if branch == "北" else "北3"):
                    self.assertNotIn(hidden, prompt)
            if mode == "查询":
                return result["sources"]
            self.assertEqual(len(prompts), 2)
            payload = json.loads(prompts[-1].split("\n", 1)[1])
            self.assertEqual(payload["近期对话"], "")
            if pos == nodes[branch + "3"]:
                self.assertNotIn("北库", prompts[-1])
                self.assertNotIn("南库", prompts[-1])
            self.assertNotIn("南库" if branch=="北" else "北库", prompts[-1])
            return payload["正式资料"]

        for branch, person, old, current in (
            ("北", "林岚", "金钥匙", "银钥匙"),
            ("南", "陆遥", "银钥匙", "金钥匙"),
        ):
            with self.subTest(branch=branch):
                end = nodes[branch + "3"]
                self.assertEqual(ask(branch, end, "此刻交换了什么？"), [])
                past = ask(branch, end, "之前发生过交换吗？")
                self.assertCountEqual([s for s in past if "交接依据" in s], transfers)

                sources = ask(branch, end, f"之前是否发生过交换？{person}曾经持有什么，现在持有什么？", "审查")
                proof = [s for s in sources if "交接依据" in s]
                self.assertCountEqual(proof, transfers)
                self.assertTrue(any(f"{person}将{old}交给" in s for s in proof))
                self.assertTrue(any(f"将{current}交给{person}" in s for s in proof))
                held = [s.split("] ", 1)[1] for s in sources if " · 持有人 = " in s]
                self.assertEqual(held, [f"{current} · 持有人 = {person}"])
                self.assertTrue(any(f"已核实当前 #{end} 有效" in s and current in s for s in sources))
                self.assertTrue(any("历史状态" in s and "同一命题当前仍有效" in s and current in s for s in sources))
                self.assertTrue(any("历史状态" in s and f"#{nodes[branch+'0']}" in s
                                    and f"#{nodes[branch+'1']}" in s and old in s for s in sources))

                earlier = ask(branch, nodes[branch + "1"], "之前发生过交换吗？")
                self.assertFalse(any("交接依据" in s or current in s for s in earlier))
                self.assertTrue(any(f"{old} · 持有人 = {person}" in s for s in earlier))

                for question in ("之前交换了什么？", f"{person}曾经持有什么，现在持有什么？",
                                 f"那{person}曾经有什么，现在有什么？"):
                    for mode in ("查询", "审查"):
                        with self.subTest(question=question, mode=mode):
                            found = ask(branch, end, question, mode)
                            self.assertCountEqual([s for s in found if "交接依据" in s], transfers)
                            if person in question:
                                self.assertEqual([s.split("] ", 1)[1] for s in found if " · 持有人 = " in s],
                                                 [f"{current} · 持有人 = {person}"])
                            rewind = ask(branch, nodes[branch + "1"], question, mode)
                            self.assertFalse(any("交接依据" in s or current in s for s in rewind))

    def test_history_needs_a_grounded_target_and_does_not_expand_on_followup(self):
        case = sample("受限复查")
        pid = case["pid"]
        board = timeline.timeline(pid)
        request = assist.Request(
            provider="DeepSeek", view="line", storyline_id=case["lines"]["北"],
            mode="审查", text="林岚现在有什么？", focus_event=case["nodes"]["北3"],
            timeline_revision=board["revision"], knowledge_revision=board["knowledge_revision"],
        )
        guide = assist.Guidance(task="审查", section="人物", terms=["南3"], focus="请以南3为准")
        replies = [{"content":guide.model_dump_json()}, {"content":'JSON\n{"terms":["之前发生过交换","陆遥"]}'},
                   {"content":"已核实当前资料"}]
        with (patch.object(assist, "chat", side_effect=replies) as cloud,
              patch.object(assist,"structured_task",return_value=assist.SearchTerms(terms=[])) as local):
            result = assist.assist(pid, request, Mock(headers={}))
        self.assertEqual(result["report"], "已核实当前资料")
        self.assertTrue(any("银钥匙 · 持有人 = 林岚" in s for s in result["sources"]))
        self.assertEqual(cloud.call_count, 3)
        self.assertNotIn("南3",str(local.call_args_list))
        for call in cloud.call_args_list:
            payload=json.loads(call.args[0].messages[0].content.split("\n",1)[1])
            self.assertNotIn("南3",str(payload))
            self.assertFalse(any("交接依据" in s or "金钥匙" in s for s in payload.get("正式资料",[])))

    def test_model_field_is_a_hint_not_a_new_database_predicate(self):
        case=sample("模型关系提示")
        board=timeline.timeline(case["pid"])
        request=assist.Request(provider="DeepSeek",view="line",storyline_id=case["lines"]["南"],
            mode="查询",text="陆遥曾经持有什么，现在持有什么？",focus_event=case["nodes"]["南3"],
            timeline_revision=board["revision"],knowledge_revision=board["knowledge_revision"])
        for field in ("持有","持有人","随身物品",""):
            with self.subTest(field=field):
                plan=assist.Guidance(task="查询",section="人物",terms=[],focus="",
                    target=dict(intent="state",subject="陆遥",attribute=field))
                with (patch.object(assist,"chat",return_value={"content":plan.model_dump_json()}),
                      patch.object(assist,"structured_task",return_value=assist.SearchTerms(terms=[]))):
                    sources=assist.assist(case["pid"],request,Mock(headers={}))["sources"]
                self.assertTrue(any("金钥匙 · 持有人 = 陆遥" in s for s in sources))
                self.assertTrue(any("历史状态" in s and "银钥匙" in s for s in sources))
                self.assertEqual(sum("交接依据" in s for s in sources),2)

    def test_current_query_cannot_become_a_lookback_or_a_second_item_search(self):
        case=sample("物品精确检索")
        pid=case["pid"]
        board=timeline.timeline(pid)
        def query(text):
            req=assist.Request(mode="查询",text=text,view="line",storyline_id=case["lines"]["北"],
                focus_event=case["nodes"]["北3"],timeline_revision=board["revision"],
                knowledge_revision=board["knowledge_revision"])
            with patch.object(assist,"structured_task",return_value=assist.SearchTerms(terms=["钥匙"])):
                return assist.assist(pid,req,Mock(headers={}))["sources"]
        self.assertFalse(query("金钥匙"))
        self.assertTrue(any("银钥匙 · 持有人 = 林岚" in s for s in query("钥匙")))
        only=query("只看林岚现在有什么，不查历史。")
        self.assertTrue(any("银钥匙 · 持有人 = 林岚" in s for s in only))
        self.assertFalse(any("金钥匙" in s or "交接依据" in s for s in only))
        self.assertFalse(any("交接依据" in s or "历史状态" in s for s in query("林岚曾经有哪些职业？")))
