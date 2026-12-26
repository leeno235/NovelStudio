"""Author-only reuse of a visible definition. All writes use the temporary test database."""
import json
import unittest
from contextlib import closing
from unittest.mock import patch

from fastapi import HTTPException
from backend.app import assist, database, dialogue_model as dm, dialogue_plan as dp
from backend.tests import test_relation_store as fixtures


def link(who, meaning=None, name="星纹", **fields):
    text = f"{who}与岑林缔结{name}。" + ("含义是" + meaning + "。" if meaning else "")
    return dict(name=name, meaning=meaning, evidence=text, roles=[
        dict(name=n, section="人物", role="当事人", use="participant") for n in (who, "岑林")
    ], **fields)


class ExistingDefinition(unittest.TestCase):
    def setUp(self):
        self.fx = f = fixtures.RuleStore()
        self.addCleanup(f.doCleanups)
        f.setUp()
        f.commit(f.send(link("云九", "共担费用"), link("何柳", "共享记忆")))

    def review(self, draft, edits=()):
        args = dict(**self.fx.ctx, revision=draft["revision"],
                    selected_item_ids=[r["id"] for r in draft["items"]], definition_edits=list(edits))
        rv = dp.review(1, draft["task_id"], dp.Selection(**args), self.fx.http)
        return rv, dp.Confirmation(**args, review_ref=rv["review_ref"])

    def test_live_adapter_uses_visible_reference_and_first_source_without_copying(self):
        f = self.fx
        rule = link("白鸿", definition_ref="关系2")
        result = dict(primary_task="编排", reply="请核对", rules=[rule])
        with patch.object(dm, "propose", f.real_propose), patch.object(
            dm, "chat", return_value=dict(content=json.dumps(result))
        ) as chat:
            request = assist.Request(**f.ctx, mode="自动", turn_id="use", text=rule["evidence"])
            draft = assist.assist(1, request, f.http)
            self.assertIn("definition_ref", chat.call_args.kwargs["system"])
            self.assertIn(rule["evidence"],chat.call_args.args[0].messages[0].content)
            self.assertEqual(chat.call_count, 1)
        row, = draft["items"]
        self.assertEqual(row["definition"]["meaning"], "共享记忆")
        self.assertEqual(row["definition"]["evidence"], link("何柳", "共享记忆")["evidence"])
        self.assertNotIn("共享记忆", row["rule"]["evidence"])
        self.assertEqual(len(f.records()), 2)
        receipt = f.commit(draft)
        first, second, third = f.records()
        for key in ("definition_id", "definition_version", "definition_source"):
            self.assertEqual(second[key], third[key])
        self.assertNotEqual(second["source_ref"], third["source_ref"])
        self.assertNotEqual(first["definition_id"], third["definition_id"])
        self.assertEqual(third["relation"].effects, ())
        self.assertEqual(third["evidence"], rule["evidence"])
        item, = receipt["item_results"]
        self.assertEqual(item["definition_version"], second["definition_version"])
        self.assertEqual(item["definition_meaning"], second["meaning"])
        self.assertEqual(item["definition_evidence"], second["evidence"])
        f.ctx["model"] = "other"
        f.send(text="查询", read_only=True, thread="other")
        visible = f.planner.call_args.args[2]["作者确认的关系规则"]
        self.assertEqual(visible[-1]["已确认释义"], "共享记忆")
        self.assertEqual(visible[-1]["释义原文"], link("何柳", "共享记忆")["evidence"])
        self.assertNotIn(third["definition_id"], str(visible))

    def test_invalid_or_hidden_reference_never_falls_back_and_keeps_other_facts(self):
        f = self.fx
        from backend.app import timeline
        event = timeline.add_event(1, timeline.Event(title="起雾", revision=0))["events"][0]["id"]
        for rule, pid, focus in [
            (link("白鸿", definition_ref="关系9"), 1, None),
            (link("白鸿", definition_ref="关系1", name="霞纹"), 1, None),
            (link("白鸿", definition_ref="关系1"), 2, None),
            (link("白鸿", definition_ref="关系1"), 1, event),
            (link("白鸿", "新定义", definition_ref="关系1"), 1, None),
        ]:
            with self.subTest(pid=pid, focus=focus, rule=rule):
                text = "夏英的爱好是爬山。"
                d = f.send(rule, pid=pid, focus=focus, text=rule["evidence"]+text,
                           facts=[dict(section="人物", subject="夏英", attribute="爱好", value="爬山", evidence=text)])
                self.assertEqual([r["operation"] for r in d["items"]], ["add"])
                self.assertTrue(d["questions"])
                self.assertNotIn("共享记忆", str(d))
        self.assertEqual(len(f.records()), 2)

    def test_author_selection_is_signed_reversible_and_not_silently_applied(self):
        f = self.fx
        draft = f.send(link("白鸿", definition_ref="关系1"))
        row, = draft["items"]
        def change(ref):
            return dict(item_id=row["id"], definition_ref=ref)
        rv, confirmation = self.review(draft, [change("关系2")])
        self.assertEqual(rv["items"][0]["definition"]["meaning"], "共享记忆")
        empty, _ = self.review(draft, [change(None)])
        self.assertFalse(empty["items"][0].get("definition"))
        for edits in ([change("关系3")], [change("关系1")] * 2, [dict(change(None), item_id="missing")]):
            with self.assertRaises(HTTPException):
                self.review(draft, edits)
        with self.assertRaises(HTTPException):
            dp.submit(1, draft["task_id"], "bad", confirmation.model_copy(update={"definition_edits": []}), f.http)
        self.assertEqual(len(f.records()), 2)
        args = (1, draft["task_id"], "ok", confirmation, f.http)
        self.assertEqual(dp.submit(*args), dp.submit(*args))
        self.assertEqual(f.records()[-1]["meaning"], "共享记忆")

    def test_different_meaning_requires_explicit_choice_same_name_alone_stays_unbound(self):
        f = self.fx
        plain = f.send(link("小莫"))
        self.assertFalse(plain["items"][0].get("definition"))
        f.commit(plain)
        self.assertIsNone(f.records()[-1]["definition_id"])
        draft = f.send(link("周全", "观测山火"))
        self.assertTrue(draft["items"][0]["requires_definition_choice"])
        with self.assertRaises(HTTPException):
            self.review(draft)
        rv, choice = self.review(draft, [dict(item_id=draft["items"][0]["id"], definition_ref="new")])
        self.assertEqual(rv["items"][0]["rule"]["meaning"], "观测山火")
        dp.submit(1, draft["task_id"], "extra", choice, f.http)
        self.assertEqual([r["meaning"] for r in f.records()], ["共担费用", "共享记忆", None, "观测山火"])

    def test_same_version_replaced_evidence_or_meaning_invalidates_confirmation(self):
        f = self.fx
        draft = f.send(link("小莫", definition_ref="关系2"))
        _, confirmation = self.review(draft)
        with closing(database.get_connection()) as conn, conn:
            conn.execute("UPDATE relation_definitions SET meaning='后来修订' WHERE meaning='共享记忆'")
        with self.assertRaises(HTTPException) as rejected:
            dp.submit(1, draft["task_id"], "changed", confirmation, f.http)
        self.assertEqual(rejected.exception.status_code, 409)
        self.assertEqual(len(f.records()), 2)
