import {useState} from "react"
import {workspace,type ChapterKey} from "./workspaceStore"


type Area="draft"|"body"
type Chapter={title:string;text:string;area:Area;position:number;removed:boolean}
type Row=Chapter&{key:ChapterKey}

export const names={draft:"草稿",body:"正文",trash:"回收站"}
type View=keyof typeof names

export function useWriter(id:number){
  const store=workspace(id)
  const pref="novel.writer."+id
  const [cursor,setCursor]=useState<{view:View;key?:ChapterKey}>(()=>JSON.parse(localStorage.getItem(pref)??'{"view":"draft"}'))
  const rows:Row[]=[]
  for(const [key,record] of Object.entries(store.data)){
    if(key.startsWith("chapter:")&&record)rows.push({...record.content as Chapter,key:key as ChapterKey})
  }
  const old=store.data.draft?.content
  if(typeof old==="string"&&old&&!store.data["chapter:legacy"]){
    rows.push({key:"chapter:legacy",title:"原有草稿",text:old,area:"draft",position:0,removed:false})
  }
  rows.sort((a,b)=>a.position-b.position||a.key.localeCompare(b.key))
  const byArea=(view:View)=>rows.filter(c=>view==="trash"?c.removed:!c.removed&&c.area===view)
  const list=byArea(cursor.view)
  const current=list.find(c=>c.key===cursor.key)??list[0]
  const index=list.indexOf(current)
  function select(view:View,key?:ChapterKey){
    const next={view,key}
    setCursor(next)
    localStorage.setItem(pref,JSON.stringify(next))
  }
  function end(area:Area){return (byArea(area).at(-1)?.position??0)+1024}
  function create(area:Area,text=""){
    const key=("chapter:"+crypto.randomUUID()) as ChapterKey
    store.write(key,{area,text,title:"",position:end(area),removed:false})
    select(area,key)
  }
  function update(change:Partial<Chapter>){
    if(!current)return
    const {key,...content}=current
    store.write(key,{...content,...change})
  }
  function append(text:string){
    if(!current||current.removed)create("draft",text)
    else update({text:[current.text,text].filter(Boolean).join("\n\n")})
  }
  function reorder(delta:number){
    const target=list[index+delta]
    if(!target)return
    const beyond=list[index+2*delta]
    update({position:beyond?(target.position+beyond.position)/2:target.position+delta*1024})
    select(cursor.view,current.key)
  }
  function transfer(area:Area){
    update({area,position:end(area),removed:false})
    select(area,current.key)
  }
  return {store,view:cursor.view,list,current,index,select,create,update,append,reorder,transfer,byArea}
}
