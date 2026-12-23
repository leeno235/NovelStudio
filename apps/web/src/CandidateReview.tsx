import {useEffect,useRef,useState} from "react"
import {apiFetch} from "./localApi"
import {available,selectItems,selectionKey} from "./candidateSelection"
import "./ChatPlan.css"

type Claim={id:string;section:string;subject:string;attribute:string;value:string;giver?:string
  identity?:string;group_id:string;depends_on:string[];visibility:string;range:string;operation:string;status:string
  before:{id:number;version:number;value:string;period:string}[]
  source_refs:{source_ref:string;text:string;occurrence:number}[]}
type Warning={message:string;evidence_refs:string[]}
type Path={name:string;people:string[];events:string[]}
type Change={subject:string;attribute:string;scope:string;locations:string[];before_items:{value:string}[];after_items:{value:string}[]}
export type Dialogue={task_id:string;revision:number;primary_task:string;thread_id:string;reply:string;execution_model:string
  items:Claim[];paths:Path[];questions:{text:string;id:string}[];warnings:Warning[];notices:string[];status:string;stale?:boolean
  receipts:{submission_id:string;item_results:{item_id:string;subject:string;value:string;operation:string;setting_id?:number}[]}[]}
type Preview={review_ref:string;items:Claim[];warnings:Warning[];changes:Change[];paths:Path[]}
type Props={data:Dialogue;base:string;active:boolean;locked:boolean;context:{provider:string;model:string;focus_event:string|number|null}
  update:(data:Dialogue)=>void;lock:(v:boolean)=>void;timeline:()=>void}
const verbs:Record<string,string>={line:"建立线路",handover:"交接",add:"新增",coexist:"并存",correct:"修正",end:"结束生效",
  transition:"结束原状态并新增",override:"临时替代",retract:"撤销",merge:"合并",add_source:"追加出处"}

async function request(url:string,body?:unknown,method="POST"){
  const res=await apiFetch(url,body?{method,headers:{"Content-Type":"application/json"},body:JSON.stringify(body)}:{cache:"no-store"})
  const value=await res.json()
  if(!res.ok)throw Error(typeof value.detail==="string"?value.detail:"核对失败，请刷新并重试")
  return value
}

function Warnings({rows}:{rows:Warning[]}){
  return rows.map((w,i)=><details className="nsDifference" key={i}><summary>{w.message} · 查看依据</summary>
    {w.evidence_refs.map((v,j)=><p key={j}>{v}</p>)}</details>)
}
function Routes({paths}:{paths:Path[]}){
  return paths.map(path=><div className="nsPath" key={path.name}><b>{path.name} {path.people.join("、")}</b>
    <span>{path.events.join(" → ")}</span></div>)
}

export function CandidateReview({data,active,base,context,locked,lock,update,timeline}:Props){
  const {task_id,revision,thread_id,items}=data
  const key="ns.selection."+thread_id+"."+task_id
  const choices=available(items)
  const [ids,setIds]=useState<string[]>(()=>{
    try{return (JSON.parse(sessionStorage.getItem(key)??"[]") as string[]).filter(id=>choices.includes(id))}
    catch{return []}
  })
  const [error,setError]=useState("")
  const [busy,setBusy]=useState(false)
  const [preview,setPreview]=useState<{key:string;body:Preview;submission:string}>()
  const [ready,setReady]=useState(false)
  const [stale,setStale]=useState(false)
  const url=base+"/assist/tasks/"+task_id
  const params={...context,thread_id,view:"author"}
  const query=new URLSearchParams({...params,focus_event:String(context.focus_event??"")})
  if(context.focus_event===null)query.delete("focus_event")
  const address=url+"?"+query
  const ref=useRef(update)
  useEffect(()=>{ref.current=update})
  useEffect(()=>{
    if(!active||data.status!=="active")return
    let valid=true
    request(address).then((latest:Dialogue)=>{
      if(!valid)return
      if(latest.revision>revision){ref.current(latest);return}
      setStale(!!latest.stale)
      setReady(latest.revision===revision)
    }).catch(e=>{if(valid)setError(e.message)})
    return ()=>{valid=false}
  },[active,address,data.status,revision])
  const selectedKey=selectionKey(task_id,revision,ids)
  const plan=preview?.key===selectedKey?preview.body:undefined
  const disabled=locked||busy||!ready
  const open=active&&data.status==="active"
  function select(next:string[]){
    setIds(next);sessionStorage.setItem(key,JSON.stringify(next));setPreview(undefined);setError("")
  }
  async function submit(action:"review"|"cancel"|"save"){
    if(disabled)return
    const body={...params,revision}
    setBusy(true);lock(true);setError("")
    try{
      if(action==="cancel")update(await request(url+"/cancel",body))
      else if(action==="review"){
        const checked=await request(url+"/review",{...body,selected_item_ids:ids})
        setPreview({key:selectedKey,body:checked,submission:crypto.randomUUID()})
      }else if(plan&&preview){
        await request(url+"/submissions/"+preview.submission,{...body,selected_item_ids:ids,review_ref:plan.review_ref},"PUT")
        update(await request(address))
      }
    }catch(e){setError(e instanceof Error?e.message:"操作失败，请重试")}
    finally{setBusy(false);lock(false)}
  }
  if(!items.length&&!data.questions.length&&!data.receipts.length&&!data.notices.length&&data.status==="completed")return null
  return <div className="nsPlan nsDialogue">
    {data.notices.map((n,i)=><p key={i}>{n}</p>)}
    {data.receipts.map(r=><details key={r.submission_id}><summary>已采纳 {r.item_results.length} 项 · 查看回执</summary>
      {r.item_results.map(v=><div key={v.item_id}>{verbs[v.operation]} {v.subject} · {v.value} {v.setting_id?"命题 #"+v.setting_id:""}</div>)}</details>)}
    {!open&&<strong>{data.status==="cancelled"?"已取消，未采纳项不生效":data.status==="completed"?"本轮已完成":"历史版本 · 仅供回看"}</strong>}
    {data.questions.map(q=><p key={q.id}><strong>待确认　</strong>{q.text}</p>)}
    <Warnings rows={data.warnings}/>
    {!!items.length&&<>
      <Routes paths={data.paths}/>
      <div className="nsPick"><b>待核对 · {choices.length} 项</b>
        {open&&<><button disabled={disabled} onClick={()=>select(choices)}>全选可采纳项</button>
          <button disabled={disabled} onClick={()=>select([])}>清空选择</button></>}</div>
      {items.map(row=>{
        const deps=row.depends_on.filter(d=>!ids.includes(d))
        return <section className="nsClaim" key={row.id}>
          <label>{open&&row.status==="ready"&&<input type="checkbox" checked={ids.includes(row.id)} disabled={disabled}
            onChange={e=>select(selectItems(items,ids,row.id,e.target.checked))}/>}
            <strong>{row.section} · {row.subject}</strong>　{row.attribute} · {row.giver&&row.giver+" → "}{row.value}</label>
          <small>{row.status==="deferred"?"已暂缓":verbs[row.operation]} · {row.range} · {row.visibility}{row.identity&&" · 身份区分 "+row.identity}
            {row.group_id&&" · 联动选择 "+row.group_id}</small>
          {row.before.map(r=><small key={r.id}>原命题 #{r.id} v{r.version} · {r.value} · {r.period}</small>)}
          {open&&deps.length>0&&<button disabled={disabled} onClick={()=>select(selectItems(items,ids,row.id,true,true))}>
            连同依赖选择 · {deps.map(d=>items.find(r=>r.id===d)?.subject).join("、")}</button>}
          <details><summary>原文依据</summary>{row.source_refs.map((s,i)=><p key={i}>{s.source_ref.slice(0,7)}　{s.text}</p>)}</details>
        </section>
      })}
    </>}
    {stale&&<p role="alert">作品已变化，请发送补充消息重新核对。</p>}
    {error&&<p role="alert">{error}</p>}
    {open&&<>
      {plan&&<section className="nsPreview"><strong>本次将采纳 {plan.items.length} 项</strong><Routes paths={plan.paths}/>
        {plan.items.map(r=><p key={r.id}>{verbs[r.operation]} · {r.subject} · {r.attribute} · {r.operation==="transition"&&r.before.length===1?r.before[0].value+" → ":r.giver?r.giver+" → ":""}{r.value} · {r.range} · {r.visibility}</p>)}
        <Warnings rows={plan.warnings}/>
        {plan.changes.map((c,i)=><details key={i}><summary>{c.scope} · {c.subject} · {c.attribute}</summary>
          {c.before_items.map(r=>r.value).join("、")||"无"} → {c.after_items.map(r=>r.value).join("、")||"无"}
          <p>{c.locations.join("、")}</p></details>)}
      </section>}
      <div className="nsPick">
        {!!items.length&&<button className="primary-button" disabled={disabled||!ids.length||stale}
          onClick={()=>void submit(plan?"save":"review")}>{plan?"确认采纳所选":"预览所选"}（{ids.length}）</button>}
        <button disabled={disabled} onClick={()=>void submit("cancel")}>取消本轮</button>
        <button disabled={locked} onClick={timeline}>查看时间轴</button>
      </div>
    </>}
  </div>
}
