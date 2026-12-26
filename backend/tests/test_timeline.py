import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock, patch

from fastapi import HTTPException
from backend.app import database, storage
from backend.app.timeline import Event, add_event, edit_event, remove_event, swap_events, timeline


class TimelineTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        db = patch.object(database,"DB_PATH",Path(tmp.name)/"db")
        db.start()
        self.addCleanup(db.stop)
        state = patch.dict(storage.state,epoch="initial")
        state.start()
        self.addCleanup(state.stop)
        from backend.app.main import init_database
        init_database()
        with closing(database.get_connection()) as c,c:
            c.executemany("INSERT INTO projects(name,created_at,updated_at) VALUES(?,'','')",[("A",),("B",)])

    def add(self,name,*before):
        result=add_event(1,Event(title=name,predecessors=list(before),revision=timeline(1)["revision"]))
        return result["events"][-1]["id"]

    def test_fork_join_and_cycle_rollback(self):
        a=self.add("起点")
        b=self.add("分支甲",a)
        c=self.add("分支乙",a)
        d=self.add("汇合",b,c)
        saved=timeline(1)
        self.assertEqual(saved["layers"],[[a],[b,c],[d]])
        with self.assertRaises(HTTPException) as error:
            edit_event(1,a,Event(title="错误",revision=4,predecessors=[d],successors=[b,c]))
        self.assertEqual(error.exception.status_code,409)
        self.assertEqual(timeline(1),saved)
        with self.assertRaises(HTTPException):
            swap_events(1,b,c,4)

    def test_swap_delete_and_isolation(self):
        a=self.add("A")
        b=self.add("B",a)
        c=self.add("C",b)
        self.assertEqual(swap_events(1,a,b,3)["layers"],[[b],[a],[c]])
        with self.assertRaises(HTTPException):
            remove_event(1,a,3)
        self.assertEqual(remove_event(1,a,4)["edges"],[(b,c)])
        with self.assertRaises(HTTPException):
            add_event(2,Event(revision=0,title="跨作品",predecessors=[b]))
        self.assertEqual(timeline(2)["events"],[])
        with closing(database.get_connection()) as conn,conn:
            conn.execute("DELETE FROM projects WHERE id=1")
            self.assertFalse(conn.execute("SELECT * FROM story_order").fetchall())
            self.assertFalse(conn.execute("PRAGMA foreign_key_check").fetchall())

    def test_old_snapshot_upgrade_and_undo(self):
        with closing(database.get_connection()) as conn,conn:
            for table in ("story_order","story_events","story_revisions"):
                conn.execute("DROP TABLE "+table)
        old=storage.create_snapshot("manual")
        from backend.app.main import init_database
        init_database()
        self.add("起点")
        restore=lambda name:storage.restore(storage.Restore(name=name,confirm="恢复全部作品"),Mock(headers={}))
        safety=restore(old)["safety"]
        self.assertFalse(timeline(1)["events"])
        restore(safety)
        self.assertEqual(timeline(1)["events"][0]["title"],"起点")

    def fact(self,value,start=None,end=None,*,attribute="职业"):
        from backend.app import settings as s
        from backend.app.setting_ai import ExtractionResult,ExtractedSetting
        src=s.save_setting_input(1,s.SettingInput(original_text="林岚是"+value,focus_event=start))
        result=ExtractionResult(candidates=[ExtractedSetting(subject="林岚",attribute=attribute,value=value)])
        with patch.object(s,"extract_settings",return_value=result):
            candidate=s.extract_setting_input(1,src["id"])["candidates"][0]
        plan=s.review_candidate(1,candidate,start_event=start,end_event=end)
        s.confirm_setting_changes(1,str(src["id"]),plan)
        with closing(database.get_connection()) as conn:
            return conn.execute("SELECT id FROM settings WHERE input_id=?",(src["id"],)).fetchone()[0]

    def test_focused_retrieval(self):
        from backend.app import assist
        a=self.add("入学")
        b=self.add("实习",a)
        c=self.add("毕业",b)
        d=self.add("平行事件",a)
        self.fact("作家")
        self.fact("学生",a,c)
        self.fact("实习生",b,b)
        self.fact("医生",c)
        for node,value in [(a,"学生"),(b,"实习生"),(c,"医生"),(d,"作家")]:
            hits=assist.lookup(1,"林岚",[],focus_event=node)
            self.assertEqual(len(hits),1)
            self.assertTrue(hits[0].endswith(value),hits)
        self.assertEqual(len(assist.lookup(1,"林岚",[])),4)
        self.assertIn(f"仅此位置 #{b} 有效",assist.lookup(1,"林岚",[],focus_event=b)[0])
        self.assertIn("全局（未提供起点）",assist.lookup(1,"林岚",[],focus_event=d)[0])
        with patch.object(assist,"check_origin"),patch.object(assist,"structured_task",return_value=assist.SearchTerms(terms=[])):
            result=assist.assist(1,assist.Request(mode="查询",text="林岚的职业和时间轴",focus_event=b),Mock())
        self.assertIn("入学",result["story"])
        for hidden in ["毕业","平行事件","医生"]:
            self.assertNotIn(hidden,str(result))

    def test_review_and_followup_respect_time(self):
        from backend.app import assist
        a=self.add("入学")
        b=self.add("毕业",a)
        self.fact("学生",a,b)
        self.fact("医生",b)
        replies=[{"content":'{"task":"审查","section":"人物","terms":["林岚"],"focus":"职业","overview":true}'},
                 {"content":'{"terms":["职业"]}'},{"content":"已检查"}]
        with patch.object(assist,"check_origin"),patch.object(assist,"chat",side_effect=replies) as model,patch.object(
                assist,"structured_task",return_value=assist.SearchTerms(terms=[])):
            result=assist.assist(1,assist.Request(mode="审查",provider="DeepSeek",model="test",text="检查林岚",focus_event=a),Mock())
        self.assertEqual(result["report"],"已检查")
        self.assertEqual(model.call_count,3)
        for call in model.call_args_list:
            prompt=call.args[0].messages[0].content
            self.assertIn("入学",prompt)
            self.assertNotIn("毕业",prompt)
            self.assertNotIn("医生",prompt)
        self.assertIn("学生",prompt)

    def test_time_conflicts_and_history(self):
        from backend.app.settings import move_time, MoveTime, list_setting_history
        a=self.add("A")
        b=self.add("B",a)
        c=self.add("C",b)
        d=self.add("D")
        sid=self.fact("学生",a,c)
        self.fact("兼职",b)
        from backend.app import assist
        self.assertEqual(len(assist.lookup(1,"林岚",[],focus_event=b)),2)
        for start,end in [(c,a),(a,d)]:
            with self.assertRaises(HTTPException):
                self.fact("冲突",start,end)
        with self.assertRaises(HTTPException):
            remove_event(1,c,4)
        with self.assertRaises(HTTPException):
            edit_event(1,b,Event(title="B",revision=4))
        self.assertEqual(timeline(1)["revision"],4)
        move_time(1,sid,MoveTime(start_event=b,end_event=b,expected_version=1))
        old=list_setting_history(1,sid)[0]
        self.assertEqual((old["start_event"],old["end_event"]),(a,c))
        with self.assertRaises(HTTPException):
            move_time(1,sid,MoveTime(expected_version=1))

    def test_continuous_gap_boundaries_and_point_override(self):
        from backend.app import assist, settings as s
        a=self.add("出港")
        b=self.add("未来的沉船",a)
        pos=lambda tick:f"{a}:{b}:{tick}"
        self.fact("学徒")
        sid=self.fact("水手",pos(2500),pos(7500))
        self.fact("代理船长",pos(5000),pos(5000))
        self.fact("船长",pos(7500))
        for moment,value in [(a,"学徒"),(pos(2499),"学徒"),(pos(2500),"水手"),(pos(5000),"代理船长"),
                             (pos(5001),"水手"),(pos(7499),"水手"),(pos(7500),"船长"),(b,"船长")]:
            hits=assist.lookup(1,"林岚",[],focus_event=moment)
            self.assertEqual([h.split(" = ")[1] for h in hits],[value])
        with patch.object(assist,"check_origin"),patch.object(assist,"structured_task",return_value=assist.SearchTerms(terms=[])):
            result=assist.assist(1,assist.Request(mode="查询",text="介绍作品和林岚的时间轴",focus_event=pos(4000)),Mock())
        self.assertIn("40%",result["story"])
        self.assertIn("水手",str(result))
        for hidden in ("未来的沉船","船长","学徒"):
            self.assertNotIn(hidden,str(result))
        self.assertEqual(next(r for r in s.list_settings(1) if r["id"]==sid)["start_event"],pos(2500))
        self.fact("重叠",pos(2000),pos(3000))
        self.assertEqual(len(assist.lookup(1,"林岚",[],focus_event=pos(2550))),2)
        with self.assertRaises(HTTPException):
            self.fact("逆序",pos(9000),pos(8000))
        s.move_time(1,sid,s.MoveTime(start_event=pos(3500),end_event=pos(6500),expected_version=1))
        old=s.list_setting_history(1,sid)[0]
        self.assertEqual((old["start_event"],old["end_event"]),(pos(2500),pos(7500)))
        with self.assertRaises(HTTPException):
            remove_event(1,b,2)
        self.assertEqual(timeline(1)["revision"],2)

    def test_continuous_branch_and_rejoin(self):
        from backend.app import assist,settings as s
        a=self.add("启程")
        b=self.add("北线",a)
        c=self.add("南线",a)
        d=self.add("汇合",b,c)
        left=f"{a}:{b}:4000"
        right=f"{a}:{c}:4000"
        self.fact("向导",left,f"{b}:{d}:8000")
        self.assertIn(f"有效期起点 #{a} → #{b} 的 40%",assist.lookup(1,"林岚",[],focus_event=b)[0])
        for pos,visible in [(left,True),(right,False),(b,True),(c,False),(f"{b}:{d}:7999",True),
                            (f"{b}:{d}:8000",False),(f"{c}:{d}:1000",False),(d,False)]:
            self.assertEqual(bool(assist.lookup(1,"林岚",[],focus_event=pos)),visible)
        for bad in (f"{a}:{d}:4000",f"{b}:{c}:1000",f"{b}:{a}:1000"):
            with self.assertRaises(HTTPException):
                s.save_setting_input(1,s.SettingInput(original_text="原文",focus_event=bad))
        with self.assertRaises(HTTPException):
            self.fact("跨分支",left,right)
        with self.assertRaises(HTTPException):
            s.save_setting_input(2,s.SettingInput(original_text="原文",focus_event=left))

    def test_review_within_one_edge(self):
        from backend.app import assist
        a=self.add("出发")
        b=self.add("到达",a)
        self.fact("游客",a,f"{a}:{b}:6000")
        self.fact("领队",f"{a}:{b}:6000")
        replies=[{"content":'{"task":"审查","section":"人物","terms":["林岚"],"focus":"身份","overview":true}'},
                 {"content":'{"terms":["职业"]}'},{"content":"已检查"}]
        with patch.object(assist,"check_origin"),patch.object(assist,"chat",side_effect=replies) as model,patch.object(
                assist,"structured_task",return_value=assist.SearchTerms(terms=[])):
            assist.assist(1,assist.Request(mode="审查",provider="DeepSeek",model="test",text="检查林岚",focus_event=f"{a}:{b}:5999"),Mock())
        for call in model.call_args_list:
            prompt=call.args[0].messages[0].content
            self.assertIn("59.99%",prompt)
            self.assertNotIn("到达",prompt)
            self.assertNotIn("领队",prompt)
        self.assertIn("游客",prompt)

    def test_author_dialogue_and_lookup_keep_the_approved_start_not_the_focus(self):
        from backend.app import assist, dialogue_model as model
        a=self.add("报名")
        b=self.add("面试",a)
        c=self.add("签约",b)
        d=self.add("外派",c)
        end=self.add("离任",d)
        self.fact("译员",c,end)
        answer=model.Proposal(primary_task="查询",read_only=True,reply="只读")
        for focus in (a,b,c,d,end):
            with self.subTest(focus=focus), patch.object(model,"propose",return_value=(answer,[])) as plan:
                body=assist.Request(provider="DeepSeek",model="test",view="author",thread_id=f"read-{focus}",
                    turn_id=f"turn-{focus}",text="林岚的职业是什么？",focus_event=focus)
                assist.assist(1,body,Mock(headers={}))
                payload=plan.call_args.args[2]
                query=assist.Request(view="author",mode="查询",text=body.text,focus_event=focus)
                with patch.object(assist,"structured_task",return_value=assist.SearchTerms(terms=[])):
                    result=assist.assist(1,query,Mock(headers={}))
                self.assertIn("只覆盖查询位置",payload["时间轴"])
                self.assertIn("当前状态已核实",payload["时间轴"])
                self.assertIn("起点未知不影响当前判断",payload["时间轴"])
                self.assertEqual(payload["时间轴"],result["story"])
                hits=result["sources"]
                if focus not in (c,d):
                    self.assertEqual(payload["正史"],[])
                    self.assertEqual(hits,[])
                    continue
                row,=payload["正史"]
                source,=hits
                self.assertEqual(row[-2],"译员")
                self.assertIn(f"有效期起点 #{c}",row[-1])
                self.assertIn(row[-1],source)
                self.assertIn(f"已核实当前 #{focus} 有效",source)
                self.assertNotIn(f"#{end}",row[-1])
                self.assertNotIn("离任",str(payload))
        self.assertIn(f"从 #{c} 起 至 #{end} 前",assist.lookup(1,"林岚",[])[0])

    def test_each_visible_attribute_keeps_its_own_start_title(self):
        from backend.app import assist, dialogue_claims
        a=self.add("进入剧团")
        b=self.add("首次巡演",a)
        c=self.add("返乡",b)
        self.fact("鼓手",a)
        self.fact("领班",b,attribute="职务")
        with closing(database.get_connection()) as conn:
            visible=dialogue_claims.canonical(conn,1,c)
        labels={r["attribute"]:r["period"] for r in visible}
        self.assertEqual(labels,{"职业":f"有效期起点 #{a}「进入剧团」","职务":f"有效期起点 #{b}「首次巡演」"})
        hits=assist.lookup(1,"林岚",[],focus_event=c)
        for attr,label in labels.items():
            hit,=[item for item in hits if f" · {attr} = " in item]
            self.assertIn(label,hit)
        self.assertNotIn("首次巡演",str(assist.lookup(1,"林岚",[],focus_event=a)))

    def test_focused_start_inside_edge_does_not_disclose_future_endpoint(self):
        from backend.app import assist
        a=self.add("出港")
        b=self.add("停泊",a)
        self.fact("领航员",f"{a}:{b}:2500",b)
        self.assertFalse(assist.lookup(1,"林岚",[],focus_event=f"{a}:{b}:2499"))
        hit,=assist.lookup(1,"林岚",[],focus_event=f"{a}:{b}:6200")
        self.assertIn(f"有效期起点 #{a} 之后的段内位置 25%",hit)
        self.assertIn("62%",hit)
        self.assertNotIn(f"#{b}",hit)
        self.assertFalse(assist.lookup(1,"林岚",[],focus_event=b))
