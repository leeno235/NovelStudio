import {createPortal} from "react-dom"
import {useEffect,useRef,useState} from "react"
import {between,gap,validPosition,type Position,point,globalRange,labelOf,rangeName,type Line,type RangeSpec} from "./storyTimeData"
import {ParallelTrack} from "./ParallelTrack"
import {canShowLanes,parallelLayout} from "./parallelLayout"
import "./StoryTime.css"

function later(line:Line,start:number){
  const found=new Set([start])
  for(const id of found)for(const [a,b] of line.edges)if(a===id)found.add(b)
  return line.layers.flat().filter(n=>found.has(n)&&n!==start)
}

type Mode="auto"|"global"|"point"|"since"|"range"
type EditorProps={
  line:Line;initial:RangeSpec;mode:Mode;chapter?:string;chat?:boolean;caption?:string
  close:()=>void;save:(range:RangeSpec,mode:Mode)=>void|Promise<void>;manage?:()=>void
}

function TimeEditor({line,initial,mode,chapter,chat,caption,close,save,manage}:EditorProps){
  const dialog=useRef<HTMLDialogElement>(null)
  const [draft,setDraft]=useState(initial)
  const [kind,setKind]=useState(mode)
  const separate=canShowLanes(line)
  const [showOrder,setShowOrder]=useState(()=>{
    if(!separate)return false
    const gaps=[gap(initial.start_event),gap(initial.end_event)]
    const links=parallelLayout(line).links
    return gaps.some(g=>g&&!links.some(l=>l.direct&&l.from===g.left&&l.to===g.right))
  })
  const parallel=separate&&!showOrder
  const [hover,setHover]=useState<number>()
  const [warning,setWarning]=useState("")
  const [saving,setSaving]=useState(false)
  const drag=useRef<{pointer:number;end:boolean}|undefined>(undefined)
  const linked=line.events.filter(e=>chapter&&e.chapter===chapter)
  const ids=line.layers.flat()
  const nodes=new Map(line.events.map(e=>[e.id,e]))
  const a=kind==="auto"?(linked.length===1?linked[0].id:null):draft.start_event
  const b=kind==="range"?draft.end_event:null
  const cols=new Map<number,{col:number;dy:number}>()
  line.layers.forEach((group,col)=>group.forEach((n,row)=>cols.set(n,{col,dy:(row-(group.length-1)/2)*54})))
  const x=(col:number)=>line.layers.length===1?50:col*100/(line.layers.length-1)
  function coords(p:Position|null){
    const g=gap(p)
    const left=cols.get(g?g.left:Number(p))??{col:0,dy:0}
    if(!g)return left
    const right=cols.get(g.right)??left
    return {col:left.col+(right.col-left.col)*g.tick/10000,dy:left.dy+(right.dy-left.dy)*g.tick/10000}
  }
  const height=Math.max(1,...line.layers.map(g=>g.length))*54+18
  function before(p:Position,q:Position){
    const l=gap(p),r=gap(q)
    if(l&&r&&l.left===r.left&&l.right===r.right)return l.tick<r.tick
    const from=l?.right??Number(p),to=r?.left??Number(q)
    return p!==q&&(from===to||later(line,from).includes(to))
  }
  const near=nodes.get(hover??gap(a)?.left??Number(a))??nodes.get(ids[0])
  const options:Partial<Record<Mode,string>>=chat?{auto:"跟随章节",global:"全局规划",point:"指定位置"}:
    {global:"全局",point:"仅此位置",since:"从此生效",range:"指定区间"}
  const valid=kind==="auto"?linked.length<=1:kind==="global"||!!(a&&validPosition(line,a)&&(kind!=="range"||(b&&validPosition(line,b)&&before(a,b))))
  const start=x(coords(a).col)
  const end=b?x(coords(b).col):100
  const summary=!valid&&kind!=="auto"?"原位置已失效，请重新选择":kind==="auto"?(linked.length>1?"本章关联多个事件，请指定位置":a?"跟随章节 · "+labelOf(line,a):"章节未关联事件，当前为全局"):
    kind==="global"?(chat?"全局规划 · 可查看所有时期":"全局 · 所有时期生效"):rangeName(draft,line)
  useEffect(()=>{
    const el=dialog.current!
    el.showModal()
    el.querySelector(".axisHandle,.axisChosen")?.scrollIntoView({inline:"center",block:"nearest"})
    return ()=>el.close()
  },[])
  function switchMode(next:Mode){
    setWarning("");setHover(undefined)
    const first=a&&validPosition(line,a)?a:ids[0]
    if(next==="range"){
      const g=gap(first)
      if(g)setDraft({start_event:first,end_event:g.right})
      else{
        const from=line.edges.some(([n])=>n===first)?Number(first):ids.find(id=>line.edges.some(([n])=>n===id))!
        setDraft({start_event:from,end_event:later(line,from)[0]})
      }
    }else if(next==="since")setDraft({start_event:first,end_event:null})
    else setDraft(next==="point"?point(first):globalRange)
    setKind(next)
  }
  function choose(n:Position,isEnd:boolean){
    setHover(gap(n)?.left??Number(n));setWarning("")
    if(kind==="range"){
      const from=isEnd?a:n,to=isEnd?n:b
      if(!from||!to||!before(from,to)){
        setWarning("终点须明确晚于起点。请沿同一条故事路径选择。")
        return
      }
      setDraft({start_event:from,end_event:to})
    }else if(kind==="since")setDraft({start_event:n,end_event:null})
    else {setKind("point");setDraft(point(n))}
  }
  function isEndHandle(n:Position){
    if(!a||!b||n===a)return false
    return n===b||Math.abs(coords(n).col-coords(a).col)>Math.abs(coords(b).col-coords(n).col)
  }
  function positionAt(e:React.PointerEvent<HTMLDivElement>):Position|null{
    const rect=e.currentTarget.getBoundingClientRect()
    const px=e.clientX-rect.left,dy=e.clientY-rect.top-height/2
    const unit=rect.width/Math.max(1,line.layers.length-1)
    const col=Math.max(0,Math.min(line.layers.length-1,px/unit))
    const nearest=Math.round(col)
    const group=line.layers[nearest]
    const row=Math.round(dy/54+(group.length-1)/2)
    const event=group[Math.max(0,Math.min(group.length-1,row))]
    if(Math.abs(col-nearest)*unit<5)return event
    let best=Infinity,hit:Position|null=null
    for(const [left,right] of line.edges){
      const l=cols.get(left)!,r=cols.get(right)!
      if(col<=l.col||col>=r.col)continue
      const ratio=(col-l.col)/(r.col-l.col)
      const distance=Math.abs(dy-(l.dy+ratio*(r.dy-l.dy)))
      if(distance<best){
        best=distance;hit=between(left,right,Math.round(ratio*10000))
      }
    }
    return hit
  }
  function move(e:React.PointerEvent<HTMLDivElement>){
    if(drag.current?.pointer!==e.pointerId)return
    const scroll=e.currentTarget.parentElement!.parentElement!
    const bounds=scroll.getBoundingClientRect()
    if(e.clientX<bounds.left+24)scroll.scrollLeft-=14
    if(e.clientX>bounds.right-24)scroll.scrollLeft+=14
    const n=positionAt(e)
    if(n!==null)choose(n,drag.current.end)
    else setWarning("这些事件之间没有确定的先后关系。")
  }
  function handle(p:Position|null,isEnd:boolean){
    const g=gap(p)
    if(!g||!p||!validPosition(line,p))return null
    const position=coords(p)
    return <button className="axisHandle" data-handle={isEnd?"end":"start"} aria-label={(isEnd?"终点":"起点")+" · "+labelOf(line,p)}
      style={{left:x(position.col)+"%",top:height/2+position.dy}}
      onKeyDown={e=>{
        if(e.key==="ArrowRight"||e.key==="ArrowLeft"){
          e.preventDefault()
          choose(between(g.left,g.right,g.tick+(e.key==="ArrowRight"?1:-1)*(e.shiftKey?1:100)),isEnd)
        }
      }}><span>{g.tick/100}%</span></button>
  }
  function fine(p:Position|null,isEnd:boolean){
    const g=gap(p)
    if(!g||!p)return null
    const name=kind==="range"?(isEnd?"终点":"起点"):"位置"
    const col=coords(p).col
    const paths=line.edges.filter(([u,v])=>coords(u).col<col&&coords(v).col>col)
    return <div className="axisFine">
      <label>{name}
        {paths.length>1?<select aria-label={name+"路径"} value={g.left+":"+g.right} onChange={e=>{
          const [l,r]=e.target.value.split(":").map(Number)
          if(parallel&&!parallelLayout(line).links.some(edge=>edge.direct&&edge.from===l&&edge.to===r))setShowOrder(true)
          choose(between(l,r,Math.round((col-coords(l).col)/(coords(r).col-coords(l).col)*10000)),isEnd)
        }}>{paths.map(([l,r])=><option key={l+":"+r} value={l+":"+r}>{labelOf(line,l)} → {labelOf(line,r)}</option>)}</select>:
          <span>{labelOf(line,g.left)} → {labelOf(line,g.right)}</span>}
      </label>
      <input type="range" aria-label={name+"进度"} min="1" max="9999" step="1" value={g.tick}
        onChange={e=>choose(between(g.left,g.right,Number(e.target.value)),isEnd)}/>
      <label className="axisPercent"><input key={p} type="number" aria-label={name+"百分比"} min="0" max="100" step="0.01"
        defaultValue={g.tick/100} onBlur={e=>{
          const value=e.currentTarget.valueAsNumber
          e.currentTarget.value=String(g.tick/100)
          if(Number.isFinite(value)&&value>=0&&value<=100)choose(between(g.left,g.right,Math.round(value*100)),isEnd)
          else setWarning("请输入 0 到 100 之间的百分比。")
        }} onKeyDown={e=>{if(e.key==="Enter")e.currentTarget.blur()}}/>%</label>
    </div>
  }
  async function commit(){
    if(!valid||saving)return
    setSaving(true)
    try{await save(draft,kind)}catch(e){setWarning(e instanceof Error?e.message:"未能保存，请重试");setSaving(false)}
  }
  return createPortal(<dialog ref={dialog} aria-label={chat?"对话时间轴":"设定生效时间"} className={"axisDialog"+(parallel?" axisParallel":"")}
    onCancel={e=>{e.preventDefault();if(!saving)close()}}>
    <div className="axisHead"><strong>{chat?"对话时间轴":"设定生效时间"}</strong><button disabled={saving} onClick={close} aria-label="关闭">×</button></div>
    {caption&&<div className="axisCaption">{caption}</div>}
    <fieldset disabled={saving}>
      <div className="axisModes">{(Object.keys(options) as Mode[]).map(k=><button key={k} aria-pressed={k===kind}
        disabled={k==="range"?!line.edges.length:(k==="point"||k==="since")&&!ids.length} onClick={()=>switchMode(k)}>{options[k]}</button>)}</div>
      {separate&&<div className="laneControls">
        <button aria-pressed={parallel} onClick={()=>setShowOrder(false)}>分线视图</button>
        <button aria-pressed={showOrder} onClick={()=>setShowOrder(true)}>全部先后关系</button>
      </div>}
      {near?<><div className="axisInfo" role="status"><strong>#{near.id}　{near.title}</strong>
        {(!parallel||near.description)&&<span>{near.description.slice(0,120)||"暂无事件简介"}</span>}</div>
      {parallel?<ParallelTrack line={line} selected={a} until={b} disabled={saving}
        inspect={setHover} pick={n=>choose(n,isEndHandle(n))} pickGap={p=>choose(p,isEndHandle(p))}/>:
      <div className="axisScroll">
        <div className="axisSpace" style={{minWidth:Math.max(144,line.layers.length*126)}}>
          <div className="axisTrack" style={{height}}
            onPointerMove={move} onLostPointerCapture={()=>{drag.current=undefined}}
            onPointerLeave={()=>{if(!drag.current)setHover(undefined)}}
            onPointerDown={e=>{
              if(e.button!==0||drag.current||saving)return
              const target=e.target as HTMLElement
              const knob=target.closest<HTMLElement>("[data-handle]")
              const dot=target.closest<HTMLElement>("[data-event]")
              const n=knob?(knob.dataset.handle==="end"?b:a):dot&&target.closest("span,small")?Number(dot.dataset.event):positionAt(e)
              if(n===null){setWarning("这些事件之间没有确定的先后关系。");return}
              drag.current={pointer:e.pointerId,end:knob?knob.dataset.handle==="end":isEndHandle(n)}
              e.currentTarget.setPointerCapture(e.pointerId)
              choose(n,drag.current.end)
            }}>
            <svg width="100%" height={height} className="axisLines" aria-hidden="true">
              {line.edges.map(([l,r])=>{
                const left=x(coords(l).col),right=x(coords(r).col)
                const top=height/2+coords(l).dy,bottom=height/2+coords(r).dy
                const from=Math.max(start,left),to=Math.min(end,right)
                const y=(at:number)=>top+(bottom-top)*(at-left)/(right-left)
                const along=(p:Position)=>gap(p)?.left===l&&gap(p)?.right===r
                const active=valid&&a&&(kind==="since"||b)&&from<to&&
                  (a===l||along(a)||before(a,l))&&(!b||b===r||along(b)||before(r,b))
                return <g key={l+":"+r}>
                  <line x1={left+"%"} x2={right+"%"} y1={top} y2={bottom}/>
                  {active&&<line className="axisActive" x1={from+"%"} x2={to+"%"} y1={y(from)} y2={y(to)}/>}
                </g>
              })}
            </svg>
            {line.layers.map((group,i)=><div key={i} className="axisColumn" style={{left:x(i)+"%"}}>
              {group.map(n=><button key={n} data-event={n} aria-label={labelOf(line,n)} aria-pressed={n===a||n===b}
                className={"axisDot"+(n===a||n===b?" axisChosen":"")}
                onFocus={()=>setHover(n)} onMouseEnter={()=>setHover(n)}
                onClick={e=>{if(!e.detail)choose(n,isEndHandle(n))}}>
                <span/><small>{labelOf(line,n)}</small>
              </button>)}
            </div>)}
            {handle(a,false)}{handle(b,true)}
          </div>
        </div>
      </div>}
      {fine(a,false)}{fine(b,true)}
      <div className="axisHint">{parallel?"点击节点或沿实线选择位置。跨线先后与其他路径可在「全部先后关系」中查看。":"点击或拖动连线选择事件之间的位置，点击圆点回到事件。"}{kind==="range"?" 区间包含起点，不含终点。":""}{!parallel&&line.layers.some(g=>g.length>1)?" 分支可在路径菜单中切换。":""}</div>
      </>:<div className="axisInfo">作品还没有事件，请先在作品时间轴添加事件。</div>}
      <div className="axisResult"><span>{chat?"对话位置":"生效范围"}</span><strong>{summary}</strong></div>
      {warning&&<div className="axisWarning" role="alert">{warning}</div>}
      <div className="axisActions">{manage&&<button className="axisManage" onClick={manage}>编辑作品时间轴 ↗</button>}
        <button onClick={close}>取消</button><button className="axisSave" disabled={!valid} onClick={()=>void commit()}>{saving?"保存中…":"保存"}</button>
      </div>
    </fieldset>
  </dialog>,document.body)
}

export function ScopePicker({value,line,onChange,disabled,caption}:{value:RangeSpec;line?:Line;onChange:(v:RangeSpec)=>void;disabled?:boolean;caption:string}){
  const [open,setOpen]=useState(false)
  return <><button className="timeTag" disabled={disabled||!line} onClick={()=>setOpen(true)}>◷ 生效时间 · {rangeName(value,line)}</button>
    {open&&line&&<RangeDialog line={line} value={value} caption={caption+" · 保存后仍需采纳"} close={()=>setOpen(false)} save={v=>{onChange(v);setOpen(false)}}/>}</>
}
export function RangeDialog({line,value,caption,close,save}:{line:Line;value:RangeSpec;caption:string;close:()=>void;save:(v:RangeSpec)=>void|Promise<void>}){
  const {start_event:a,end_event:b}=value
  return <TimeEditor line={line} initial={{start_event:a,end_event:b}} mode={!a?"global":a===b?"point":b?"range":"since"} caption={caption} close={close} save={save}/>
}
export function FocusDialog({line,focus,chapter,choose,close,manage}:{line:Line;focus:number|string;chapter?:string;choose:(v:number|string)=>void;close:()=>void;manage?:()=>void}){
  return <TimeEditor chat line={line} chapter={chapter} initial={point(focus==="auto"||focus==="global"?null:focus)}
    mode={focus==="auto"?"auto":focus==="global"?"global":"point"} close={close} manage={manage}
    save={(v,k)=>choose(k==="point"?v.start_event!:k)}/>
}
