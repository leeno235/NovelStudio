import {useEffect,useMemo,useRef,useState} from "react"
import {apiFetch} from "./localApi"
import {EventRelations} from "./EventRelations"
import {ParallelTrack} from "./ParallelTrack"
import {canShowLanes} from "./parallelLayout"
import {LineEditor} from "./LineEditor"
import type {Line,Moment} from "./storyTimeData"
import "./Timeline.css"

type StoryEvent=Moment&{source_id:number|null}
type Draft=Omit<StoryEvent,"id">&{id?:number;predecessors:number[];successors:number[]}
type Board=Omit<Line,"events">&{
  events:StoryEvent[]
  chapters:{id:string;title:string;area:string}[]
  facts:{id:number;title:string;value:string}[]
}

function indexEdges(edges:Board["edges"]){
  const incoming=new Map<number,number[]>(),outgoing=new Map<number,number[]>()
  for(const [a,b] of edges){
    if(!incoming.has(b))incoming.set(b,[])
    if(!outgoing.has(a))outgoing.set(a,[])
    incoming.get(b)!.push(a)
    outgoing.get(a)!.push(b)
  }
  return {incoming,outgoing}
}

type Affected={id:number;entity_id:number;version:number;value:string}
type Impact={subject:string;attribute:string;scope?:string;before_items?:Affected[];after_items?:Affected[];before:Affected|null;after:Affected|null;locations:string[]}
type Preview={proof:string;revision:number;changes:Impact[]}
type Edit={path:string;method:string;payload?:object}

function ImpactDialog({review,cancel,save,busy}:{review:Preview;cancel:()=>void;save:()=>void;busy:boolean}){
  const dialog=useRef<HTMLDialogElement>(null)
  useEffect(()=>{const el=dialog.current!;el.showModal();return ()=>el.close()},[])
  const describe=(f:Affected|null)=>f?f.value+"（命题 #"+f.id+" · v"+f.version+"）":"无生效值"
  return <dialog className="timeImpact" ref={dialog} aria-label="生效范围变化" onCancel={e=>{e.preventDefault();if(!busy)cancel()}}>
    <h2>此次改动会改变设定的生效范围</h2>
    <small>时间轴第 {review.revision} 版 · 尚未保存。请核对以下位置的变化。</small>
    {review.changes.map((item,index)=><section key={index}>
      <strong>{item.subject} #{(item.before??item.after)!.entity_id} · {item.attribute} · {item.scope??"全书"}</strong>
      <p>{item.before_items?.map(describe).join("、")||describe(item.before)} → {item.after_items?.map(describe).join("、")||describe(item.after)}</p>
      <b>{!item.before?"新增位置":!item.after?"失去位置":"生效值变化"}</b>
      <ul>{item.locations.map((label,i)=><li key={i}>{label}</li>)}</ul>
    </section>)}
    <div className="timeSubmit">
      <button type="button" disabled={busy} onClick={cancel}>取消改动</button>
      <button type="button" className="timePrimary" disabled={busy} onClick={save}>确认范围并保存</button>
    </div>
  </dialog>
}

export function Timeline({id,title,back,backLabel="作品主页"}:{backLabel?:string;id:number;title:string;back:()=>void}){
  const url="http://127.0.0.1:8000/api/projects/"+id+"/timeline"
  const [data,setData]=useState<Board>()
  const [draft,setDraft]=useState<Draft>()
  const [error,setError]=useState("")
  const [busy,setBusy]=useState(false)
  const [review,setReview]=useState<{edit:Edit;preview:Preview}>()
  const [showList,setShowList]=useState(false)
  const [inspected,inspect]=useState<number>()
  const [attempt,retry]=useState(0)
  const {incoming,outgoing}=useMemo(()=>indexEdges(data?.edges??[]),[data?.edges])
  useEffect(()=>{
    const controller=new AbortController()
    apiFetch(url,{signal:controller.signal,cache:"no-store"}).then(async r=>{
      if(!r.ok)throw Error()
      const next=await r.json()
      if(!controller.signal.aborted){setData(next);setError("")}
    }).catch(()=>{if(!controller.signal.aborted)setError("时间轴读取失败")})
    return ()=>controller.abort()
  },[url,attempt])
  if(!data)return <p>{error?<button onClick={()=>retry(attempt+1)}>读取失败，重试</button>:"正在读取事件…"}</p>
  const {events,layers,revision,chapters,facts}=data
  const nodes=new Map(events.map(e=>[e.id,e]))
  const separate=canShowLanes(data)
  const selected=inspected&&nodes.has(inspected)?inspected:
    data.handovers?.[0]?.event_id??events.find(e=>e.storyline_ids?.length>1)?.id??events[0]?.id
  const linear=layers.every(group=>group.length===1)
  const connected=(n:number)=>incoming.has(n)||outgoing.has(n)
  const isolated=events.filter(e=>!connected(e.id))
  const ordered=layers.map(group=>group.filter(connected)).filter(group=>group.length)
  function begin(after?:number,ids:number[]=[]){
    setError("")
    setDraft({storyline_ids:ids,title:"",description:"",chapter:null,source_id:null,predecessors:after===undefined?[]:[after],successors:[]})
  }
  async function change(path:string,method:string,payload?:object,confirmed?:Preview){
    if(busy)return
    setBusy(true);setError("")
    const send=async(param:string)=>{
      const endpoint=url+path+(path.includes("?")?"&":"?")+param
      const r=await apiFetch(endpoint,{method,headers:{"Content-Type":"application/json"},body:payload?JSON.stringify(payload):undefined})
      const result=await r.json()
      if(!r.ok)throw Error(typeof result.detail==="string"?result.detail:"请核对事件内容")
      return result
    }
    try{
      const preview:Preview=confirmed??await send("preview=true")
      if(!confirmed&&preview.changes.length){
        setReview({edit:{path,method,payload},preview});return
      }
      const saved:Board=await send("proof="+encodeURIComponent(preview.proof))
      if(payload)inspect(draft?.id??saved.events.at(-1)?.id)
      setData(saved)
      setReview(undefined);setDraft(undefined)
    }catch(e){setReview(undefined);setError(e instanceof Error?e.message:"保存失败，请重试")}
    finally{setBusy(false)}
  }
  function swap(n:number,other:number){void change("/"+n+"/swap/"+other+"?revision="+revision,"POST")}
  function card(n:number){
    const event=nodes.get(n)!
    const predecessors=incoming.get(n)??[],successors=outgoing.get(n)??[]
    const names=(ids:number[])=>ids.map(p=>"「"+nodes.get(p)!.title+"」").join("、")
    const chapter=chapters.find(c=>c.id===event.chapter)
    const fact=facts.find(f=>f.id===event.source_id)
    const pos=linear?layers.findIndex(g=>g[0]===n):-1
    return <article key={n} className="timeEvent">
      <div className="timeName"><small>#{n}</small><strong>{event.title}</strong>
        {linear&&events.length>1&&<>
          <button aria-label="提前一位" disabled={busy||pos===0} onClick={()=>swap(n,layers[pos-1][0])}>↑</button>
          <button aria-label="推后一位" disabled={busy||pos===events.length-1} onClick={()=>swap(n,layers[pos+1][0])}>↓</button>
        </>}
      </div>
      {!!data?.storylines?.length&&<small>归属 · {data.storylines.filter(l=>event.storyline_ids.includes(l.id)).map(l=>l.name).join("、")||"待核对"}</small>}
      {event.description&&<p>{event.description}</p>}
      {!!predecessors.length&&<div className="timeBefore">发生在 {names(predecessors)} 之后</div>}
      {!linear&&!!successors.length&&<div className="timeBefore">发生在 {names(successors)} 之前</div>}
      {event.chapter&&<small>章节 · {chapter?chapter.title||"未命名章节":"已移入回收站或不可用"}</small>}
      {event.source_id!==null&&<small>剧情 · {fact?fact.title+" · "+fact.value:"来源已删除"}</small>}
      <div className="timeButtons">
        {separate&&event.storyline_ids.length?data!.storylines.filter(l=>event.storyline_ids.includes(l.id)).map(l=>
          <button key={l.id} disabled={busy} onClick={()=>begin(n,[l.id])}>＋ 接续{l.name}</button>):
          <button disabled={busy} onClick={()=>begin(n)}>＋ 后续事件</button>}
        <button disabled={busy} onClick={()=>{setError("");setDraft({...event,predecessors,successors})}}>编辑顺序与内容</button>
        <button disabled={busy} onClick={()=>{
          if(window.confirm("删除事件「"+event.title+"」？前后事件将直接相连，原章节和剧情资料不变。"))void change("/"+n+"?revision="+revision,"DELETE")
        }}>删除</button>
      </div>
    </article>
  }
  return <div className="timeline">
    <header><div><small>{title}　/　{events.length} 个事件</small><h1>事件时间轴</h1></div>
      <button onClick={back}>← {backLabel}</button>
      <button className="timePrimary" disabled={busy} onClick={()=>begin()}>＋ 新建事件</button>
    </header>
    {(!separate||showList)&&<p className="timeHint">章节只标记出处。先后顺序由直接指定的关系和沿同一方向推导出的关系决定。同组不代表同时，不同组也可能先后未定。</p>}
    {data.storylines&&<LineEditor url={url.replace(/timeline$/,"storylines")} board={data} disabled={busy} reload={()=>retry(n=>n+1)}/>}
    {error&&!draft&&<p role="alert">{error}</p>}
    {!events.length&&<div className="timeEmpty"><span>◇</span><h2>故事从哪件事开始？</h2><p>写下第一个事件，或从已确认的剧情资料中选取。</p>
      <button className="timePrimary" onClick={()=>begin()}>创建第一个事件</button></div>}
    {separate&&<>
      <div className="laneControls">
        <button aria-pressed={!showList} onClick={()=>setShowList(false)}>分线视图</button>
        <button aria-pressed={showList} onClick={()=>setShowList(true)}>全部事件与先后</button>
        <button disabled={busy} onClick={()=>begin(undefined,data.storylines.length===2?data.storylines.map(l=>l.id):[])}>＋ 新建共同节点</button>
      </div>
      {!showList&&<>
        <ParallelTrack line={data} selected={selected} pick={inspect} disabled={busy}/>
        <p className="laneIntro">点选节点查看详情。共同节点可以分别接续各线，只有核对并采纳的物件会换手。</p>
        {card(selected)}
      </>}
    </>}
    {(!separate||showList)&&ordered.map((group,i)=><section className="timeStep" key={group.join("-")}>
      <div className="timeLabel">第 {i+1} 组{group.length>1?" · 组内先后未定":""}</div>
      <div className="timeGrid">{group.map(card)}</div>
    </section>)}
    {(!separate||showList)&&!!isolated.length&&<section className="timeUnsorted"><div className="timeLabel">{events.length===1?"起始事件":"顺序未定"}</div><div className="timeGrid">{isolated.map(e=>card(e.id))}</div></section>}
    {review&&<ImpactDialog review={review.preview} busy={busy} cancel={()=>setReview(undefined)}
      save={()=>void change(review.edit.path,review.edit.method,review.edit.payload,review.preview)}/>}
    {draft&&<div className="timeShade">
      <form role="dialog" aria-modal="true" aria-label="编辑时间轴事件" onSubmit={e=>{
        e.preventDefault()
        const {id:eventId,...fields}=draft
        void change(eventId?"/"+eventId:"",eventId?"PUT":"POST",{...fields,revision})
      }}>
        <h2>{draft.id?"编辑事件":"新建事件"}</h2>
        {!!facts.length&&<label>关联剧情资料<select value={draft.source_id??""} onChange={e=>{
          const f=facts.find(item=>item.id===Number(e.target.value))
          setDraft({...draft,source_id:f?.id??null,title:draft.title||f?.title.slice(0,180)||"",description:draft.description||f?.value||""})
        }}><option value="">不关联</option>{facts.map(f=><option key={f.id} value={f.id}>{f.title} · {f.value.slice(0,40)}</option>)}</select></label>}
        <label>事件名称<input autoFocus required maxLength={180} value={draft.title} placeholder="用一句话概括发生的事" onChange={e=>setDraft({...draft,title:e.target.value})}/></label>
        {!!data.storylines?.length&&<fieldset className="lineGrants">
          <legend>事件归属 · 交接时勾选双方</legend>
          {data.storylines.map(l=><label key={l.id}>
            <input type="checkbox" checked={draft.storyline_ids.includes(l.id)} onChange={e=>setDraft({...draft,
              storyline_ids:e.target.checked?[...draft.storyline_ids,l.id]:draft.storyline_ids.filter(n=>n!==l.id)})}/>{l.name}</label>)}
          <small>未选时仅全书可见。共同事件的标题和经过不进入本线查询。</small>
        </fieldset>}
        <label>事件经过（可选）<textarea rows={3} maxLength={16000} value={draft.description} onChange={e=>setDraft({...draft,description:e.target.value})}/></label>
        <label>出现章节（可选）<select value={draft.chapter??""} onChange={e=>setDraft({...draft,chapter:e.target.value||null})}>
          <option value="">暂不关联</option>{chapters.map((c,i)=><option value={c.id} key={c.id}>{c.area==="body"?"正文":"草稿"} · {c.title||"未命名章节 "+(i+1)}</option>)}
        </select></label>
        {draft.storyline_ids?.length>1&&<p className="laneIntro">为双方分别指定前序事件。交接后用「接续」延伸各自的情节线。物件互换时，将两条持有命题在此节点一起采纳。</p>}
        {events.some(e=>e.id!==draft.id)&&<EventRelations draft={draft} joint={draft.storyline_ids?.length>1} incoming={incoming} outgoing={outgoing} nodes={nodes}
          ids={layers.flat().filter(n=>n!==draft.id)} disabled={busy}
          onChange={relations=>{setDraft({...draft,...relations});setError("")}}/>}
        {error&&<p role="alert">{error}</p>}
        <div className="timeSubmit"><button type="button" disabled={busy} onClick={()=>{setDraft(undefined);setError("")}}>取消</button>
          <button type="submit" className="timePrimary" disabled={busy||!draft.title.trim()}>{busy?"保存中…":"确认保存"}</button></div>
      </form>
    </div>}
  </div>
}
