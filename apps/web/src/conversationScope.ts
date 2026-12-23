export function canMoveQuestion(view:string,ready:boolean,nextView:string){
  return !ready&&nextView!=="author"&&(view==="auto"||view===nextView)
}

export function resumeMode(thread?:{view?:string;plain?:boolean}){
  if(thread?.plain)return "对话"
  return thread?.view&&thread.view!=="author"?"查询":"自动"
}

type TaskContext={
  text:string;mode:string;restricted:boolean;selected:boolean;attached:boolean;localOnly:boolean;deepSeek?:boolean
}

export function conversationTask({text,mode,restricted,selected,attached,localOnly}:TaskContext){
  if(mode==="对话")return mode
  if(restricted)return mode==="审查"?mode:"查询"
  if(selected)return mode
  if(mode==="编排")return "对话"
  if(mode!=="自动"||!localOnly)return mode
  const lookup=/查询|查一下|谁持有|持有人|谁手里|交接依据|此刻交换|时间轴|时间线|已有设定|人物列表/
  return attached&&lookup.test(text)?"查询":"对话"
}

type DraftScopes={
  views?:Record<string,string>
  newFocus?:Record<string,number|string>
}

export function resetDraftScope<T extends DraftScopes>(book:T,inputKey:string):Required<DraftScopes>{
  return {
    views:{...book.views,[inputKey]:"author"},
    newFocus:{...book.newFocus,[inputKey]:"auto"},
  }
}

// Studio validates the position against the current timeline before sending.
// Only a single-line event can establish an implicit line, never an interval.
export function resolveComposerScope(view:string,moment:number|string|null,possible:number[]){
  if(view==="author")return {restricted:false,lineId:undefined,ready:true}
  const event=typeof moment==="number"&&Number.isSafeInteger(moment)&&moment>0
  const autoLine=event&&possible.length===1?possible[0]:undefined
  const lineId=view==="auto"?autoLine:/^[1-9]\d*$/.test(view)?Number(view):undefined
  const positioned=event||typeof moment==="string"&&moment.length>0
  const ready=positioned&&lineId!==undefined&&Number.isSafeInteger(lineId)&&lineId>0&&possible.includes(lineId)
  return {restricted:true,lineId,ready}
}
