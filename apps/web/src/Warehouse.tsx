import {useEffect,useState} from "react"
import {Writer} from "./Writer"
import {useWriter} from "./useWriter"
import {workspace,type ChapterKey} from "./workspaceStore"
import {SettingWorkspace} from "./SettingWorkspace"
import "./Warehouse.css"

type Project={id:number;name:string}
export type Recent={project_id:number;project:string;section:string;entity_id?:number;chapter?:ChapterKey;area?:"body"|"draft";updated:string|null;amount:number;title:string;summary:string}
const endpoint="http://127.0.0.1:8000/api"

export function LibraryIndex({section,projects,open,enter}:{enter?:(id:number)=>void;section?:string;projects:Project[];open:(row:Recent)=>void}){
  const [rows,setRows]=useState<Recent[]>()
  const [error,setError]=useState(false)
  const [attempt,retry]=useState(0)
  const [filter,setFilter]=useState(0)
  const [search,setSearch]=useState("")
  const [limit,setLimit]=useState(15)
  useEffect(()=>{
    const controller=new AbortController()
    fetch(endpoint+"/library",{signal:controller.signal,cache:"no-store"}).then(async r=>{
      if(!r.ok)throw Error()
      setRows(await r.json())
    }).catch(()=>{if(!controller.signal.aborted)setError(true)})
    return ()=>controller.abort()
  },[attempt,projects])
  if(error)return <button className="secondary-button" onClick={()=>{setError(false);retry(attempt+1)}}>读取失败，点击重试</button>
  if(!rows)return <p>正在读取作品资料…</p>
  const items=rows.filter(r=>(!section||section===r.section)&&(!filter||filter===r.project_id)&&
    [r.title,r.project,r.summary].join(" ").toLowerCase().includes(search.trim().toLowerCase()))
  const count=(kind:string)=>rows.filter(r=>r.section===kind).length
  return <>
    {!section&&<section className="stats-grid">{["人物","世界观","剧情","正文"].map(k=><div className="stat-card" key={k}>
      <span>{k==="正文"?"章节（含草稿）":k}</span><strong>{count(k)}</strong></div>)}</section>}
    <section className="panel warehouseFeed">
      <div className="feedTools"><h3>最近修改</h3>
        {section&&<><select aria-label="所属作品" value={filter} onChange={e=>{setFilter(Number(e.target.value));setLimit(15)}}>
          <option value={0}>全部作品</option>{projects.map(p=><option key={p.id} value={p.id}>{p.name}</option>)}
        </select><input type="search" placeholder="搜索名称或内容" aria-label="搜索最近修改" value={search} onChange={e=>{setSearch(e.target.value);setLimit(15)}}/></>}
      </div>
      {section&&enter&&projects.length>0&&<div className="feedLinks">
        <span>进入作品</span>
        {projects.filter(p=>!filter||p.id===filter).map(p=><button key={p.id} onClick={()=>enter(p.id)}>{p.name} ↗</button>)}
      </div>}
      {!items.length&&<p className="progress-note">{filter||search?"没有符合条件的记录。":"暂无记录。打开作品后编写章节或采纳设定，内容就会出现在这里。"}</p>}
      {items.slice(0,section?limit:6).map(row=><button className="feedRow" key={row.project_id+":"+(row.chapter??row.entity_id)} onClick={()=>open(row)}>
        <span className="feedTag">{row.area?(row.area==="body"?"正文":"草稿"):row.section}</span>
        <span className="feedText"><strong>{row.title}</strong>
          <span>《{row.project}》 · {row.amount}{row.chapter?" 字":" 条属性"}</span>
          {row.summary&&<small>{row.summary}</small>}
        </span>
        <time>{row.updated?new Date(row.updated).toLocaleString("zh-CN",{month:"2-digit",day:"2-digit",year:"numeric",hour:"2-digit",minute:"2-digit",hour12:false}):"未记录时间"}</time>
      </button>)}
      {section&&items.length>limit&&<button className="secondary-button" onClick={()=>setLimit(limit+15)}>查看更多</button>}
    </section>
  </>
}

export function ProjectWriting({project,back}:{project:Project;back:()=>void}){
  const store=workspace(project.id)
  const [state,setState]=useState("loading")
  const [extract,setExtract]=useState(false)
  const [,redraw]=useState(0)
  useEffect(()=>{
    const update=()=>redraw(x=>x+1)
    store.listeners.add(update)
    store.load().then(()=>setState("ready"),()=>setState("error"))
    return ()=>{store.listeners.delete(update)}
  },[store])
  const writer=useWriter(project.id)
  return <div className="projectWriting">
    <div className="writingNav"><button className="secondary-button" onClick={back}>← 作品主页</button>
      <button className="secondary-button" onClick={()=>setExtract(!extract)}>{extract?"返回章节":"片段提取"}</button></div>
    {extract?<SettingWorkspace section="正文" projectId={project.id} base={endpoint+"/projects/"+project.id} onBack={back}/>:
    state==="ready"?<div className="ns embeddedWriter"><Writer title={project.name} writer={writer} close={back}/></div>:
    <p>{state==="loading"?"正在读取章节…":"读取失败，请返回后重试。"}</p>}
  </div>
}
