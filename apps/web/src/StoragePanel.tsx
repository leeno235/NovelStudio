import {useState,useEffect} from "react"
import {apiFetch} from "./localApi"
import {waitForSaves} from "./workspaceStore"

const url="http://127.0.0.1:8000/api/storage"
type Backup={name:string;time:string;size:number;reason:"daily"|"manual"|"safety"}
type Info={size:number;free:number;path:string;folder:string;items:Backup[];warning:string}
const labels={daily:"启动备份",manual:"手动备份",safety:"恢复前备份"}
function size(n:number){return n>=1073741824?(n/1073741824).toFixed(1)+" GB":n>=1048576?(n/1048576).toFixed(1)+" MB":Math.ceil(n/1024)+" KB"}
function date(s:string){return s.replace(/^(....)(..)(..)-(..)(..)(..)$/,"$1-$2-$3 $4:$5:$6")}

async function readStorage(signal?:AbortSignal):Promise<Info>{
  const r=await apiFetch(url,{cache:"no-store",signal})
  if(!r.ok)throw Error("无法读取存储状态")
  return r.json()
}

export function StoragePanel(){
  const [info,setInfo]=useState<Info>()
  const [busy,setBusy]=useState(false)
  const [note,setNote]=useState("")
  const [selected,select]=useState<Backup>()
  const [confirm,setConfirm]=useState("")
  useEffect(()=>{
    const controller=new AbortController()
    const {signal}=controller
    readStorage(signal).then(data=>{
      if(!signal.aborted)setInfo(data)
    }).catch(()=>{if(!signal.aborted)setNote("读取存储状态失败，请刷新。")})
    return ()=>controller.abort()
  },[])
  async function run(restore:boolean){
    setBusy(true);setNote("")
    try{
      await waitForSaves()
      const r=await apiFetch(url+(restore?"/restore":"/backup"),{method:"POST",headers:{"Content-Type":"application/json"},
        body:JSON.stringify(restore?{name:selected?.name,confirm}:{})})
      const data=await r.json()
      if(!r.ok)throw Error(data.detail||"操作失败")
      if(restore){window.location.reload();return}
      setInfo(await readStorage())
      setNote("已创建备份，数据库完整性与关联检查通过。")
    }catch(e){setNote(e instanceof Error?e.message:"操作失败，请检查服务。")}
    finally{setBusy(false)}
  }
  return <section className="panel storagePanel"><h2>本地存储与备份</h2>
    {info&&<>
      <div className="storagePaths"><b>数据库 · {size(info.size)}　可用空间 · {size(info.free)}</b><code>{info.path}</code>
        <b>备份 · {info.items.length} 份 · {size(info.items.reduce((n,i)=>n+i.size,0))}</b><code>{info.folder}</code></div>
      <p>每天首次启动非空资料库时自动备份。整库包含已保存的作品、章节、对话、设定和历史，不含密钥、模型和浏览器偏好。备份未加密，建议另存到其他磁盘。</p>
      {info.warning&&<p role="alert">{info.warning}</p>}
      <button className="nsOk" disabled={busy||!!selected} onClick={()=>void run(false)}>{busy?"处理中…":"立即备份"}</button>
      {selected&&<div className="storageConfirm">
        <strong>恢复到 {date(selected.time)}</strong>
        <p>将替换全部作品、对话和章节。请先关闭其他窗口。系统会先备份当前库，恢复后自动刷新。</p>
        <input aria-label="确认恢复" placeholder="输入「恢复全部作品」" value={confirm} onChange={e=>setConfirm(e.target.value)}/>
        <button disabled={busy||confirm!=="恢复全部作品"} onClick={()=>void run(true)}>确认整库恢复</button>
        <button disabled={busy} onClick={()=>select(undefined)}>取消</button>
      </div>}
    </>}
    {note&&<p role="status">{note}</p>}
    <div className="storageList">{info?.items.map(item=><div key={item.name}>
      <span>{labels[item.reason]} · {date(item.time)}<br/><small>{size(item.size)}</small></span>
      <a href={url+"/download/"+item.name} download>下载</a>
      <button disabled={busy} onClick={()=>{select(item);setConfirm("");setNote("")}}>恢复</button>
    </div>)}</div>
  </section>
}
