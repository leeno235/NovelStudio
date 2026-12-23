type Option={id:string;status:string;group_id?:string;depends_on:string[]}

export function available(items:Option[]){
  return items.filter(r=>r.status==="ready").map(r=>r.id)
}

export function selectItems(items:Option[],current:string[],id:string,on:boolean,includeDependencies=false){
  const ready=items.filter(r=>r.status==="ready")
  const chosen=new Set(current.filter(i=>ready.some(r=>r.id===i)))
  const pending=new Set([id])
  for(const key of pending){
    const item=ready.find(r=>r.id===key)
    if(!item)continue
    if(on)chosen.add(key)
    else chosen.delete(key)
    if(item.group_id)for(const peer of ready)if(peer.group_id===item.group_id)pending.add(peer.id)
    if(on&&includeDependencies)for(const dep of item.depends_on)pending.add(dep)
  }
  return [...chosen]
}

export function selectionKey(task:string,rev:number,ids:string[]){
  return JSON.stringify([task,rev,[...ids].sort()])
}
