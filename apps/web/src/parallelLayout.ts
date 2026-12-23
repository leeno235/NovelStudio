import type {Line} from "./storyTimeData"

export type LaneLink={from:number;to:number;lane:number;direct:boolean}
export type Place={column:number;row:number;lanes:number[]}

export function canShowLanes(line:Line){
  return (line.storylines?.length??0)>1&&line.events.some(e=>e.storyline_ids?.length)
}

// Layout only. A column has no time semantics. Never add an order edge to the saved graph.
export function parallelLayout(line:Line){
  const lanes=[...line.storylines]
  if(line.events.some(e=>!e.storyline_ids.length))lanes.push({id:0,name:"待归属"})
  const rows=new Map(lanes.map((item,i)=>[item.id,i]))
  const events=new Map(line.events.map(e=>[e.id,e]))
  const places=new Map<number,Place>()
  const parents=new Map<number,number[]>()
  for(const [a,b] of line.edges){
    if(!parents.has(b))parents.set(b,[])
    parents.get(b)!.push(a)
  }
  let columns=0
  for(const layer of line.layers){
    // Multiple incomparable events in one lane need separate slots, not an invented edge.
    const next=new Map<number,number>()
    for(const id of layer){
      const e=events.get(id)!
      const assigned=e.storyline_ids.length?e.storyline_ids:[0]
      const indices=assigned.map(n=>rows.get(n)!)
      const min=Math.min(...indices),max=Math.max(...indices)
      let col=columns
      for(let row=min;row<=max;row++)col=Math.max(col,next.get(row)??0)
      for(let row=min;row<=max;row++)next.set(row,col+1)
      places.set(id,{column:col,row:(min+max)/2,lanes:assigned})
    }
    columns=Math.max(columns,...next.values())
  }
  // Only join events that are actually reachable. If another lane intervenes,
  // show a dashed order guide, never a selectable time interval.
  const links:LaneLink[]=[]
  for(const [to,point] of places){
    const incoming=parents.get(to)??[]
    for(const lane of point.lanes){
      const pending=new Set(incoming)
      const prior=new Set<number>()
      for(const n of pending){
        if(places.get(n)!.lanes.includes(lane))prior.add(n)
        else for(const parent of parents.get(n)??[])pending.add(parent)
      }
      // A direct edge is always retained. Avoid drawing an extra implied shortcut.
      for(const from of prior){
        const direct=incoming.includes(from)
        if(!direct&&prior.size>1){
          const other=new Set([...prior].filter(n=>n!==from))
          for(const n of other)for(const parent of parents.get(n)??[])other.add(parent)
          if(other.has(from))continue
        }
        links.push({from,to,lane,direct})
      }
    }
  }
  return {lanes,rows,places,columns,links}
}
