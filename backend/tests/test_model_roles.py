import json
import unittest
from unittest.mock import Mock, patch

from fastapi import HTTPException
from pydantic import ValidationError

from backend.app import assist, chat as transport, dialogue_model as dm
from backend.app.chat import Chat


class ModelRoles(unittest.TestCase):
    def setUp(self):
        self.http = Mock(headers={})
        db = Mock()
        db.execute.return_value.fetchone.return_value = {"name": "测试作品", "description": ""}
        for name, value in [
            ("get_connection", Mock(return_value=db)), ("time_context",Mock(return_value="")),
            ("structured_task", Mock(return_value=assist.SearchTerms(terms=[]))),
            ("chat", Mock()), ("lookup", Mock()),
        ]:
            replacement = patch.object(assist, name, value)
            setattr(self, name, replacement.start())
            self.addCleanup(replacement.stop)

    def test_writer_voice_does_not_rewrite_internal_plans_or_quoted_text(self):
        question="照原文抄写这句带编号的台词。"
        request=Chat(provider="DeepSeek",model="test",messages=[dict(role="user",content=question)])
        with patch.object(transport,"read_key",return_value="unused"), patch.object(transport,"HTTPSConnection") as http:
            client=http.return_value
            response=client.getresponse.return_value
            response.status=200
            response.read.return_value=json.dumps({"choices":[{"message":{"content":"编号 #15，出列。"}}]}).encode()
            answer=transport.author_chat(request,self.http)
            self.assertEqual(answer["content"],"编号 #15，出列。")
            system,user=json.loads(client.request.call_args.args[2])["messages"]
            self.assertEqual(system,{"role":"system","content":transport.AUTHOR_VOICE})
            self.assertEqual(user["content"],question)
            transport.chat(request,self.http)
            self.assertEqual(json.loads(client.request.call_args.args[2])["messages"],[user])
        self.assertIn(transport.AUTHOR_VOICE,dm.INSTRUCTIONS)
        self.assertIn("cited_rows",dm.INSTRUCTIONS)

    def test_planner_sends_fixed_rules_separately_from_the_writers_material(self):
        body=assist.Request(provider="DeepSeek",model="test",text="复核编号的来源。")
        data={"本次作者原文":body.text,"正史":[["档案8","人物","杜衡","专长","航海","全局"]]}
        with patch.object(dm,"chat",return_value={"content":'{"primary_task":"查询","reply":"已核对。"}'}) as send:
            dm.invoke(body,self.http,dm.Proposal,dm.INSTRUCTIONS,data)
            dm.assess(body,self.http,data)
        self.assertEqual(send.call_count,2)
        for sent in send.call_args_list:
            rules=sent.kwargs["system"]
            self.assertIn(transport.AUTHOR_VOICE,rules)
            self.assertIn("命题编号",rules)
            self.assertNotIn(body.text,rules)
            self.assertNotIn("杜衡",rules)
            user,=sent.args[0].messages
            self.assertEqual(user.role,"user")
            self.assertEqual(json.loads(user.content),data)

    def test_review_uses_cloud_and_two_local_followups(self):
        plan = {"task":"审查","section":"人物","terms":["林岚"],"focus":"核对时间和动机"}
        self.chat.side_effect = [
            {"content":json.dumps(plan)}, {"content":'{"terms":["医院"]}'},
            {"content":'{"terms":["档案室"]}'}, {"content":"线上最终报告"},
        ]
        self.lookup.side_effect = [["[人物 实体#1 命题#2 v1 原文#3] 林岚 · 职业 = 医生"],
                                   ["医院资料"],["档案室资料"]]
        result = assist.assist(8, assist.Request(provider="DeepSeek",model="test",
                               text="林岚的职业是教师。请检查她的动机。"),self.http)
        self.assertEqual(result["report"],"线上最终报告")
        self.assertEqual(len(result["sources"]),3)
        self.assertEqual(self.chat.call_count,4)
        self.assertTrue(all(call.args[0].provider=="DeepSeek" for call in self.chat.call_args_list))
        self.assertTrue(all(call.args[0] is assist.SearchTerms for call in self.structured_task.call_args_list))
        self.assertTrue(all(call.args[0]==8 for call in self.lookup.call_args_list))
        final = self.chat.call_args.args[0].messages[0].content
        self.assertIn(transport.AUTHOR_VOICE,final)
        self.assertNotIn("摘句、命题编号",final)
        for term in ["字面值不同","医院资料","档案室资料"]:
            self.assertIn(term,final)

    def test_no_local_review_or_chat(self):
        with self.assertRaises(HTTPException):
            assist.assist(8,assist.Request(text="检查",mode="审查"),self.http)
        with self.assertRaises(ValidationError):
            Chat(provider="Ollama",model="qwen2.5:3b",messages=[{"role":"user","content":"检查"}])
        self.structured_task.assert_not_called()
        self.chat.assert_not_called()

    def test_no_fallback_on_cloud_failure(self):
        self.chat.side_effect = HTTPException(502,"offline")
        with self.assertRaises(HTTPException):
            assist.assist(8,assist.Request(provider="OpenAI",model="test",text="审查"),self.http)
        self.structured_task.assert_not_called()

    def test_manual_extraction_and_lookup_stay_local(self):
        self.lookup.return_value=["资料"]
        for mode in ["查询","拆解"]:
            result = assist.assist(8,assist.Request(text="林岚",mode=mode,section="人物"),self.http)
            self.assertEqual(result["task"],mode)
        self.chat.assert_not_called()
