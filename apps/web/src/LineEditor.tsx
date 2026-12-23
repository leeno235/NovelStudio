import {useState} from "react"
import {apiFetch} from "./localApi"
import {rangeName, type Line} from "./storyTimeData"

type Props={url:string;board:Line;disabled:boolean;reload:()=>void}
export function LineEditor({url,board,disabled,reload}:Props){
  const [name,setName]=useState("")
  const [rename,setRename]=useState(0)
  const [person,setPerson]=useState(0)
  const [busy,setBusy]=useState(false)
  const [error,setError]=useState("")
  const {storylines,people,events,members,revision}=board
  async function submit(path:string,method:string,fields:object){
    setBusy(true);setError("")
    try{
      const r=await apiFetch(url+path,{method,headers:{"Content-Type":"application/json"},body:JSON.stringify({...fields,revision})})
      const result=await r.json()
      if(!r.ok)throw Error(typeof result.detail==="string"?result.detail:"请检查名称与时期")
      if(path==="/members")setPerson(result.id)
      else {setName("");setRename(0)}
      reload()
    }catch(e){setError(e instanceof Error?e.message:"未能登记，请重试")}
    finally{setBusy(false)}
  }
  return <details className="lineEditor">
    <summary>情节线与人物归属 · {storylines.length} 条线</summary>
    <p>先登记人物与线路，再给事件勾选归属。人物可以参与多条线，物件的可见范围在采纳设定时单独指定。</p>
    <fieldset disabled={disabled||busy}>
      <form onSubmit={e=>{e.preventDefault();void submit(rename?"/"+rename:"",rename?"PUT":"POST",{name})}}>
        <select aria-label="编辑情节线" value={rename} onChange={e=>{
          const id=Number(e.target.value);setRename(id);setName(storylines.find(l=>l.id===id)?.name??"")
        }}>
          <option value={0}>新建情节线</option>
          {storylines.map(l=><option key={l.id} value={l.id}>改名 · {l.name}</option>)}
        </select>
        <input required maxLength={80} aria-label="情节线名称" placeholder="情节线名称" value={name} onChange={e=>setName(e.target.value)}/>
        <button type="submit" className="timePrimary">{rename?"保存名称":"添加情节线"}</button>
      </form>
      {!!storylines.length&&<form onSubmit={e=>{
        e.preventDefault()
        const f=new FormData(e.currentTarget)
        void submit("/members","POST",{storyline_id:Number(f.get("line")),entity_id:person||null,
          name:person?null:f.get("person"),start_event:Number(f.get("start"))||null,end_event:Number(f.get("end"))||null})
      }}>
        <select aria-label="参与人物" value={person} onChange={e=>setPerson(Number(e.target.value))}>
          <option value={0}>新建人物</option>
          {people.map(p=><option key={p.id} value={p.id}>{p.name} #{p.id}</option>)}
        </select>
        {!person&&<input name="person" required maxLength={200} aria-label="新人物姓名" placeholder="姓名，可同名"/>}
        <select name="line" aria-label="参与线路">{storylines.map(l=><option key={l.id} value={l.id}>{l.name}</option>)}</select>
        {["start","end"].map((field,i)=><select key={field} name={field} aria-label={i?"参与终点":"参与起点"}>
          <option value="">{i?"无截止":"全程参与"}</option>
          {events.map(v=><option key={v.id} value={v.id}>{v.title} #{v.id}{i?" 前":" 起"}</option>)}
        </select>)}
        <button type="submit" className="timePrimary">登记参与</button>
      </form>}
    </fieldset>
    {error&&<p role="alert">{error}</p>}
    {members.map(m=><div key={m.id}>{people.find(p=>p.id===m.entity_id)?.name} #{m.entity_id} · {storylines.find(l=>l.id===m.storyline_id)?.name} · {rangeName(m,board)}</div>)}
  </details>
}
