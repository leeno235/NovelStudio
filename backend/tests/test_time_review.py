"""Regression cases for author review, graph previews and idempotent retries."""
import json
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException
from backend.app import assist, database, settings, storage, timeline
from backend.app.setting_ai import ExtractedSetting, ExtractionResult
from docs.examples.time_scope_trial import example, link, proposal, state


class Isolated(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.enterContext(patch.object(database,"DB_PATH",Path(tmp.name)/"test.db"))
        self.enterContext(patch.dict(storage.state,epoch="initial"))
        from backend.app.main import init_database
        init_database()

    def candidate(self, name, attr, value, start=None, section="人物"):
        text = f"{name}的{attr}是{value}。"
        src = settings.save_setting_input(1,settings.SettingInput(section=section,original_text=text,focus_event=start))
        result = ExtractionResult(candidates=[ExtractedSetting(subject=name,attribute=attr,value=value)])
        with patch.object(settings,"extract_settings",return_value=result):
            return settings.extract_setting_input(1,src["id"])["candidates"][0]

    def save(self, name, attr, value, start=None, end=None, section="人物", **kwargs):
        row = self.candidate(name,attr,value,start,section)
        plan = settings.review_candidate(1,row,start_event=start,end_event=end,**kwargs)
        settings.confirm_setting_changes(1,"save-"+str(row["id"]),plan)
        with closing(database.get_connection()) as db:
            return db.execute("SELECT id FROM settings WHERE input_id=?", (row["input_id"],)).fetchone()[0]

    def rejects(self, fn, *args, **kwargs):
        with self.assertRaises(HTTPException) as error:
            fn(*args,**kwargs)
        self.assertIn(error.exception.status_code,(409,422))
        return error.exception.detail


class ReviewRegression(Isolated):
    def setUp(self):
        super().setUp()
        self.ids = example(1)

    def test_change_before_prepare_and_between_transactions(self):
        ids = self.ids
        request = proposal(1,ids)
        link(1,ids,"B→X")
        self.assertIn("重新核对",self.rejects(settings.confirm_setting_changes,1,"old",request))
        self.assertIsNone(state(1,ids)["submission"])
        fresh = proposal(1,ids)
        with closing(database.get_connection()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            settings.prepare_submission(db,1,"saved",fresh)
        link(1,ids,"未定")
        detail = self.rejects(settings.confirm_setting_changes,1,"saved",fresh)
        self.assertIn("移除节点「X」",detail)
        with closing(database.get_connection()) as db:
            self.assertEqual(db.execute("SELECT last_error FROM setting_submissions").fetchone()[0],detail)
        self.assertEqual(state(1,ids)["history"],0)
        self.assertFalse(settings.list_settings(1))

    def test_same_id_changed_request_and_stale_source(self):
        plan = proposal(1,self.ids)
        changed = plan.model_copy(deep=True)
        changed.selections[0].start_event=self.ids["A"]
        self.rejects(settings.confirm_setting_changes,1,"bad",changed)
        saved=settings.confirm_setting_changes(1,"done",plan)
        self.rejects(settings.confirm_setting_changes,1,"done",changed)
        self.rejects(settings.confirm_setting_changes,1,"done",plan.model_copy(update={"plan_id":"other"}))
        self.assertEqual(saved,settings.confirm_setting_changes(1,"done",plan))
        another=self.candidate("小林","身份","向导")
        fresh=settings.review_candidate(1,another)
        with closing(database.get_connection()) as db,db:
            db.execute("UPDATE setting_inputs SET original_text='changed' WHERE id=?", (another["input_id"],))
        self.rejects(settings.confirm_setting_changes,1,"stale",fresh)
        self.assertEqual(len(settings.list_settings(1)),1)

    def test_old_plan_missing_revision_and_old_applied_receipt(self):
        plan = proposal(1,self.ids)
        legacy = dict(selections=[{"candidate_id":plan.selections[0].candidate_id}],entries=[])
        with closing(database.get_connection()) as db,db:
            for key,time in [("interrupted",None),("completed","earlier")]:
                db.execute("""INSERT INTO setting_submissions(id,project_id,authorized_plan_json,authorized_at,applied_at)
                   VALUES(?,1,?,'test',?)""",(key,json.dumps(legacy),time))
        request=settings.Confirmation(selections=legacy["selections"])
        self.assertIn("重新核对",self.rejects(settings.confirm_setting_changes,1,"interrupted",request))
        self.assertEqual(settings.confirm_setting_changes(1,"completed",request)["applied_at"],"earlier")
        self.assertFalse(settings.list_settings(1))

    def test_point_wins_and_interval_changes_only_on_intervening_edges(self):
        ids=self.ids
        settings.confirm_setting_changes(1,"a",proposal(1,ids))
        self.save("林岚","职业","船长",ids["X"],ids["X"])
        changes=link(1,ids,"B→X",preview=True)
        change,=changes["changes"]
        self.assertTrue(all("→" in location and "99.99%" in location for location in change["locations"]))
        self.assertEqual(len(change["locations"]),2)
        link(1,ids,"B→X",proof=changes["proof"])
        for pos,value in [(ids["X"],"船长"),(f'{ids["X"]}:{ids["C"]}:5000',"向导")]:
            self.assertTrue(assist.lookup(1,"林岚",[],focus_event=pos)[0].endswith(value))
        reverted=link(1,ids,"未定",preview=True)
        self.assertIsNone(reverted["changes"][0]["after"])
        self.rejects(link,1,ids,"未定")
        link(1,ids,"未定",proof=reverted["proof"])

    def test_proof_cannot_be_reused_for_other_edit_version_or_graph(self):
        ids=self.ids
        settings.confirm_setting_changes(1,"a",proposal(1,ids))
        preview=link(1,ids,"B→X",preview=True)
        self.rejects(link,1,ids,"X→B",proof=preview["proof"])
        sid=settings.list_settings(1)[0]["id"]
        settings.move_time(1,sid,settings.MoveTime(expected_version=1,start_event=ids["B"],end_event=ids["B"]))
        self.rejects(link,1,ids,"B→X",proof=preview["proof"])
        unrelated=link(1,ids,"B→X",preview=True)
        self.assertFalse(unrelated["changes"])
        timeline.add_event(1,timeline.Event(title="独立",revision=5))
        self.rejects(link,1,ids,"B→X",proof=unrelated["proof"])
        self.assertEqual(timeline.timeline(1)["revision"],6)

    def test_add_swap_delete_reconnect_and_gap_only(self):
        ids=self.ids
        link(1,ids,"B→X")
        self.save("小林","状态","在线",ids["A"],ids["D"])
        def guarded(fn,*args):
            before=timeline.timeline(1)
            result=fn(*args,preview=True)
            self.assertTrue(result["changes"])
            self.rejects(fn,*args)
            self.assertEqual(timeline.timeline(1),before)
            fn(*args,proof=result["proof"])
            self.rejects(fn,*args,proof=result["proof"])
            return result["changes"]
        # Redundant A→C adds a new edge interior while no event changes.
        event=timeline.Event(title="C",predecessors=[ids[x] for x in "ABX"],successors=[ids["D"]],revision=6)
        delta=guarded(timeline.edit_event,1,ids["C"],event)
        self.assertEqual(delta[0]["locations"],[f'#{ids["A"]} A → #{ids["C"]} C · 0.01%–99.99%'])
        guarded(timeline.swap_events,1,ids["B"],ids["X"],7)
        removed=guarded(timeline.remove_event,1,ids["X"],8)
        self.assertTrue(any(f'#{ids["X"]} X' in d["locations"] and d["after"] is None for d in removed))
        guarded(timeline.add_event,1,timeline.Event(revision=9,title="增",predecessors=[ids["A"]],successors=[ids["D"]]))
        self.assertEqual(len(settings.list_settings(1)),1)
