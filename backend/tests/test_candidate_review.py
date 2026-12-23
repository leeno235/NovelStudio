from contextlib import closing
from unittest.mock import patch
import tempfile
import unittest
from pathlib import Path

from fastapi import HTTPException

from backend.app import database, settings as s
from backend.app.setting_ai import ExtractedSetting, ExtractionResult
from backend.app.timeline import add_event, Event, timeline


class ReviewTests(unittest.TestCase):
    def setUp(self):
        literal=patch("backend.app.grounding.is_literal",return_value=True)
        literal.start()
        self.addCleanup(literal.stop)
        folder=tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        db=patch.object(database,"DB_PATH",Path(folder.name)/"project.db")
        db.start()
        self.addCleanup(db.stop)
        from backend.app.main import init_database
        init_database()
        with closing(database.get_connection()) as c,c:
            c.executemany("INSERT INTO projects(name,created_at,updated_at) VALUES(?,'','')",[("作品",),("其他",)])
            c.executemany("INSERT INTO entities(project_id,section,name) VALUES(?,?,?)",
                          [(1,"人物","江遥"),(1,"世界观","白塔城"),(2,"人物","江遥")])
        self.event("启程")
        self.event("北港巡航")
        self.event("南港交接")

    def event(self,name):
        add_event(1,Event(title=name,revision=timeline(1)["revision"]))

    def source(self,text,section="剧情"):
        return s.save_setting_input(1,s.SettingInput(original_text=text,section=section,focus_event=1))["id"]

    def extract(self,source,*items,redo=None):
        responses=[ExtractionResult(candidates=[item]) for item in items]
        with patch.object(s,"extract_settings",side_effect=responses):
            return s.extract_setting_input(1,source,s.ExtractionHints(redo=redo))["candidates"]

    def accept(self,row,key="once"):
        node=row["suggested_event"]
        return s.confirm_setting_changes(1,key,s.review_candidate(1,row,start_event=node,end_event=node))

    def test_split_across_sections_and_times(self):
        src=self.source("记录江遥在巡航时情绪低落，白塔城在交接时禁止通行")
        person,town=self.extract(src,ExtractedSetting(attribute="心理状态",value="情绪低落"),
                                   ExtractedSetting(subject="白塔城",attribute="通行规则",value="禁止通行"))
        self.assertEqual([(r["target_section"],r["suggested_event"]) for r in (person,town)],
                         [("人物",2),("世界观",3)])
        self.assertEqual(person["subject"],"江遥")
        self.assertEqual(len(person["entities"]),1)
        self.accept(person)
        self.accept(town,"two")
        self.assertEqual(s.list_settings(1)[0]["entity_id"],1)
        self.assertEqual(s.list_settings(1,"世界观")[0]["entity_id"],2)
        self.assertEqual(s.list_settings(1,"剧情"),[])
        self.assertEqual(s.list_settings(2),[])

    def test_ambiguous_time_and_negation(self):
        self.event("东港巡航")
        for text in ("江遥在巡航时疲惫","江遥在无人岛时疲惫","江遥没有疲惫"):
            row=self.extract(self.source(text),ExtractedSetting(subject="江遥",attribute="状态",value="疲惫"))[0]
            self.assertTrue(row["clarification"])
            self.assertIsNone(row["suggested_event"])
            with self.assertRaises(HTTPException):
                self.accept(row)

    def test_revision_is_a_new_candidate_not_an_accepted_fact(self):
        src=self.source("请记录新的站点")
        old=self.extract(src,ExtractedSetting(attribute="事件",value="新的站点"))[0]
        fix=s.Correction(section="人物",subject="江遥",attribute="所在地",value="驿站")
        with self.assertRaises(HTTPException):
            s.correct_candidate(2,old["id"],fix)
        s.correct_candidate(1,old["id"],fix)
        row=s.read_setting_input(1,src)["candidates"][0]
        self.assertEqual(row["corrects"],old["id"])
        self.assertEqual(s.list_settings(1),[])
        with self.assertRaises(HTTPException):
            self.accept(old)
        with self.assertRaises(HTTPException):
            self.extract(src,redo=[row["id"]])
        self.accept(row)
        self.assertEqual(s.list_settings(1)[0]["value"],"驿站")
        with self.assertRaises(HTTPException):
            s.correct_candidate(1,row["id"],fix)

    def test_redo_and_stale_input(self):
        src=self.source("请添加江遥在交接时的身份是联络人")
        fragment=ExtractedSetting(attribute="主体",value="江遥")
        with patch("backend.app.grounding.classify",return_value="未分类"):
            old=self.extract(src,fragment)[0]
        item=ExtractedSetting(subject="江遥",attribute="身份",value="联络人")
        row=self.extract(src,item,redo=[old["id"]])[0]
        self.assertEqual(row["suggested_event"],3)
        with self.assertRaises(HTTPException):
            self.extract(src,item,redo=[old["id"]])
        with self.assertRaises(HTTPException):
            self.accept(old)

    def test_duplicate_name_needs_author(self):
        with closing(database.get_connection()) as c,c:
            c.execute("INSERT INTO entities(project_id,section,name) VALUES(1,'人物','江遥')")
        row=self.extract(self.source("江遥在巡航时疲惫"),ExtractedSetting(subject="江遥",attribute="状态",value="疲惫"))[0]
        self.assertEqual(len(row["entities"]),2)
        with self.assertRaises(HTTPException):
            self.accept(row)

    def test_empty_prose_not_promoted(self):
        with patch.object(s,"extract_settings",return_value=ExtractionResult(candidates=[])):
            data=s.extract_setting_input(1,self.source("江遥看上去像片云。","正文"))
        self.assertEqual(data["candidates"],[])
