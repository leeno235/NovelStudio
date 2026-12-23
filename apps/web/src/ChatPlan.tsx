import "./ChatPlan.css"

type Fact={value:string;entity_id:number}
type Change={subject:string;attribute:string;scope?:string;before_items?:Fact[];after_items?:Fact[];before:Fact|null;after:Fact|null;locations:string[]}
export type TimelinePlan={
  plan_id:string
  revision:number
  lines:{name:string;person:string|null;events:string[]}[]
  changes:Change[]
}
type StoryEntry={
  section:"人物"|"世界观"|"剧情";subject:string;attribute:string;value:string
  start:string|null;end:string|null;line:string|null;giver:string|null;node:boolean;evidence:string|null
}
export type StoryPlan={
  plan_id:string;revision:number;text:string;focus:number|string|null
  lines:{name:string;people:string[];events:string[]}[];entries:StoryEntry[];changes:Change[]
}
export type ChatAction=({kind:"story";plan:StoryPlan}|{kind:"timeline";plan:TimelinePlan}|{kind:"project";name:string})&{result?:"confirmed"|"cancelled"}

function StoryGroups({story}:{story:StoryPlan}){
  return <>{(["人物","世界观","剧情"] as const).map(section=>{
    const entries=story.entries.filter(row=>row.section===section)
    if(!entries.length)return null
    return <section className="nsStoryGroup" key={section} aria-label={section+"候选"}>
      <strong>{section} · {entries.length}</strong>
      {entries.map((row,i)=>{
        const transfer=row.attribute==="持有人"&&story.entries.find(e=>e.subject===row.subject&&e.giver===row.value)
        const bound=row.end??(transfer?transfer.start:null)
        const period=row.node?"仅此节点":row.start?row.start+(bound?" 至 "+bound+" 前":" 起"):!story.lines.length&&story.focus?"仅当前选点":"全局"
        return <div key={i} className="nsStoryFact">
          <div><b>{row.subject}</b> · {row.giver?row.giver+" → "+row.value:row.attribute+" · "+row.value}</div>
          <small>{row.line??"仅作者"} · {period}{row.giver?" · 双方可回查此次交接":""}</small>
          {row.evidence&&<details><summary>原文依据</summary>{row.evidence}</details>}
        </div>
      })}
    </section>
  })}</>
}

export function ChatPlan({action,locked,decide,show}:{action:ChatAction;locked:boolean;decide:(save:boolean)=>void;show:()=>void}){
  const story=action.kind==="story"?action.plan:null
  const plan=action.kind==="timeline"?action.plan:story
  const titles=plan?.lines.flatMap(l=>l.events)??[]
  const common=new Set(titles.filter((t,i)=>titles.indexOf(t)!==i))
  return <div className="nsPlan">
    {plan?.lines.map(l=><div className="nsPath" key={l.name}>
      <strong>{l.name}{"people" in l?(l.people.length?" · "+l.people.join("、"):""):l.person&&" · "+l.person}</strong>
      <div>{l.events.map((event,i)=><span key={event}>{!!i&&" → "}<span className={common.has(event)?"joint":""}>{event}</span></span>)}</div>
    </div>)}
    {!!common.size&&<p>共同节点 · {[...common].join("、")}。其他节点各归其线。</p>}
    {story&&<StoryGroups story={story}/>}
    {!!plan?.lines.length&&<strong>{plan.changes.length?"生效范围变化 · "+plan.changes.length+" 项":"已有设定的生效范围无变化"}</strong>}
    {plan?.changes.map((item,index)=><div className="nsImpact" key={index}>
      <b>{item.scope??"全书"} · {item.subject} #{(item.before??item.after)?.entity_id} · {item.attribute}</b>
      <div>{item.before_items?.map(r=>r.value).join("、")||item.before?.value||"无生效值"} → {item.after_items?.map(r=>r.value).join("、")||item.after?.value||"无生效值"}</div>
      <ul>{item.locations.map((label,i)=><li key={i}>{label}</li>)}</ul>
    </div>)}
    <div className="nsDecision">
      {action.result==="cancelled"?"已取消":action.result==="confirmed"?<>
        已确认{!!plan?.lines.length&&<button disabled={locked} onClick={show}>查看时间轴</button>}
      </>:<>
        <button disabled={locked} onClick={()=>decide(true)}>{story?"确认保存全部关联":plan?plan.changes.length?"确认影响并保存":"确认编排":"确认创建作品"}</button>
        <button disabled={locked} onClick={()=>decide(false)}>取消</button>
      </>}
    </div>
  </div>
}
