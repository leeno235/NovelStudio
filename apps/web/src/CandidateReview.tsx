import {useEffect,useRef,useState} from "react"
import {apiFetch} from "./localApi"
import {available,bulkChoices,isRemoval,changeTargets,selectItems,selectionKey,ruleApprovals,type TargetEdit,type DefinitionEdit} from "./candidateSelection"
import {formatTerms,type Condition} from "./ruleConditions"
import "./ChatPlan.css"

type Outcome={source?:number;action:string;content?:string;value:boolean|null}
type Definition={ref:string;meaning:string;version:number;evidence:string}
type Claim={id:string;section:string;subject:string;attribute:string;value:string;giver?:string
  review_fields?:string[];review_context?:string
  definition?:Definition
  definition_options?:Definition[]
  requires_definition_choice?:boolean
  separate_definition?:boolean
  requires_condition_approval?:boolean
  triggerless_effects?:number[]
  actor_ids?:(number|null)[]
  rule_notes?:string[]
  model_excerpt?:string
  rule?:{meaning?:string;roles:{name:string;role:string;section:string;use:"participant"|"target"|"observer"}[]
    effects:{result:string;outcome?:Outcome;targets:number[];when:Condition[];only_if:Condition[];unless:Condition[];condition_text?:string;reason?:string}[]}
  identity?:string;group_id:string;depends_on:string[];visibility:string;range:string;operation:string;status:string
  before:{id:number;version:number;value:string;period:string}[]
  source_refs:{source_ref:string;text:string;occurrence:number}[]}
type Warning={message:string;evidence_refs:string[];item_ids?:string[]}
type Path={name:string;people:string[];events:string[]}
type Change={subject:string;attribute:string;scope:string;locations:string[];before_items:{value:string}[];after_items:{value:string}[]}
export type Dialogue={task_id:string;revision:number;primary_task:string;thread_id:string;reply:string;execution_model:string
  sources?:string[]
  supplement_ids?:string[]
  blocked_facts?:{subject:string;attribute:string;value:string;reason:string;verified_quote:string|null}[]
  items:Claim[];paths:Path[];questions:{text:string;id:string}[];warnings:Warning[];notices:string[];status:string;stale?:boolean;read_only?:boolean
  receipts:{submission_id:string;item_results:{item_id:string;subject:string;value:string;operation:string;setting_id?:number
    review_fields?:string[];definition_meaning?:string;definition_version?:number|null;definition_evidence?:string}[]}[]}
type Preview={review_ref:string;items:Claim[];warnings:Warning[];changes:Change[];paths:Path[]}
type Props={data:Dialogue;base:string;active:boolean;locked:boolean;context:{provider:string;model:string;focus_event:string|number|null}
  update:(data:Dialogue)=>void;lock:(v:boolean)=>void;timeline:()=>void}
const verbs:Record<string,string>={rule:"保存关系依据",line:"建立线路",handover:"交接",add:"新增",coexist:"并存",correct:"修正",end:"结束生效",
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

type Rule=NonNullable<Claim["rule"]>
function effectTargets(rule:Rule,indices:number[]){
  const implicit=indices.length===0
  const names=implicit?rule.roles.filter(r=>r.use==="target"):indices.map(i=>rule.roles[i-1])
  if(implicit&&(rule.effects.length!==1||names.length!==1))return null
  if(names.some(r=>r?.use!=="target"))return null
  return {implicit,label:names.map(r=>r.name).join("、")}
}

// Old conversations may still contain proposals made before per-result validation.
function missingTargets(row:Claim){
  const rule=row.rule
  return rule?.effects.some(e=>!effectTargets(rule,e.targets))
}

function Conclusion({rule,outcome,target}:{rule:Rule;outcome:Outcome;target:string}){
  const source=outcome.source?rule.roles[outcome.source-1]?.name:undefined
  const verdict=outcome.value===true?"成立":outcome.value===false?"明确不成立":"未定"
  return <div className="nsConclusion">
    <b>{source?source+" → "+target:"作用对象　"+target}</b>
    <span>动作或属性　{outcome.action}</span>
    {outcome.content&&<span>作用内容　{outcome.content}</span>}
    <strong data-value={String(outcome.value)}>规则结论　{verdict}</strong>
  </div>
}

type TargetReview={edits:TargetEdit[];disabled:boolean;change:(edit:TargetEdit,original:number[])=>void}
function TargetPicker({id,rule,index,review}:{id:string;rule:Rule;index:number;review:TargetReview}){
  const effect=index+1
  const clause=rule.effects[index]
  const roles=rule.roles.map((r,i)=>({...r,slot:i+1})).filter(r=>r.use!=="observer")
  const original=clause.targets.length?clause.targets:roles.filter(r=>r.use==="target").map(r=>r.slot)
  const edit=review.edits.find(e=>e.item_id===id&&e.effect===effect)
  const chosen=edit?.targets??original
  const content=clause.outcome?.content
  const sameName=(slots:number[])=>!!content&&original.some(i=>slots.includes(i)&&rule.roles[i-1].name===content)
  if(roles.length<2&&!sameName(original))return null
  function change(targets:number[],omit=edit?.omit_repeated_content){
    review.change({item_id:id,effect,targets,...(omit&&sameName(targets)?{omit_repeated_content:true}:{})},original)
  }
  return <details className="nsTargets" data-changed={!!edit}>
    <summary>调整作用对象 · {edit?"本次选择":"可多选"}　{chosen.map(i=>rule.roles[i-1].name).join("、")||"尚未选择"}
      {edit?.omit_repeated_content&&" · 移除同名内容"}</summary>
    <fieldset disabled={review.disabled}>
      <legend>第 {effect} 项作用对象</legend>
      <div className="nsTargetOptions">{roles.map(r=><label key={r.slot}>
        <input type="checkbox" checked={chosen.includes(r.slot)} onChange={e=>change(e.target.checked
          ?[...chosen,r.slot]:chosen.filter(i=>i!==r.slot))}/>
        {r.name} · {r.role}{clause.outcome?.source===r.slot&&"（来源）"}
      </label>)}</div>
      {sameName(chosen)&&<label className="nsRepeated"><input type="checkbox" checked={!!edit?.omit_repeated_content}
        onChange={e=>change(chosen,e.target.checked)}/>「{content}」只是重复填写的对象，移除同名作用内容</label>}
      <small>只调整这一项。对象的条件或结论不同时，请分开描述。</small>
      {edit&&<button type="button" onClick={()=>change(original,false)}>恢复原提议</button>}
    </fieldset>
    {!chosen.length&&<p role="alert">第 {effect} 项至少选择一个作用对象，才能预览。</p>}
  </details>
}

type MeaningReview={edits:DefinitionEdit[];disabled:boolean;change:(edit:DefinitionEdit)=>void}

function Meaning({row,control}:{row:Claim;control?:MeaningReview}){
  const options=row.definition_options??[]
  const proposed=row.rule?.meaning
  if(!options.length)return proposed?<p><b>本次释义</b>　{proposed}</p>:null
  const edit=control?.edits.find(e=>e.item_id===row.id)
  const selected=edit?(edit.definition_ref??"none"):
    row.requires_definition_choice?"pending":row.definition?.ref??(proposed?"new":"none")
  const choice=options.find(o=>o.ref===selected)
  return <div className="nsMeaning">
    {control&&<label>采用的释义
      <select aria-label={row.subject+"采用的释义"} disabled={control.disabled} value={selected}
        onChange={e=>control.change({item_id:row.id,definition_ref:e.target.value==="none"?null:e.target.value})}>
        {row.requires_definition_choice&&<option value="pending" disabled>请选择如何处理同名释义</option>}
        {options.map(o=><option key={o.ref} value={o.ref}>沿用 · {o.meaning}（第 {o.version} 版）</option>)}
        {proposed&&<option value="new">使用本次原文 · {proposed}</option>}
        <option value="none">只记录本次关系，暂不绑定释义</option>
      </select>
    </label>}
    {choice?<><p><b>沿用已确认释义 · 第 {choice.version} 版</b>　{choice.meaning}</p>
      <small>释义出处　{choice.evidence}</small></>:
      selected==="none"?<p>仅记录本次关系，不沿用同名释义。</p>:
      <p><b>本次释义</b>　{proposed}</p>}
    {selected==="pending"&&<p role="alert">已有同名关系。请先选择释义，原有定义不会被修改。</p>}
    {selected==="new"&&(row.requires_definition_choice||row.separate_definition)&&
      <small>将另存这项释义，原有定义保持不变。</small>}
  </div>
}

function RuleDetails({row,review,meaningReview}:{row:Claim;review?:TargetReview;meaningReview?:MeaningReview}){
  const rule=row.rule
  if(!rule)return null
  const uses={participant:"参与",target:"作用对象",observer:"旁观"}
  const unlinked=rule.roles.filter((r,i)=>r.use==="target"&&rule.effects.length>0&&
    rule.effects.every(e=>e.targets.length>0&&!e.targets.includes(i+1)))
  return <div className="nsRule">
    {row.model_excerpt&&<div className="nsQuoteCheck">
      <b>模型摘录漏掉了名称「{row.subject}」</b>
      <p>模型摘录　{row.model_excerpt}</p>
      <p>拟保留的完整原文　{row.value}</p>
      <small>请核对两段是否属于同一条规则。若涉及其他条款，请取消选择并分别说明。</small>
    </div>}
    <Meaning row={row} control={meaningReview}/>
    {row.rule_notes?.map(note=><p key={note} role="alert">{note}</p>)}
    {!!row.triggerless_effects?.length&&<p role="alert">请核对原文中是否有遗漏的触发条件。如有遗漏，请补充条件后重发完整规则原文，或改为按原文保留。</p>}
    <div>{rule.roles.map((r,i)=><span key={i}>{r.name} · {r.role}（{uses[r.use]}）
      {r.section} · {row.actor_ids?.[i]?"关联已有档案":"新建档案"}</span>)}</div>
    {!!unlinked.length&&<p role="alert">{unlinked.map(r=>r.name).join("、")}被列为作用对象，但没有结果指向该角色。请核对角色归属。</p>}
    {rule.effects.map((effect,i)=>{
      const target=effectTargets(rule,effect.targets)
      const trigger=formatTerms(effect.when,rule.roles)
      const required=formatTerms(effect.only_if,rule.roles)
      const exception=formatTerms(effect.unless,rule.roles,"或")
      return <div key={i} className="nsClause">
        {review?.edits.some(e=>e.item_id===row.id&&e.effect===i+1)&&<small>下方为原提议，调整后的结果请在预览中核对。</small>}
        {row.triggerless_effects?.includes(i+1)&&<p><b>第 {i+1} 项未设触发条件。</b>
          {exception.label?"仅受下列例外限制。":"将按无条件规则处理。"}</p>}
        {trigger.label&&<p>触发条件　{trigger.label}</p>}
        {required.label&&<p>必要条件　{required.label}</p>}
        {exception.label&&<p>例外　{exception.label}</p>}
        {[...new Set([...trigger.notes,...required.notes,...exception.notes])].map(note=><small key={note}>{note}</small>)}
        {effect.condition_text&&<p><b>按原文保留</b>　{effect.condition_text}</p>}
        {effect.reason&&<small>{effect.reason}</small>}
        {target?<>{effect.outcome
          ?<><Conclusion rule={rule} outcome={effect.outcome} target={target.label}/><p>结果原文　{effect.result}</p></>
          :<p>可能结果　{target.label} · {effect.result}</p>}
          {target.implicit&&<small>按唯一作用对象推定，请核对。</small>}</>
          :<p role="alert">第 {i+1} 项结果「{effect.result}」的作用对象未明确。请补充对象后重新核对这条规则。</p>}
        {target&&review&&<TargetPicker id={row.id} rule={rule} index={i} review={review}/>}
      </div>
    })}
    <small>只保存关系和依据，不会自动发生剧情变化。</small>
  </div>
}

type ApprovalField="approved"|"triggerlessApproved"|"quoteApproved"
export function RulePreview({row,disabled,approved,triggerlessApproved,quoteApproved,onApproval}:{
  row:Claim;disabled:boolean;approved:boolean;triggerlessApproved:boolean;quoteApproved:boolean
  onApproval:(field:ApprovalField,checked:boolean)=>void
}){
  const positions=row.triggerless_effects??[]
  const needsReview=row.requires_condition_approval||positions.length>0||!!row.model_excerpt
  const hasExceptions=positions.some(n=>row.rule?.effects[n-1]?.unless.length)
  return <div className={needsReview?"nsConditionReview":"nsConditionSummary"}>
    <strong>{row.subject} · {row.model_excerpt?"请核对原文和作用":needsReview?"请核对条件":"条件与作用"}</strong>
    <RuleDetails row={row}/>
    {row.model_excerpt&&<label><input type="checkbox" disabled={disabled} checked={quoteApproved}
      onChange={e=>onApproval("quoteApproved",e.target.checked)}/>
      我已核对名称和摘录属于同一条规则，同意按上方完整原文保存。</label>}
    {row.requires_condition_approval&&<label><input type="checkbox" disabled={disabled} checked={approved}
      onChange={e=>onApproval("approved",e.target.checked)}/>
      {positions.length?"同意按原文保存标出的条件。":"同意按原文保存这条规则。"}条件是否满足留待判断。</label>}
    {positions.length>0&&<label><input type="checkbox" disabled={disabled} checked={triggerlessApproved}
      onChange={e=>onApproval("triggerlessApproved",e.target.checked)}/>
      我已核对原文，确认第 {positions.join("、")} 项不设触发条件。{hasExceptions&&"所列例外仍需判断。"}</label>}
  </div>
}

export function CandidateReview({data,active,base,context,locked,lock,update,timeline}:Props){
  const {task_id,revision,thread_id}=data
  const all=data.items.map(row=>missingTargets(row)?{...row,status:"blocked"}:row)
  const added=all.filter(r=>data.supplement_ids?.includes(r.id))
  const earlier=all.filter(r=>!data.supplement_ids?.includes(r.id))
  const [showEarlier,setShowEarlier]=useState(false)
  const supplement=!!data.supplement_ids&&!showEarlier
  const items=supplement?added:earlier
  const key="ns.selection."+thread_id+"."+task_id+(supplement?".supplement":"")
  const choices=available(items)
  const ordinary=bulkChoices(items)
  const [ids,setIds]=useState<string[]>(()=>{
    try{return (JSON.parse(sessionStorage.getItem(key)??"[]") as string[]).filter(id=>choices.includes(id))}
    catch{return []}
  })
  const [error,setError]=useState("")
  const [busy,setBusy]=useState(false)
  const [preview,setPreview]=useState<{key:string;body:Preview;submission:string}&Record<ApprovalField|"interpretations"|"removals",string[]>>()
  const [keepText,setKeepText]=useState<string[]>([])
  const [edits,setEdits]=useState<TargetEdit[]>([])
  const [definitions,setDefinitions]=useState<DefinitionEdit[]>([])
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
  const selectedKey=selectionKey(task_id,revision,ids,keepText,edits,definitions)
  const plan=preview?.key===selectedKey?preview.body:undefined
  const approvals=plan&&preview?ruleApprovals(plan.items,preview.approved,preview.triggerlessApproved,preview.quoteApproved,
    preview.interpretations,preview.removals):null
  const disabled=locked||busy||!ready
  const open=active&&data.status==="active"
  const incomplete=edits.some(e=>!e.targets.length)||items.some(r=>ids.includes(r.id)&&r.requires_definition_choice&&
    !definitions.some(d=>d.item_id===r.id))
  const meaningReview:MeaningReview={edits:definitions,disabled:disabled||stale,change:edit=>{
    setDefinitions(current=>[...current.filter(e=>e.item_id!==edit.item_id),edit])
    setPreview(undefined);setError("")
  }}
  const targetReview:TargetReview={edits,disabled:disabled||stale,change:(edit,original)=>{
    setEdits(current=>changeTargets(current,edit,original))
    setPreview(undefined);setError("")
  }}
  function select(next:string[]){
    setDefinitions(current=>current.filter(e=>next.includes(e.item_id)))
    setEdits(current=>current.filter(e=>next.includes(e.item_id)))
    setKeepText(current=>current.filter(id=>next.includes(id)))
    setIds(next);sessionStorage.setItem(key,JSON.stringify(next));setPreview(undefined);setError("")
  }
  async function dismiss(item_id:string){
    if(disabled||stale)return
    setBusy(true);lock(true);setError("")
    try{update(await request(url+"/dismiss",{...params,revision,item_id}))}
    catch(e){setError(e instanceof Error?e.message:"放弃失败，请重试")}
    finally{setBusy(false);lock(false)}
  }
  async function submit(action:"review"|"cancel"|"save"){
    if(disabled||(action!=="cancel"&&(incomplete||stale)))return
    const body={...params,revision}
    const selection={...body,selected_item_ids:ids,...(keepText.length?{preserve_rule_ids:keepText}:{}),
      ...(edits.length?{target_edits:edits}:{}),...(definitions.length?{definition_edits:definitions}:{})}
    setBusy(true);lock(true);setError("")
    try{
      if(action==="cancel")update(await request(url+"/cancel",body))
      else if(action==="review"){
        const checked=await request(url+"/review",selection)
        setPreview({key:selectedKey,body:checked,submission:crypto.randomUUID(),approved:[],triggerlessApproved:[],quoteApproved:[],
          interpretations:[],removals:[]})
      }else if(plan&&preview&&approvals){
        await request(url+"/submissions/"+preview.submission,{...selection,review_ref:plan.review_ref,...approvals},"PUT")
        update(await request(address))
      }
    }catch(e){setError(e instanceof Error?e.message:"操作失败，请重试")}
    finally{setBusy(false);lock(false)}
  }
  const empty=data.status==="completed"&&!all.length&&!data.questions.length&&!data.receipts.length
  const blockedPreview=plan?.items.some(missingTargets)
  const justReading=empty&&data.read_only
  return <div className={justReading?"nsDialogue nsReplyMeta":"nsPlan nsDialogue"}>
    {justReading&&<small role="status" title="没有改动作品资料">只读</small>}
    {!!data.sources?.length&&<details><summary>参考设定 · {data.sources.length}</summary>
      {data.sources.map((line,i)=><p key={i}>{line}</p>)}
    </details>}
    {empty&&!data.read_only&&<p role="status" className="nsOutcome">本轮未生成可采纳的候选，正式资料没有变化。</p>}
    {data.notices.map((n,i)=><p key={i}>{n}</p>)}
    {data.receipts.map(r=><details key={r.submission_id}><summary>已采纳 {r.item_results.length} 项 · 查看回执</summary>
      {r.item_results.map(v=><div key={v.item_id}>{verbs[v.operation]} {v.subject} · {v.value} {v.setting_id?"命题 #"+v.setting_id:""}
        {v.review_fields?.length&&<small>已核对归纳的{v.review_fields.join("、")}</small>}
        {v.definition_meaning&&<p>{v.definition_evidence?"沿用释义":"确认释义"} · 第 {v.definition_version} 版　{v.definition_meaning}</p>}
        {v.definition_evidence&&<p>释义出处　{v.definition_evidence}</p>}
        {v.operation==="rule"&&v.definition_version===null&&<p>本次关系未绑定释义。</p>}
      </div>)}</details>)}
    {!open&&!empty&&<strong>{data.status==="cancelled"?"已取消，未采纳项不生效":data.status==="completed"?"本轮已完成":"历史版本 · 仅供回看"}</strong>}
    {data.supplement_ids&&!!earlier.length&&<div className="nsPick">
      <button aria-pressed={supplement} disabled={busy} onClick={()=>{select([]);setShowEarlier(false)}}>本次补录（{added.length}）</button>
      <button aria-pressed={!supplement} disabled={busy} onClick={()=>{select([]);setShowEarlier(true)}}>此前待核对（{earlier.length}）</button>
    </div>}
    {supplement&&<small>仅补充遗漏内容或追加出处。此前的待核对项单独处理。</small>}
    {data.blocked_facts?.map((row,i)=><div className="nsBlocked" key={i}>
      <strong>暂不能采纳 · {row.subject} · {row.attribute} · {row.value}</strong>
      <p>{row.reason}</p>
      <small>{row.verified_quote?"可定位原文　"+row.verified_quote:"未定位到对应引文，请在对话中补充原文。"}</small>
    </div>)}
    {data.questions.filter(q=>!data.blocked_facts?.some(r=>r.reason===q.text)).map(q=><p key={q.id}><strong>待确认　</strong>{q.text}</p>)}
    <Warnings rows={data.warnings.filter(w=>!w.item_ids?.length||w.item_ids.some(id=>items.some(r=>r.id===id)))}/>
    {!!items.length&&<>
      {!supplement&&<Routes paths={data.paths}/>}
      <div className="nsPick"><b>待核对 · {choices.length} 项</b>
        {open&&choices.length>0&&<>{!!ordinary.length&&<button disabled={disabled} onClick={()=>select(ordinary)}>
          {ordinary.length===choices.length?"全选可采纳项":"仅选普通项"}</button>}
          <button disabled={disabled} onClick={()=>select([])}>清空选择</button></>}</div>
      {items.map(row=>{
        const deps=row.depends_on.filter(d=>!ids.includes(d))
        return <section className="nsClaim" key={row.id}>
          <label>{open&&choices.includes(row.id)&&<input type="checkbox" checked={ids.includes(row.id)} disabled={disabled}
            onChange={e=>select(selectItems(items,ids,row.id,e.target.checked))}/>}
            <strong>{row.section} · {row.subject}</strong>　{row.attribute} · {row.giver&&row.giver+" → "}{row.value}</label>
          <small>{row.status==="deferred"?"已暂缓":verbs[row.operation]} · {row.range} · {row.visibility}{row.identity&&" · 身份区分 "+row.identity}
            {row.group_id&&" · 联动选择 "+row.group_id}</small>
          {row.before.map(r=><small key={r.id}>原命题 #{r.id} v{r.version} · {r.value} · {r.period}</small>)}
          {!!row.review_fields?.length&&<div className="nsQuoteCheck">
            <strong>{row.review_fields.includes("主体指代")?"同一段引文用于多个主体，请核对指代":row.review_fields.join("、")+"由模型归纳 · 请对照原文"}</strong>
            <p>{row.source_refs[0]?.text}</p>
            {row.review_context&&row.review_context!==row.source_refs[0]?.text&&<details>
              <summary>查看上下文</summary><p>{row.review_context}</p></details>}
            {open&&!row.group_id&&!all.some(r=>r.depends_on.includes(row.id))&&<button disabled={disabled||stale}
              onClick={()=>void dismiss(row.id)}>放弃本项</button>}
          </div>}
          <RuleDetails row={row} review={open&&row.status==="ready"&&ids.includes(row.id)?targetReview:undefined}
            meaningReview={open&&row.status==="ready"&&ids.includes(row.id)?meaningReview:undefined}/>
          {open&&ids.includes(row.id)&&row.rule?.effects.some(c=>!c.condition_text)&&
            <label className="nsKeepText"><input type="checkbox" disabled={disabled} checked={keepText.includes(row.id)}
              onChange={e=>{setPreview(undefined);setKeepText(e.target.checked?[...keepText,row.id]:keepText.filter(k=>k!==row.id))}}/>
              拆分会改变原意，改为按原文保留整条规则，所有作用暂不自动判断</label>}
          {open&&choices.includes(row.id)&&deps.length>0&&<button disabled={disabled} onClick={()=>select(selectItems(items,ids,row.id,true,true))}>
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
        {preview&&plan.items.filter(r=>r.review_fields?.length||isRemoval(r)).map(r=>{
          const removal=isRemoval(r)
          const field=removal?"removals":"interpretations"
          const verified=preview[field]
          return <div key={r.id} className={removal?"nsBlocked":"nsQuoteCheck"}>
            <strong>{r.subject} · {r.attribute} · {r.value}</strong>
            {removal?r.before.map(v=><p key={v.id}>原命题 #{v.id} v{v.version} · {v.value} · {v.period}</p>)
              :<p>原文　{r.source_refs[0]?.text}</p>}
            <label><input type="checkbox" checked={verified.includes(r.id)} disabled={disabled||stale}
              onChange={e=>setPreview({...preview,[field]:e.target.checked?[...verified,r.id]:verified.filter(k=>k!==r.id)})}/>
              {removal?"已核对原命题，确认"+verbs[r.operation]+"所列记录":"已对照原文，认可归纳的"+r.review_fields?.join("、")}</label>
          </div>
        })}
        {preview&&plan.items.filter(r=>r.rule).map(r=><RulePreview key={r.id} row={r} disabled={disabled}
          approved={preview.approved.includes(r.id)} triggerlessApproved={preview.triggerlessApproved.includes(r.id)}
          quoteApproved={preview.quoteApproved.includes(r.id)}
          onApproval={(field,checked)=>setPreview({...preview,
            [field]:checked?[...preview[field],r.id]:preview[field].filter(k=>k!==r.id)})}/>)}
        <Warnings rows={plan.warnings}/>
        {plan.changes.map((c,i)=><details key={i}><summary>{c.scope} · {c.subject} · {c.attribute}</summary>
          {c.before_items.map(r=>r.value).join("、")||"无"} → {c.after_items.map(r=>r.value).join("、")||"无"}
          <p>{c.locations.join("、")}</p></details>)}
      </section>}
      <div className="nsPick">
        {!!choices.length&&<button className="primary-button" disabled={disabled||!ids.length||stale||incomplete||blockedPreview||!!plan&&!approvals}
          onClick={()=>void submit(plan?"save":"review")}>{plan?"确认采纳所选":"预览所选"}（{ids.length}）</button>}
        <button disabled={disabled} onClick={()=>void submit("cancel")}>{data.supplement_ids&&earlier.length?"取消全部未采纳项":"取消本轮"}</button>
        <button disabled={locked} onClick={timeline}>查看时间轴</button>
      </div>
    </>}
  </div>
}
