import json
import unittest
from unittest.mock import Mock, patch

from fastapi import HTTPException
from pydantic import ValidationError

from backend.app import assist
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
