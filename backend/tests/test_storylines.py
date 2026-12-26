"""Project, event, holder, source, history and backup isolation."""
import json
import sqlite3
from contextlib import closing
from unittest.mock import Mock, patch

from fastapi import HTTPException
from backend.app import assist, database, settings, storage, storylines as lines, timeline
from backend.app.relations import Relation, find_relations
from backend.tests.test_time_review import Isolated


class StorylineRegression(Isolated):
    def setUp(self):
        super().setUp()
        with closing(database.get_connection()) as db,db:
            db.executemany("INSERT INTO projects(name,created_at,updated_at) VALUES(?,'','')",[("测试",),("其他",)])
        self.left=lines.new_line(1,lines.Storyline(name="甲",revision=0))["id"]
        self.right=lines.new_line(1,lines.Storyline(name="乙",revision=1))["id"]
        self.a=self.member(self.left,"同名")
        self.b=self.member(self.right,"同名")
        self.c=self.member(self.right,"接收人")
        self.first=self.event("故意叫南线",self.left)
        self.second=self.event("乙的内部事件",self.right,self.first)
        self.joint=self.event("共同事件私密标题",[self.left,self.right],self.second)
        self.last=self.event("返程",self.left,self.joint)
        self.end=self.event("抵达",self.right,self.last)

    def rev(self):
        return timeline.timeline(1)["revision"]

    def member(self,line,name=None,**kwargs):
        return lines.enroll(1,lines.Member(name=name,storyline_id=line,revision=self.rev(),**kwargs))["id"]

    def event(self,title,ids,prev=None):
        event=timeline.Event(title=title,description="未授权的说明",revision=self.rev(),
                predecessors=[prev] if prev else [],storyline_ids=ids if isinstance(ids,list) else [ids])
        return timeline.add_event(1,event)["events"][-1]["id"]

    def scope(self,pos,line=None,**kwargs):
        board=timeline.timeline(1)
        return assist.Request(view="line",mode="查询",text="有哪些资料",focus_event=pos,storyline_id=line,
            timeline_revision=board["revision"],knowledge_revision=board["knowledge_revision"],**kwargs)

    def query(self,request):
        with patch.object(assist,"structured_task",return_value=assist.SearchTerms(terms=[])):
            return assist.assist(1,request,Mock(headers={}))

    def held(self):
        return self.save("铜铃","持有人","同名",self.first,section="世界观",
                        holder_id=self.a,visibility="lines",storyline_ids=[self.left])

    def transfer(self,sid):
        row = self.candidate("铜铃","持有人","接收人",self.joint,"世界观")
        return settings.review_candidate(1,row,start_event=self.joint,visibility="lines",
            storyline_ids=[self.right],holder_id=self.c,handover_from=sid,handover_version=1)

    def test_holding_relation_keeps_confirmed_ids_sources_and_both_directions(self):
        old = self.held()
        settings.confirm_setting_changes(1, "transfer", self.transfer(old))
        before, after = settings.list_settings(1, "世界观", attribute="持有人")
        self.assertEqual((before["id"], after["handover_from"]), (old, old))
        self.assertNotEqual(before["input_id"], after["input_id"])
        records = []
        for item, holder in ((before, self.a), (after, self.c)):
            self.assertIn("relation", item)
            relation = Relation.model_validate_json(json.dumps(item["relation"]))
            self.assertEqual(relation.key.project_id, 1)
            self.assertEqual(relation.key.instance_id, f"setting:{item['id']}")
            self.assertEqual(relation.key.version, item["version"])
            original, = [s for s in item["sources"] if s["input_id"] == item["input_id"]]
            self.assertEqual(relation.source_ref, original["source_ref"])
            self.assertEqual(relation.entities("物件"), (item["entity_id"],))
            self.assertEqual(relation.entities("持有人"), (holder,))
            self.assertEqual(relation.effects, ())
            records.append(relation)
        by_item = find_relations(records, project_id=1, entity_id=before["entity_id"], role="物件")
        self.assertEqual(by_item, records)
        for holder, expected in ((self.a, [records[0]]), (self.b, []), (self.c, [records[1]])):
            self.assertEqual(find_relations(records, project_id=1, entity_id=holder, role="持有人"), expected)
        self.assertEqual(settings.list_settings(2, "世界观"), [])
        self.assertEqual(settings.list_settings(1, "世界观"), [before, after])
        for pos, line in ((self.first, self.left), (self.end, self.right)):
            result = self.query(self.scope(pos, line))
            self.assertIn("铜铃", result["report"])
            self.assertNotIn("source_ref", str(result))
            self.assertNotIn("instance_id", str(result))

    def test_unlinked_holder_text_does_not_bind_a_namesake(self):
        self.save("笙", "持有人", "同名", self.first, section="世界观")
        item, = settings.list_settings(1, "世界观")
        self.assertIsNone(item["holder_id"])
        self.assertNotIn("relation", item)

    def test_membership_same_name_cross_line_and_revision(self):
        self.rejects(self.save,"铜铃","持有人","同名",self.first,section="世界观",
                     holder_id=self.b,visibility="lines",storyline_ids=[self.left])
        sid=self.held()
        self.member(self.right,entity_id=self.a,start_event=self.second,end_event=self.end)
        self.assertIn("铜铃",self.query(self.scope(self.joint,self.left))["report"])
        self.assertNotIn("铜铃",str(self.query(self.scope(self.joint,self.right))))
        old=self.scope(self.last)
        lines.rename_line(1,self.left,lines.Storyline(name="乙的同伴",revision=self.rev()))
        self.rejects(self.query,old)
        self.assertIn("铜铃",self.query(self.scope(self.last))["report"])
        with closing(database.get_connection()) as db:
            self.assertEqual(db.execute("SELECT target_entity_id FROM entity_relations WHERE setting_id=?",(sid,)).fetchone()[0],self.a)

    def test_sharing_current_state_does_not_share_its_private_start(self):
        self.save("灯塔","信号","常亮",self.second,visibility="shared")
        full,=assist.lookup(1,"灯塔",[],focus_event=self.last)
        self.assertIn(f"有效期起点 #{self.second}",full)
        limited=self.query(self.scope(self.last,self.left))
        self.assertIn("常亮",limited["report"])
        self.assertNotIn(f"起点 #{self.second}",str(limited))
        self.assertNotIn("乙的内部事件",str(limited))
        self.assertIn("未提供起点",limited["report"])

    def test_explicit_scope_required_before_model_and_no_fallback(self):
        self.held()
        edge=f"{self.joint}:{self.last}:5000"
        invalid=[self.scope(None),self.scope(self.joint),self.scope(self.first,self.right),self.scope(edge),
                 self.scope(f"{self.first}:{self.second}:20",self.right),self.scope(self.end,999),
                 assist.Request(text="这条线有哪些",mode="查询",focus_event=self.last),
                 self.scope(self.first).model_copy(update={"mode":"拆解"})]
        with patch.object(assist,"chat") as model,patch.object(assist,"structured_task") as local:
            for request in invalid:
                self.rejects(assist.assist,1,request,Mock(headers={}))
            model.assert_not_called()
            local.assert_not_called()
        got=self.query(self.scope(edge,self.left,previous="不应出现"))
        self.assertIn("铜铃",got["report"])
        for leak in ["不应出现","私密标题","未授权的说明","乙的内部事件","抵达"]:
            self.assertNotIn(leak,str(got))

    def test_private_point_does_not_reveal_shared_default_or_hidden_counts(self):
        self.save("规则","通行","旧值",visibility="shared")
        cached=self.scope(self.last)
        self.save("规则","通行","隐藏值",self.last,self.last)
        self.rejects(self.query,cached)
        self.assertNotIn("规则",str(self.query(self.scope(self.last))))
        self.assertIn("旧值",self.query(self.scope(self.first))["report"])
        for index in range(13):
            self.save(f"隐藏{index:02d}","编号",str(index))
        self.save("可见","编号","末尾",visibility="lines",storyline_ids=[self.left])
        result=self.query(self.scope(self.last))
        self.assertIn("末尾",result["report"])
        self.assertIn("可见(1条)",result["report"])
        self.assertNotIn("隐藏",str(result))

    def test_cross_project_guard_and_member_period(self):
        foreign=lines.new_line(2,lines.Storyline(revision=0,name="甲"))["id"]
        stranger=lines.enroll(2,lines.Member(storyline_id=foreign,name="同名",revision=1))["id"]
        self.rejects(self.member,foreign,"另一个")
        self.rejects(self.member,self.left,entity_id=stranger)
        self.rejects(self.event,"无效",foreign)
        self.rejects(self.save,"甲物","来源","外",visibility="lines",storyline_ids=[foreign])
        self.rejects(self.save,"甲物","持有人","同名",self.first,section="世界观",visibility="lines",
                     storyline_ids=[self.left],holder_id=stranger)
        limited=self.member(self.left,"过客",start_event=self.first,end_event=self.last)
        self.save("琴","持有人","过客",self.first,section="世界观",holder_id=limited,
                  visibility="lines",storyline_ids=[self.left])
        self.assertIn("琴",self.query(self.scope(self.joint,self.left))["report"])
        self.assertNotIn("琴",self.query(self.scope(self.last))["report"])
        self.rejects(timeline.remove_event,1,self.last,self.rev(),preview=True)
        with closing(database.get_connection()) as db,db:
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute("INSERT INTO event_storylines VALUES(1,?,?)",(self.first,foreign))

    def test_atomic_handover_rollback_replay_and_backup_restore(self):
        old=self.held()
        before=storage.create_snapshot("manual")
        plan=self.transfer(old)
        coverage, = plan.coverage.values()
        self.assertEqual(coverage["visible"],[self.joint,self.end])
        self.assertEqual(coverage["previous"]["visible"],[self.first])
        self.assertEqual(coverage["previous"]["temporal"],[self.first,self.second])
        with patch.object(
                settings,"save_grants",side_effect=sqlite3.OperationalError("interrupted")):
            with self.assertRaises(HTTPException) as error:
                settings.confirm_setting_changes(1,"move",plan)
            self.assertEqual(error.exception.status_code,503)
        fact,=settings.list_settings(1,"世界观")
        self.assertEqual((fact["version"],fact["end_event"]),(1,None))
        self.assertFalse(settings.list_setting_history(1,old))
        self.assertIn("铜铃",self.query(self.scope(self.last))["report"])
        receipt=settings.confirm_setting_changes(1,"move",plan)
        self.assertEqual(receipt,settings.confirm_setting_changes(1,"move",plan))
        self.rejects(settings.delete_setting,1,old,2)
        self.rejects(settings.move_time,1,old,settings.MoveTime(expected_version=2,start_event=self.first))
        self.rejects(timeline.edit_event,1,self.joint,timeline.Event(revision=self.rev(),title="改归属",
            predecessors=[self.second],successors=[self.last],storyline_ids=[self.right]),preview=True)
        def readings():
            with closing(database.get_connection()) as db:
                self.assertEqual(db.execute("PRAGMA integrity_check").fetchone()[0],"ok")
                self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())
            return [self.query(self.scope(n))["report"] for n in (self.first,self.second,self.last,self.end)]
        actual=readings()
        self.assertEqual(["铜铃" in r for r in actual],[True,False,False,True])
        def restore(name):
            return storage.restore(storage.Restore(name=name,confirm="恢复全部作品"),Mock(headers={}))["safety"]
        undo=restore(before)
        self.assertEqual(["铜铃" in r for r in readings()],[True,False,True,False])
        restore(undo)
        self.assertEqual(readings(),actual)
        self.assertEqual(settings.confirm_setting_changes(1,"move",plan),receipt)
        self.assertEqual(len(settings.list_setting_history(1,old)),1)

    def test_mapping_only_impact_and_legacy_snapshot(self):
        self.save("路牌","方向","东",self.first,visibility="lines",storyline_ids=[self.left])
        edit=timeline.Event(title="返程",predecessors=[self.joint],successors=[self.end],
                            revision=self.rev(),storyline_ids=[self.right])
        changes=timeline.edit_event(1,self.last,edit,preview=True)
        self.assertEqual({item["scope"] for item in changes["changes"]},{"甲"})
        self.rejects(timeline.edit_event,1,self.last,edit)
        timeline.edit_event(1,self.last,edit,proof=changes["proof"])
        self.assertNotIn("路牌",self.query(self.scope(self.last))["report"])
        original,=settings.list_settings(1)
        self.assertEqual(original["storyline_ids"],[self.left])
        # Pre-line snapshots cannot contain any grants. Only author facts survive as-is.
        prior=[dict(original,storyline_ids=[],visibility="pending")]
        with closing(database.get_connection()) as db,db:
            for table in ("handovers","entity_relations","setting_storylines","setting_visibility",
                          "entity_storylines","event_storylines","storylines"):
                db.execute("DROP TABLE "+table)
        legacy=storage.create_snapshot("manual")
        from backend.app.main import init_database
        init_database()
        self.assertEqual(settings.list_settings(1),prior)
        storage.restore(storage.Restore(name=legacy,confirm="恢复全部作品"),Mock(headers={}))
        self.assertEqual(settings.list_settings(1),prior)
        self.assertIn("路牌",assist.lookup(1,"路牌",[],focus_event=self.first)[0])
        self.rejects(self.query,self.scope(self.first))
        with closing(database.get_connection()) as db:
            self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())
            self.assertFalse(db.execute("SELECT * FROM setting_storylines").fetchall())
