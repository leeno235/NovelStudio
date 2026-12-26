"""Isolated end-to-end author decisions using unrelated invented examples."""
from contextlib import closing
import json
from unittest.mock import Mock, patch
from uuid import uuid4

from backend.app import assist, database, dialogue_model as model, dialogue_plan as plan, settings
from backend.tests.test_time_review import Isolated


def fact(subject, attr, value, quote, **fields):
    return dict(section="剧情", subject=subject, attribute=attr, value=value, evidence=quote) | fields


class AuthorCheck(Isolated):
    def setUp(self):
        super().setUp()
        self.http=Mock(headers={})
        self.ctx=dict(thread_id="author",provider="DeepSeek",model="test",view="author")
        self.propose=self.enterContext(patch.object(model,"propose"))
        self.enterContext(patch.object(model,"assess",return_value=model.Assessment(reply="核对")))
        with closing(database.get_connection()) as conn,conn:
            conn.execute("INSERT INTO projects(name,created_at,updated_at) VALUES('演出','','')")
            conn.execute("INSERT INTO projects(name,created_at,updated_at) VALUES('另一个','','')")

    def send(self,text,facts,previous=None,mode="自动",**extras):
        self.propose.return_value=(model.Proposal(primary_task="录入",reply="核对",facts=facts,**extras),[])
        context=dict(task_id=previous["task_id"],base_revision=previous["revision"]) if previous else {}
        req=assist.Request(**self.ctx,**context,text=text,turn_id=uuid4().hex,mode=mode)
        return assist.assist(1,req,self.http)

    def preview(self,snap,ids=None):
        body=plan.Selection(**self.ctx,revision=snap["revision"],
            selected_item_ids=[row["id"] for row in snap["items"]] if ids is None else ids)
        result=plan.review(1,snap["task_id"],body,self.http)
        return plan.Confirmation(**body.model_dump(),review_ref=result["review_ref"])

    def save(self,snap,body):
        sid=uuid4().hex
        receipt=plan.submit(1,snap["task_id"],sid,body,self.http)
        self.assertEqual(receipt,plan.submit(1,snap["task_id"],sid,body,self.http))
        return receipt

    def test_title_is_not_evidence_and_each_claim_needs_its_own_decision(self):
        text="台上放映的是朝霞，幕后投出的却是灯影。"
        rows=[fact("放映片段","幕前","朝霞","台上放映的是朝霞"),
              fact("放映片段","幕后","灯影","幕后投出的却是灯影")]
        snap=self.send(text,rows)
        self.assertEqual(len(snap["items"]),2)
        for row in snap["items"]:
            self.assertEqual(row["review_fields"],["主体"])
            self.assertTrue(all(r["text"] in text for r in row["source_refs"]))
        a,b=[x["id"] for x in snap["items"]]
        body=self.preview(snap)
        for ids in ([],[a],[a,a],[a,"unknown"],[a,b,"extra"]):
            body.approved_interpretation_ids=ids
            self.rejects(self.save,snap,body)
        self.assertFalse(settings.list_settings(1,"剧情"))
        body.approved_interpretation_ids=[a,b]
        result=self.save(snap,body)
        self.assertTrue(all(r["review_fields"]==["主体"] for r in result["item_results"]))
        facts=settings.list_settings(1,"剧情")
        self.assertEqual({f["value"] for f in facts},{"朝霞","灯影"})
        self.assertEqual(len({f["entity_id"] for f in facts}),1)
        self.assertTrue(all(f["original_text"]==text and f["sources"] for f in facts))

    def test_shared_quote_outside_names_requires_review_without_guessing_who_is_meant(self):
        text="风铃、小丘和夏草都来了。两人一同出发。"
        snap=self.send(text,[fact(name,"行动","出发","两人一同出发",section="人物")
                             for name in ("风铃","夏草")])
        self.assertEqual([r["review_fields"] for r in snap["items"]],[["主体指代"]]*2)
        self.assertTrue(all(r["review_context"]==text for r in snap["items"]))
        self.rejects(self.save,snap,self.preview(snap))
        self.assertFalse(settings.list_settings(1))

    def test_another_value_from_the_same_message_is_not_accepted_as_literal(self):
        snap=self.send("日记记的是晴，窗外却在下雨。",[fact("日记","天气","下雨","日记记的是晴")])
        self.assertEqual(snap["items"][0]["review_fields"],["取值"])
        self.rejects(self.save,snap,self.preview(snap))

    def test_a_summarized_title_does_not_hide_an_unresolved_time_in_the_cited_sentence(self):
        snap=self.send("从换班起，车站暂停检票。",[fact("车站异动","状态","暂停检票","车站暂停检票")])
        self.assertFalse(snap["items"])
        self.assertIn("换班",snap["blocked_facts"][0]["reason"])

    def test_missing_evidence_time_and_identity_cannot_be_approved(self):
        text="邮局仍未营业。"
        snap=self.send(text,[fact("邮局","状态","闭门","邮局尚未营业"),
                             fact("邮局","状态","闭门","邮局仍未营业",start="不存在"),
                             fact("邮局","状态","闭门","邮局仍未营业",identity="另一个"),
                             fact("陌生人","职务","主任","邮局仍未营业",section="人物")])
        self.assertFalse(snap["items"])
        self.assertTrue(snap["questions"])
        self.assertEqual(len(snap["blocked_facts"]),4)
        self.assertFalse(snap["blocked_facts"][0]["verified_quote"])
        self.rejects(self.preview,snap,["unknown"])
        self.assertFalse(settings.list_settings(1))

    def test_review_survives_recovery_then_can_be_dismissed_without_losing_siblings(self):
        text="钟声响了，街灯暗了。"
        snap=self.send(text,[fact("钟声","变化","鸣响","钟声响了"),fact("街灯","变化","暗了","街灯暗了")])
        a,b=snap["items"]
        self.assertEqual(a["review_fields"],["取值"])
        prior=self.preview(snap,[a["id"]])
        prior.approved_interpretation_ids=[a["id"]]
        abandon=plan.Dismiss(**self.ctx,revision=snap["revision"],item_id=a["id"])
        new=plan.dismiss(1,snap["task_id"],abandon,self.http)
        self.assertEqual([i["id"] for i in new["items"]],[b["id"]])
        self.rejects(self.save,snap,prior)
        self.save(new,self.preview(new))
        self.assertEqual([r["value"] for r in settings.list_settings(1,"剧情")],["暗了"])

    def test_supplement_is_additive_even_with_destructive_proposals_and_prior_candidate(self):
        old=self.send("渡轮停泊北岸",[fact("渡轮","停靠","北岸","渡轮停泊北岸")])
        self.save(old,self.preview(old))
        previous=self.send("渡轮颜色青灰",[fact("渡轮","颜色","青灰","渡轮颜色青灰")])
        pid=previous["items"][0]["id"]
        s=self.send("删除渡轮停靠北岸，另补渡轮可载十人。",
             [fact("渡轮","停靠","北岸","删除渡轮停靠北岸",operation="retract",previous=["北岸"]),
              fact("渡轮","载客","十人","渡轮可载十人")],previous,"补录",withdraw=[pid],
             lines=[dict(name="渡轮",people=[],events=["北岸"])])
        self.assertEqual([r["value"] for r in s["items"]],["青灰","十人"])
        self.assertEqual(s["supplement_ids"],[s["items"][1]["id"]])
        self.assertTrue(s["notices"])
        self.rejects(self.preview,s)
        self.save(s,self.preview(s,s["supplement_ids"]))
        self.assertEqual({f["value"] for f in settings.list_settings(1,"剧情")},{"十人","北岸"})
        updated=self.send("渡轮仍停靠北岸。",[fact("渡轮","停靠","北岸","渡轮仍停靠北岸")],mode="补录")
        self.assertEqual(updated["items"][0]["operation"],"add_source")
        self.save(updated,self.preview(updated))
        saved=[r for r in settings.list_settings(1,"剧情") if r["value"]=="北岸"]
        self.assertEqual(len(saved),1)
        self.assertEqual(len(saved[0]["sources"]),2)

    def test_partial_adoption_followed_by_supplement_keeps_prior_questions_and_adds_only_a_source(self):
        first=self.send("山谷有溪流和松林",[fact("山谷","景物",v,"山谷有溪流和松林") for v in ("溪流","松林")],
                        questions=["还有别的地点吗？"])
        self.save(first,self.preview(first,[first["items"][0]["id"]]))
        prior=plan.recover(1,first["task_id"],http=self.http,**self.ctx)
        snap=self.send("山谷另记有溪流。",[fact("山谷","景物","溪流","山谷另记有溪流")],prior,"补录")
        self.assertEqual(snap["questions"],prior["questions"])
        self.assertEqual([r["operation"] for r in snap["items"]],["add","add_source"])
        self.save(snap,self.preview(snap,snap["supplement_ids"]))
        self.assertEqual([(r["value"],len(r["sources"])) for r in settings.list_settings(1,"剧情")],[("溪流",2)])

    def test_query_same_approved_record_can_recover_several_fields_from_one_over_narrow_target(self):
        text="舞台揭幕时，报幕员是甲，执灯人是乙，布景是蓝天。散场时间未定。"
        snap=self.send(text,[fact("舞台揭幕",a,v,text) for a,v in [
            ("报幕员","甲"),("执灯人","乙"),("布景","蓝天"),("散场时间","未定")]])
        self.save(snap,self.preview(snap,[r["id"] for r in snap["items"][:3]]))
        request=assist.Request(provider="DeepSeek",model="test",view="author",mode="查询",
                               text="舞台揭幕，哪位主持，哪位打灯，几点散场？")
        def call(refs,req=request):
            def guide(payload,http):
                data=json.loads(payload.messages[0].content.split("\n",1)[1])
                fields=data.get("可选字段",[])
                self.assertNotIn("蓝天",str(fields))
                self.assertNotIn("散场时间",str(fields))
                ids=[f["ref"] for f in fields if f["attribute"] in ("报幕员","执灯人")]
                return dict(content=json.dumps(dict(task="查询",section="剧情",terms=[],focus="",
                    target=dict(intent="event",subject="舞台"),field_refs=ids if refs is None else refs)))
            with patch.object(assist,"chat",side_effect=guide),patch.object(assist,"structured_task",return_value=assist.SearchTerms(terms=[])):
                return assist.assist(1,req,self.http)["sources"]
        self.assertFalse(call([]))
        selected=call(None)
        self.assertEqual(len(selected),2)
        self.assertIn("执灯人 = 乙",str(selected))
        self.assertIn("报幕员 = 甲",str(selected))
        self.assertFalse(call(["f1","invalid"]))
        self.assertFalse(call(None,request.model_copy(update={"readonly":True})))
        self.assertFalse(call(None,request.model_copy(update={"text":"舞台上哪位打灯？"})))

    def test_field_refs_do_not_survive_a_change_or_cross_a_scope(self):
        first=self.send("航拍中云层浓厚",[fact("航拍","云层","浓厚","航拍中云层浓厚")])
        self.save(first,self.preview(first))
        request=assist.Request(mode="查询",text="航拍时天气如何？",provider="DeepSeek",view="author")
        with closing(database.get_connection()) as conn:
            offer=assist.NamedFields.offer(conn,1,request)
            self.assertIsNotNone(offer)
            for change in ({"view":"line"},{"readonly":True},{"focus_event":1},{"provider":"Ollama"}):
                self.assertIsNone(assist.NamedFields.offer(conn,1,request.model_copy(update=change)))
        choice=offer,offer.selection(["f1"])
        self.assertIsNone(offer.selection(["f1","f1"]))
        self.rejects(assist.lookup,2,request.text,[],named=choice)
        self.rejects(assist.lookup,1,request.text,[],focus_event=1,named=choice)
        other=self.send("航拍记录的是清晨",[fact("航拍","时段","清晨","航拍记录的是清晨")])
        self.save(other,self.preview(other))
        self.rejects(assist.lookup,1,request.text,[],named=choice)
        second=self.send("航拍是一种摄影手法",[fact("航拍","定义","摄影手法","航拍是一种摄影手法",section="世界观")])
        self.save(second,self.preview(second))
        with closing(database.get_connection()) as conn:
            self.assertIsNone(assist.NamedFields.offer(conn,1,request))

    def test_supplement_is_not_available_to_read_only_or_restricted_sessions(self):
        for change in ({"view":"line"},{"readonly":True},{"storyline_id":1},{"turn_id":None}):
            req=assist.Request(**{**self.ctx,"turn_id":"turn","text":"记录资料","mode":"补录",**change})
            self.rejects(assist.assist,1,req,self.http)
        self.propose.assert_not_called()

    def test_single_and_whole_attribute_deletion_do_not_remove_other_attributes(self):
        text="沙丘有风车、植被和岩石，天气晴。"
        snap=self.send(text,[fact("沙丘","景物",v,text) for v in ["风车","植被","岩石"]]+[fact("沙丘","天气","晴",text)])
        self.save(snap,self.preview(snap))
        def remove(scope,n):
            row=next(r for r in settings.list_settings(1,"剧情") if r["attribute"]=="景物")
            args=1,row["id"],row["version"],scope
            preview=settings.deletion_preview(*args)
            self.assertEqual(len(preview["items"]),n)
            result=settings.delete_setting(*args,preview["review_ref"],True)
            self.assertEqual(result["count"],n)
            self.rejects(settings.delete_setting,*args,preview["review_ref"],True)
        remove("value",1)
        remove("attribute",2)
        self.assertEqual([r["value"] for r in settings.list_settings(1,"剧情")],["晴"])

    def test_removal_approval_and_bulk_deletion_targets_are_version_bound(self):
        first=self.send("指针标有星和月",[fact("指针","图案",v,"指针标有星和月") for v in "星月"])
        self.save(first,self.preview(first))
        star,moon=settings.list_settings(1,"剧情")
        old=settings.deletion_preview(1,star["id"],star["version"],"attribute")
        self.assertEqual(len(old["items"]),2)
        self.rejects(settings.delete_setting,1,star["id"],star["version"])
        self.rejects(settings.delete_setting,1,star["id"],star["version"],"value",old["review_ref"],True)
        self.rejects(settings.delete_setting,2,star["id"],star["version"],"attribute",old["review_ref"],True)
        snap=self.send("撤销指针图案的月，这是误录。",[fact("指针","图案","月","撤销指针图案的月",
                         operation="retract",previous=["月"])])
        body=self.preview(snap)
        self.rejects(self.save,snap,body)
        body.approved_removal_ids=[snap["items"][0]["id"]]
        self.save(snap,body)
        self.assertEqual([r["value"] for r in settings.list_settings(1,"剧情")],["星"])
        self.rejects(settings.delete_setting,1,star["id"],star["version"],"attribute",old["review_ref"],True)
        new=settings.deletion_preview(1,star["id"],star["version"],"attribute")
        self.rejects(settings.delete_setting,1,star["id"],star["version"],"attribute",new["review_ref"],False)
        self.assertEqual(settings.delete_setting(1,star["id"],star["version"],"attribute",new["review_ref"],True)["count"],1)
        self.assertFalse(settings.list_settings(1,"剧情"))
