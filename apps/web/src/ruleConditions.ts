const symbols={">":">",">=":"≥","<":"<","<=":"≤","==":"=","!=":"≠"} as const

export type Condition =
  | string
  | {op:"fact";text:string}
  | {op:"text";text:string;reason:string}
  | {op:"and"|"or"|"not";args:Condition[]}
  | {op:keyof typeof symbols;slot:number;field:string;value:string;unit?:string|null}

export function formatTerms(terms:Condition[],roles:{name:string}[],join="且"){
  const notes=new Set<string>()
  function format(term:Condition):string{
    if(typeof term==="string")return term
    if("args" in term){
      if(term.op==="not")return "非（"+format(term.args[0])+"）"
      return "（"+term.args.map(format).join(term.op==="and"?" 且 ":" 或 ")+"）"
    }
    if(term.op==="fact")return term.text
    if(term.op==="text"){
      const label="「"+term.text+"」"
      notes.add(label+"需结合原文判断，"+term.reason)
      return label
    }
    const subject=roles[term.slot-1]?.name??"待核对对象"
    return subject+"的"+term.field+" "+symbols[term.op]+" "+term.value+(term.unit??"")
  }
  const label=terms.map(format).join(" "+join+" ")
  return {label,notes:[...notes]}
}
