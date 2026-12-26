"""Author-only rules use isolated databases, including both restore directions."""
from contextlib import closing
import json
import sqlite3
from unittest.mock import Mock, patch
from uuid import uuid4

from fastapi import HTTPException

from backend.app import assist, database, dialogue_model as dm, dialogue_plan as dp, storage
from backend.tests.test_time_review import Isolated


def rule(label="归愿", actor="言初", target="木铃", condition="真正放下过去", result="停止鸣响"):
    text = f"{label}约定，只有{actor}{condition}，{target}才会{result}。"
    return dict(name=label, evidence=text, roles=[
        dict(name=actor, role="许愿人", section="人物", use="participant"),
        dict(name=target, role="受影响物", section="世界观", use="target"),
    ], effects=[dict(result=result, condition_text=condition, reason="涉及内心判断")])


def two_effects():
    return dict(name="封存令", evidence="封存令要求白塔停用并上锁，林青只负责见证。", roles=[
        dict(name="林青", role="见证人", section="人物", use="observer"),
        dict(name="白塔", role="建筑", section="世界观", use="target"),
    ], effects=[dict(result="停用", targets=[2]), dict(result="上锁", targets=[2])])


def channel():
    return dict(name="中继条款", evidence="中继条款规定，甲站上线时，图像会送达乙站，声音不会送达乙站，"
                "字幕能否送达乙站待定。乙站上线时，图像不会送达甲站。小苏只旁观。", roles=[
        dict(name="乙站", role="站点乙", section="世界观", use="target"),
        dict(name="小苏", role="见证", section="人物", use="observer"),
        dict(name="甲站", role="站点甲", section="世界观", use="target"),
    ], effects=[dict(result=text, targets=[target], when=[dict(op="fact", text=trigger)],
                      outcome=dict(source=source, action="送达", content=content, value=value))
                for text, target, trigger, source, content, value in [
                    ("图像会送达乙站", 1, "甲站上线", 3, "图像", True),
                    ("声音不会送达乙站", 1, "甲站上线", 3, "声音", False),
                    ("字幕能否送达乙站待定", 1, "甲站上线", 3, "字幕", None),
                    ("图像不会送达甲站", 3, "乙站上线", 1, "图像", False)]])


def split_rule():
    fragment = "乙港库存超过3且已靠岸时，乙港不向甲港寄送种子。"
    return (
        dict(name="沿河约定", evidence="沿河约定，出航时甲港向乙港寄送器具。" + fragment,
             roles=[dict(name="甲港",role="发起港",use="participant",section="世界观"),
                    dict(name="乙港",role="接收港",use="target",section="世界观")],
             effects=[dict(result="甲港向乙港寄送器具", targets=[2], when=[dict(op="fact",text="出航")],
                           outcome=dict(source=1,action="寄送",content="器具",value=True))]),
        dict(name="沿河约定", evidence=fragment,
             roles=[dict(name="乙港",role="发起港",use="participant",section="世界观"),
                    dict(name="甲港",role="接收港",use="target",section="世界观")],
             effects=[dict(result="乙港不向甲港寄送种子", targets=[2], when=[dict(op="and",args=[
                 dict(op=">",slot=1,field="库存",value="3"),dict(op="fact",text="已靠岸")])],
                 outcome=dict(source=1,action="寄送",content="种子",value=False))]))


class RuleStore(Isolated):
    def setUp(self):
        super().setUp()
        self.http = Mock(headers={})
        self.ctx = dict(thread_id="t", provider="DeepSeek", model="test", view="author")
        self.real_propose = dm.propose
        self.planner = self.enterContext(patch.object(dm, "propose"))
        with closing(database.get_connection()) as c, c:
            c.executemany("INSERT INTO projects(name,created_at,updated_at) VALUES(?,'','')",[("一",),("二",)])

    def send(self, *rules, text=None, pid=1, thread="t", focus=None, **kwargs):
        self.planner.return_value = (dm.Proposal(primary_task="编排", reply="已列候选",
                                                rules=list(rules), **kwargs), [])
        r = assist.Request(**{**self.ctx, "thread_id":thread}, turn_id=uuid4().hex,
                           text=text or "".join(x["evidence"] for x in rules), focus_event=focus)
        return assist.assist(pid, r, self.http)

    def preview(self, snap, pid=1, ids=None, definition_edits=()):
        selected = ids or [x["id"] for x in snap["items"]]
        body = dp.Selection(**self.ctx, revision=snap["revision"], selected_item_ids=selected,
                            definition_edits=list(definition_edits))
        review = dp.review(pid, snap["task_id"], body, self.http)
        return dict(**body.model_dump(), review_ref=review["review_ref"])

    def commit(self, snap, pid=1, confirm=True, ids=None, definition_edits=()):
        body = self.preview(snap, pid, ids, definition_edits)
        if confirm:
            body["approved_condition_ids"] = [x["id"] for x in snap["items"] if
                x.get("requires_condition_approval") and x["id"] in body["selected_item_ids"]]
            body["approved_triggerless_ids"] = [x["id"] for x in snap["items"] if
                x.get("triggerless_effects") and x["id"] in body["selected_item_ids"]]
        sub = uuid4().hex
        args = (pid, snap["task_id"], sub, dp.Confirmation(**body), self.http)
        result = dp.submit(*args)
        self.assertEqual(result, dp.submit(*args))
        return result

    def records(self, pid=1):
        from backend.app import relation_store
        with closing(database.get_connection()) as c:
            return relation_store.read(c, pid)

    def test_effect_outcomes_round_trip_on_the_dialogue_path(self):
        from backend.app import relation_store
        a = channel()
        raw = dict(primary_task="编排", reply="请核对", rules=[a])
        with patch.object(dm, "propose", self.real_propose), patch.object(dm, "chat", return_value={"content":json.dumps(raw)}):
            req = assist.Request(**self.ctx, mode="编排", turn_id="content", text=a["evidence"])
            draft = assist.assist(1, req, self.http)
        expected = [e["outcome"] for e in a["effects"]]
        self.assertEqual(len(draft["items"]), 1, draft["questions"])
        self.assertEqual([e["outcome"] for e in draft["items"][0]["rule"]["effects"]], expected)
        self.preview(draft)
        self.assertEqual(self.records(), [])
        self.commit(draft, confirm=False)
        record, = self.records()
        saved = record["relation"]
        self.assertEqual(saved.applicable({}), ())
        for trigger, indexes in [("甲站上线", [0,1,2]), ("乙站上线", [3])]:
            effects = saved.applicable({(saved.key, trigger): True})
            self.assertEqual([e.outcome.model_dump() for e in effects], [expected[i] for i in indexes])
            self.assertEqual([e.targets[0].slot for e in effects],
                             [str(a["effects"][i]["targets"][0]) for i in indexes])
        with closing(database.get_connection()) as c:
            context, = relation_store.for_model(c, 1)
            self.assertEqual([e["outcome"] for e in context["作用"]], expected)
            self.assertEqual([e["条件判断"] for e in context["作用"]], ["未知"] * 4)
            self.assertEqual(relation_store.for_model(c, 2), [])
            self.assertEqual(c.execute("SELECT count(*) FROM settings").fetchone()[0], 0)
        for change in [dict(source=1), dict(value=False), dict(content="图")]:
            modified = saved.model_dump(mode="json")
            modified["effects"][0]["outcome"].update(change)
            with self.assertRaisesRegex(ValueError, "不一致"):
                saved.check_projection(json.dumps(modified))

    def test_bad_outcome_stays_out_of_independent_proposals(self):
        for change in [dict(source=2), dict(source=9), dict(content="声音"), dict(action="寄出"),
                       dict(value="false"), dict(value=0), dict(value="乙站"), dict(missing=True)]:
            with self.subTest(change=change):
                a = channel()
                outcome = a["effects"][0]["outcome"]
                if "missing" in change:
                    del outcome["value"]
                else:
                    outcome.update(change)
                other = two_effects()
                raw = dict(primary_task="编排", reply="请核对", rules=[a,other])
                with patch.object(dm, "propose", self.real_propose), patch.object(dm, "chat", return_value={"content":json.dumps(raw)}):
                    req = assist.Request(**self.ctx, mode="编排", turn_id=uuid4().hex,
                                         text=a["evidence"]+other["evidence"])
                    draft = assist.assist(1,req,self.http)
                self.assertTrue(draft["questions"])
                self.assertEqual([x["subject"] for x in draft["items"]], [other["name"]])
        self.assertEqual(self.records(), [])

    def test_same_action_needs_distinct_content_or_distinct_conditions(self):
        a = channel()
        a["effects"] = a["effects"][:2]
        for clause in a["effects"]:
            del clause["outcome"]["content"]
        rejected = self.send(a)
        self.assertFalse(rejected["items"])
        self.assertIn("作用内容", str(rejected["questions"]))
        a["effects"][1]["when"][0]["text"] = "乙站上线"
        self.assertTrue(self.send(a)["items"])

    def test_intransitive_and_pre_upgrade_results_do_not_invent_content_or_truth(self):
        a = two_effects()
        a["effects"][1]["outcome"] = dict(action="上锁", value=True)
        draft = self.send(a)
        body = self.preview(draft)
        self.assertIn("触发", self.rejects(dp.submit, 1, draft["task_id"], "empty",
                                         dp.Confirmation(**body), self.http))
        self.assertFalse(self.records())
        self.assertEqual(draft["items"][0]["triggerless_effects"], [1, 2])
        auth = dp.Confirmation(**body, approved_triggerless_ids=body["selected_item_ids"])
        saved = dp.submit(1, draft["task_id"], "explicit", auth, self.http)
        self.assertEqual(dp.submit(1, draft["task_id"], "explicit", auth, self.http), saved)
        self.assertEqual(self.records()[0]["relation"].evaluate({}), (True, True))
        first, second = self.records()[0]["relation"].effects
        self.assertNotIn("outcome", first.model_dump())
        self.assertIsNone(second.outcome.content)
        self.assertIsNone(second.outcome.source)
        self.assertTrue(second.outcome.value)

    def test_omitted_trigger_cannot_be_approved_by_the_model_or_by_selecting_all(self):
        a = channel()
        for e in a["effects"]:
            e["when"] = []
        raw = dict(primary_task="编排", reply="核对", rules=[a], approved_triggerless_ids=["*"])
        with patch.object(dm, "propose", self.real_propose), patch.object(
                dm, "chat", return_value={"content":json.dumps(raw)}):
            req = assist.Request(**self.ctx, mode="编排", turn_id="omitted", text=a["evidence"])
            snap = assist.assist(1, req, self.http)
        task = snap["task_id"]
        body = self.preview(snap)
        ids = body["selected_item_ids"]
        for rejected in ([], ids * 2, ["wrong"]):
            with self.subTest(rejected=rejected):
                confirm = dp.Confirmation(**body, approved_triggerless_ids=rejected)
                self.assertIn("触发", self.rejects(dp.submit, 1, task, "blocked", confirm, self.http))
        self.assertFalse(self.records())
        with closing(database.get_connection()) as c:
            self.assertEqual(c.execute("SELECT count(*) FROM dialogue_submissions").fetchone()[0], 0)
        select = dp.Selection(**self.ctx,revision=1,selected_item_ids=ids,preserve_rule_ids=ids)
        quote = dp.review(1, task, select, self.http)
        self.assertFalse(quote["items"][0].get("triggerless_effects"))
        self.assertNotEqual(quote["review_ref"],body["review_ref"])
        auth = dp.Confirmation(**select.model_dump(), review_ref=quote["review_ref"], approved_condition_ids=ids)
        self.rejects(dp.submit, 1, task, "cross", auth.model_copy(update={"approved_triggerless_ids":ids}), self.http)
        dp.submit(1, task, "saved", auth, self.http)
        relation = self.records()[0]["relation"]
        for evidence in ({}, {(relation.key, "甲站上线"):False}, {(relation.key,"甲站上线"):True}):
            self.assertEqual(relation.evaluate(evidence), (None,)*4)
        self.assertEqual([e.outcome.value for e in relation.effects], [True, False, None, False])

    def test_mixed_conditions_and_exceptions_have_independent_approvals(self):
        a = channel()
        one, two, three, four = a["effects"]
        two["only_if"] = two.pop("when")
        three["unless"] = three.pop("when")
        four.pop("when")
        four.update(condition_text="乙站上线", reason="留给作者")
        snap = self.send(a)
        body = self.preview(snap)
        ids = body["selected_item_ids"]
        self.assertEqual(snap["items"][0]["triggerless_effects"], [3])
        for key in ("approved_condition_ids", "approved_triggerless_ids"):
            auth = dp.Confirmation(**body, **{key:ids})
            self.rejects(dp.submit, 1, snap["task_id"], "partial", auth, self.http)
        auth = dp.Confirmation(**body, approved_condition_ids=ids, approved_triggerless_ids=ids)
        dp.submit(1, snap["task_id"], "both", auth, self.http)
        relation = self.records()[0]["relation"]
        self.assertEqual(relation.evaluate({(relation.key, "甲站上线"): True}), (True, None, False, None))
        self.assertEqual(relation.evaluate({(relation.key, "甲站上线"): False}), (False, False, True, None))

    def test_old_unmarked_preview_is_recalculated_and_requires_a_fresh_review(self):
        snap = self.send(two_effects(), rule())
        task = snap["task_id"]
        ids = [snap["items"][0]["id"]]
        sel = dp.Selection(**self.ctx,revision=1,selected_item_ids=ids)
        with closing(database.get_connection()) as conn, conn:
            old = dp.latest(conn,1,task,sel)
            old["items"][0].pop("triggerless_effects",None)
            conn.execute("UPDATE dialogue_turns SET snapshot=? WHERE task_id=?", (dp.dump(old), task))
            # SQLite backup for rehearsal needs a source without a pending write.
            conn.commit()
            before = dp.write.rehearse(conn,1,old,ids)
            before["items"][0].pop("triggerless_effects",None)
            old_ref = dp.sign(conn,1,old,before)
        check = dp.review(1,task,sel,self.http)
        self.assertEqual(check["items"][0]["triggerless_effects"], [1,2])
        self.assertNotEqual(check["review_ref"],old_ref)
        auth = dp.Confirmation(**sel.model_dump(),review_ref=old_ref,approved_triggerless_ids=ids)
        self.rejects(dp.submit,1,task,"stale-quote",auth,self.http)
        self.assertFalse(self.records())
        self.commit(snap,ids=[snap["items"][1]["id"]])
        self.assertEqual([r["relation"].name for r in self.records()],["归愿"])

    def test_pending_authorization_from_before_trigger_review_cannot_silently_apply(self):
        snap = self.send(two_effects())
        body = self.preview(snap)
        args = (1,snap["task_id"],"pending-old",dp.Confirmation(**body),self.http)
        execute = dp.write.execute

        def fail_after_authorization(*params):
            if params[-1] != "preview":
                raise sqlite3.IntegrityError("interrupted")
            return execute(*params)

        with patch.object(dp.relation_store,"check_approvals"), patch.object(
                dp.write,"execute",side_effect=fail_after_authorization), self.assertRaises(HTTPException) as e:
            dp.submit(*args)
        self.assertEqual(e.exception.status_code,503)
        self.assertIn("触发", self.rejects(dp.submit,*args))
        self.assertEqual(self.records(),[])
        self.commit(snap)
        self.assertEqual(len(self.records()),1)

    def test_explicit_dual_role_uses_same_slot_and_discloses_redundant_recipient(self):
        a = channel()
        a["roles"][2]["use"] = "participant"
        a["evidence"] = a["evidence"].replace("图像不会送达甲站", "不会干扰甲站")
        a["effects"][-1].update(result="不会干扰甲站", outcome=dict(
            source=1, action="干扰", content="甲站", value=False))
        draft = self.send(a)
        self.assertEqual(len(draft["items"]), 1, draft["questions"])
        row, = draft["items"]
        self.assertEqual(row["rule"]["roles"][2]["use"], "target")
        self.assertEqual(row["rule"]["effects"][-1]["targets"], [3])
        self.assertNotIn("content", row["rule"]["effects"][-1]["outcome"])
        self.assertIn("甲站", "".join(row["rule_notes"]))
        self.assertEqual(len(row["rule_notes"]), 2)
        self.assertEqual(a["roles"][2]["use"], "participant")
        self.assertEqual(a["effects"][-1]["outcome"]["content"], "甲站")
        self.commit(draft)
        rel = self.records()[0]["relation"]
        self.assertEqual(rel.effects[0].outcome.source, 3)
        self.assertEqual(rel.effects[-1].targets[0].slot, "3")
        self.assertEqual(rel.effects[-1].result, "不会干扰甲站")
        self.assertIsNone(rel.effects[-1].outcome.content)

    def test_no_dual_role_inference_from_a_name_or_observation_alone(self):
        for change in ["observer", "missing_target", "unmentioned", "ambiguous", "not_source"]:
            a = channel()
            a["roles"][2]["use"] = "participant"
            reverse = a["effects"][-1]
            if change == "observer":
                reverse.update(result="小苏只旁观", targets=[2], outcome=dict(action="旁观", value=True))
            elif change == "missing_target":
                del reverse["targets"]
            elif change == "unmentioned":
                reverse.update(result="图像不会送达")
            elif change == "ambiguous":
                a["roles"].append(dict(a["roles"][2], role="另一方"))
            else:
                a["effects"] = [reverse]
            with self.subTest(change=change):
                self.assertFalse(self.send(a)["items"])

    def test_nested_quote_keeps_its_direction_and_local_comparison_on_reordered_roles(self):
        parent, part = split_rule()
        draft = self.send(part, parent, text=parent["evidence"])
        self.assertFalse(draft["questions"])
        row, = draft["items"]
        self.assertIn("引文", "".join(row["rule_notes"]))
        self.assertEqual(row["rule"]["evidence"], parent["evidence"])
        self.assertEqual([r["name"] for r in row["rule"]["roles"]], ["甲港","乙港","乙港","甲港"])
        self.commit(draft)
        relation = self.records()[0]["relation"]
        self.assertEqual(len(relation.effects), 2)
        first, second = relation.effects
        self.assertEqual((second.outcome.source, second.targets[0].slot, second.outcome.value), (3, "4", False))
        self.assertEqual(relation.applicable({(relation.key,"出航"): True}), (first,))
        for slot, result in [("1", ()), ("3", (second,))]:
            self.assertEqual(relation.applicable({(relation.key,slot,"库存"):4,
                                                  (relation.key,"已靠岸"):True}), result)

    def test_never_attach_on_name_alone_or_borrow_evidence_from_another_clause(self):
        for kind in ("disjoint", "same_label", "section", "observer", "wrong_source",
                     "duplicate", "borrow", "other_definition", "another_anchor", "different_person",
                     "invalid_action", "bad_target", "ambiguous_role"):
            parent, part = split_rule()
            source = parent["evidence"]
            more = []
            if kind == "disjoint":
                parent["evidence"] = source.split("。")[0]+"。"
            elif kind == "same_label":
                part["name"] = "沿河约定二"
            elif kind == "section":
                part["roles"][0]["section"] = "人物"
            elif kind == "observer":
                part["roles"][0]["use"] = "observer"
            elif kind == "wrong_source":
                part["effects"][0]["outcome"]["source"] = 3
            elif kind == "duplicate":
                source += part["evidence"]
            elif kind == "borrow":
                part["effects"][0]["when"] = [dict(op="fact",text="出航")]
            elif kind == "other_definition":
                part["meaning"] = "寄送种子"
            elif kind == "another_anchor":
                source = "旧本"+source
                more.append(dict(parent,evidence=source))
            elif kind == "different_person":
                part["roles"][1]["name"] = "丙港"
            elif kind == "invalid_action":
                part["effects"][0]["outcome"]["action"] = "转发"
            elif kind == "bad_target":
                part["effects"][0]["targets"] = [1]
            elif kind == "ambiguous_role":
                part["roles"].append(dict(part["roles"][1],role="同名者"))
            with self.subTest(kind=kind):
                draft = self.send(parent,part,*more,text=source)
                self.assertTrue(draft["questions"])
                self.assertEqual(len(draft["items"]), 1+len(more))
                self.assertTrue(all(len(row["rule"]["effects"]) == 1 for row in draft["items"]))
        self.assertFalse(self.records())

    def test_appending_roles_cannot_make_out_of_range_references_valid(self):
        for field in ("targets","source","condition"):
            parent, part = split_rule()
            clause = parent["effects"][0]
            if field == "targets":
                clause["targets"] = [4]
            elif field == "source":
                clause["outcome"]["source"] = 3
            else:
                clause["when"] = [dict(op=">", slot=3, field="库存", value="3")]
            with self.subTest(field=field):
                draft = self.send(parent,part,text=parent["evidence"])
                self.assertFalse(draft["items"])
                self.assertTrue(draft["questions"])

    def test_old_snapshot_upgrades_only_on_staged_copy_and_retains_old_settings(self):
        from backend.app.main import init_database
        self.save("林照", "爱好", "折纸")
        with closing(database.get_connection()) as c, c:
            before = tuple(c.execute("SELECT * FROM settings").fetchone())
            for table in ("relation_instances", "relation_definitions"):
                c.execute("DROP TABLE IF EXISTS " + table)
        old = storage.manual_backup(self.http)["name"]
        init_database()
        with closing(database.get_connection()) as c:
            self.assertEqual(before, tuple(c.execute("SELECT * FROM settings").fetchone()))
        restored = storage.restore(storage.Restore(name=old, confirm="恢复全部作品"), self.http)
        self.assertTrue(restored["safety"])
        with closing(database.get_connection()) as c:
            self.assertEqual(before, tuple(c.execute("SELECT * FROM settings").fetchone()))
            self.assertEqual(c.execute("PRAGMA foreign_key_check").fetchall(), [])
        self.assertEqual(self.records(), [])

    def test_review_never_grants_fallback_permission(self):
        draft = rule()
        plan = self.send(draft)
        self.assertEqual(len(plan["items"]), 1)
        row, = plan["items"]
        self.assertTrue(row["requires_condition_approval"])
        body = self.preview(plan)
        for approvals in ([], ["unknown"], [row["id"]] * 2):
            request = dp.Confirmation(**body, approved_condition_ids=approvals)
            self.rejects(dp.submit, 1, plan["task_id"], uuid4().hex, request, self.http)
        self.assertEqual(self.records(), [])
        with closing(database.get_connection()) as c:
            self.assertEqual(c.execute("SELECT count(*) FROM dialogue_submissions").fetchone()[0], 0)
        self.commit(plan)
        record, = self.records()
        self.assertEqual(record["evidence"], draft["evidence"])
        self.assertTrue(record["source_ref"])
        self.assertEqual(record["relation"].effects[0].condition_text, "真正放下过去")
        self.assertEqual(record["relation"].applicable({}), ())
        self.assertEqual(record["relation"].applicable({(record["relation"].key, "真正放下过去"):True}), ())
        with closing(database.get_connection()) as c:
            self.assertEqual(c.execute("SELECT count(*) FROM settings").fetchone()[0], 0)

    def test_instances_definitions_reopen_and_restore(self):
        from backend.app.main import init_database
        from backend.app.relations import find_relations
        a, b = rule(), rule(target="绢灯", condition="不再牵挂")
        for item in (a,b):
            item["meaning"] = item["effects"][0]["condition_text"]
        self.commit(self.send(a,b))
        self.commit(self.send(a,pid=2),pid=2)
        saved = self.records()
        snap = storage.manual_backup(self.http)["name"]
        init_database()
        self.assertEqual(self.records(), saved)
        self.assertEqual(len({r["definition_id"] for r in saved}), 2)
        self.assertEqual(len({r["relation"].key for r in saved}), 2)
        self.assertTrue(all(r["definition_version"] == 1 for r in saved))
        relations = [r["relation"] for r in saved]
        member = relations[0].entities("许愿人")[0]
        self.assertEqual(len(find_relations(relations, project_id=1, entity_id=member)),2)
        self.assertEqual(find_relations(relations, project_id=2, entity_id=member),[])
        self.assertEqual(len(self.records(2)), 1)
        self.commit(self.send(rule(target="风帆")))
        self.assertIsNone(self.records()[-1]["definition_id"])
        storage.restore(storage.Restore(name=snap, confirm="恢复全部作品"), self.http)
        self.assertEqual(self.records(), saved)

    def test_approval_is_scoped_to_exact_task_and_stale_preview_fails(self):
        plan = self.send(rule())
        old = self.preview(plan)
        self.commit(self.send(rule("重逢", "湘君", "锦囊")))
        req = dp.Confirmation(**old, approved_condition_ids=old["selected_item_ids"])
        self.rejects(dp.submit,1,plan["task_id"],"stale",req,self.http)
        self.assertEqual(len(self.records()),1)

    def test_plain_rule_partial_selection_and_no_readonly_write(self):
        a = rule()
        b = rule(label="归航", target="白帆")
        effect = b["effects"][0]
        effect["only_if"] = [effect.pop("condition_text")]
        del effect["reason"]
        plan = self.send(a,b)
        self.assertEqual(len(plan["items"]), 2)
        plain, = [x for x in plan["items"] if not x.get("requires_condition_approval")]
        self.commit(plan, ids=[plain["id"]], confirm=False)
        one, = self.records()
        self.assertEqual(one["relation"].name, "归航")
        self.assertFalse(one["relation"].applicable({}))
        self.assertFalse(self.send(a, read_only=True)["items"])

    def test_reject_unanchored_name_target_or_condition_and_block_duplicate_effect_fact(self):
        for change in ("actor","condition","target"):
            a = rule()
            if change=="actor":
                a["roles"][0]["name"]="无名"
            elif change=="condition":
                a["effects"][0]["condition_text"]="不可能"
            else:
                a["roles"][1]["use"]="observer"
            result=self.send(a)
            self.assertFalse(result["items"])
            self.assertTrue(result["questions"])
        a=rule()
        result=self.send(a, facts=[dict(section="世界观", subject="木铃", attribute="状态",
                        value="停止鸣响", evidence=a["evidence"])])
        self.assertEqual([x["operation"] for x in result["items"]], ["rule"])

    def test_each_result_needs_its_own_target_even_with_one_target_role(self):
        for index, empty in ((0, None), (1, [])):
            bad = two_effects()
            missing = bad["effects"][index]
            missing["targets"] = empty
            with self.subTest(result=missing["result"]):
                snap = self.send(bad, rule())
                self.assertEqual([r["subject"] for r in snap["items"]], ["归愿"])
                question, = snap["questions"]
                for word in (bad["name"], missing["result"], "作用对象"):
                    self.assertIn(word, question["text"])
        self.assertFalse(self.records())

    def test_omitted_targets_are_ambiguous_with_multiple_roles_or_multiple_results(self):
        single = rule()
        single["roles"][0]["use"] = "target"
        multiple = two_effects()
        for effect in multiple["effects"]:
            del effect["targets"]
        snap = self.send(single, multiple)
        self.assertEqual(snap["items"], [])
        questions = [q["text"] for q in snap["questions"]]
        self.assertEqual(len(questions), 2)
        for draft, question in zip((single, multiple), questions, strict=True):
            self.assertIn(draft["name"], question)
            for effect in draft["effects"]:
                self.assertIn(effect["result"], question)

    def test_observation_without_target_does_not_inherit_another_result_or_hide_other_rules(self):
        bad = two_effects()
        bad["effects"][1] = dict(result="见证")
        good = rule()
        raw = dict(primary_task="编排", reply="规则候选", rules=[bad, good])
        with patch.object(dm, "propose", self.real_propose), patch.object(
                dm, "chat", return_value={"content": json.dumps(raw)}):
            req = assist.Request(**self.ctx, mode="编排", turn_id="missing-target",
                                 text=bad["evidence"] + good["evidence"])
            snap = assist.assist(1, req, self.http)
        self.assertEqual([r["subject"] for r in snap["items"]], ["归愿"])
        self.assertIn("见证", snap["questions"][0]["text"])
        self.commit(snap)
        stored, = self.records()
        self.assertEqual(stored["relation"].effects[0].targets[0].slot, "2")

    def test_explicit_targets_may_repeat_or_differ_across_results(self):
        for split in (False, True):
            proposal = two_effects()
            if split:
                proposal["evidence"] = "封存令要求白塔停用，库房上锁，林青只负责见证。"
                proposal["roles"].append(dict(name="库房", role="建筑", section="世界观", use="target"))
                proposal["effects"][1]["targets"] = [3]
            with self.subTest(split=split):
                self.commit(self.send(proposal))
                effects = self.records()[-1]["relation"].effects
                self.assertEqual([(e.result, e.targets[0].slot) for e in effects],
                                 [("停用", "2"), ("上锁", "3" if split else "2")])

    def test_old_unbound_result_blocks_preview_preserve_submit_and_authorized_retry(self):
        from backend.app.relation_store import Rule
        draft = two_effects()
        draft["effects"][1]["targets"] = []
        bind = Rule.bind
        execute = dp.write.execute

        def old_bind(rule, *args):
            # The old binder silently assigned slot 2 without changing the stored draft.
            old = rule.model_copy(deep=True)
            old.effects[1].targets = [2]
            return bind(old, *args)

        def interrupt_submit(*args):
            if args[-1] != "preview":
                raise sqlite3.IntegrityError("interrupted")
            return execute(*args)

        with patch.object(Rule, "bind", old_bind), patch.object(dp.write, "execute", side_effect=interrupt_submit):
            snap = self.send(draft)
            task = snap["task_id"]
            body = self.preview(snap)
            retry = (1, task, "pending", dp.Confirmation(**body, approved_triggerless_ids=body["selected_item_ids"]), self.http)
            with self.assertRaises(HTTPException) as error:
                dp.submit(*retry)
        self.assertEqual(error.exception.status_code, 503)
        with closing(database.get_connection()) as conn:
            self.assertIsNotNone(conn.execute("SELECT 1 FROM dialogue_submissions WHERE receipt IS NULL").fetchone())
        recovered = dp.recover(1, task, **self.ctx, http=self.http)
        self.assertEqual(recovered["items"][0]["rule"]["effects"][1]["targets"], [])
        with self.assertRaises(HTTPException) as error:
            dp.submit(*retry)
        self.assertEqual(error.exception.status_code, 409)
        self.assertIn("上锁", error.exception.detail)
        for preserve in ([], body["selected_item_ids"]):
            selection = dp.Selection(**self.ctx, revision=snap["revision"],
                                     selected_item_ids=body["selected_item_ids"], preserve_rule_ids=preserve)
            with self.subTest(preserve=bool(preserve)):
                self.assertIn("上锁", self.rejects(dp.review, 1, task, selection, self.http))
                confirm = dp.Confirmation(**selection.model_dump(), review_ref=body["review_ref"],
                                          approved_condition_ids=preserve,
                                          approved_triggerless_ids=[] if preserve else body["selected_item_ids"])
                self.assertIn("上锁", self.rejects(dp.submit, 1, task, uuid4().hex, confirm, self.http))
        self.assertFalse(self.records())
        with closing(database.get_connection()) as conn:
            self.assertFalse(conn.execute("SELECT 1 FROM entities").fetchall())

    def test_world_rule_keeps_source_on_next_author_thread(self):
        a = rule()
        self.commit(self.send(a))
        self.send(text="解释这条约定。", thread="second", read_only=True)
        data = self.planner.call_args.args[2]
        self.assertIn(a["evidence"], str(data["作者确认的关系规则"]))
        self.send(text="解释这条约定。", pid=2, read_only=True)
        self.assertNotIn(a["evidence"], str(self.planner.call_args.args[2]))

    def test_reopen_pins_the_original_meaning_across_models_and_reuses_only_exact_definitions(self):
        from backend.app.main import init_database
        a, b = rule(), rule(target="古琴")
        for r in (a, b):
            r["meaning"] = "真正放下过去"
        self.commit(self.send(a))
        self.commit(self.send(b))
        first, second = self.records()
        self.assertNotEqual(first["source_ref"], second["source_ref"])
        self.assertEqual(first["definition_id"], second["definition_id"])
        self.assertEqual(first["source_ref"], second["definition_source"])
        other = rule(condition="每月偿付一枚银币")
        other["meaning"] = "每月偿付一枚银币"
        self.commit(self.send(other, pid=2), pid=2)
        init_database()
        self.ctx["model"] = "another"
        self.send(other, text="按已经定好的规则，现在有什么义务？", thread="other", read_only=True)
        visible = self.planner.call_args.args[2]["作者确认的关系规则"]
        self.assertEqual([r["已确认释义"] for r in visible], [a["meaning"], a["meaning"]])
        self.assertNotIn(other["meaning"], str(visible))
        self.assertEqual(self.records(), [first, second])

    def test_rule_evidence_cannot_ground_an_old_style_holding_or_timeline(self):
        a = rule(condition="真心悔过", result="由言初持有")
        snap = self.send(a, holdings=[dict(item="木铃", person="言初")])
        self.assertEqual([r["operation"] for r in snap["items"]], ["rule"])
        snap = self.send(a, lines=[dict(name="归愿", people=["言初"], events=["真心悔过"])])
        self.assertEqual([r["operation"] for r in snap["items"]], ["rule"])
        snap = self.send(a, text=a["evidence"]+"海螺由舟清持有。",
                         holdings=[dict(item="海螺", person="舟清")])
        self.assertEqual({r["subject"] for r in snap["items"]}, {"归愿", "海螺"})

    def test_scoped_author_request_excludes_unpositioned_rules_and_no_reproposal(self):
        from backend.app import timeline
        a = rule()
        self.commit(self.send(a))
        event = timeline.add_event(1, timeline.Event(title="初见", revision=0))
        self.send(text="现场能看见什么？",focus=event["events"][0]["id"],read_only=True)
        self.assertNotIn(a["evidence"],str(self.planner.call_args.args[2]))
        repeated = self.send(a,text="陆喜喜欢养花。",facts=[
            dict(section="人物",subject="陆喜",attribute="爱好",value="养花",evidence="陆喜喜欢养花。")])
        self.assertEqual(repeated["questions"],[])
        self.assertEqual([x["operation"] for x in repeated["items"]],["add"])

    def test_opaque_names_only_and_no_automatic_meaning_or_effect(self):
        plain = dict(name="同路",evidence="今雨与龄枝结为同路。",
                     roles=[dict(name=who,section="人物",role="当事人",use="participant")
                            for who in ("今雨","龄枝")])
        snap=self.send(plain)
        self.commit(snap,confirm=False)
        row,=self.records()
        self.assertIsNone(row["meaning"])
        self.assertEqual(row["relation"].effects,())
        self.assertEqual(len(row["relation"].entities("当事人")),2)

    def test_model_cannot_grant_approval_or_poison_unrelated_fact(self):
        bad = rule()
        bad["approved"]=True
        fact=dict(section="人物",subject="阿南",attribute="爱好",value="画画",evidence="阿南喜欢画画")
        response=dict(primary_task="编排",reply="提议",rules=[bad],facts=[fact])
        with patch.object(dm,"chat",return_value={"content":json.dumps(response)}):
            request=assist.Request(**self.ctx,text="核对",turn_id="trial")
            parsed=dm.invoke(request,self.http,dm.Proposal,dm.INSTRUCTIONS,{})
        self.assertFalse(parsed.rules)
        self.assertTrue(parsed.questions)
        self.assertEqual(parsed.facts[0].value,"画画")

    def test_two_rules_share_a_subject_but_not_triggers_or_approval(self):
        a,b = rule(),rule(label="余音",target="小鼓")
        snap=self.send(a,b)
        content=self.preview(snap)
        auth=dp.Confirmation(**content,approved_condition_ids=content["selected_item_ids"][:1])
        self.rejects(dp.submit,1,snap["task_id"],"half",auth,self.http)
        self.assertFalse(self.records())
        self.commit(snap)
        for r in self.records():
            effect,=r["relation"].effects
            self.assertEqual(effect.targets[0].instance,r["relation"].key)

    def test_abort_midway_rolls_back_rule_and_roles_and_retry_is_idempotent(self):
        from backend.app import relation_store
        snap = self.send(rule())
        body = self.preview(snap)
        req = dp.Confirmation(**body, approved_condition_ids=body["selected_item_ids"])
        args=(1,snap["task_id"],"recover",req,self.http)
        real = relation_store.write
        def fail(*args):
            value=real(*args)
            if args[-1]!="preview":
                raise sqlite3.IntegrityError("fault")
            return value
        with patch.object(relation_store,"write",side_effect=fail),self.assertRaises(HTTPException) as err:
            dp.submit(*args)
        self.assertEqual(err.exception.status_code,503)
        with closing(database.get_connection()) as c:
            self.assertFalse(c.execute("SELECT id FROM entities").fetchall())
        self.assertFalse(self.records())
        self.assertEqual(dp.submit(*args),dp.submit(*args))
        self.assertEqual(len(self.records()),1)

    def test_author_override_is_reviewed_and_never_weakens_the_model_guard(self):
        a = rule()
        c = a["effects"][0]
        c["when"] = [c.pop("condition_text")]
        del c["reason"]
        snap = self.send(a)
        tid = snap["task_id"]
        row, = snap["items"]
        ids = [row["id"]]
        old = self.preview(snap)
        select = dp.Selection(**self.ctx,revision=1,selected_item_ids=ids,preserve_rule_ids=ids)
        preview = dp.review(1,tid,select,self.http)
        self.assertTrue(preview["items"][0]["requires_condition_approval"])
        self.assertNotEqual(old["review_ref"],preview["review_ref"])
        auth = dp.Confirmation(**select.model_dump(),review_ref=preview["review_ref"],approved_condition_ids=ids)
        self.rejects(dp.submit,1,tid,"miss",auth.model_copy(update={"approved_condition_ids":[]}),self.http)
        self.rejects(dp.submit,1,tid,"old",auth.model_copy(update={"review_ref":old["review_ref"]}),self.http)
        dp.submit(1,tid,"ok",auth,self.http)
        stored = self.records()[0]["relation"]
        self.assertEqual(stored.effects[0].condition_text, a["evidence"])
        self.assertFalse(stored.applicable({(stored.key,c["when"][0]):True}))

    def test_nested_author_approval_reopen_and_scope(self):
        from backend.app.main import init_database
        self.save("温璇", "积分", "10")
        self.save("路一", "积分", "300")
        a = rule("月令","温璇","风筝","积分达到10或诚心求雨","升空")
        cmp = dict(op=">=",slot=1,field="积分",value="10")
        subjective = dict(op="text",text="诚心求雨",reason="动机待定")
        a["effects"]=[dict(when=[dict(op="or",args=[cmp,subjective])],result="升空")]
        snap = self.send(a)
        row,=snap["items"]
        self.assertTrue(row["requires_condition_approval"])
        req = dp.Confirmation(**self.preview(snap))
        self.rejects(dp.submit,1,snap["task_id"],"no",req,self.http)
        self.commit(snap)
        init_database()
        self.send(text="只分析月令",thread="new",read_only=True)
        context,=self.planner.call_args.args[2]["作者确认的关系规则"]
        effect,=context["作用"]
        self.assertEqual(effect["条件判断"], "满足")
        self.assertEqual(len(effect["依据"]),1)
        self.assertNotIn("300",str(effect["依据"]))
        self.assertEqual(effect["when"][0]["args"][1]["op"], "text")
        with closing(database.get_connection()) as c:
            self.assertEqual(c.execute("SELECT count(*) FROM settings").fetchone()[0],2)
        self.send(text="其他作品",thread="newer",pid=2,read_only=True)
        self.assertNotIn("作者确认的关系规则",self.planner.call_args.args[2])

    def test_comparison_must_be_supported_by_source_and_visible_snapshot(self):
        from backend.app import timeline
        event = timeline.add_event(1,timeline.Event(title="夜航",revision=0))["events"][0]["id"]
        self.save("东舟","余量","150",start=event)
        a = rule("停泊","东舟","船锚","余量超过100","落下")
        cmp=dict(op=">",slot=1,field="余量",value=100)
        a["effects"]=[dict(when=[cmp],result="落下")]
        for field, change in (("value",10),("field","存款"),("slot",99)):
            bad={**a,"effects":[dict(when=[{**cmp,field:change}],result="落下")]}
            self.assertFalse(self.send(bad)["items"])
        self.commit(self.send(a),confirm=False)
        self.send(text="当下是否可用",thread="z",read_only=True)
        ctx,=self.planner.call_args.args[2]["作者确认的关系规则"]
        self.assertEqual(ctx["作用"][0]["条件判断"],"未知")
        self.assertFalse(ctx["作用"][0]["依据"])

    def test_model_legacy_flat_proposal_preserves_source_instead_of_assuming_a_single_fact(self):
        a=rule(condition="听见风声或看到闪光")
        a["effects"]=[dict(when=["听见风声或看到闪光"],result="停止鸣响")]
        with patch.object(dm,"chat",return_value={"content":json.dumps(
                dict(primary_task="编排",reply="候选",rules=[a]))}):
            parsed=dm.invoke(assist.Request(**self.ctx,text=a["evidence"],turn_id="x"),self.http,
                             dm.Proposal,dm.INSTRUCTIONS,{})
        self.assertTrue(parsed.rules[0].needs_approval)
        self.assertEqual(parsed.rules[0].effects[0].condition_text,a["evidence"])
        self.assertEqual(parsed.rules[0].effects[0].when,[])

    def test_live_model_shape_with_nested_exception_and_unrelated_bad_rule(self):
        a=rule(label="闸约",actor="守塔人",target="闸口",condition="抵达或发信",result="开启")
        a["evidence"]="闸约规定，守塔人抵达或发信时闸口就会开启，除非并非当值。"
        a["effects"]=[dict(result="开启", when=[dict(op="or",args=[
            dict(op="fact",text="抵达"),dict(op="fact",text="发信")])],
            unless=[dict(op="not",args=[dict(op="fact",text="当值")])])]
        b=rule()
        b["effects"]=[dict(result="停止鸣响",when=[dict(op="run",command="noop")])]
        raw=dict(primary_task="编排",reply="候选",rules=[a,b])
        with patch.object(dm,"propose",self.real_propose), patch.object(dm,"chat",return_value={"content":json.dumps(raw)}):
            req=assist.Request(**self.ctx,mode="编排",turn_id="live",text=a["evidence"]+b["evidence"])
            draft=assist.assist(1,req,self.http)
        self.assertEqual([x["subject"] for x in draft["items"]],["闸约"])
        self.assertTrue(draft["questions"])
        self.commit(draft,confirm=False)
        saved=self.records()[0]["relation"]
        self.assertTrue(saved.applicable({(saved.key,"发信"):True,(saved.key,"当值"):True}))
        self.assertFalse(saved.applicable({(saved.key,"发信"):True}))

    def test_preserve_whole_rule_and_reject_unanchored_leaf(self):
        a=rule(condition="吹哨或自愿离去")
        f=dict(op="fact",text="吹哨")
        subjective=dict(op="text",text="自愿离去",reason="意愿不明")
        a["effects"]=[dict(when=[dict(op="or",args=[f,subjective])],result="停止鸣响")]
        draft=self.send(a)
        ids=[draft["items"][0]["id"]]
        req=dp.Selection(**self.ctx,revision=draft["revision"],selected_item_ids=ids,preserve_rule_ids=ids)
        r=dp.review(1,draft["task_id"],req,self.http)
        self.assertNotEqual(self.preview(draft)["review_ref"],r["review_ref"])
        confirm=dp.Confirmation(**req.model_dump(),review_ref=r["review_ref"],approved_condition_ids=ids)
        dp.submit(1,draft["task_id"],"keep",confirm,self.http)
        saved=self.records()[0]["relation"]
        self.assertEqual(saved.effects[0].condition_text,a["evidence"])
        self.assertEqual(saved.evaluate({(saved.key,"吹哨"):True}),(None,))
        f["text"]="原文中不存在"
        self.assertFalse(self.send(a)["items"])

    def test_scoped_or_multiple_field_values_cannot_fill_an_unresolved_comparison(self):
        from backend.app import relation_store
        a=rule(condition="声望高于40")
        a["effects"]=[dict(when=[dict(op=">",slot=1,field="声望",value="40")],result="停止鸣响")]
        self.commit(self.send(a))
        r=self.records()[0]["relation"]
        eid=r.entities("许愿人")[0]
        row=dict(entity_id=eid,attribute="声望",value="50",start_event=None,end_event=None)
        with closing(database.get_connection()) as conn:
            for material,wanted in [([],"未知"),([row],"满足"),([{**row,"value":"39"}],"不满足"),
                   ([row,{**row,"value":"39"}],"未知"),([{**row,"end_event":42}],"未知"),
                   ([{**row,"entity_id":eid+1}],"未知")]:
                effect=relation_store.for_model(conn,1,material)[0]["作用"][0]
                self.assertEqual(effect["条件判断"],wanted)
                if wanted=="未知":
                    self.assertFalse(effect["依据"])
