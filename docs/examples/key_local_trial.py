"""Isolated K4 probe against the configured local Ollama only. No cloud requests."""
import json
import os
import tempfile
from pathlib import Path
from unittest.mock import Mock, patch

from backend.app import database
from docs.examples.key_trial import QUESTION, seed


def run():
    from backend.app import assist, setting_ai, settings, timeline
    model = os.environ.get("NOVELSTUDIO_OLLAMA_MODEL")
    if not model:
        raise RuntimeError("请指定已安装的本地模型")
    with patch.dict(os.environ,NOVELSTUDIO_OLLAMA_MODEL=""):
        sample = seed()["cases"]["K3 两次交换"]
    pid = sample["pid"]
    state = timeline.timeline(pid)
    records = []
    original = setting_ai.run_task

    def capture(payload,schema,task):
        data = dict(task=task,messages=payload["messages"])
        records.append(data)
        output = original(payload,schema,task)
        data["output"] = output.model_dump()
        return output

    results = dict(model=model,questions=[],extraction=[],mismatches=[])
    with patch.object(setting_ai,"run_task",side_effect=capture):
        previous = ""
        for label,expected in [("南2",["金钥匙=陆遥","银钥匙=陆遥"]),("北1",["金钥匙=林岚"]),
                               ("北3",["银钥匙=林岚"]),("南1",["银钥匙=陆遥"])]:
            request = assist.Request(provider="Ollama",mode="查询",text=QUESTION,focus_event=sample["nodes"][label],
                view="line",storyline_id=sample["lines"][label[0]],timeline_revision=state["revision"],
                knowledge_revision=state["knowledge_revision"],previous=previous+" 内部历史")
            records.clear()
            answer = assist.assist(pid,request,Mock(headers={}))
            rows = sorted(s.split("] ")[1].replace(" · 持有人 = ","=") for s in answer["sources"] if " · 持有人 = " in s)
            forbidden = ["雁 17","潮 42","内部历史","北库" if label[0]=="南" else "南库"]
            forbidden += [k for k in ("金钥匙","银钥匙") if k not in str(expected)]
            if (not records or not all("output" in r for r in records) or rows!=sorted(expected)
                    or any(word in str([records,answer]) for word in forbidden)):
                results["mismatches"].append(label)
            results["questions"].append(dict(label=label,expected=expected,inputs=records.copy(),answer=answer))
            previous = answer["report"]
        # Probe model extraction separately. The engine cannot authorize any of these proposals.
        for text,key,person,label in [
            ("林岚从北库领取金钥匙。领用凭条为雁 17。","金钥匙","林岚","北0"),
            ("陆遥从南库领取银钥匙。领用凭条为潮 42。","银钥匙","陆遥","南0"),
            ("林岚把金钥匙交给陆遥，陆遥已收下。","金钥匙","陆遥","交金"),
            ("陆遥把银钥匙交给林岚，林岚已收下。","银钥匙","林岚","交银")]:
            source = settings.save_setting_input(pid,settings.SettingInput(
                section="世界观",original_text=text,focus_event=sample["nodes"][label]))
            records.clear()
            rows = settings.extract_setting_input(pid,source["id"])["candidates"]
            observed = [[r["subject"],r["attribute"],r["value"],r["target_section"]] for r in rows if not r["clarification"]]
            expected = [key,"持有人",person,"世界观"]
            results["extraction"].append(dict(label=label,expected=expected,observed=observed,inputs=records.copy()))
            if expected not in observed:
                results["mismatches"].append("候选"+label)
    assert settings.list_settings(pid,"世界观")==sample["facts"]
    print(json.dumps(results,ensure_ascii=False,indent=2))
    return int(bool(results["mismatches"]))


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp,patch.object(database,"DB_PATH",Path(tmp)/"test.db"), \
            patch.dict(os.environ,LOCALAPPDATA=tmp):
        raise SystemExit(run())
