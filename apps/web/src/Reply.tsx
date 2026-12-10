import { memo, useRef, useState, type ReactNode } from "react"
import Markdown, { type Components } from "react-markdown"
import gfm from "remark-gfm"
import breaks from "remark-breaks"
import highlight from "rehype-highlight"
import "./Reply.css"

function Copy({read,label}:{read:()=>string;label:string}){
  const [notice,setNotice]=useState("")
  const timer=useRef<number|undefined>(undefined)
  async function copy(){
    try{
      await navigator.clipboard.writeText(read())
      setNotice("已复制")
    }catch{setNotice("请手动复制")}
    window.clearTimeout(timer.current)
    timer.current=window.setTimeout(()=>setNotice(""),1800)
  }
  return <button type="button" onClick={copy} aria-label={label} title={label}>
    <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" aria-hidden="true">
      <rect x="8" y="8" width="13" height="13" rx="2"/><path d="M15 5V4a1 1 0 0 0-1-1H5a2 2 0 0 0-2 2v9a1 1 0 0 0 1 1h1"/>
    </svg><span aria-live="polite">{notice||label}</span>
  </button>
}

function CodeBlock({children,language}:{children:ReactNode;language:string}){
  const ref=useRef<HTMLPreElement>(null)
  return <div className="replyCode">
    <div className="codeBar"><span>{language||"纯文本"}</span>
      <Copy label="复制代码" read={()=>ref.current?.textContent??""}/></div>
    <pre ref={ref}>{children}</pre>
  </div>
}

const renderers:Components={
  pre({node,children}){
    const code=node?.children[0]
    const classes=code?.type==="element"?String(code.properties.className??""):""
    return <CodeBlock language={classes.match(/language-([^,\s]+)/)?.[1]??""}>{children}</CodeBlock>
  },
  table({children}){return <div className="replyTable" tabIndex={0} role="region" aria-label="表格"><table>{children}</table></div>},
  a({href,children}){
    return href&&/^https?:\/\//i.test(href)?<a href={href} target="_blank" rel="noopener noreferrer" referrerPolicy="no-referrer">{children}</a>:<>{children}</>
  },
  // Never let model-provided image URLs trigger network requests.
  img({alt}){return <span>{alt||"图片"}</span>},
}

export const Reply=memo(function Reply({text}:{text:string}){
  return <div className="replyBody">
    <Markdown skipHtml remarkPlugins={[gfm,breaks]} rehypePlugins={[highlight]} components={renderers}>{text}</Markdown>
  </div>
})

export function ReplyActions({text,append}:{text:string;append?:(plain:string)=>void}){
  const ref=useRef<HTMLDivElement>(null)
  function plain(){
    const body=ref.current?.closest("article")?.querySelector<HTMLElement>(".replyBody")
    if(!body)return text
    const bars=body.querySelectorAll<HTMLElement>(".codeBar")
    bars.forEach(bar=>bar.style.display="none")
    try{return body.innerText.trim()}finally{bars.forEach(bar=>bar.style.removeProperty("display"))}
  }
  return <div ref={ref} className="replyActions">
    <Copy label="复制正文" read={plain}/>
    <Copy label="复制 Markdown" read={()=>text}/>
    {append&&<button onClick={()=>append(plain())}>＋ 追加到写作区</button>}
  </div>
}
