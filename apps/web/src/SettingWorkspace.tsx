import {RangeDialog,ScopePicker} from "./StoryTime"
import {labelOf,point,rangeName,useLine,type Line,type RangeSpec} from "./storyTimeData"
import {apiFetch,cachePrefix} from "./localApi"
import { useEffect, useState } from "react";
import "./SettingWorkspace.css";

type Grant={visibility?:"lines"|"shared"|"pending";storyline_ids?:number[];holder_id?:number;handover_from?:number;handover_version?:number}
type Fact = RangeSpec & { holder_id?:number;storyline_id?:number; subject: string; attribute: string; value: string; version: number };
type Coverage={temporal:number[];visible:number[];previous?:Coverage}
type RemovalScope="value"|"attribute"
type RemovalPreview={scope:RemovalScope;entity_id:number;review_ref:string
  items:{id:number;subject:string;attribute:string;value:string;version:number;input_id:number;period:string}[]}
function HolderCoverage({data,line,title}:{data:Coverage;line:Line;title:string}){
  const names=(ids:number[])=>ids.map(id=>labelOf(line,id)+" #"+id).join("、")||"无"
  return <details className="holderCoverage">
    <summary>{title} · 本线可查 {data.visible.length} 个节点</summary>
    <p>本线可查　{names(data.visible)}</p>
    <p>全书时间覆盖　{names(data.temporal)}</p>
    <small>这里只列事件节点，边内位置按实际刻度判定。</small>
  </details>
}
type SavedFact = Fact & Grant & { sources?:{input_id:number;version:number;evidence:string}[]; coverage?:Coverage; entity_id:number; entity_name:string; id: number; original_text: string };
type Correction={subject:string;attribute:string;value:string;section:string}
type Candidate = {
  candidate_ref:string;
  target_section:string; suggested_event:number|null; corrects:number|null;
  entities: {id:number; states:(Fact & {id:number})[]; current:(Fact & {id:number}) | null}[];
  id: number;
  subject: string | null;
  attribute: string | null;
  value: string | null;
  clarification: string | null;
  accepted_at: string | null;
  existing_setting: (Fact & { id: number }) | null;
};
type Source = { focus_event:number|string|null; id: number; original_text: string; extracted_at: string | null };
type Detail = { timeline_revision:number; names:{name:string;section:string}[]; input: Source; candidates: Candidate[] };
type Summary = { id: number; preview: string; extracted_at: string | null; pending_count: number };
type Choice = RangeSpec & { candidate_ref:string; entity_id?:number; candidate_id: number; replace_setting_id?: number; expected_version?: number };
type Review = {timeline_revision:number; selections:Choice[]}
type Confirmation = Review & {plan_id:string;coverage?:Record<number,Coverage>}
type Pending = Confirmation & { id:string; inputId:number };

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

function useSelectionReview(base:string, review:Review|null) {
  const body=review?JSON.stringify(review):null
  const [state,setState]=useState<{body:string;plan?:Confirmation;error?:string}>()
  useEffect(()=>{
    if(!body)return
    const controller=new AbortController()
    request<Confirmation>(base+"/setting-review",{method:"POST",signal:controller.signal,
      headers:{"Content-Type":"application/json"},body}).then(
      plan=>{if(!controller.signal.aborted)setState({body,plan})},
      e=>{if(!controller.signal.aborted)setState({body,error:message(e)})})
    return ()=>controller.abort()
  },[base,body])
  return state?.body===body?state:undefined
}

function Pager({ page, count, change }: { page: number; count: number; change: (n: number) => void }) {
  if (page === 0 && count <= 10) return null;
  return <div className="setting-actions">
    <button className="secondary-button" disabled={page === 0} onClick={() => change(page - 1)}>上一页</button>
    <span>第 {page + 1} 页</span>
    <button className="secondary-button" disabled={count <= 10} onClick={() => change(page + 1)}>下一页</button>
  </div>;
}

function Versions({ base, fact, line }: { line?:Line; base: string; fact: SavedFact }) {
  const [open, setOpen] = useState(false);
  const history = useRead<(Fact & { original_text: string })[]>(
    open ? base + "/settings/" + fact.id + "/history" : null, fact.version,
  );
  return <details onToggle={e => setOpen(e.currentTarget.open)}>
    <summary>来源与历史</summary>
    {fact.sources?.length?fact.sources.map((source,i)=><p key={i}>第 {source.version} 版 · 原文 #{source.input_id}　{source.evidence}</p>):<p>当前来源　{fact.original_text}</p>}
    {history.error && <p role="alert">{history.error}</p>}
    {open && !history.error && !history.data && <p>正在读取历史…</p>}
    {history.data?.map(row => <p key={row.version}>第 {row.version} 版 · {rangeName(row,line)} · {row.value}<br />来源　{row.original_text}</p>)}
  </details>;
}

function Library({ line, focusId, base, revision, section, edit, refresh, locked }: { line?:Line; focusId?:number; edit:(prefix:string)=>void; refresh:()=>void; locked:boolean; base: string; revision: number; section: string }) {
  const [moving,setMoving]=useState<SavedFact>()
  async function move(fact:SavedFact,range:RangeSpec){
    setRemoving(true);setFailure("")
    try{
      await request(base+"/settings/"+fact.id+"/time",{method:"PUT",headers:{"Content-Type":"application/json"},body:JSON.stringify({...range,expected_version:fact.version})})
      setMoving(undefined);refresh()
    }catch(e){throw new Error(message(e))}finally{setRemoving(false)}
  }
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
  const [removal,setRemoval]=useState<{id:number;version:number;plan:RemovalPreview;checked:boolean}>()
  const [failure,setFailure] = useState("");
  const groups = new Map<number,SavedFact[]>();
  for(const fact of facts.data ?? []){
    const rows=groups.get(fact.entity_id) ?? [];
    rows.push(fact);
    groups.set(fact.entity_id,rows);
  }
  async function previewRemoval(fact:SavedFact,scope:RemovalScope){
    setRemoving(true);setFailure("");setRemoval(undefined)
    try{
      const plan=await request<RemovalPreview>(base+"/settings/"+fact.id+"/deletion-preview?expected_version="+fact.version+"&scope="+scope,{cache:"no-store"})
      setRemoval({id:fact.id,version:fact.version,plan,checked:false})
    }catch(e){setFailure(message(e));setRetry(n=>n+1)}
    finally{setRemoving(false)}
  }
  async function remove(fact:SavedFact){
    if(!removal?.checked||removal.id!==fact.id||removal.version!==fact.version||removal.plan.entity_id!==fact.entity_id)return
    const {plan}=removal
    setRemoving(true);setFailure("");
    try{
      const params=new URLSearchParams({expected_version:String(fact.version),scope:plan.scope,review_ref:plan.review_ref,confirmed:"true"})
      await request(base+"/settings/"+fact.id+"?"+params,{method:"DELETE"});
      if(facts.data?.length===plan.items.length && page>0)setPage(page-1);
      refresh();
    }catch(e){setFailure(message(e));setRetry(n=>n+1)}
    finally{setRemoving(false);setRemoval(undefined)}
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
            <button disabled={locked||removing} onClick={()=>void previewRemoval(fact,"value")}>删除</button>
          </div>
          {removal?.id===fact.id&&removal.version===fact.version&&removal.plan.entity_id===fact.entity_id&&
            <div className="setting-removal">
              <strong>{fact.subject} · {fact.attribute} · {removal.plan.scope==="value"?"仅删除此值":"删除整个属性"}（{removal.plan.items.length} 项）</strong>
              {removal.plan.items.map(r=><p key={r.id}>{r.value} · {r.period} · 命题 #{r.id} v{r.version} · 原文 #{r.input_id}</p>)}
              <small>从正式资料中移除，保留原文及历史。只想结束生效时，请取消并选择「调整时间」。</small>
              <button className="source-link" disabled={locked||removing}
                onClick={()=>void previewRemoval(fact,removal.plan.scope==="value"?"attribute":"value")}>
                {removal.plan.scope==="value"?"查看整个属性的删除范围":"改为仅删除此值"}</button>
              <label><input type="checkbox" disabled={locked||removing} checked={removal.checked}
                onChange={e=>setRemoval({...removal,checked:e.target.checked})}/> 我已核对全部受影响的记录和生效时间</label>
              <div className="setting-actions">
                <button className="secondary-button" disabled={removing} onClick={()=>setRemoval(undefined)}>取消</button>
                <button className="confirm-removal" disabled={!removal.checked||locked||removing} onClick={()=>void remove(fact)}>
                  {removal.plan.scope==="value"?"确认删除此值":"确认删除整个属性（"+removal.plan.items.length+" 项）"}</button>
              </div>
            </div>}
          <div className="timeScopeEdit">
            <button className="source-link timeTag" disabled={locked||removing||!line} onClick={()=>setMoving(fact)}>◷ {rangeName(fact,line)} · 调整时间</button>
          </div>
          {!!line?.storylines?.length&&<small>
            {fact.visibility==="shared"?"线路共享":fact.visibility==="lines"?line.storylines.filter(l=>fact.storyline_ids?.includes(l.id)).map(l=>l.name).join("、"):"待核对 · 仅全书作者可见"}
            {fact.holder_id&&" · 持有人 #"+fact.holder_id}{fact.handover_from&&" · 接手自命题 #"+fact.handover_from}
          </small>}
          {line&&fact.coverage&&<HolderCoverage title="实际持有" line={line} data={fact.coverage}/>}
          <Versions line={line} base={base} fact={fact}/>
        </div>)}
      </article>)}
    {moving&&line&&<RangeDialog line={line} value={moving} caption={moving.entity_name+" · "+moving.attribute+" · "+moving.value}
      close={()=>setMoving(undefined)} save={range=>move(moving,range)}/>}
    {failure&&<p role="alert" className="setting-error">{failure}</p>}
    <Pager page={page} count={groups.size} change={setPage} />
  </section>;
}

function CandidateEditor({candidate:c,names,save,close,busy}:{candidate:Candidate;names:Detail["names"];save:(v:Correction)=>void;close:()=>void;busy:boolean}){
  const [v,set]=useState({section:c.target_section,subject:c.subject??"",attribute:c.attribute??"",value:c.value??""})
  const matches=names.filter(n=>n.name.toLowerCase()===v.subject.trim().toLowerCase())
  return <form className="candidateEdit" onSubmit={e=>{e.preventDefault();if(!busy)save(v)}}>
    <label>所属板块<select value={v.section} onChange={e=>set({...v,section:e.target.value})}>
      {["人物","世界观","剧情","正文"].map(k=><option key={k}>{k}</option>)}
    </select></label>
    <label>主体<input required maxLength={200} list={"subjects-"+c.id} placeholder="输入名称或选择已有档案" value={v.subject} onChange={e=>set({...v,subject:e.target.value})}/></label>
    <datalist id={"subjects-"+c.id}>{names.filter(n=>n.section===v.section).map(n=><option key={n.name} value={n.name}/>)}</datalist>
    {matches.filter(n=>n.section!==v.section).map(n=><button key={n.section} type="button" onClick={()=>set({...v,section:n.section,subject:n.name})}>切换到已有档案 · {n.section} / {n.name}</button>)}
    <label>属性<input required maxLength={200} value={v.attribute} onChange={e=>set({...v,attribute:e.target.value})}/></label>
    <label>取值<textarea required maxLength={2000} rows={2} value={v.value} onChange={e=>set({...v,value:e.target.value})}/></label>
    <div className="setting-actions">
      <button className="primary-button" disabled={busy||!v.subject.trim()||!v.attribute.trim()||!v.value.trim()}>保存修正</button>
      <button type="button" className="secondary-button" disabled={busy} onClick={close}>取消</button>
    </div>
    <small>仅更新候选。请核对档案和时间，勾选采纳后才写入资料库。</small>
  </form>
}

function groupKey(c:Candidate){return JSON.stringify([c.target_section,c.subject?.toLowerCase(),c.entities.length>1?c.id:null])}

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
    return targets[groupKey(c)] ?? (c.entities.length===1?c.entities[0].id:undefined);
  }
  const [grants,setGrants]=useState<Record<number,Grant>>({})
  function grant(c:Candidate,value:Grant){
    setGrants(all=>({...all,[c.id]:value}))
    setSelected(ids=>ids.filter(n=>n!==c.id))
  }
  const [ranges,setRanges]=useState<Record<number,RangeSpec>>({})
  function scope(c:Candidate){return ranges[c.id]??point(c.suggested_event??source.data?.input.focus_event??null)}
  function current(c:Candidate){
    const span=scope(c)
    return c.entities.find(e=>e.id===identity(c))?.states.find(s=>s.start_event===span.start_event&&s.end_event===span.end_event);
  }
  const [selected, setSelected] = useState<number[]>([]);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [revision, setRevision] = useState(0);
  const [page, setPage] = useState(0);
  const line=useLine(projectId,revision)?.line
  const source = useRead<Detail>(inputId ? base + "/setting-inputs/" + inputId : null, revision);
  const [pendingOnly, setPendingOnly] = useState(true);
  const records = useRead<Summary[]>(base + "/setting-inputs?section=" + encodeURIComponent(section) + "&limit=11&pending_only=" + pendingOnly + "&offset=" + page * 10, revision);
  const [editing,setEditing]=useState<number>()
  const locked = Boolean(busy || pending || editing)
  async function correct(c:Candidate,v:Correction){
    setBusy("正在保存修正…");setError("");setNotice("")
    try{
      const result=await request<{id:number}>(base+"/setting-candidates/"+c.id,{method:"PUT",headers:{"Content-Type":"application/json"},body:JSON.stringify(v)})
      const span=scope(c)
      setRanges(prev=>({...prev,[result.id]:span}))
      setTargets({});setSelected([]);setEditing(undefined);setRevision(n=>n+1)
      setNotice("候选已修正。请核对档案和生效时间，再勾选采纳。")
    }catch(e){setError(message(e))}finally{setBusy("")}
  }
  async function redo(data:Detail){
    setBusy("正在根据原文重新拆解…");setError("");setNotice("")
    try{
      await request(base+"/setting-inputs/"+data.input.id+"/extract",{method:"POST",headers:{"Content-Type":"application/json"},
        body:JSON.stringify({redo:data.candidates.map(c=>c.id)})})
      setTargets({});setSelected([]);setRevision(n=>n+1)
      setNotice("已重新拆解，请核对新候选。")
    }catch(e){setError(message(e))}finally{setBusy("")}
  }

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

  const selections=source.data?.candidates.filter(c=>selected.includes(c.id)).map(c=>{
    return {...scope(c), ...grants[c.id], entity_id:identity(c), candidate_id:c.id, candidate_ref:c.candidate_ref,
      independent:true}
  })??[]
  const review=useSelectionReview(base, !pending&&source.data&&selections.length?
    {timeline_revision:source.data.timeline_revision,selections}:null)
  const outdated=!!source.data&&!!line&&line.revision!==source.data.timeline_revision
  function refreshReview(){
    setSelected([]);setTargets({});setRanges({});setGrants({});setError("");setRevision(n=>n+1)
  }

  async function confirm() {
    let plan = pending;
    setError("");
    setNotice("");
    setBusy("正在提交…");
    try {
      if (!plan) {
        if(!inputId||!review?.plan||outdated)return
        plan = {id:crypto.randomUUID(),inputId,...review.plan}
        keepPending(plan);
      }
      const receipt=await request<{id:string;applied_at:string}>(base + "/setting-submissions/" + plan.id, {
        method: "PUT", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ selections:plan.selections,timeline_revision:plan.timeline_revision,plan_id:plan.plan_id }),
      });
      if(receipt.id!==plan.id||!receipt.applied_at)throw new ApiError(503,"未收到生效回执，请重试原提交。")
      keepPending(null);
      setSelected([]);
      window.dispatchEvent(new Event("novel-facts"))
      setNotice("所选设定已生效。");
    } catch (e) {
      if (e instanceof ApiError && e.status >= 400 && e.status < 500) {
        keepPending(null);
        setSelected([]);setTargets({});setRanges({});setGrants({});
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
    {!pending&&!busy&&(outdated||review?.error||error.includes("核对"))&&<div className="setting-actions">
      <span role="alert">{outdated?"时间轴已变化，请重新核对。":review?.error}</span>
      <button className="secondary-button" onClick={refreshReview}>刷新并重新核对</button>
    </div>}
    {source.error && <div role="alert">{source.error} <button className="secondary-button" onClick={() => setRevision(n => n + 1)}>重新加载</button></div>}
    {source.data && <section className="panel setting-panel">
      <h2>核对候选设定</h2>
      <blockquote>{source.data.input.original_text}</blockquote>
      {!source.data.input.extracted_at && <button className="secondary-button" disabled={locked}
        onClick={() => extract(source.data!.input.id)}>拆解这段原文</button>}
      {source.data.input.extracted_at && !source.data.candidates.length && <p>这段原文未提取到相关条目。</p>}
      {source.data.input.extracted_at&&source.data.candidates.every(c=>!c.accepted_at&&!c.corrects)&&
        <button className="secondary-button" disabled={locked} onClick={()=>void redo(source.data!)}>按原文重新拆解</button>}
      {Array.from(new Map(source.data.candidates.filter(c=>c.subject&&!c.accepted_at).map(c=>[groupKey(c),c])).values()).map(c=>
        <div className="setting-actions" key={groupKey(c)}>
          <strong>{c.target_section} · {c.subject}</strong>
          {c.entities.length===0?<span>首次采纳时建立档案</span>:
            <select aria-label={"确认归属 "+c.subject} disabled={locked} value={identity(c)??""} onChange={e=>{
              const id=Number(e.target.value);
              setTargets(prev=>({...prev,[groupKey(c)]:id}));setSelected([]);setGrants({});
            }}>
              <option value="" disabled>存在同名档案，请选择</option>
              {c.entities.map(e=><option key={e.id} value={e.id}>关联已有档案 #{e.id}</option>)}
              <option value={0}>另建同名档案</option>
            </select>}
        </div>)}
      {source.data.candidates.length>1&&<div className="setting-actions">
        <button className="secondary-button" disabled={locked} onClick={()=>{
          const eligible=source.data!.candidates.filter(c=>!c.accepted_at&&!c.clarification&&c.subject&&c.attribute&&c.value&&(c.entities.length<2||identity(c)!==undefined));
          setSelected(eligible.map(c=>c.id));
        }}>全选可采纳项</button>
        <button className="secondary-button" disabled={locked} onClick={()=>setSelected([])}>清空选择</button>
        <span>已选 {selected.length} 项</span>
      </div>}
      {source.data.candidates.map(c => {
        const old = current(c)
        const allowed=grants[c.id]??{}
        const holder=c.attribute==="持有人"
        const last=c.entities.find(e=>e.id===identity(c))?.states.filter(s=>s.holder_id&&s.start_event&&!s.end_event)??[]
        const start=scope(c).start_event
        const coverage=(pending??review?.plan)?.coverage?.[c.id]
        const incomplete = Boolean(c.clarification || !c.subject || !c.attribute || !c.value);
        const duplicate = old?.value === c.value;
        return <div className="setting-row" key={c.id}>
          <label className="candidate-label"><input type="checkbox" checked={selected.includes(c.id)}
            disabled={locked || !!c.accepted_at || incomplete || (c.entities.length>1&&identity(c)===undefined)}
            onChange={e => setSelected(ids => e.target.checked ? [...ids, c.id] : ids.filter(id => id !== c.id))} />
            <span><strong>{c.subject || "主体待明确"} · {c.attribute || "属性待明确"}</strong><br />{c.value ?? "取值待明确"}</span>
          </label>
          {!c.accepted_at&&(editing===c.id?
            <CandidateEditor candidate={c} names={source.data!.names} save={v=>void correct(c,v)} close={()=>setEditing(undefined)} busy={!!busy}/>:
            <div className="setting-actions"><span className="candidateSection">{c.target_section}{c.corrects?" · 已修正":""}</span>
              <button type="button" className="secondary-button" disabled={locked} onClick={()=>{setEditing(c.id);setError("");setNotice("")}}>修正候选</button></div>)}
          {!c.accepted_at&&<ScopePicker caption={[c.subject,c.attribute,c.value].filter(Boolean).join(" · ")} line={line} value={scope(c)} disabled={locked} onChange={range=>{
            setRanges(prev=>({...prev,[c.id]:range}))
            grant(c,{...allowed,handover_from:undefined,handover_version:undefined})
          }}/>}
          {!c.accepted_at&&!!line?.storylines?.length&&<fieldset className="grantPicker" disabled={locked}>
            <legend>资料可见范围</legend>
            <select aria-label={"可见范围 "+c.subject+" "+c.attribute} value={allowed.storyline_ids?.[0]??allowed.visibility??"pending"} onChange={e=>{
              const id=Number(e.target.value)
              grant(c,id?{visibility:"lines",storyline_ids:[id]}:{visibility:e.target.value==="shared"?"shared":"pending"})
            }}>
              <option value="pending">待核对 · 仅全书作者可见</option>
              {!holder&&<option value="shared">所有线路共享此命题</option>}
              {line.storylines.map(l=><option key={l.id} value={l.id}>仅 {l.name}</option>)}
            </select>
            {holder&&allowed.visibility==="lines"&&<>
              <select aria-label="确认持有人档案" value={allowed.holder_id??""} onChange={e=>{
                grant(c,{...allowed,holder_id:Number(e.target.value),handover_from:undefined,handover_version:undefined})
              }}>
                <option value="" disabled>请确认持有人档案</option>
                {line.people.filter(p=>p.name===c.value).map(p=><option key={p.id} value={p.id}>{p.name} #{p.id} · {line.storylines.filter(l=>line.members.some(m=>m.storyline_id===l.id&&m.entity_id===p.id)).map(l=>l.name).join("、")||"未登记线路"}</option>)}
              </select>
              <small>请先在时间轴登记人物归属。持续持有请选择「从此生效」。</small>
              {last.filter(s=>s.id!==old?.id).map(s=><label key={s.id}>
                <input type="checkbox" disabled={!allowed.holder_id||typeof start!=="number"} checked={allowed.handover_from===s.id} onChange={e=>{
                  const checked=e.target.checked
                  if(checked)setRanges(all=>({...all,[c.id]:{start_event:start,end_event:null}}))
                  grant(c,{...allowed,handover_from:checked?s.id:undefined,handover_version:checked?s.version:undefined})
                }}/>
                确认交接 · {s.value} #{s.holder_id}（{line.storylines.find(l=>l.id===s.storyline_id)?.name}，命题 #{s.id} v{s.version}，{rangeName(s,line)}）将{c.subject}交给{c.value}。原持有截止至所选节点前，新持有从该节点起生效。双方可查交接事实，原文不共享。
              </label>)}
            </>}
          </fieldset>}
          {line&&coverage&&!outdated&&<>
            {coverage.previous&&<HolderCoverage title="原持有区间" line={line} data={coverage.previous}/>}
            <HolderCoverage title="拟生效区间" line={line} data={coverage}/>
          </>}
          {c.accepted_at ? <p>已采纳</p> : incomplete ? <p>{c.clarification || "请点击「修正候选」补全主体、属性或取值。"}</p> : duplicate ? <p>相同范围和授权下将追加出处。</p> : old &&
            <p>已有「{old.value}」，采纳后并存。</p>}
        </div>;
      })}
      {source.data.candidates.length > 0 && <button className="primary-button"
        disabled={locked || !review?.plan || outdated} onClick={confirm}>采纳所选（{selected.length}）</button>}
    </section>}
    {!initialId && <Library line={line} focusId={focusId} base={base} revision={revision} section={section} locked={locked}
      refresh={()=>{setSelected([]);setRevision(n=>n+1)}}
      edit={prefix=>{
        if(draft.trim()&&!window.confirm("替换尚未提交的输入内容？"))return;
        setDraft(prefix);setError("");setNotice("");setInputId(null);setSelected([]);
        const field=document.getElementById("setting-draft");
        field?.focus();field?.scrollIntoView({block:"center",behavior:"smooth"});
      }}/>}
  </div>;
}
