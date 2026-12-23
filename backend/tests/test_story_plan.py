"""Real submission machinery, fixture database and controlled planner responses."""
import json
from contextlib import closing
from unittest.mock import Mock, patch

from backend.app import assist, database, settings, story_plan, timeline
from backend.tests.test_time_review import Isolated

TEXT = ("帮我添加两条故事线，一条叫北线一条叫南线。然后北线人物林北，拥有一把金钥匙，"
        "南线叫林楠有银钥匙，他们一开始互相不认识，直到他们在桥上相逢，互相交换钥匙，"
        "然后林楠拿着金钥匙开了锁，林北到终点后门就开了")
DRAFT = {
    "lines":[{"name":"北线","people":["林北"],"events":["桥上相逢","林北到终点后门就开了"]},
             {"name":"南线","people":["林楠"],"events":["桥上相逢","林楠拿着金钥匙开了锁"]}],
    "relations":[{"a":"林北","b":"林楠","value":"互相不认识","until":"桥上相逢"}],
    "holdings":[{"item":"金钥匙","person":"林北"},{"item":"银钥匙","person":"林楠"}],
    "transfers":[{"item":"金钥匙","giver":"林北","receiver":"林楠","event":"桥上相逢"},
                 {"item":"银钥匙","giver":"林楠","receiver":"林北","event":"桥上相逢"}],
}


class StoryPlanTests(Isolated):
    def setUp(self):
        super().setUp()
        self.http=Mock(headers={})
        with closing(database.get_connection()) as db, db:
            db.executemany("INSERT INTO projects(name,created_at,updated_at) VALUES(?,'','')",[("甲",),("乙",)])
        self.cloud=self.enterContext(patch.object(assist, "chat"))

    def propose(self, text=TEXT, draft=DRAFT, **kwargs):
        result=dict(task="编排", section="剧情", terms=[], focus="", draft=draft)
        self.cloud.return_value={"content":json.dumps(result, ensure_ascii=False)}
        req=assist.Request(text=text,provider="DeepSeek",model="deepseek-chat",**kwargs)
        return assist.assist(1,req,self.http)["plan"]

    def counts(self):
        with closing(database.get_connection()) as db:
            return [db.execute("SELECT count(*) FROM "+table).fetchone()[0] for table in
                    ["entities","story_events","setting_inputs","setting_candidates","settings",
                     "setting_submissions","handovers","storylines"]]

    def test_one_prompt_one_confirmation(self):
        preview=self.propose()
        self.cloud.assert_called_once()
        self.assertEqual(self.counts(),[0]*8)
        body=story_plan.StoryPlan.model_validate_json(preview.model_dump_json())
        self.rejects(story_plan.confirm,2,body,self.http)
        bad=body.model_copy(deep=True)
        bad.entries[-1].value="林北改名"
        self.rejects(story_plan.confirm,1,bad,self.http)
        story_plan.confirm(1,body,self.http)
        self.rejects(story_plan.confirm,1,body,self.http)
        self.assertEqual(self.counts(),[7,5,3,11,11,11,2,2])
        state=timeline.timeline(1)
        self.assertEqual(len(state["people"]),2)
        self.assertEqual(len(state["members"]),2)
        self.assertEqual(len(state["edges"]),4)
        self.assertEqual(len([e for e in state["events"] if len(e["storyline_ids"])==2]),1)
        with closing(database.get_connection()) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM story_events WHERE source_id IS NOT NULL").fetchone()[0],3)
            self.assertEqual(db.execute("SELECT count(*) FROM setting_inputs WHERE original_text=?",(TEXT,)).fetchone()[0],3)
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(),[])
        for event in state["events"]:
            if len(event["storyline_ids"])!=1:
                continue
            north=event["title"].startswith(("北","林北"))
            before=event["title"].endswith("起点")
            keywords="金钥匙 银钥匙 持有人"
            scope=assist.LineScope(1,event["id"],event["storyline_ids"][0],state["revision"],state["knowledge_revision"])
            found=" ".join(assist.lookup(1,keywords,[],False,event["id"],scope))
            self.assertIn("金钥匙" if north==before else "银钥匙",found)
            self.assertNotIn("银钥匙" if north==before else "金钥匙",found)
            self.assertIn("林北" if north else "林楠",found)

    def test_collapse_only_an_immediate_encounter(self):
        import copy
        draft=copy.deepcopy(DRAFT)
        draft["lines"][0]["events"][0:1]=["在桥上相逢","互相交换钥匙"]
        draft["lines"][1]["events"][0:1]=["桥上相逢","交换钥匙"]
        for item in draft["transfers"]:
            item["event"]="交换钥匙"
        plan=self.propose(draft=draft)
        self.assertEqual([len(path.events) for path in plan.lines],[3,3])
        self.assertEqual({row.start for row in plan.entries if row.giver},{"桥上相逢"})
        for path in draft["lines"]:
            path["events"][0:2]=["桥上相逢","交换钥匙"]
        later=self.propose(TEXT.replace("互相交换","第二天互相交换"),draft)
        self.assertEqual([len(path.events) for path in later.lines],[4,4])
        self.assertEqual({row.start for row in later.entries if row.giver},{"交换钥匙"})
        self.assertEqual({row.end for row in later.entries if row.end and not row.node},{"桥上相逢"})

    def test_atomic_rollback_on_second_leg(self):
        preview=self.propose()
        original=settings.apply_submission
        def fail_last(db,pid,submission):
            if submission["id"].endswith("-10"):
                raise RuntimeError("second transfer failed")
            return original(db,pid,submission)
        with patch.object(settings,"apply_submission",side_effect=fail_last),self.assertRaises(RuntimeError):
            story_plan.confirm(1,preview,self.http)
        self.assertEqual(self.counts(),[0]*8)

    def test_same_event_aliases_are_independent_of_specific_actions(self):
        text=TEXT.replace("桥上相逢","渡口对暗号").replace("互相交换钥匙","当场递出信物")
        draft=json.loads(json.dumps(DRAFT,ensure_ascii=False).replace("桥上相逢","渡口对暗号"))
        draft["lines"][0]["events"][:1]=["在渡口对暗号","当场递出信物"]
        draft["lines"][1]["events"][:1]=["渡口对暗号","递出信物"]
        for entry in draft["transfers"]:
            entry["event"]="递出信物"
        plan=self.propose(text,draft)
        self.assertEqual({e.start for e in plan.entries if e.giver},{"渡口对暗号"})
        self.assertEqual([len(line.events) for line in plan.lines],[3,3])
        for path in draft["lines"]:
            path["events"][:2]=["渡口对暗号","递出信物"]
        later=self.propose(text.replace("当场","三天后"),draft)
        self.assertEqual({e.start for e in later.entries if e.giver},{"递出信物"})
        self.assertEqual([len(line.events) for line in later.lines],[4,4])

    def test_mixed_facts_and_stale_preview(self):
        text="城北的纪宁是医师，海州的气候是温暖。"
        facts=[dict(section="人物",subject="纪宁",attribute="职业",value="医师",evidence="纪宁是医师"),
               dict(section="世界观",subject="海州",attribute="气候",value="温暖",evidence="海州的气候是温暖")]
        plan=self.propose(text,{"facts":facts})
        other=self.propose(text,{"facts":facts[:1]})
        story_plan.confirm(1,plan,self.http)
        self.rejects(story_plan.confirm,1,other,self.http)
        with closing(database.get_connection()) as db:
            self.assertEqual(set(map(tuple,db.execute("SELECT section,name FROM entities"))),{("人物","纪宁"),("世界观","海州")})

    def test_block_misread_or_incomplete_swap_and_readonly(self):
        self.rejects(self.propose,draft={**DRAFT,"transfers":DRAFT["transfers"][:1]})
        self.rejects(self.propose,draft={**DRAFT,"holdings":[{"item":"玉佩","person":"林北"}]})
        self.rejects(self.propose,readonly=True)
        self.rejects(self.propose,view="line",mode="编排")
        self.assertEqual(self.counts(),[0]*8)

    def test_group_completeness_depends_on_declared_items_not_nouns_or_verbs(self):
        for thing in ("钥匙","信物"):
            draft=json.loads(json.dumps(DRAFT,ensure_ascii=False).replace("钥匙",thing))
            text=TEXT.replace("互相交换","交换").replace("钥匙",thing)
            first=draft["transfers"][:1]
            # Missing coverage is ambiguous, not permission to take one leg.
            self.rejects(self.propose,text,{**draft,"transfers":first})
            for t in draft["transfers"]:
                t["items"]=["金"+thing,"银"+thing]
            for action in ("交换","调换","各自把手中的物件给对方作为"):
                original=text.replace("交换",action)
                self.rejects(self.propose,original,{**draft,"transfers":first})
                plan=self.propose(original,draft)
                self.assertEqual(len([e for e in plan.entries if e.giver]),2)
            self.assertEqual(self.counts(),[0]*8)
        # One intentional change is valid even if both participants own objects.
        first[0]["items"]=["金信物"]
        one=self.propose(text.replace("交换信物","林北只把金信物送给林楠"),{**draft,"transfers":first})
        story_plan.confirm(1,one,self.http)
        after=timeline.timeline(1)
        self.assertEqual(len(after["handovers"]),1)
        end=next(e["id"] for e in after["events"] if e["title"].startswith("林楠"))
        self.assertEqual({s.split("] ")[1] for s in assist.lookup(1,"持有人",[],focus_event=end)},
                         {"金信物 · 持有人 = 林楠","银信物 · 持有人 = 林楠"})
