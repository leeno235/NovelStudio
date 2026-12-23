import {useEffect,useState} from "react"
import {apiFetch} from "./localApi"

export type RangeSpec={start_event:Position|null;end_event:Position|null}
export type Moment={storyline_ids:number[];id:number;title:string;chapter:string|null;description:string}
export type Named={id:number;name:string}
export type Handover={event_id:number;entity_id:number;subject:string;sender:string;recipient:string;from_line:number;to_line:number}
export type Line={
  handovers?:Handover[]
  storylines:Named[];people:Named[];knowledge_revision:string
  members:(RangeSpec&{id:number;entity_id:number;storyline_id:number})[]
  events:Moment[];layers:number[][];edges:[number,number][];revision:number}
export const globalRange:RangeSpec={start_event:null,end_event:null}
export const point=(id:Position|null):RangeSpec=>({start_event:id,end_event:id})
export function useLine(project?:number,refresh=0){
  const [result,setResult]=useState<{project:number;line?:Line;failed?:boolean}>()
  useEffect(()=>{
    if(!project)return
    const abort=new AbortController()
    const load=()=>apiFetch("http://127.0.0.1:8000/api/projects/"+project+"/timeline",{signal:abort.signal,cache:"no-store"})
      .then(async r=>{
        if(!r.ok)throw Error()
        const line=await r.json()
        if(!abort.signal.aborted)setResult({project,line})
      }).catch(()=>{if(!abort.signal.aborted)setResult({project,failed:true})})
    void load()
    window.addEventListener("focus",load)
    window.addEventListener("novel-facts",load)
    return ()=>{abort.abort();window.removeEventListener("focus",load);window.removeEventListener("novel-facts",load)}
  },[project,refresh])
  return result?.project===project?result:undefined
}

export type Position=number|string
export function gap(p:Position|null){
  if(typeof p!=="string")return null
  const [left,right,tick]=p.split(":").map(Number)
  return {left,right,tick}
}
export function validPosition(line:Line|undefined,p:Position){
  const g=gap(p)
  return !!line&&(g?Number.isInteger(g.tick)&&g.tick>0&&g.tick<10000&&line.edges.some(([a,b])=>a===g.left&&b===g.right):line.events.some(e=>e.id===p))
}
export function between(left:number,right:number,tick:number):Position{
  return tick<=0?left:tick>=10000?right:[left,right,tick].join(":")
}
export function labelOf(line:Line|undefined,id:Position):string{
  const g=gap(id)
  if(g)return labelOf(line,g.left)+" → "+labelOf(line,g.right)+" · "+g.tick/100+"%"
  return line?.events.find(e=>e.id===id)?.title??"节点 #"+id
}
export function rangeName(range:RangeSpec,line?:Line){
  const {start_event:a,end_event:b}=range
  if(!a)return b?"全局，至 "+labelOf(line,b)+" 前":"全局"
  if(a===b)return "仅在 · "+labelOf(line,a)
  return "从 "+labelOf(line,a)+(b?" 到 "+labelOf(line,b)+" 前":" 起")
}
