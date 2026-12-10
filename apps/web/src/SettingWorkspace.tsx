import {apiFetch,cachePrefix} from "./localApi"
import { useEffect, useState } from "react";
import "./SettingWorkspace.css";

type Fact = { subject: string; attribute: string; value: string; version: number };
type SavedFact = Fact & { entity_id:number; entity_name:string; id: number; original_text: string };
type Candidate = {
  entities: {id:number; current:(Fact & {id:number}) | null}[];
  id: number;
  subject: string | null;
  attribute: string | null;
  value: string | null;
  clarification: string | null;
  accepted_at: string | null;
  existing_setting: (Fact & { id: number }) | null;
};
type Source = { id: number; original_text: string; extracted_at: string | null };
type Detail = { input: Source; candidates: Candidate[] };
type Summary = { id: number; preview: string; extracted_at: string | null; pending_count: number };
type Choice = { entity_id?:number; candidate_id: number; replace_setting_id?: number; expected_version?: number };
type Pending = { id: string; inputId: number; selections: Choice[] };

class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

async function request<T>(url: string, options?: RequestInit): Promise<T> {
  const response = await apiFetch(url, options);
  if (!response.ok) {
    const payload = await response.json().catch(() => null);
    throw new ApiError(response.status, typeof payload?.detail === "string"
      ? payload.detail : `请求失败（${response.status}）`);
  }
  return response.json();
}

function message(error: unknown) {
  return error instanceof ApiError ? error.message : "无法连接本地服务，请稍后重试。";
}

function useRead<T>(url: string | null, revision: number): { data?: T; error?: string } {
  const key = JSON.stringify([url, revision]);
  const [result, setResult] = useState<{ key: string; data?: T; error?: string }>();
  useEffect(() => {
    if (!url) return;
    const controller = new AbortController();
    request<T>(url, { signal: controller.signal }).then(
      data => { if (!controller.signal.aborted) setResult({ key, data }); },
      error => { if (!controller.signal.aborted) setResult({ key, error: message(error) }); },
    );
    return () => controller.abort();
  }, [url, key]);
  return result?.key === key ? result : {};
}

function Pager({ page, count, change }: { page: number; count: number; change: (n: number) => void }) {
  if (page === 0 && count <= 10) return null;
  return <div className="setting-actions">
    <button className="secondary-button" disabled={page === 0} onClick={() => change(page - 1)}>上一页</button>
    <span>第 {page + 1} 页</span>
    <button className="secondary-button" disabled={count <= 10} onClick={() => change(page + 1)}>下一页</button>
  </div>;
}

function Versions({ base, fact }: { base: string; fact: SavedFact }) {
  const [open, setOpen] = useState(false);
  const history = useRead<(Fact & { original_text: string })[]>(
    open ? base + "/settings/" + fact.id + "/history" : null, fact.version,
  );
  return <details onToggle={e => setOpen(e.currentTarget.open)}>
    <summary>来源与历史</summary>
    <p>当前来源　{fact.original_text}</p>
    {history.error && <p role="alert">{history.error}</p>}
    {open && !history.error && !history.data && <p>正在读取历史…</p>}
    {history.data?.map(row => <p key={row.version}>第 {row.version} 版 · {row.value}<br />来源　{row.original_text}</p>)}
  </details>;
}

function Library({ focusId, base, revision, section, edit, refresh, locked }: { focusId?:number; edit:(prefix:string)=>void; refresh:()=>void; locked:boolean; base: string; revision: number; section: string }) {
  const [subject, setSubject] = useState("");
  const [attribute, setAttribute] = useState("");
  const [page, setPage] = useState(0);
  const [query, setQuery] = useState(focusId?"entity_id="+focusId:"");
  useEffect(()=>{
    if(focusId)document.getElementById("entity-library")?.scrollIntoView({block:"start"})
  },[focusId]);
  const [retry, setRetry] = useState(0);
  const facts = useRead<SavedFact[]>(base + "/settings?section=" + encodeURIComponent(section) + "&by_entity=true&limit=11&offset=" + page * 10 + "&" + query, revision + retry);
  const [removing,setRemoving] = useState(false);
  const [failure,setFailure] = useState("");
  const groups = new Map<number,SavedFact[]>();
  for(const fact of facts.data ?? []){
    const rows=groups.get(fact.entity_id) ?? [];
    rows.push(fact);
    groups.set(fact.entity_id,rows);
  }
  async function remove(fact:SavedFact){
    if(!window.confirm("确认删除「"+fact.subject+"」的「"+fact.attribute+"："+fact.value+"」？其他属性不变，原文和历史会保留。"))return;
    setRemoving(true);setFailure("");
    try{
      await request(base+"/settings/"+fact.id+"?expected_version="+fact.version,{method:"DELETE"});
      if(facts.data?.length===1 && page>0)setPage(page-1);
      refresh();
    }catch(e){setFailure(message(e));setRetry(n=>n+1)}
    finally{setRemoving(false)}
  }
  return <section id="entity-library" className="panel setting-panel">
    <h2>已生效的设定</h2>
    {query.startsWith("entity_id=")&&<button className="secondary-button" onClick={()=>setQuery("")}>查看全部档案</button>}
    <form className="setting-actions" onSubmit={e => {
      e.preventDefault();
      const params = new URLSearchParams();
      if (subject.trim()) params.set("subject", subject.trim());
      if (attribute.trim()) params.set("attribute", attribute.trim());
      setQuery(params.toString());
      setPage(0);
      setRetry(n => n + 1);
    }}>
      <input aria-label="主体名称" placeholder="主体名称" value={subject} onChange={e => setSubject(e.target.value)} />
      <input aria-label="属性名称" placeholder="属性名称" value={attribute} onChange={e => setAttribute(e.target.value)} />
      <button className="secondary-button">查询</button>
    </form>
    {facts.error ? <p role="alert">{facts.error}</p> : !facts.data ? <p>正在查询…</p> :
      facts.data.length === 0 ? <p>{query ? "没有符合条件的设定。" : "本板块尚无已生效的条目。"}</p> :
      Array.from(groups).slice(0,10).map(([id,rows])=><article className="fact-group" key={id}>
        <div className="setting-actions"><strong>{rows[0].entity_name} · #{id}</strong>
          <button className="secondary-button" disabled={locked||removing} onClick={()=>edit(rows[0].entity_name+"：")}>＋ 补充属性</button>
        </div>
        {rows.map(fact=><div className="setting-row" key={fact.id}>
          <div className="fact-line"><strong>{fact.attribute}</strong><p>{fact.value}</p>
            <button disabled={locked||removing} onClick={()=>edit(rows[0].entity_name+"的"+fact.attribute+"改为")}>修改</button>
            <button disabled={locked||removing} onClick={()=>remove(fact)}>删除</button>
          </div>
          <Versions base={base} fact={fact}/>
        </div>)}
      </article>)}
    {failure&&<p role="alert" className="setting-error">{failure}</p>}
    <Pager page={page} count={groups.size} change={setPage} />
  </section>;
}

export function SettingWorkspace({ base, projectId, section, onBack, initialId, focusId }: { focusId?:number; initialId?: number; base: string; projectId: number; section: string; onBack: () => void }) {
  const storageKey = cachePrefix()+"novelstudio:setting-confirmation:" + projectId + (section === "人物" ? "" : ":" + section);
  const [pending, setPending] = useState<Pending | null>(() => {
    try { return JSON.parse(sessionStorage.getItem(storageKey) || "null"); }
    catch { return null; }
  });
  const [inputId, setInputId] = useState<number | null>(pending?.inputId ?? initialId ?? null);
  const [draft, setDraft] = useState("");
  const [targets,setTargets]=useState<Record<string,number>>({});
  function identity(c:Candidate){
    return targets[c.subject??""] ?? (c.entities.length===1?c.entities[0].id:undefined);
  }
  function current(c:Candidate){
    return c.entities.find(e=>e.id===identity(c))?.current;
  }
  const [selected, setSelected] = useState<number[]>([]);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [revision, setRevision] = useState(0);
  const [page, setPage] = useState(0);
  const source = useRead<Detail>(inputId ? base + "/setting-inputs/" + inputId : null, revision);
  const [pendingOnly, setPendingOnly] = useState(true);
  const records = useRead<Summary[]>(base + "/setting-inputs?section=" + encodeURIComponent(section) + "&limit=11&pending_only=" + pendingOnly + "&offset=" + page * 10, revision);
  const locked = Boolean(busy || pending);

  function keepPending(value: Pending | null) {
    if (value) sessionStorage.setItem(storageKey, JSON.stringify(value));
    else sessionStorage.removeItem(storageKey);
    setPending(value);
  }

  function openInput(id: number) {
    setInputId(id);setTargets({});
    setSelected([]);
    setError("");
    setNotice("");
  }

  async function extract(id?: number) {
    setError("");
    setNotice("");
    setBusy("正在拆解…");
    try {
      if (id === undefined) {
        const saved = await request<Source>(base + "/setting-inputs", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ original_text: draft, section }),
        });
        id = saved.id;
        openInput(id);
        setDraft("");
        setPage(0);
      }
      await request<Detail>(base + "/setting-inputs/" + id + "/extract", { method: "POST" });
      setNotice("拆解完成。");
    } catch (e) {
      setError(message(e));
    } finally {
      setRevision(n => n + 1);
      setBusy("");
    }
  }

  async function confirm() {
    let plan = pending;
    setError("");
    setNotice("");
    setBusy("正在提交…");
    try {
      if (!plan) {
        if (!inputId || !source.data || !selected.length) return;
        const selections = source.data.candidates.filter(c => selected.includes(c.id)).map(c => {
          const target = current(c);
          return target ? { entity_id:identity(c), candidate_id: c.id, replace_setting_id: target.id, expected_version: target.version }
            : { entity_id:identity(c), candidate_id: c.id };
        });
        plan = { id: crypto.randomUUID(), inputId, selections };
        keepPending(plan);
      }
      await request(base + "/setting-submissions/" + plan.id, {
        method: "PUT", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ selections: plan.selections }),
      });
      keepPending(null);
      setSelected([]);
      setNotice("所选设定已生效。");
    } catch (e) {
      if (e instanceof ApiError && e.status >= 400 && e.status < 500) {
        keepPending(null);
        setSelected([]);
      }
      setError(message(e));
    } finally {
      setBusy("");
      setRevision(n => n + 1);
    }
  }

  return <div className="setting-workspace">
    <header className="welcome-section"><h1>{section === "人物" ? "人物设定" : section}</h1><button className="secondary-button" onClick={onBack}>{initialId ? "关闭" : "← 返回作品主页"}</button></header>
    {(!initialId || draft) && <section className="panel setting-panel">
      <h2><label htmlFor="setting-draft">{section === "正文" ? "录入正文片段" : "添加或修订设定"}</label></h2>
      <textarea id="setting-draft" rows={4} maxLength={16000} placeholder={section === "人物" ? "输入人物姓名和描述。没有明确字段的描述将按「属性一、属性二」保留原话。" : section === "正文" ? "输入正文片段，仅提取明确事实，跳过吐槽和修辞…" : "用自己的话描述" + section + "设定或修改意图…"}
        value={draft} disabled={locked} onChange={e => setDraft(e.target.value)} />
      <div className="setting-actions"><button className="primary-button" disabled={locked || !draft.trim()}
        onClick={() => extract()}>保存并拆解</button></div>
    </section>}
    {!initialId && <section className="panel setting-panel">
        <div className="setting-actions">
          <h2>{pendingOnly ? "待处理设定" : "全部原文"}</h2>
          <button className="secondary-button" onClick={() => { setPendingOnly(!pendingOnly); setPage(0); }}>
            {pendingOnly ? "查看全部原文" : "只看待处理"}
          </button>
        </div>
        {records.error && <p role="alert">{records.error}</p>}
        {!records.data && !records.error && <p>正在读取原文…</p>}
        {records.data?.length === 0 && <p>{page ? "本页已无记录。" : pendingOnly ? "暂无待处理设定。" : "尚无原文记录。"}</p>}
        {records.data?.slice(0, 10).map(item => <button key={item.id} className="source-link" disabled={locked}
          onClick={() => openInput(item.id)}>{!item.extracted_at ? "待拆解" : item.pending_count ? `待处理 ${item.pending_count} 项` : "已拆解"} · {item.preview}</button>)}
        <Pager page={page} count={records.data?.length ?? 0} change={setPage} />
    </section>}

    {busy && <p role="status">{busy}</p>}
    {notice && <p role="status">{notice}</p>}
    {error && <p className="setting-error" role="alert">{error}</p>}
    {pending && !busy && <button className="secondary-button" onClick={confirm}>重试原提交</button>}
    {source.error && <div role="alert">{source.error} <button className="secondary-button" onClick={() => setRevision(n => n + 1)}>重新加载</button></div>}
    {source.data && <section className="panel setting-panel">
      <h2>核对候选设定</h2>
      <blockquote>{source.data.input.original_text}</blockquote>
      {!source.data.input.extracted_at && <button className="secondary-button" disabled={locked}
        onClick={() => extract(source.data!.input.id)}>拆解这段原文</button>}
      {source.data.input.extracted_at && !source.data.candidates.length && <p>这段原文未提取到相关条目。</p>}
      {Array.from(new Map(source.data.candidates.filter(c=>c.subject&&!c.accepted_at).map(c=>[c.subject,c])).values()).map(c=>
        <div className="setting-actions" key={c.subject}>
          <strong>{c.subject}</strong>
          {c.entities.length===0?<span>首次采纳时建立档案</span>:
            <select aria-label={"确认归属 "+c.subject} disabled={locked} value={identity(c)??""} onChange={e=>{
              const id=Number(e.target.value);
              setTargets(prev=>({...prev,[c.subject!]:id}));setSelected([]);
            }}>
              <option value="" disabled>存在同名档案，请选择</option>
              {c.entities.map(e=><option key={e.id} value={e.id}>关联已有档案 #{e.id}</option>)}
              <option value={0}>另建同名档案</option>
            </select>}
        </div>)}
      {source.data.candidates.length>1&&<div className="setting-actions">
        <button className="secondary-button" disabled={locked} onClick={()=>{
          const eligible=source.data!.candidates.filter(c=>!c.accepted_at&&!c.clarification&&c.subject&&c.attribute&&c.value&&c.value!==current(c)?.value&&(c.entities.length<2||identity(c)!==undefined));
          setSelected(eligible.filter(c=>eligible.filter(other=>other.subject===c.subject&&other.attribute===c.attribute).length===1).map(c=>c.id));
        }}>全选无重复项</button>
        <button className="secondary-button" disabled={locked} onClick={()=>setSelected([])}>清空选择</button>
        <span>已选 {selected.length} 项</span>
      </div>}
      {source.data.candidates.map(c => {
        const old = current(c);
        const incomplete = Boolean(c.clarification || !c.subject || !c.attribute || !c.value);
        const duplicate = old?.value === c.value;
        return <div className="setting-row" key={c.id}>
          <label className="candidate-label"><input type="checkbox" checked={selected.includes(c.id)}
            disabled={locked || !!c.accepted_at || incomplete || duplicate || (c.entities.length>1&&identity(c)===undefined)}
            onChange={e => setSelected(ids => e.target.checked ? [...ids.filter(id=>!source.data!.candidates.some(other=>other.id===id&&other.subject===c.subject&&other.attribute===c.attribute)), c.id] : ids.filter(id => id !== c.id))} />
            <span><strong>{c.subject || "主体待明确"} · {c.attribute || "属性待明确"}</strong><br />{c.value ?? "取值待明确"}</span>
          </label>
          {c.accepted_at ? <p>已采纳</p> : incomplete ? <div><p>{c.clarification || "请补充缺少的信息。"}</p>
            <button className="secondary-button" disabled={locked || !!draft.trim()} onClick={() => {
              setDraft(source.data!.input.original_text + "\n");
              document.getElementById("setting-draft")?.focus();
            }}>补充原文</button></div> : duplicate ? <p>已有相同设定。</p> : old &&
            <p>采纳后将替换第 {old.version} 版的「{old.value}」。</p>}
        </div>;
      })}
      {source.data.candidates.length > 0 && <button className="primary-button"
        disabled={locked || !selected.length} onClick={confirm}>采纳所选（{selected.length}）</button>}
    </section>}
    {!initialId && <Library focusId={focusId} base={base} revision={revision} section={section} locked={locked}
      refresh={()=>{setSelected([]);setRevision(n=>n+1)}}
      edit={prefix=>{
        if(draft.trim()&&!window.confirm("替换尚未提交的输入内容？"))return;
        setDraft(prefix);setError("");setNotice("");setInputId(null);setSelected([]);
        const field=document.getElementById("setting-draft");
        field?.focus();field?.scrollIntoView({block:"center",behavior:"smooth"});
      }}/>}
  </div>;
}
