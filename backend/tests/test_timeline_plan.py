"""Chat timeline planning tests run on a fresh temporary database with a fake local model."""
from contextlib import closing
from unittest.mock import patch

from fastapi import HTTPException

from backend.app import database, timeline, timeline_plan as plans
from backend.tests.test_time_review import Isolated


PARALLEL = (
    "请建立两条平行情节线。北线（林岚）：北库领用 → 北桥赴约 → 桥上互换 → 北塔开门。"
    "南线（陆遥）：南库领用 → 南桥赴约 → 桥上互换 → 南门开锁。仅桥上互换为共同节点。"
)


class TimelinePlanTests(Isolated):
    def setUp(self):
        super().setUp()
        with closing(database.get_connection()) as db, db:
            db.executemany("INSERT INTO projects(name,created_at,updated_at) VALUES(?,'','')", [("甲",), ("乙",)])
        self.model = self.enterContext(patch.object(plans, "structured_task", return_value=plans.Draft(lines=[])))

    def preview(self, text=PARALLEL, revision=0):
        return plans.preview(1, plans.Request(text=text, revision=revision))

    def test_explicit_paths_override_inaccurate_model_then_confirm_once(self):
        before = timeline.timeline(1)
        self.model.return_value = plans.Draft(lines=[plans.Line(name="北线", events=["错误补写"])])
        draft = self.preview()
        self.model.assert_called_once()
        self.assertEqual(timeline.timeline(1), before)
        self.assertEqual(draft.lines[0].events, ["北库领用", "北桥赴约", "桥上互换", "北塔开门"])
        self.assertEqual(draft.lines[1].person, "陆遥")
        self.assertEqual(draft.changes, [])
        self.rejects(plans.confirm, 2, draft)
        tampered = draft.model_copy(deep=True)
        tampered.lines[0].events[0] = "冒名追加"
        self.rejects(plans.confirm, 1, tampered)
        self.assertEqual(timeline.timeline(1), before)
        state = plans.confirm(1, plans.Plan.model_validate_json(draft.model_dump_json()))
        self.model.assert_called_once()
        self.assertEqual(state["revision"], 1)
        self.assertEqual(len(state["members"]), 2)
        self.assertEqual(len(state["people"]), 2)
        self.assertEqual(len(state["events"]), 7)
        self.assertEqual(len(state["edges"]), 6)
        self.assertEqual(list(map(len, state["layers"])), [2, 2, 1, 2])
        self.assertEqual([e["title"] for e in state["events"] if len(e["storyline_ids"]) > 1], ["桥上互换"])
        by_id = {e["id"]: e["title"] for e in state["events"]}
        self.assertEqual({(by_id[a], by_id[b]) for a, b in state["edges"]},
                         {(a, b) for line in draft.lines for a, b in zip(line.events, line.events[1:])})
        self.rejects(plans.confirm, 1, draft)
        self.assertEqual(timeline.timeline(2)["events"], [])

    def test_free_text_grounding_and_clarification(self):
        text = "请新建北线，人物为林岚，先到北库领用，随后去北桥赴约。"
        self.model.return_value = plans.Draft(lines=[
            plans.Line(name="北线", person="林岚", events=["北库领用", "北桥赴约"])])
        draft = self.preview(text)
        self.assertEqual(draft.lines, self.model.return_value.lines)
        self.model.return_value.lines[0].events.append("失踪")
        self.rejects(self.preview, text)
        self.model.side_effect = HTTPException(502, "bad output")
        self.rejects(self.preview, text)
        self.assertEqual(len(self.preview().lines), 2)
        self.assertEqual(timeline.timeline(1)["events"], [])

    def test_append_uses_existing_names_even_if_model_splices_the_title(self):
        plans.confirm(1, self.preview())
        self.model.return_value = plans.Draft(lines=[plans.Line(name="北线的北塔", events=["北塔寻宝"])])
        text = "请在北线的北塔开门之后追加一个节点，标题为北塔寻宝。"
        for invalid in (text.replace("北线", "南线"), text.replace("北塔开门", "未知"),
                        "给北线的北塔追加一段北塔寻宝"):
            self.rejects(self.preview, invalid, 1)
        plan = self.preview(text, 1)
        self.assertEqual(plan.lines, [plans.Line(name="北线", events=["北塔开门", "北塔寻宝"])])
        result = plans.confirm(1, plan)
        self.assertEqual(len(result["storylines"]), 2)
        self.assertEqual(len(result["events"]), 8)

    def test_grounding_rejects_model_swapping_people_between_lines(self):
        text = "新建两条平行情节线。北线人物林岚，先到北库，再到北桥。南线人物陆遥，先到南库，再到南桥。"
        self.model.return_value = plans.Draft(lines=[
            plans.Line(name="北线", person="陆遥", events=["北库", "北桥"]),
            plans.Line(name="南线", person="林岚", events=["南库", "南桥"])])
        self.rejects(self.preview, text)
        self.model.return_value.lines[0].person = "林岚"
        self.model.return_value.lines[1].person = "陆遥"
        self.assertEqual(len(self.preview(text).lines), 2)
        self.assertEqual(len(self.preview(PARALLEL.replace("情节线。", "情节线：")).lines), 2)

    def test_no_implicit_merges_cycles_or_unclear_identity(self):
        for text in (PARALLEL.split("仅")[0], PARALLEL.replace("陆遥", "林岚"),
                     PARALLEL.replace("南桥赴约 → 桥上互换", "南桥赴约"),
                     "北线：甲→乙甲。南线：甲→乙甲。乙甲为共同节点。",
                     "北线：甲→乙。南线：乙→甲。甲为共同节点。乙为共同节点。",
                     "北线：甲→甲。", "北线：甲→乙。北线：乙→丙。"):
            with self.subTest(text=text):
                self.rejects(self.preview, text)
        self.assertEqual(timeline.timeline(1)["storylines"], [])

    def test_append_only_with_existing_anchor_and_no_cross_line_reassignment(self):
        saved = plans.confirm(1, self.preview())
        for text in ("北线：南门开锁→回家。", "北线：新支线→回家。", "北线：北塔开门→南门开锁。",
                     "中线（林岚）：会面→分道。", "北线（陆遥）：北塔开门→撤离。"):
            self.rejects(self.preview, text, 1)
        self.assertEqual(timeline.timeline(1), saved)
        draft = self.preview("北线（林岚）：北塔开门 → 北塔寻宝。", 1)
        # Different projects can allocate global IDs between planning and confirming.
        timeline.add_event(2, timeline.Event(title="插入其他作品", revision=0))
        state = plans.confirm(1, draft)
        self.assertEqual(state["members"], saved["members"])
        self.assertEqual(state["events"][:-1], saved["events"])
        self.assertTrue(set(state["edges"]) > set(saved["edges"]))
        self.assertEqual(state["events"][-1]["title"], "北塔寻宝")
        with closing(database.get_connection()) as db:
            self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())

    def test_effects_and_knowledge_version_are_bound_to_confirmation(self):
        saved = plans.confirm(1, self.preview())
        first = saved["events"][0]["id"]
        text = "北线：北塔开门 → 北塔寻宝 → 北塔撤离。"
        old = self.preview(text, 1)
        self.save("密库", "状态", "开启", first, section="剧情", visibility="shared")
        self.rejects(plans.confirm, 1, old)
        draft = self.preview(text, 1)
        scopes = {c["scope"] for c in draft.changes}
        self.assertEqual(scopes, {"北线", "全书正史"})
        for change in draft.changes:
            self.assertIn("新事件 北塔撤离", change["locations"])
        self.rejects(plans.confirm, 1, draft.model_copy(update={"changes": []}))
        self.assertEqual(plans.confirm(1, draft)["revision"], 2)

    def test_rollback_and_stale_inference(self):
        draft = self.preview()
        with patch.object(plans, "bump", side_effect=RuntimeError("测试回滚")), self.assertRaises(RuntimeError):
            plans.confirm(1, draft)
        state = timeline.timeline(1)
        for key in ("events", "edges", "people", "members", "storylines"):
            self.assertEqual(state[key], [])

        def concurrent_write(*args):
            timeline.add_event(1, timeline.Event(title="其他窗口新增", revision=0))
            return plans.Draft(lines=[])

        self.model.side_effect = concurrent_write
        self.rejects(self.preview)
        self.rejects(plans.confirm, 1, draft)
        self.assertEqual(timeline.timeline(1)["revision"], 1)
