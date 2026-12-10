import {initStorage} from "./localApi"
import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import './index.css'
import App from './App.tsx'

const mount=document.getElementById("root")!
initStorage().then(warning=>createRoot(mount).render(
  <StrictMode>
    {warning&&<div role="alert">{warning}</div>}
    <App />
  </StrictMode>,
)).catch(()=>{
  mount.textContent="无法连接本地资料库。请确认 NovelStudio 服务已启动后刷新。"
  const retry=document.createElement("button")
  retry.textContent="重新连接"
  retry.onclick=()=>location.reload()
  mount.append(retry)
})
