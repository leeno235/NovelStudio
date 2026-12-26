"""R04b / BUG-019: a named target can also be the subject matter of an action."""
from contextlib import closing
from unittest.mock import Mock, patch

from backend.app import assist, database, dialogue_model, dialogue_plan, relation_store
from backend.tests.test_time_review import Isolated


def delivery():
    clauses = [
        ("云台向海隅投送航图", [2, 3], "航图", True),
        ("云台不向海隅投送密函", [4, 2], "密函", False),
        ("云台是否向海隅投送信标尚未决定", [2, 5], "信标", None),
    ]
    return dict(
        name="浮空令", evidence="浮空令规定，浮岛靠岸时，" + "，".join(c[0] for c in clauses) + "。",
        roles=[dict(name="云台", role="发送站", section="世界观", use="participant"),
               dict(name="海隅", role="接收站", section="世界观", use="target"),
               *(dict(name=c[2], role="载荷", section="世界观", use="target") for c in clauses)],
        effects=[dict(result=text, targets=targets, when=[dict(op="fact", text="浮岛靠岸")],
                      outcome=dict(source=1, action="投送", content=content, value=value))
                 for text, targets, content, value in clauses])


class RelationContent(Isolated):
    def setUp(self):
        super().setUp()
        self.http = Mock(headers={})
        self.ctx = dict(thread_id="delivery", provider="DeepSeek", model="test", view="author")
        with closing(database.get_connection()) as db, db:
            db.execute("INSERT INTO projects(name,created_at,updated_at) VALUES('试验','','')")

    def propose(self, rule):
        proposal = dialogue_model.Proposal(primary_task="编排", reply="请核对", rules=[rule])
        request = assist.Request(**self.ctx, turn_id="once", mode="编排", text=rule["evidence"])
        with patch.object(dialogue_model, "propose", return_value=(proposal, [])):
            return assist.assist(1, request, self.http)

    def test_shared_recipient_keeps_distinct_content_in_either_target_order(self):
        rule = delivery()
        draft = self.propose(rule)
        self.assertEqual(len(draft["items"]), 1, draft["questions"])
        row, = draft["items"]
        expected = [e["outcome"] for e in rule["effects"]]
        self.assertEqual([e["outcome"] for e in row["rule"]["effects"]], expected)
        for item in ("航图", "密函", "信标"):
            self.assertIn(item, "".join(row["rule_notes"]))
        selection = dialogue_plan.Selection(**self.ctx, revision=draft["revision"], selected_item_ids=[row["id"]])
        review = dialogue_plan.review(1, draft["task_id"], selection, self.http)
        with closing(database.get_connection()) as db:
            self.assertEqual(relation_store.read(db, 1), [])
        confirmation = dialogue_plan.Confirmation(**selection.model_dump(), review_ref=review["review_ref"])
        dialogue_plan.submit(1, draft["task_id"], "accept", confirmation, self.http)
        with closing(database.get_connection()) as db:
            context, = relation_store.for_model(db, 1)
            self.assertEqual([e["outcome"] for e in context["作用"]], expected)
            self.assertEqual([e["targets"] for e in context["作用"]], [["2", "3"], ["4", "2"], ["2", "5"]])
            self.assertEqual(db.execute("SELECT count(*) FROM settings").fetchone()[0], 0)

    def test_same_content_and_opposite_conclusions_still_conflict(self):
        rule = delivery()
        rule["evidence"] += "浮岛靠岸时，云台不向海隅投送航图。"
        rule["effects"].append(dict(result="云台不向海隅投送航图", targets=[3, 2], when=[dict(op="fact", text="浮岛靠岸")],
                                    outcome=dict(source=1, action="投送", content="航图", value=False)))
        draft = self.propose(rule)
        self.assertFalse(draft["items"])
        self.assertIn("冲突", str(draft["questions"]))
        self.assertIn("云台不向海隅投送航图", str(draft["questions"]))

    def test_redundant_single_recipient_is_checked_per_clause(self):
        rule = delivery()
        rule["evidence"] += "浮岛靠岸时，云台通知海隅。"
        rule["effects"].append(dict(result="云台通知海隅", targets=[2], when=[dict(op="fact", text="浮岛靠岸")],
                                    outcome=dict(source=1, action="通知", content="海隅", value=True)))
        draft = self.propose(rule)
        self.assertEqual(len(draft["items"]), 1, draft["questions"])
        row, = draft["items"]
        self.assertNotIn("content", row["rule"]["effects"][-1]["outcome"])
        self.assertIn("海隅", "".join(row["rule_notes"]))
        self.assertEqual(row["rule"]["effects"][0]["outcome"]["content"], "航图")

    def test_overlapping_target_does_not_hide_a_conflict_behind_its_own_name(self):
        rule = delivery()
        rule["evidence"] = "浮空令规定，浮岛靠岸时，云台通知海隅和北港，云台不通知海隅。"
        rule["roles"] = rule["roles"][:2] + [
            dict(name="北港", role="另一接收站", section="世界观", use="target")]
        rule["effects"] = [
            dict(result=text, targets=targets, when=[dict(op="fact", text="浮岛靠岸")],
                 outcome=dict(source=1, action="通知", content="海隅", value=value))
            for text, targets, value in [("云台通知海隅和北港", [3, 2], True), ("云台不通知海隅", [2], False)]]
        draft = self.propose(rule)
        self.assertFalse(draft["items"])
        self.assertIn("冲突", str(draft["questions"]))
