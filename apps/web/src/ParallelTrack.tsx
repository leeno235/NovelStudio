import {useEffect,useMemo,useRef,type CSSProperties} from "react"
import {between,gap,labelOf,type Line,type Position} from "./storyTimeData"
import {parallelLayout,type LaneLink} from "./parallelLayout"
import "./ParallelTrack.css"

const ink=["#247253","#3765a0","#985328","#7857a2","#087884"]
const color=(row:number)=>ink[row%ink.length]
type Props={
  line:Line;selected:Position|null;until?:Position|null;disabled?:boolean
  pick:(n:number)=>void;pickGap?:(n:Position)=>void;inspect?:(n?:number)=>void
}

export function ParallelTrack({line,selected,until=null,disabled,pick,pickGap,inspect}:Props){
  const {lanes,rows,places,links,columns}=useMemo(()=>parallelLayout(line),[line])
  const scroller=useRef<HTMLDivElement>(null)
  const height=lanes.length*108
  const width=Math.max(1,columns)*100
  const spacing=Math.min(112,Math.max(72,...line.events.map(e=>e.title.length*13+20)))
  const x=(n:number)=>places.get(n)!.column*100+50
  const y=(row:number)=>row*108+42
  const selectedGap=gap(selected)
  const exchanges=(line.handovers??[]).filter(h=>h.event_id===selected)
  const joins=line.events.filter(e=>e.storyline_ids.length>1)
  const guides=links.some(edge=>!edge.direct)
  useEffect(()=>{
    const pane=scroller.current
    const el=pane?.querySelector<HTMLElement>('[aria-pressed="true"],.lanePosition')
    if(pane&&el&&pane.scrollWidth>pane.clientWidth){
      pane.scrollLeft=Math.max(0,el.offsetLeft-pane.clientWidth/2)
    }
  },[line])

  // A shared node occupies one coordinate. Its incoming and outgoing arcs immediately
  // diverge. Two consecutive encounters also have separate arcs in between.
  function curve(link:LaneLink){
    const {from,to,lane}=link
    const start=x(from),stop=x(to),delta=stop-start
    const top=y(places.get(from)!.row),bottom=y(places.get(to)!.row),track=y(rows.get(lane)!)
    const split=top!==track&&bottom!==track
    const mid=start+delta/2
    function arc(a:number,b:number,p:number,q:number){
      return " C "+(a+(b-a)/3)+" "+p+" "+(b-(b-a)/3)+" "+q+" "+b+" "+q
    }
    const path="M "+start+" "+top+(split?arc(start,mid,top,track)+arc(mid,stop,track,bottom):arc(start,stop,top,bottom))
    function at(t:number){
      const u=split?(t<=.5?t*2:t*2-1):t
      const a=split&&t>.5?track:top,b=split&&t<=.5?track:bottom
      return a+(b-a)*u*u*(3-2*u)
    }
    return {start,stop,at,path}
  }
  function mark(p:Position|null,caption:string){
    const g=gap(p)
    if(!g)return null
    const link=links.find(l=>l.direct&&l.from===g.left&&l.to===g.right)
    if(!link)return null
    const {start,stop,at}=curve(link)
    const t=g.tick/10000
    return <span className="lanePosition" style={{left:(start+(stop-start)*t)*100/width+"%",top:at(t)}}>
      <small>{caption} {g.tick/100}%</small></span>
  }
  function position(e:React.PointerEvent<SVGPathElement>,link:LaneLink){
    if(!pickGap||disabled)return
    const rect=e.currentTarget.ownerSVGElement!.getBoundingClientRect()
    const value=(e.clientX-rect.left)/rect.width*width
    pickGap(between(link.from,link.to,Math.round((value-x(link.from))/(x(link.to)-x(link.from))*10000)))
  }
  return <div className="laneMap" aria-label="平行情节线">
    <div className="laneHead">
      <strong>平行情节线</strong>
      <span>{lanes.length} 条轨道　·　{joins.length} 个共同节点</span>
    </div>
    <div className="laneViewport">
      <div className="laneNames">{lanes.map((l,i)=><div key={l.id} style={{color:color(i)}} title={l.name}>
        <span/>{l.name}
      </div>)}</div>
      <div className="laneScroll" ref={scroller}>
        <div className="laneCanvas" style={{minWidth:Math.max(150,columns*spacing),height}}>
          <svg viewBox={"0 0 "+width+" "+height} preserveAspectRatio="none" aria-hidden="true">
            {links.map(link=>{
              const {path}=curve(link)
              const active=selectedGap&&link.from===selectedGap.left&&link.to===selectedGap.right
              return <g key={[link.from,link.to,link.lane].join("-")} fill="none">
                <path d={path} vectorEffect="non-scaling-stroke" stroke={color(rows.get(link.lane)!)}
                  strokeWidth={active?4:2.6} strokeDasharray={link.direct?undefined:"5 5"} strokeLinecap="round"/>
                {pickGap&&link.direct&&<path className="laneSeek" d={path} strokeWidth={15} stroke="transparent"
                  onPointerDown={e=>{
                    if(e.button!==0||disabled)return
                    e.currentTarget.setPointerCapture(e.pointerId)
                    position(e,link)
                  }}
                  onPointerMove={e=>{if(e.currentTarget.hasPointerCapture(e.pointerId))position(e,link)}}/>}
              </g>
            })}
          </svg>
          {[...places].map(([id,place])=>{
            const joint=place.lanes.length>1
            const name=labelOf(line,id)
            const group=lanes.filter(l=>place.lanes.includes(l.id)).map(l=>l.name).join("、")
            const chosen=selected===id||until===id
            const style={left:x(id)*100/width+"%",top:y(place.row),"--lane-ink":joint?"#98501d":color(place.row)} as CSSProperties
            return <button type="button" key={id} className={"laneDot"+(joint?" laneJoint":"")}
              title={group+" · #"+id+" "+name} aria-label={name} aria-pressed={chosen}
              style={style} disabled={disabled} onClick={()=>pick(id)}
              onFocus={()=>inspect?.(id)} onMouseEnter={()=>inspect?.(id)}
              onMouseLeave={()=>inspect?.()} onBlur={()=>inspect?.()}>
              <i/><span>{until&&chosen?(id===until?"止 · ":"起 · "):""}{name}</span>
              {joint&&<small>共同节点</small>}
            </button>
          })}
          {mark(selected,until?"起":"")}{mark(until,"止")}
        </div>
      </div>
    </div>
    <div className="laneLegend">
      <span>◇ 表示共同节点。沿线判断先后，同列不代表同时。</span>
      {guides&&<span>虚线只表示可推导的先后，不能在其上选取时间。</span>}
    </div>
    {!!exchanges.length&&<div className="laneExchange" aria-label="此刻交接">
      <b>此刻交接 · {labelOf(line,selected!)}</b>
      {exchanges.map(h=><div key={h.entity_id}>
        <strong>{h.subject}</strong>
        <span style={{color:color(rows.get(h.from_line)!)}}>{h.sender}（{lanes[rows.get(h.from_line)!].name}）</span>
        <span>→</span>
        <span style={{color:color(rows.get(h.to_line)!)}}>{h.recipient}（{lanes[rows.get(h.to_line)!].name}）</span>
      </div>)}
    </div>}
  </div>
}
