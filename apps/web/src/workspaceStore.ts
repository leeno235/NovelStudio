import {apiFetch,cachePrefix} from "./localApi"
export type ChapterKey = `chapter:${string}`
type Kind = "draft"|"history"|ChapterKey
type Entry = {revision:number, content:unknown}
type Snapshot = Partial<Record<Kind,Entry>>
type Status = "已保存"|"保存中"|"保存失败"|"版本冲突"
const sessions=new Map<number,WorkspaceStore>()

export function forgetWorkspace(id:number){
  sessions.delete(id)
  localStorage.removeItem("novel.writer."+id)
  for(const key of Object.keys(localStorage)){
    if(key.startsWith(cachePrefix()+"novel.pending."+id+".chapter:"))localStorage.removeItem(key)
  }
  for(const kind of ["history","draft"])localStorage.removeItem(cachePrefix()+"novel.pending."+id+"."+kind)
  localStorage.removeItem("novel.studio."+id)
}

export function workspace(id:number){
  let current=sessions.get(id)
  if(!current){current=new WorkspaceStore(id);sessions.set(id,current)}
  return current
}

class WorkspaceStore{
  url:string
  id:number
  data:Snapshot={}
  status:Record<Kind,Status>={history:"已保存",draft:"已保存"}
  listeners=new Set<()=>void>()
  running=new Set<Kind>()
  loading?:Promise<void>
  constructor(id:number){
    this.id=id
    this.url="http://127.0.0.1:8000/api/workspaces/"+id
  }
  key(kind:Kind){return cachePrefix()+"novel.pending."+this.id+"."+kind}
  notify(){this.listeners.forEach(f=>f())}
  async load(){
    if(!this.loading)this.loading=this.read().catch(e=>{this.loading=undefined;throw e})
    return this.loading
  }
  async read(){
    const response=await apiFetch(this.url,{cache:"no-store"})
    if(!response.ok)throw Error("本地资料读取失败")
    const result:Snapshot=await response.json()
    const legacy=cachePrefix()?null:JSON.parse(localStorage.getItem("novel.studio."+this.id)??"null")
    this.data=result
    const prefix=cachePrefix()+"novel.pending."+this.id+"."
    const kinds=new Set<Kind>(["history","draft"])
    for(const key of Object.keys(localStorage)){
      if(key.startsWith(prefix+"chapter:"))kinds.add(key.slice(prefix.length) as ChapterKey)
    }
    for(const kind of kinds){
      const pending:Entry|null=JSON.parse(localStorage.getItem(this.key(kind))??"null")
      if(pending){
        this.data[kind]=pending
        this.write(kind,pending.content)
      }else if(!result[kind]&&legacy){
        if(kind==="draft"&&typeof legacy.draft==="string")this.write(kind,legacy.draft)
        if(kind==="history"&&Array.isArray(legacy.threads)){
          this.write(kind,{threads:legacy.threads,current:legacy.current||legacy.threads[0]?.id||""})
        }
      }
    }
  }
  write(kind:Kind,content:unknown){
    const entry={revision:this.data[kind]?.revision??0,content}
    this.data[kind]=entry
    this.status[kind]="保存中"
    try{localStorage.setItem(this.key(kind),JSON.stringify(entry))}catch{/* SQLite remains primary. */}
    this.notify()
    if(!this.running.has(kind))void this.flush(kind)
  }
  async flush(kind:Kind){
    this.running.add(kind)
    try{
      while(this.data[kind]){
        const sent:Entry=this.data[kind]!
        const body=JSON.stringify(sent)
        const response=await apiFetch(this.url+"/"+kind,{method:"PUT",headers:{"Content-Type":"application/json"},body,keepalive:body.length<12000})
        if(!response.ok){this.status[kind]=response.status===409?"版本冲突":"保存失败";break}
        const {revision}=await response.json()
        const latest:Entry=this.data[kind]!
        latest.revision=revision
        if(sent===latest){
          this.status[kind]="已保存"
          if(localStorage.getItem(this.key(kind))===body)localStorage.removeItem(this.key(kind))
          break
        }
        try{localStorage.setItem(this.key(kind),JSON.stringify(latest))}catch{/* keep writing */}
      }
    }catch{this.status[kind]="保存失败"}
    finally{this.running.delete(kind);this.notify()}
  }
}

export async function waitForSaves(){
  for(let i=0;i<80&&[...sessions.values()].some(s=>s.running.size);i++){
    await new Promise(resolve=>setTimeout(resolve,100))
  }
  for(const s of sessions.values()){
    if(s.running.size||Object.values(s.status).some(v=>v!=="已保存"))throw Error("仍有未保存或冲突的内容，请先处理后再试。")
  }
}
