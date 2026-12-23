"""临时 SQLite 中的真实对话抽查。默认仅用本机 Qwen，加 --deepseek 才调用已配置的云模型。"""
import argparse
import asyncio
import os
import tempfile
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock, patch
from uuid import uuid4

from backend.app import database
from docs.examples.parallel_trial import POINT, sample


def recall(deepseek):
    from backend.app import assist, timeline
    case = sample("历史和当前状态")
    pid = case["pid"]
    state = timeline.timeline(pid)
    joint = case["nodes"][POINT]
    for branch, person, old, current in (("北", "林岚", "金钥匙", "银钥匙"), ("南", "陆遥", "银钥匙", "金钥匙")):
        def ask(node, question, mode="查询"):
            req = assist.Request(text=question, mode=mode, view="line", storyline_id=case["lines"][branch],
                focus_event=case["nodes"][node], timeline_revision=state["revision"],
                knowledge_revision=state["knowledge_revision"], previous="未授权上文",
                provider="Ollama" if mode=="查询" else "DeepSeek",
                model="qwen2.5:3b" if mode=="查询" else "deepseek-chat")
            local = assist.structured_task
            expanded = []
            def observe(*args, **kwargs):
                result = local(*args, **kwargs)
                expanded.append(result)
                return result
            with patch.object(assist, "chat", wraps=assist.chat) as cloud, patch.object(assist,"structured_task",side_effect=observe):
                result = assist.assist(pid, req, Mock(headers={}))
            assert expanded, "实际本地模型没有成功返回，不能将回退结果计入实测"
            for call in cloud.call_args_list:
                content = call.args[0].messages[0].content
                excluded = "南3" if branch=="北" else "北3"
                assert not any(s in content for s in ("未授权上文", "雁 17", "潮 42", "南库", "北库", excluded))
            assert not any(s in str(result) for s in ("未授权上文", "雁 17", "潮 42"))
            print(branch, node, question, result["sources"])
            if mode=="审查":
                print(result["report"])
            return result["sources"]

        def check_proof(sources):
            proof = [s for s in sources if "交接依据" in s]
            assert len(proof)==2 and all(f"交接依据 #{joint}]" in s for s in proof)
            assert any(f"{person}将{old}交给" in s for s in proof)
            assert any(f"将{current}交给{person}" in s for s in proof)

        end = branch+"3"
        check_proof(ask(POINT, "此刻交换了哪些物件？"))
        assert not ask(end, "此刻交换了什么？")
        for question in ("之前发生过交换吗？", "之前交换了什么？"):
            check_proof(ask(end, question))
        for question in (f"那{person}曾经有什么，现在有什么？", f"{person}曾经持有什么，现在持有什么？"):
            hits = ask(end, question)
            check_proof(hits)
            assert [s.split("] ")[1] for s in hits if " · 持有人 = " in s]==[f"{current} · 持有人 = {person}"]
            assert any("历史状态" in s and old in s for s in hits)
        earlier = ask(branch+"1", "之前交换了什么？")
        assert not any(current in s or "交接依据" in s for s in earlier)
        if deepseek:
            check_proof(ask(end, f"{person}曾经持有什么，现在持有什么？", "审查"))
    assert timeline.timeline(pid)==state


def author_trial():
    from backend.app import assist, dialogue_plan, main, settings, timeline
    with closing(database.get_connection()) as db, patch.object(main, "get_connection", return_value=db):
        pid = asyncio.run(main.create_project(main.ProjectCreate(name="航线状态变化")))["id"]
    ctx = dict(thread_id=uuid4().hex, provider="DeepSeek", model="deepseek-chat", view="author")
    http = Mock(headers={})

    def facts():
        return [r for section in ("人物","世界观","剧情") for r in settings.list_settings(pid,section)]

    def submit(text, expected):
        state, before = timeline.timeline(pid), facts()
        req = assist.Request(**ctx, turn_id=uuid4().hex, text=text,
            timeline_revision=state["revision"], knowledge_revision=state["knowledge_revision"])
        task = assist.assist(pid,req,http)
        rows = task["items"]
        actual = [(r["subject"],r["attribute"],r["operation"],r["value"],r["start"],r["end"],r["visibility"]) for r in rows]
        print(text, actual, task["questions"])
        assert sorted(actual)==sorted(expected), "候选不符，不提交"
        sel = dialogue_plan.Selection(**ctx,revision=task["revision"],selected_item_ids=[i["id"] for i in rows])
        preview = dialogue_plan.review(pid, task["task_id"], sel, http)
        assert facts()==before and timeline.timeline(pid)==state
        body = dialogue_plan.Confirmation(**sel.model_dump(),review_ref=preview["review_ref"])
        sid = uuid4().hex
        receipt = dialogue_plan.submit(pid,task["task_id"],sid,body,http)
        assert receipt==dialogue_plan.submit(pid,task["task_id"],sid,body,http)
        print("采纳", len(receipt["item_results"]), "项，重试回执一致")

    submit("请建立航线，人物叫顾舟。航线的节点依次是出发、渡河、停泊、返程。顾舟最初持有星盘，顾舟的佩兵是长刀。", [
        ("航线","结构起点","line","航线起点",None,None,"仅作者"),
        ("顾舟","所属故事线","add","航线","航线起点",None,"航线"),
        ("星盘","持有人","add","顾舟","航线起点",None,"航线"),
        ("顾舟","佩兵","add","长刀",None,None,"仅作者"),
        *((title,"所属故事线","add","航线",title,title,"仅作者") for title in ("出发","渡河","停泊","返程"))])
    submit("顾舟在渡河时遗失了星盘。", [("星盘","持有人","end","顾舟","渡河",None,"航线")])
    submit("顾舟在返程时找回了星盘。", [("星盘","持有人","add","顾舟","返程",None,"航线")])
    submit("从停泊起，顾舟的佩兵由长刀更换为短剑。", [("顾舟","佩兵","transition","短剑","停泊",None,"仅作者")])
    state = timeline.timeline(pid)
    assert not state["handovers"]
    old, new = [r for r in facts() if r["attribute"]=="持有人"]
    assert old["entity_id"]==new["entity_id"] and old["holder_id"]==new["holder_id"] and old["holder_id"]
    for event in state["events"]:
        title = event["title"]
        hits = assist.lookup(pid,"顾舟",[],focus_event=event["id"])
        print(title,[s.split("] ")[1] for s in hits])
        assert any("星盘 · 持有人 = 顾舟" in s for s in hits)==(title not in ("渡河","停泊"))
        assert [s.split(" = ")[1] for s in hits if " · 佩兵 = " in s]==["短剑" if title in ("停泊","返程") else "长刀"]


if __name__=="__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--deepseek", action="store_true", help="向已配置的 DeepSeek 发送自拟样本，使用 API 额度")
    args = parser.parse_args()
    if not __debug__:
        raise RuntimeError("验收依赖断言，不能使用 -O。")
    with tempfile.TemporaryDirectory() as tmp, patch.object(database, "DB_PATH", Path(tmp)/"test.db"), \
            patch.dict(os.environ,NOVELSTUDIO_OLLAMA_MODEL="qwen2.5:3b"):
        recall(args.deepseek)
        if args.deepseek:
            author_trial()
        with closing(database.get_connection()) as conn:
            assert conn.execute("PRAGMA integrity_check").fetchone()[0]=="ok"
            assert not conn.execute("PRAGMA foreign_key_check").fetchall()
