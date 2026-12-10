import {useRef,useState} from "react"
import {names,type useWriter} from "./useWriter"
import "./Writer.css"
const count=(s:string)=>s.replace(/\s/g,"").length
type WriterState=ReturnType<typeof useWriter>

export function Writer({writer:w,title,close}:{writer:WriterState;title:string;close:()=>void}){
  const [wide,setWide]=useState(false)
  const [catalog,setCatalog]=useState(true)
  const [font,setFont]=useState(()=>Number(localStorage.getItem("novel.font"))||17)
  const editor=useRef<HTMLTextAreaElement>(null)
  const {current:c,index,view,list,store}=w
  const trash=view==="trash"
  const status=c?store.status[c.key]??"已保存":""
  const total=list.reduce((sum,r)=>sum+count(r.text),0)
  function newChapter(){w.create(view==="body"?"body":"draft");requestAnimationFrame(()=>editor.current?.focus())}
  return <aside className={"writer"+(wide?" writerWide":"")} aria-label="章节写作区" onKeyDown={e=>{if(e.key==="Escape")setWide(false)}}>
    <header><button title="切换目录" aria-expanded={catalog} onClick={()=>setCatalog(!catalog)}>☰ 目录</button>
      <strong title={title}>{title}</strong>
      <button onClick={()=>setWide(!wide)}>{wide?"退出专注":"专注写作"}</button>
      <button aria-label="关闭写作区" onClick={close}>×</button>
    </header>
    <div className="writerLayout">
      <div className="writerShelf">
        <div className="writerTabs">{(["draft","body","trash"] as const).map(v=>
          <button key={v} aria-pressed={v===view} onClick={()=>{w.select(v,v===view?c?.key:undefined);setCatalog(true)}}>{names[v]} <small>{w.byArea(v).length}</small></button>)}</div>
        {catalog&&<div className="writerList">
          {list.map((row,i)=><div className={"writerItem"+(row===c?" chosen":"")} key={row.key}>
            <button className="writerPick" onClick={()=>w.select(view,row.key)}>
              <span>{trash?names[row.area]:"第 "+(i+1)+" 章"}</span><b>{row.title||"未命名"}</b><small>{count(row.text)} 字</small>
            </button>
            {row===c&&!trash&&<><button aria-label="章节上移" disabled={!i} onClick={()=>w.reorder(-1)}>↑</button><button aria-label="章节下移" disabled={i===list.length-1} onClick={()=>w.reorder(1)}>↓</button></>}
          </div>)}
        </div>}
        {!trash&&<button className="writerNew" onClick={newChapter}>＋ 新建{view==="draft"?"草稿":"章节"}</button>}
      </div>
      {c?<div className="writerPage">
        <div className="writerTools">
          <span>{trash?"已移入回收站":"第 "+(index+1)+" 章"}</span>
          <button disabled={font<=14} onClick={()=>setFont(font-1)} aria-label="缩小字号">A−</button>
          <button disabled={font>=26} onClick={()=>setFont(font+1)} aria-label="增大字号">A＋</button>
          {trash?<button className="writerMove" onClick={()=>w.transfer(c.area)}>恢复到{names[c.area]}</button>:<>
            <button className="writerMove" onClick={()=>w.transfer(c.area==="draft"?"body":"draft")}>{c.area==="draft"?"移入正文":"退回草稿"}</button>
            <button aria-label="移入回收站" title="移入回收站" onClick={()=>{
              if(window.confirm("将「"+(c.title||"未命名章节")+"」移入回收站？可以稍后恢复。"))w.update({removed:true})
            }}>删除</button></>}
        </div>
        <input className="writerTitle" aria-label="章节标题" placeholder="输入章节标题" maxLength={200} value={c.title} readOnly={trash} onChange={e=>w.update({title:e.target.value})}/>
        <textarea key={c.key} ref={editor} style={{fontSize:font}} aria-label="章节内容" placeholder="从这里开始写作…" value={c.text} readOnly={trash} onChange={e=>w.update({text:e.target.value})}/>
        <div className="writerFoot"><span>本章 {count(c.text)} 字　{names[view]}共 {total} 字</span>
          {status==="保存失败"?<button onClick={()=>w.update({})}>保存失败，重试</button>:status==="版本冲突"?<button onClick={()=>w.create("draft",c.text)}>另存草稿副本</button>:<span>{status}</span>}
        </div>
      </div>:<div className="writerEmpty"><strong>{trash?"回收站为空":view==="body"?"还没有正文章节":"还没有草稿"}</strong>
        {!trash&&<><p>{view==="body"?"从草稿移入，或直接新建章节。":"先写下灵感，整理好后再移入正文。"}</p>
        <button className="writerMove" onClick={newChapter}>{view==="body"?"新建第一章":"开始写作"}</button></>}
      </div>}
    </div>
  </aside>
}

