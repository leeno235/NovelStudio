from contextlib import closing
import sqlite3
import json
import runpy
from backend.app import storage
from unittest import TestCase
from pathlib import Path
from unittest.mock import Mock, patch
from uuid import uuid4

from fastapi import HTTPException
from backend.app import assist, database, dialogue_model as dm, dialogue_plan as dp, settings, timeline
from backend.tests.test_time_review import Isolated
from backend.tests.test_story_plan import TEXT, DRAFT


def fact(attr,value,**options):
    return dict(subject="林岚",attribute=attr,section="人物",value=value,evidence=value,**options)


class Dialogue(Isolated):
    def setUp(self):
        super().setUp()
        self.http=Mock(headers={})
        self.ctx=dict(thread_id="thread",provider="DeepSeek",model="test",view="author")
        self.plan=self.enterContext(patch.object(dm,"propose"))
        self.assess=self.enterContext(patch.object(dm,"assess",return_value=dm.Assessment(reply="分析")))
        with closing(database.get_connection()) as db,db:
            db.execute("INSERT INTO projects(name,created_at,updated_at) VALUES('验收','','')")

    def send(self,text,previous=None,turn=None,**kwargs):
        self.plan.return_value=(dm.Proposal(primary_task="录入",reply="答复",**kwargs),[])
        context={} if not previous else dict(task_id=previous["task_id"],base_revision=previous["revision"])
        return assist.assist(1,assist.Request(**self.ctx,**context,text=text,turn_id=turn or uuid4().hex),self.http)

    def prepare(self,snap,ids=None):
        sel=dp.Selection(**self.ctx,revision=snap["revision"],selected_item_ids=ids or [r["id"] for r in snap["items"]])
        plan=dp.review(1,snap["task_id"],sel,self.http)
        return dp.Confirmation(**sel.model_dump(),review_ref=plan["review_ref"])

    def apply(self,snap,ids=None):
        body=self.prepare(snap,ids)
        sid=uuid4().hex
        receipt=dp.submit(1,snap["task_id"],sid,body,self.http)
        self.assertEqual(receipt,dp.submit(1,snap["task_id"],sid,body,self.http))
        return receipt

    def setup_book(self):
        snap=self.send("林岚在这条线上，海州线，林岚是医师，24岁，爱好游泳。抵达、开课、运粮、秋祭。",
              facts=[fact("职业","医师"),fact("年龄","24岁"),fact("爱好","游泳")],
              lines=[dict(name="海州线",people=["林岚"],events=["抵达","开课","运粮","秋祭"])])
        self.assertEqual(len(snap["items"]),9)
        self.assertFalse(timeline.timeline(1)["events"])
        self.apply(snap)
        return [r["id"] for r in timeline.timeline(1)["events"]][1:]

    def test_author_answer_keeps_only_cited_visible_rows_out_of_the_prose(self):
        self.setup_book()
        def reply(body,http,payload):
            alias,_,_,field,value,_=next(row for row in payload["正史"] if row[3]=="爱好")
            ref=[alias,field,value]
            return dm.Proposal(primary_task="查询",read_only=True,reply="林岚喜欢游泳。",
                               cited_rows=[ref,ref,["档案0",field,value],[alias,"职业",value],
                                           [alias,field,"医师"],[alias,{},value],1,True,"1",{}]),[]
        self.plan.side_effect=reply
        req=assist.Request(**self.ctx,text="林岚平时喜欢做什么？",turn_id="citation")
        result=assist.assist(1,req,self.http)
        self.assertEqual(result["reply"],"林岚喜欢游泳。")
        source,=result["sources"]
        self.assertIn("命题#",source)
        self.assertIn("林岚 · 爱好 = 游泳",source)
        self.assertNotIn("医师",source)
        self.assertNotIn("model_input",result)
        self.assertEqual(result["sources"],assist.assist(1,req,self.http)["sources"])

    def test_citations_never_guess_between_versions_or_same_named_subjects(self):
        from backend.app.dialogue_evidence import reply_sources
        row=dict(id=42,section="人物",entity_id=3,subject="杜衡",attribute="专长",
                 value="航海",version=1,period="全局")
        other=dict(row,id=43,entity_id=9)
        aliases={3:"档案甲",9:"档案乙"}
        refs=[["档案甲","专长","航海"]]
        source,=reply_sources([other,row],aliases,refs)
        self.assertIn("命题#42 ",source)
        self.assertEqual(reply_sources([other],aliases,refs),[])
        self.assertEqual(reply_sources([row,dict(row,id=44,period="当前")],aliases,refs),[])
        self.assertEqual(dm.Assessment(reply="答复",cited_rows="格式错误").cited_rows,[])

    def test_read_only_proposals_explain_conflict_without_creating_candidates(self):
        self.plan.return_value=dm.Proposal(primary_task="录入",reply="已经列出可采纳清单",
            read_only=True,facts=[fact("职业","校对员")]),[]
        req=assist.Request(**self.ctx,text="请将林岚的职业校对员列为候选",turn_id="conflict")
        snap=assist.assist(1,req,self.http)
        self.assertTrue(snap["read_only"])
        self.assertEqual((snap["items"],snap["receipts"]),([],[]))
        self.assertIn("只读",snap["reply"])
        self.assertNotIn("已经列出",snap["reply"])
        self.assertIn("未生成",snap["reply"])
        self.assertEqual(assist.assist(1,req,self.http),snap)
        self.assertFalse(settings.list_settings(1))

    def test_discussion_and_existing_candidates_survive_read_only_conflicts(self):
        ordinary=self.send("只讨论设定",read_only=True)
        self.assertEqual((ordinary["reply"],ordinary["notices"]),("答复",[]))
        prior=self.send("林岚爱好绘画，另有一封信",facts=[fact("爱好","绘画")],questions=["信属于哪位？"])
        snap=self.send("讨论林岚是否改行当向导",prior,read_only=True,facts=[fact("职业","向导")])
        self.assertEqual(snap["items"],prior["items"])
        self.assertEqual(snap["questions"],prior["questions"])
        self.assertTrue(snap["questions"])
        self.assertIn("原有候选",snap["reply"])
        self.assertFalse(settings.list_settings(1))

    def test_partial_resume_and_time(self):
        a,b,c,d=self.setup_book()
        snap=self.send("从开课起，林岚当老师。另补两项全局爱好，林岚喜欢下棋和爬山。"+"略"*2200,questions=["兼职还是转职？"],
                       facts=[fact("爱好","下棋"),fact("爱好","爬山")])
        old=self.prepare(snap)
        query=self.send("只查已有事件",snap,read_only=True)
        self.assertEqual(query["questions"],snap["questions"])
        self.rejects(dp.submit,1,snap["task_id"],"old",old,self.http)
        answer=self.send("老师只是他的掩护身份。",query,facts=[fact("掩护身份","老师")])
        self.assertEqual(len(answer["items"]),3)
        receipt=self.apply(answer,[answer["items"][0]["id"]])
        resumed=dp.recover(1,snap["task_id"],http=self.http,**self.ctx)
        self.assertEqual(resumed["revision"],receipt["revision"])
        self.assertEqual(len(resumed["items"]),2)
        self.rejects(dp.recover,1,snap["task_id"],http=self.http,**{**self.ctx,"thread_id":"another"})
        self.apply(resumed)
        for pos in (c,a,b):
            hits=assist.lookup(1,"林岚",[],focus_event=pos)
            self.assertEqual(sum("爱好 =" in s for s in hits),3)
            self.assertEqual("老师" in str(hits),pos!=a)

    def test_reclassification_and_no_unrelated_time_inheritance(self):
        _,b,_,_=self.setup_book()
        first=self.send("从开课起，林岚当老师，海州开始宵禁。",questions=["身份？"])
        resp=self.send("老师是掩护身份。商队持有通行证。",first,facts=[
            dict(fact("职业","老师",qualifier="掩护身份"),evidence="老师是掩护身份"),
            dict(section="世界观",subject="商队",attribute="通行依据",value="通行证",evidence="商队持有通行证",start="开课")])
        self.assertEqual([(r["attribute"],r["value"],r["start"]) for r in resp["items"]],
                         [("掩护身份","老师","开课"),("通行依据","通行证",None)])
        reply=self.send("通行证也是从开课起生效。",resp)
        self.assertEqual(reply["items"][1]["start"],"开课")
        self.apply(reply)
        self.assertIn("通行证",str(assist.lookup(1,"商队",[],focus_event=b)))
        with closing(database.get_connection()) as db:
            text=db.execute("""SELECT i.original_text FROM settings s JOIN setting_inputs i ON s.input_id=i.id
                    WHERE s.subject='商队'""").fetchone()[0]
            self.assertIn("商队持有通行证",text)
            self.assertNotIn("海州开始宵禁",text)

    def test_targeted_changes(self):
        a,b,c,d=self.setup_book()
        self.apply(self.send("林岚25岁和26岁也都保留",facts=[fact("年龄","25岁"),fact("年龄","26岁")]))
        self.apply(self.send("名册也说林岚24岁",facts=[fact("年龄","24岁")]))
        ages=[r for r in settings.list_settings(1) if r["attribute"]=="年龄"]
        self.assertEqual(len(ages),3)
        self.assertEqual(len(ages[0]["sources"]),2)
        self.apply(self.send("林岚职业写错了，改正成药师",facts=[fact("职业","药师",operation="correct",previous=["医师"])]))
        self.apply(self.send("林岚从开课起转职成老师",facts=[fact("职业","老师",operation="transition",previous=["药师"],start="开课")]))
        for pos in [a,b,c,d]:
            hits=assist.lookup(1,"林岚",[],focus_event=pos)
            self.assertEqual("药师" in str(hits),pos==a)
            self.assertEqual("老师" in str(hits),pos!=a)
            self.assertEqual(sum("年龄 =" in s for s in hits),3)

    def test_end_and_reopen_same_relation_with_a_gap(self):
        for line, person, obj, stop, resume in (("航线","顾舟","星盘","遗失了","找回了"),
                                                ("山道","白棋","铜符","弄丢了","又拿到了")):
            with self.subTest(obj=obj):
                a,b,c,d=[line+s for s in ("出发","途中","休息","归来")]
                self.apply(self.send(f"建立{line}，{person}在{line}，{person}持有{obj}。{a}、{b}、{c}、{d}。",
                    lines=[dict(name=line,people=[person],events=[a,b,c,d])],
                    holdings=[dict(item=obj,person=person)]))
                def records():
                    return [r for r in settings.list_settings(1,"世界观") if r["subject"]==obj]
                old,=records()
                def change(op, event, verb):
                    text=f"{person}在{event}时{verb}{obj}。"
                    return self.send(text,facts=[dict(section="世界观",subject=obj,attribute="持有人",
                        value=person,evidence=text,operation=op,start=event,previous=[person] if op=="end" else [])])
                lost=change("end",b,stop)
                self.assertFalse(lost["questions"])
                self.assertEqual([(i["operation"], i["visibility"]) for i in lost["items"]],[("end",line)])
                self.assertIn(b+" 前",lost["items"][0]["range"])
                self.prepare(lost)
                self.assertEqual(records(),[old])
                self.apply(lost)
                reopened=change("add",d,resume)
                self.assertEqual([r["visibility"] for r in reopened["items"]],[line])
                self.apply(reopened)
                board=timeline.timeline(1)
                nodes={e["title"]:e["id"] for e in board["events"]}
                self.assertEqual(board["handovers"],[])
                self.assertEqual([(r["entity_id"],r["holder_id"],r["start_event"],r["end_event"]) for r in records()],
                    [(old["entity_id"],old["holder_id"],old["start_event"],nodes[b]),
                     (old["entity_id"],old["holder_id"],nodes[d],None)])
                self.assertEqual(len(settings.list_setting_history(1,old["id"])),1)
                def read(title, text):
                    req=assist.Request(mode="查询",view="line",text=text,storyline_id=old["storyline_ids"][0],
                        focus_event=nodes[title],timeline_revision=board["revision"],knowledge_revision=board["knowledge_revision"])
                    with patch.object(assist,"structured_task",return_value=assist.SearchTerms(terms=[])):
                        return assist.assist(1,req,self.http)["sources"]
                for title in (a,b,c,d):
                    found=read(title,person+"现在有什么？")
                    self.assertEqual(any(f"{obj} · 持有人 = {person}" in v for v in found),title in (a,d))
                unchanged=read(a,person+"曾经有什么，现在有什么？")
                self.assertTrue(any("历史状态" in v and obj in v for v in unchanged))
                self.assertTrue(any(f"{obj} · 持有人 = {person}" in v for v in unchanged))
                past=read(c,person+"曾经有什么，现在有什么？")
                self.assertTrue(any("历史状态" in v and obj in v and person in v for v in past))
                self.assertFalse(any("交接依据" in v or "持有人 =" in v for v in past))
                self.assertFalse(change("end",b,stop)["items"])

    def test_can_end_received_relation_without_erasing_handover(self):
        self.apply(self.send(TEXT,**DRAFT))
        before=timeline.timeline(1)
        title="林北到终点后门就开了"
        def end(person,when):
            text=f"{when}时，{person}不再持有银钥匙。"
            return self.send(text,facts=[dict(section="世界观",subject="银钥匙",attribute="持有人",
                value=person,evidence=text,operation="end",previous=[person],start=when)])
        self.assertFalse(end("林楠",title)["items"])
        self.assertFalse(end("林北","桥上相逢")["items"])
        self.assertFalse(end("林北","林楠拿着金钥匙开了锁")["items"])
        snap=end("林北",title)
        self.assertFalse(snap["questions"])
        self.apply(snap)
        after=timeline.timeline(1)
        self.assertEqual(after["handovers"],before["handovers"])
        self.assertEqual(len(after["handovers"]),2)
        nodes={e["title"]:e["id"] for e in after["events"]}
        self.assertFalse(assist.lookup(1,"银钥匙",[],focus_event=nodes[title]))
        self.assertIn("银钥匙 · 持有人 = 林北",str(assist.lookup(1,"银钥匙",[],focus_event=nodes["桥上相逢"])))
        for line,where in (("北线",title),("南线","林楠拿着金钥匙开了锁")):
            req=assist.Request(mode="查询",view="line",text="之前发生过什么？",
                storyline_id=next(r["id"] for r in after["storylines"] if r["name"]==line),focus_event=nodes[where],
                timeline_revision=after["revision"],knowledge_revision=after["knowledge_revision"])
            with patch.object(assist,"structured_task",return_value=assist.SearchTerms(terms=[])):
                self.assertEqual(sum("交接依据" in s for s in assist.assist(1,req,self.http)["sources"]),2)

    def test_two_periods_in_one_message_preserve_grant_and_gap(self):
        self.apply(self.send("建立西线，白棋在西线，有玉佩。西线依次经过进山、宿营、下山。",
            lines=[dict(name="西线",people=["白棋"],events=["进山","宿营","下山"])],
            holdings=[dict(item="玉佩",person="白棋")]))
        def claim(op, title):
            return dict(section="世界观",subject="玉佩",attribute="持有人",value="白棋",start=title,
                        previous=["白棋"] if op=="end" else [],operation=op,evidence="白棋")
        for text in ("白棋在进山时没有遗失玉佩。","如果白棋在进山时遗失玉佩呢？"):
            denied=self.send(text,facts=[claim("end","进山")])
            self.assertFalse(denied["items"])
        text="白棋进山时弄丢玉佩，下山时又拾回玉佩。"
        # Planning order is irrelevant.
        pending=self.send(text,facts=[claim("add","下山"),claim("end","进山")])
        self.assertFalse(pending["questions"])
        rows={r["operation"]:r for r in pending["items"]}
        self.assertEqual(rows["add"]["visibility"],"西线")
        self.assertIn(rows["end"]["id"],rows["add"]["depends_on"])
        self.rejects(self.prepare,pending,[rows["add"]["id"]])
        self.apply(pending)
        facts=settings.list_settings(1,"世界观")
        self.assertEqual(len(facts),2)
        self.assertEqual(facts[0]["holder_id"],facts[1]["holder_id"])
        self.assertEqual(facts[0]["storyline_ids"],facts[1]["storyline_ids"])
        self.assertFalse(assist.lookup(1,"玉佩",[],focus_event=timeline.timeline(1)["events"][2]["id"]))

    def test_transition_changes_only_the_requested_attribute(self):
        a,b,c,d=self.setup_book()
        self.apply(self.send("林岚的佩兵是长刀，林岚持有长刀。",facts=[fact("佩兵","长刀")],
                             holdings=[dict(item="长刀",person="林岚")]))
        for verb in ("更换为","换成","调整为"):
            text=f"从开课起林岚的佩兵由长刀{verb}短剑。"
            pending=self.send(text,facts=[dict(fact("佩兵","短剑",operation="transition",
                previous=["长刀"],start="开课"),evidence=text)])
            self.assertFalse(pending["questions"])
            row,=pending["items"]
            self.assertNotIn("转职",row["group_id"])
            self.assertIn("佩兵",row["group_id"])
        self.apply(pending)
        for pos in (a,b,c,d):
            held=assist.lookup(1,"林岚",[],focus_event=pos)
            self.assertIn("长刀 · 持有人 = 林岚",str(held))
            self.assertEqual([s.split(" = ")[1] for s in held if " · 佩兵 = " in s],
                             ["长刀" if pos==a else "短剑"])
        self.assertFalse(timeline.timeline(1)["handovers"])

    def test_invalid_selection_not_authorized_and_receipt_replays_after_restart(self):
        snap=self.send("林岚爱好游泳和爬山",facts=[fact("爱好","游泳"),fact("爱好","爬山")])
        body=self.prepare(snap)
        tampered=body.model_copy(update={"selected_item_ids":body.selected_item_ids[:1]})
        self.rejects(dp.submit,1,snap["task_id"],"once",tampered,self.http)
        with closing(database.get_connection()) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM dialogue_submissions").fetchone()[0],0)
        with patch("backend.app.review._key",b"restart"):
            self.rejects(dp.submit,1,snap["task_id"],"once",body,self.http)
        receipt=dp.submit(1,snap["task_id"],"once",body,self.http)
        with patch("backend.app.review._key",b"restart"):
            self.assertEqual(receipt,dp.submit(1,snap["task_id"],"once",body,self.http))
            self.rejects(dp.submit,1,snap["task_id"],"once",tampered,self.http)
        self.assertEqual(len(settings.list_settings(1)),2)

    def test_swap_rollback_and_replay(self):
        snap=self.send(TEXT,turn="t1",**DRAFT)
        self.assertEqual(self.send(TEXT,turn="t1",**DRAFT)["revision"],1)
        self.rejects(self.send,"不同",turn="t1")
        self.assertEqual(len(snap["items"]),13)
        self.rejects(self.prepare,snap,[r["id"] for r in snap["items"][:-1]])
        body=self.prepare(snap)
        real=settings.save_grants
        def fault(conn,pid,sid,row):
            real(conn,pid,sid,row)
            if row["subject"]=="银钥匙" and row.get("handover") and conn.execute("PRAGMA database_list").fetchone()[2]:
                raise sqlite3.OperationalError("injected")
        with patch.object(settings,"save_grants",side_effect=fault),self.assertRaises(HTTPException) as e:
            dp.submit(1,snap["task_id"],"retry",body,self.http)
        self.assertEqual(e.exception.status_code,503)
        self.assertEqual(timeline.timeline(1)["events"],[])
        with patch("backend.app.review._key",b"restart"):
            dp.submit(1,snap["task_id"],"retry",body,self.http)
        line=timeline.timeline(1)
        self.assertEqual([len(line[k]) for k in ("events","edges","handovers")],[5,4,2])

    def test_one_citation_can_support_an_independent_fact_and_grouped_changes(self):
        text=TEXT+"。林北喜欢唱歌。"
        for count in (1,2):
            entries=[dict(t,items=["金钥匙","银钥匙"]) for t in DRAFT["transfers"][:count]]
            pending=self.send(text,**{**DRAFT,"transfers":entries},facts=[
                dict(fact("爱好","唱歌"),subject="林北",evidence=text)])
            self.assertEqual(len([i for i in pending["items"] if i["giver"]]),0 if count==1 else 2)
            self.assertEqual(bool(pending["questions"]),count==1)
            independent,=[i for i in pending["items"] if i["attribute"]=="爱好"]
            self.assertFalse(independent["group_id"])
            self.prepare(pending,[independent["id"]])
        self.assertFalse(settings.list_settings(1))

    def test_replanning_cannot_split_an_atomic_group(self):
        original=self.send(TEXT,**DRAFT)
        movements=[r["id"] for r in original["items"] if r["giver"]]
        self.assertEqual(len(movements),2)
        pending=self.send("这项先放着。",original,defer=movements[:1])
        self.assertFalse([r for r in pending["items"] if r["giver"] and r["status"]=="ready"])
        others=[r["id"] for r in pending["items"] if r["status"]=="ready"]
        self.prepare(pending,others)
        self.rejects(self.prepare,pending,others+movements[1:])
        removed=self.send("取消这条。",pending,withdraw=movements[:1])
        self.assertFalse([r for r in removed["items"] if r["giver"]])
        self.assertFalse(timeline.timeline(1)["handovers"])

    def test_author_conversation_separates_current_facts_from_historical_evidence(self):
        self.apply(self.send(TEXT,**DRAFT))
        self.plan.return_value=dm.Proposal(primary_task="查询",reply="仅查询",read_only=True),[]
        board=timeline.timeline(1)
        for title,expected in (("林北到终点后门就开了",2),("北线起点",0)):
            pos=next(n["id"] for n in board["events"] if n["title"]==title)
            result=assist.assist(1,assist.Request(**self.ctx,text="林北曾经有什么，现在有什么？",
                                 turn_id=uuid4().hex,focus_event=pos),self.http)
            payload=self.plan.call_args.args[-1]
            self.assertEqual(sum("交接依据" in r for r in result["sources"]),expected)
            self.assertEqual(payload.get("回查依据（与当前状态分列）",[]),result["sources"])
            self.assertFalse(result["items"])
            if expected:
                self.assertFalse(any(row[2:5]==["金钥匙","持有人","林北"] for row in payload["正史"]))

    def test_same_name_and_unresolved_holder(self):
        first=self.send("新建两位同名人物，都叫陆遥，一位是医师，另一位是船长。",
                        facts=[dict(fact("职业",v),subject="陆遥") for v in ["医师","船长"]])
        self.apply(first)
        self.assertEqual(len({r["entity_id"] for r in settings.list_settings(1)}),2)
        response=self.send("陆遥有一把短刀，海州是港城。",holdings=[dict(item="短刀",person="陆遥")],
             facts=[dict(section="世界观",subject="海州",attribute="类型",value="港城",evidence="海州是港城")])
        self.assertIn("医师还是船长",response["questions"][0]["text"])
        reply=self.send("是船长那位。短刀这条先不记了。",response)
        self.assertEqual([r["subject"] for r in reply["items"]],["海州"])
        self.apply(reply)
        self.assertEqual([r["subject"] for r in settings.list_settings(1,"世界观")],["海州"])

    def test_unresolved_time_cannot_widen(self):
        _,_,_,d=self.setup_book()
        f=dict(subject="海州",attribute="通行条件",value="只允许白天通行",section="世界观",evidence="海州只允许白天通行")
        first=self.send("从那次停航起，海州只允许白天通行。",facts=[f])
        self.assertFalse(first["items"])
        self.assertTrue(first["questions"])
        answer=self.send("我说的是秋祭，不要另建事件。",first,facts=[f])
        self.apply(answer)
        self.assertEqual(settings.list_settings(1,"世界观")[0]["start_event"],d)

    def test_clarification_replaces_stale_time_hint(self):
        _,_,_,d=self.setup_book()
        text="从那次停航起，海州只允许白天通行。"
        f=dict(subject="海州",attribute="通行条件",value="只允许白天通行",section="世界观",
               evidence=text,start="那次停航",qualifier="从那次停航起")
        for facts in ([f],[]):
            first=self.send(text,facts=[f],questions=["那次停航是哪个事件？"])
            self.assertFalse(first["items"])
            self.assertEqual(len(first["questions"]),1)
            interlude=self.send("我说的是秋祭，但先只查不记录。",first,read_only=True)
            self.assertEqual(interlude["questions"],first["questions"])
            self.assertFalse(interlude["items"])
            answer=self.send("我说的是秋祭，不要另建事件。",interlude,facts=facts,
                             read_only=not facts,questions=["秋祭是起点吗？"])
            self.assertFalse(answer["questions"])
            self.assertEqual([(r["value"],r["start"]) for r in answer["items"]],[("只允许白天通行","秋祭")])
        self.apply(answer)
        self.assertEqual(settings.list_settings(1,"世界观")[0]["start_event"],d)

    def test_temporal_qualifier_includes_full_value(self):
        self.setup_book()
        f=dict(subject="海州",attribute="通行条件",value="白天通行",section="世界观",
               evidence="海州只允许白天通行",qualifier="只允许白天通行")
        pending=self.send("从那次停航起，海州只允许白天通行。",facts=[f])
        answer=self.send("我说的是秋祭，不要另建事件。",pending,read_only=True)
        self.assertEqual([(r["value"],r["start"]) for r in answer["items"]],[("只允许白天通行","秋祭")])

    def test_point_holder_and_independent_testimony(self):
        first=self.send("新建北线，林北和林楠在北线。添加事件盘点，盘点时金钥匙由林北持有。",
            lines=[dict(name="北线",people=["林北","林楠"],events=["盘点"])],
            holdings=[dict(item="金钥匙",person="林北")],facts=[
              dict(section="人物",subject="林北",attribute="持有物品",value="盘点时金钥匙",
                   evidence="盘点时金钥匙由林北持有",start="盘点")])
        self.assertEqual(len(first["items"]),5)
        self.assertEqual(first["items"][-1]["range"],"仅 盘点")
        self.apply(first)
        start,event=timeline.timeline(1)["events"]
        self.assertNotIn("金钥匙",str(assist.lookup(1,"金钥匙",[],focus_event=start["id"])))
        statement="盘点时另有一份口供称金钥匙在林楠手里"
        second=self.send(statement+"。请把口供与原记载都保留，没有发生交接。",
            holdings=[dict(item="金钥匙",person="林楠")],
            transfers=[dict(item="金钥匙",giver="林北",receiver="林楠",event="盘点")])
        self.assertEqual([(r["attribute"],r["visibility"]) for r in second["items"]],[("持有说法","仅作者")])
        self.apply(second)
        self.assertEqual(timeline.timeline(1)["handovers"],[])
        facts=settings.list_settings(1,"世界观")
        self.assertEqual([(f["value"],f["start_event"],f["end_event"],f["version"]) for f in facts],
             [("林北",event["id"],event["id"],1),(statement,event["id"],event["id"],1)])
        self.assertNotEqual(facts[0]["input_id"],facts[1]["input_id"])
        self.assertIsNone(facts[1]["holder_id"])

    def test_overlap_override_and_end(self):
        a,b,c,d=self.setup_book()
        self.apply(self.send("林岚从抵达到运粮前做巡查员，从开课到秋祭前兼任教员。",facts=[
            fact("职业","巡查员",start="抵达",end="运粮"),fact("职业","教员",start="开课",end="秋祭")]))
        self.apply(self.send("林岚在开课当日临时代替医师做老师。",facts=[
            fact("职业","老师",previous=["医师"],operation="override",start="开课",end="开课")]))
        for pos,expected in [(a,{"医师","巡查员"}),(b,{"老师","巡查员","教员"}),(c,{"医师","教员"}),(d,{"医师"})]:
            self.assertEqual({s.split(" = ")[1] for s in assist.lookup(1,"林岚",[],focus_event=pos)
                              if "职业 =" in s},expected)
        self.apply(self.send("林岚从运粮起不再游泳",facts=[fact("爱好","游泳",operation="end",start="运粮")]))
        self.assertIn("游泳",str(assist.lookup(1,"林岚",[],focus_event=b)))
        self.assertNotIn("游泳",str(assist.lookup(1,"林岚",[],focus_event=c)))

    def test_protocol_offsets_use_value_inside_evidence(self):
        text="我把林岚职业写错了，林岚一直是药师。备注中也写了林岚是药师。"
        snap=self.send(text,facts=[dict(fact("职业","药师"),evidence="林岚一直是药师")])
        with closing(database.get_connection()) as db:
            saved=json.loads(db.execute("SELECT snapshot FROM dialogue_turns WHERE task_id=?",(snap["task_id"],)).fetchone()[0])
        verifier=runpy.run_path(str(Path(__file__).parents[2]/"docs/protocols/extraction-v1/verify.py"))
        for batch in saved["trace"]["extraction"]:
            fixture=verifier["Fixture"](source=text,plan=batch["plan"],execution=batch["execution"])
            verifier["check"](fixture)

    def test_over_thirty_and_no_truncation(self):
        values=[f"技能{i:02d}" for i in range(35)]
        snap=self.send("林岚会"+"、".join(values),facts=[fact("技能",v) for v in values])
        self.assertEqual(len(snap["items"]),35)
        verifier=runpy.run_path(str(Path(__file__).parents[2]/"docs/protocols/extraction-v1/verify.py"))
        with closing(database.get_connection()) as db:
            saved=json.loads(db.execute("SELECT snapshot FROM dialogue_turns").fetchone()[0])
        batches=saved["trace"]["extraction"]
        self.assertGreater(len(batches),1)
        for batch in batches:
            fixture=verifier["Fixture"](source=saved["text"],plan=batch["plan"],execution=batch["execution"])
            verifier["check"](fixture)
        self.apply(snap)
        self.assertEqual(len(assist.lookup(1,"林岚",[])),35)

    def test_scope_and_earlier_time_model_input(self):
        a,b,_,_=self.setup_book()
        self.apply(self.send("林岚从开课起爱好骑射",facts=[fact("爱好","骑射",start="开课")]))
        with closing(database.get_connection()) as db,db:
            db.execute("INSERT INTO projects(name,created_at,updated_at) VALUES('另一部','','')")
        task=self.send("林岚当老师。",questions=["兼职还是转职？"])
        ctx=dict(self.ctx,task_id=task["task_id"],base_revision=1,text="他是伪装的",turn_id="t")
        self.plan.reset_mock()
        for project,change in ((2,{}),(1,dict(thread_id="another")),(1,dict(focus_event=b)),
                               (1,dict(provider="Ollama")),(1,dict(view="line",focus_event=b))):
            self.rejects(assist.assist,project,assist.Request(**{**ctx,**change}),self.http)
        self.plan.assert_not_called()
        self.plan.return_value=dm.Proposal(primary_task="查询",reply="无",read_only=True),[]
        assist.assist(1,assist.Request(**self.ctx,text="爱好呢",turn_id="start",focus_event=a),self.http)
        payload=self.plan.call_args.args[-1]
        self.assertNotIn("骑射",str(payload))
        self.assertNotIn("老师",str(payload))
        self.assertIn("游泳",str(payload))
        self.assertEqual(payload["待定"],[])

    def test_task_restore_rejects_unsigned_changes_and_replays_receipt(self):
        accepted=self.send("林岚爱好游泳",facts=[fact("爱好","游泳")])
        signed=self.prepare(accepted)
        receipt=dp.submit(1,accepted["task_id"],"saved",signed,self.http)
        new=self.send("林岚爱好爬山",facts=[fact("爱好","爬山")])
        old=self.prepare(new)
        name=storage.manual_backup(self.http)["name"]
        self.apply(new)
        storage.restore(storage.Restore(name=name,confirm="恢复全部作品"),self.http)
        self.assertEqual(receipt,dp.submit(1,accepted["task_id"],"saved",signed,self.http))
        restored=dp.recover(1,new["task_id"],http=self.http,**self.ctx)
        self.assertTrue(restored["stale"])
        self.rejects(dp.submit,1,new["task_id"],"outdated",old,self.http)
        self.assertEqual([f["value"] for f in settings.list_settings(1)],["游泳"])

    def test_slow_response_cannot_reactivate_cancelled_task(self):
        active=self.send("林岚爱好游泳",facts=[fact("爱好","游泳")])
        def late(*args):
            dp.cancel(1,active["task_id"],dp.Context(**self.ctx,revision=1),self.http)
            return dm.Proposal(primary_task="录入",reply="迟到",facts=[fact("爱好","爬山")]),[]
        self.plan.side_effect=late
        self.rejects(self.send,"林岚爱好爬山",active)
        self.assertEqual(dp.recover(1,active["task_id"],http=self.http,**self.ctx)["status"],"cancelled")
        self.assertEqual(settings.list_settings(1),[])

    def test_cancel_and_stale(self):
        snap=self.send("林岚是医师",facts=[fact("职业","医师")])
        body=self.prepare(snap)
        self.assertEqual(dp.cancel(1,snap["task_id"],dp.Context(**self.ctx,revision=1),self.http)["status"],"cancelled")
        self.rejects(dp.submit,1,snap["task_id"],"cancel",body,self.http)
        self.rejects(self.send,"伪装",snap)
        snap=self.send("林岚是老师",facts=[fact("职业","老师")])
        body=self.prepare(snap)
        self.apply(self.send("林岚是药师",facts=[fact("职业","药师")]))
        self.rejects(dp.submit,1,snap["task_id"],"late",body,self.http)


class MixedIntentTests(TestCase):
    def test_explicit_path_uses_structure_not_a_compass_direction(self):
        for line in ("北线","航线","钟楼支线"):
            text=f"请建立{line}，人物叫顾舟。{line}的节点依次是出发、渡河、停泊、返程。"
            self.assertTrue(dm.explicit_path(text))
            self.assertFalse(dm.explicit_path("只讨论，"+text))
        self.assertFalse(dm.explicit_path("请设置顾舟的发际线。"))
        self.assertFalse(dm.explicit_path("如果建立航线，设置节点会怎样？"))

    def test_recheck_conflicting_story_time_and_edit_operation(self):
        text="从冬至起白棋的巡查职责告一段落。"
        body=assist.Request(provider="DeepSeek",model="test",text=text)
        def mistaken():
            return dm.Proposal(primary_task="录入",reply="拟撤销",facts=[
                dict(subject="白棋",section="人物",attribute="职责",value="巡查",start="冬至",
                     operation="retract",previous=["巡查"],evidence=text)])
        for result,expected in [("end",["end"]),("clarify",[])]:
            with (patch.dict("os.environ",{"NOVELSTUDIO_OLLAMA_MODEL":""}),patch.object(
                    dm,"invoke",side_effect=[mistaken(),Mock(operations=[result])]) as invoke):
                proposal,_=dm.propose(body,Mock(),{"本次作者原文":text})
                self.assertEqual(invoke.call_count,2)
                self.assertEqual([f.operation for f in proposal.facts],expected)
                self.assertEqual(bool(proposal.questions),not expected)
                self.assertTrue(all(c.args[0] is body for c in invoke.call_args_list))
                self.assertNotIn("撤销",proposal.reply)

    def test_no_implicit_model_switch_and_missing_units_are_reported(self):
        request=assist.Request(provider="Ollama",text="林岚是医师")
        with patch.object(dm,"structured_task",side_effect=HTTPException(503,"未配置")),patch.object(dm,"chat") as cloud:
            with self.assertRaises(HTTPException):
                dm.propose(request,Mock(),{})
            cloud.assert_not_called()
        request.provider="DeepSeek"
        with patch.object(dm,"chat",side_effect=HTTPException(504,"超时")),patch.object(dm,"structured_task") as local:
            with self.assertRaises(HTTPException):
                dm.propose(request,Mock(),{})
            local.assert_not_called()
        literal=dm.Proposal(primary_task="录入",reply="草稿",facts=[fact("职业","医师")])
        with patch.dict("os.environ",{"NOVELSTUDIO_OLLAMA_MODEL":"test"}),patch.object(
                dm,"invoke",return_value=literal),patch.object(dm,"structured_task",return_value=dm.Extraction(results=[])):
            plan,notices=dm.propose(request,Mock(),{})
            self.assertIn("差异","".join(notices))
            self.assertEqual(plan.facts[0].evidence,"医师")

    def test_review_keeps_declarations_but_not_hypothetical_scene(self):
        body=assist.Request(provider="DeepSeek",model="test",mode="审查",
                   text="补充全局设定，林岚怕火，海州禁止明火。帮我审查火把巡夜是否合理。")
        review=dm.Proposal(primary_task="审查",reply="审查",read_only=True)
        retry=dm.Proposal(primary_task="录入",reply="待定",facts=[
            dict(fact("恐惧","火"),evidence="林岚怕火"),
            dict(section="世界观",subject="海州",attribute="禁令",value="禁止明火",evidence="海州禁止明火"),
            dict(section="剧情",subject="巡夜",attribute="工具",value="火把",evidence="火把巡夜")])
        with patch.dict("os.environ",{"NOVELSTUDIO_OLLAMA_MODEL":""}),patch.object(dm,"invoke",side_effect=[review,retry]) as invoke:
            plan,_=dm.propose(body,Mock(),{})
            self.assertEqual(invoke.call_args.args[-1]["本次作者原文"],"林岚怕火，海州禁止明火")
            self.assertFalse(plan.read_only)
            self.assertEqual([f.section for f in plan.facts],["人物","世界观"])
        body.text+="不要记录。"
        with patch.object(dm,"invoke",return_value=dm.Proposal(primary_task="审查",reply="审查",read_only=True)) as invoke:
            plan,_=dm.propose(body,Mock(),{})
            invoke.assert_called_once()
            self.assertTrue(plan.read_only)
