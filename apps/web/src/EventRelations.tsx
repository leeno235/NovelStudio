import {useMemo,useState} from "react"

type Relations={predecessors:number[];successors:number[]}
type Links=ReadonlyMap<number,number[]>
type Props={
  joint?:boolean
  draft:Relations&{id?:number;title:string}
  incoming:Links
  outgoing:Links
  nodes:ReadonlyMap<number,{title:string}>
  ids:number[]
  disabled:boolean
  onChange:(relations:Relations)=>void
}

// Follow the draft's direct links first. Its saved links are being replaced.
function routes(next:Links,id:number|undefined,direct:number[]){
  // One shortest path per reachable event, with null denoting the draft.
  const via=new Map<number,number|null>()
  for(const n of direct)via.set(n,null)
  for(const n of via.keys()){
    for(const neighbor of next.get(n)??[]){
      if(neighbor!==id&&!via.has(neighbor))via.set(neighbor,n)
    }
  }
  return via
}

export function EventRelations({draft,joint,incoming,outgoing,nodes,ids,disabled,onChange}:Props){
  const {id,predecessors,successors}=draft
  const [expanded,setExpanded]=useState(!!joint)
  const [selected,setSelected]=useState<number>()
  const beforeIds=useMemo(()=>new Set(predecessors),[predecessors])
  const afterIds=useMemo(()=>new Set(successors),[successors])
  const paths=useMemo(()=>{
    if(!expanded)return
    const earlier=routes(incoming,id,predecessors)
    const later=routes(outgoing,id,successors)
    return {earlier,later,conflict:predecessors.find(n=>later.has(n))}
  },[expanded,incoming,outgoing,id,predecessors,successors])
  const name=(n:number)=>"#"+n+" "+nodes.get(n)!.title
  const current=(id===undefined?"":"#"+id+" ")+(draft.title.trim()||"本事件")

  function bound(key:keyof Relations,caption:string){
    const chosen=draft[key]
    const opposite=key==="predecessors"?afterIds:beforeIds
    if(chosen.length>1)return <div>{caption}<small>{chosen.map(name).join("、")}（请在下方逐项调整）</small></div>
    return <label>{caption}
      <select value={chosen[0]??""} onChange={e=>{
        const value=e.target.value
        onChange({predecessors,successors,[key]:value?[Number(value)]:[]})
      }}>
        <option value="">暂不指定</option>
        {ids.map(n=><option key={n} value={n} disabled={opposite.has(n)}>{name(n)}</option>)}
      </select>
    </label>
  }

  function setDirect(n:number,value:string){
    const before=predecessors.filter(p=>p!==n),after=successors.filter(p=>p!==n)
    if(value==="before")before.push(n)
    if(value==="after")after.push(n)
    onChange({predecessors:before,successors:after})
  }

  function path(n:number,via:Map<number,number|null>){
    const names=[name(n)]
    let step=via.get(n)
    while(step!=null){
      names.push(name(step))
      step=via.get(step)
    }
    names.push(current)
    return names
  }

  function explain(n:number){
    if(!paths)return null
    const {earlier,later}=paths
    const before=earlier.has(n)
    if(!before&&!later.has(n))return <div className="timeProof" role="status">
      「{current}」与「{name(n)}」先后未定。两个方向都没有已知的先后路径。
    </div>
    const chain=before?path(n,earlier):path(n,later).reverse()
    return <div className="timeProof" role="status">
      「{chain[0]}」早于「{chain.at(-1)}」。{chain.length===2?"这是直接指定的关系。":"可沿下面的路径推导。"}
      <div className="timePath">{chain.map((s,i)=><span key={i}>{s}</span>)}</div>
    </div>
  }

  return <fieldset disabled={disabled}>
    <legend>本事件的发生顺序（可选）</legend>
    <div className="timeBounds">
      {bound("predecessors","发生在以下事件之后")}
      {bound("successors","发生在以下事件之前")}
    </div>
    <small>只选能确定的关系。两边都留空，顺序就暂时未定。</small>
    <details className="timeDetails" open={expanded} onToggle={e=>setExpanded(e.currentTarget.open)}>
      <summary>逐项设置与查看先后依据</summary>
      {paths?.conflict!==undefined&&<div role="alert">
        先后关系形成循环，请调整。{[...path(paths.conflict,paths.later).reverse(),current].join(" → ")}
      </div>}
      {paths&&<div className="timeRelations">
        {ids.map(n=>{
          const direct=beforeIds.has(n)?"before":afterIds.has(n)?"after":""
          const verdict=paths.earlier.has(n)?"早于本事件":paths.later.has(n)?"晚于本事件":"先后未定"
          return <div className="timeRelation" key={n}>
            <div className="timeRelationRow">
              <span>{name(n)}</span>
              <select aria-label={"与事件 "+n+" 的关系"} value={direct} onChange={e=>setDirect(n,e.target.value)}>
                <option value="">无直接关系</option><option value="before">早于本事件</option><option value="after">晚于本事件</option>
              </select>
            </div>
            {paths.conflict===undefined&&<>
              <button type="button" aria-expanded={selected===n} aria-label={name(n)+" "+verdict+(selected===n?"，收起依据":"，为什么？")}
                onClick={()=>setSelected(selected===n?undefined:n)}>{verdict} · {selected===n?"收起依据":"为什么？"}</button>
              {selected===n&&explain(n)}
            </>}
          </div>
        })}
      </div>}
    </details>
  </fieldset>
}
