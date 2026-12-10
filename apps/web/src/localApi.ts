const root="http://127.0.0.1:8000/api/storage"
let epoch="initial"
export function cachePrefix(){
  return epoch==="initial"?"":epoch+"."
}
export async function initStorage(){
  const res=await window.fetch(root,{cache:"no-store"})
  if(!res.ok)throw Error("读取资料库状态失败")
  const info=await res.json()
  epoch=info.epoch
  return info.warning as string
}
export async function apiFetch(url:string,options:RequestInit={}){
  if(!options.method||options.method==="GET")return window.fetch(url,options)
  const headers=new Headers(options.headers)
  headers.set("X-Novel-Epoch",epoch)
  return window.fetch(url,{...options,headers})
}
