type Option={id:string;status:string;group_id?:string;depends_on:string[];operation?:string;review_fields?:string[]}

export function isRemoval(row:{operation?:string}){
  return row.operation==="retract"||row.operation==="merge"
}

export function bulkChoices(items:Option[]){
  const safe=new Set(items.filter(r=>r.status==="ready"&&!r.review_fields?.length&&!isRemoval(r)
    &&!["transition","end","correct","override"].includes(r.operation??"")).map(r=>r.id))
  // Never select only one half of a linked change.
  let previous
  do{
    previous=safe.size
    const excluded=new Set(items.filter(r=>r.group_id&&!safe.has(r.id)).map(r=>r.group_id))
    for(const r of items)if(excluded.has(r.group_id)||r.depends_on.some(k=>!safe.has(k)))safe.delete(r.id)
  }while(previous!==safe.size)
  return [...safe]
}

export function available(items:Option[]){
  return items.filter(r=>r.status==="ready"||r.status==="review").map(r=>r.id)
}

export function selectItems(items:Option[],current:string[],id:string,on:boolean,includeDependencies=false){
  const ready=items.filter(r=>r.status==="ready"||r.status==="review")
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

export type TargetEdit={item_id:string;effect:number;targets:number[];omit_repeated_content?:boolean}

export function changeTargets(current:TargetEdit[],next:TargetEdit,original:number[]){
  const rest=current.filter(e=>e.item_id!==next.item_id||e.effect!==next.effect)
  if(!next.omit_repeated_content&&original.length===next.targets.length&&original.every(id=>next.targets.includes(id)))return rest
  return [...rest,next]
}

export type DefinitionEdit={item_id:string;definition_ref:string|null}

export function selectionKey(task:string,rev:number,ids:string[],preserve:string[]=[],edits:TargetEdit[]=[],definitions:DefinitionEdit[]=[]){
  const ordered=[...edits].sort((a,b)=>a.item_id.localeCompare(b.item_id)||a.effect-b.effect)
  const meanings=[...definitions].sort((a,b)=>a.item_id.localeCompare(b.item_id))
  return JSON.stringify([task,rev,[...ids].sort(),[...preserve].sort(),ordered,meanings])
}

type ReviewItem={id:string;requires_condition_approval?:boolean;triggerless_effects?:number[];model_excerpt?:string;review_fields?:string[];operation?:string}
function exactApproval(needed:string[],checked:string[]){
  return needed.length===checked.length&&needed.every(id=>checked.includes(id))?needed:null
}

export function conditionApproval(rows:ReviewItem[],checked:string[]){
  return exactApproval(rows.filter(r=>r.requires_condition_approval).map(r=>r.id),checked)
}

export function ruleApprovals(rows:ReviewItem[],approved:string[],triggerlessApproved:string[],quoteApproved:string[]=[],
  interpretations:string[]=[],removals:string[]=[]){
  const conditions=conditionApproval(rows,approved)
  const triggerless=exactApproval(rows.filter(r=>r.triggerless_effects?.length).map(r=>r.id),triggerlessApproved)
  const quotes=exactApproval(rows.filter(r=>r.model_excerpt).map(r=>r.id),quoteApproved)
  const reviewed=exactApproval(rows.filter(r=>r.review_fields?.length).map(r=>r.id),interpretations)
  const removed=exactApproval(rows.filter(isRemoval).map(r=>r.id),removals)
  if(!conditions||!triggerless||!quotes||!reviewed||!removed)return null
  return {
    ...(reviewed.length?{approved_interpretation_ids:reviewed}:{}),
    ...(removed.length?{approved_removal_ids:removed}:{}),
    ...(quotes.length?{approved_quote_ids:quotes}:{}),
    ...(conditions.length?{approved_condition_ids:conditions}:{}),
    ...(triggerless.length?{approved_triggerless_ids:triggerless}:{})
  }
}
