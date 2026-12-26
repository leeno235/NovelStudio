import {test} from "node:test"
import assert from "node:assert/strict"
import {canMoveQuestion,conversationTask,resumeMode,resetDraftScope,resolveComposerScope} from "../src/conversationScope.ts"

test("only author mode in the active project can propose timeline changes",()=>{
  const author={text:"请在北线追加节点",mode:"自动",selected:true,attached:true,localOnly:true,restricted:false}
  assert.equal(conversationTask(author),"自动")
  assert.equal(conversationTask({...author,mode:"对话"}),"对话")
  assert.equal(conversationTask({...author,mode:"编排",restricted:true}),"查询")
  assert.equal(conversationTask({...author,mode:"编排",selected:false}),"对话")
  assert.equal(conversationTask({...author,mode:"补录"}),"补录")
  assert.equal(conversationTask({...author,mode:"补录",restricted:true}),"查询")
  assert.equal(conversationTask({...author,mode:"补录",selected:false}),"对话")
  assert.equal(conversationTask({...author,text:"你好"}),"自动")
  assert.equal(conversationTask({...author,text:"此刻交换了什么？"}),"自动")
  assert.equal(conversationTask({...author,text:"你好",localOnly:false}),"自动")
})

test("local automatic chat consults the referenced work regardless of phrasing",()=>{
  const context={mode:"自动",selected:false,attached:true,localOnly:true,restricted:false}
  for(const text of ["印章现在由谁持有？","印章现在在谁那儿？","她后来还住在原来的地方吗？","你好"]){
    assert.equal(conversationTask({...context,text}),"查询",text)
    assert.equal(conversationTask({...context,text,attached:false}),"对话")
    assert.equal(conversationTask({...context,text,mode:"对话"}),"对话")
    assert.equal(conversationTask({...context,text,localOnly:false}),"自动")
  }
})

test("explicit mode and line restrictions take priority over automatic read-only lookup",()=>{
  const context={mode:"自动",selected:false,attached:true,localOnly:true,restricted:false}
  for(const mode of ["查询","审查","对话"]){
    assert.equal(conversationTask({...context,mode}),mode)
    assert.equal(conversationTask({...context,mode,restricted:true}),mode)
  }
  assert.equal(conversationTask({...context,mode:"编排"}),"对话")
  assert.equal(conversationTask({...context,mode:"编排",restricted:true}),"查询")
  assert.equal(conversationTask({...context,selected:true}),"自动")
  assert.equal(conversationTask({...context,selected:true,restricted:true}),"查询")
})

test("DeepSeek author planning stays in the active project",()=>{
  const context={text:"帮我添加两条故事线",mode:"自动",selected:true,attached:true,localOnly:false,deepSeek:true}
  for(const text of ["帮我添加两条故事线","新建两条情节线","北线：一 → 二","金钥匙在哪"]){
    assert.equal(conversationTask({...context,text}),"自动")
  }
  assert.equal(conversationTask({...context,mode:"编排"}),"编排")
  assert.equal(conversationTask({...context,restricted:true}),"查询")
  assert.equal(conversationTask({...context,mode:"对话"}),"对话")
})
test("resolving a position does not carry a private question to another line",()=>{
  assert.equal(canMoveQuestion("auto",false,"31"),true)
  assert.equal(canMoveQuestion("31",false,"31"),true)
  for(const next of ["auto","author","19"])assert.equal(canMoveQuestion("31",false,next),false)
  assert.equal(canMoveQuestion("31",true,"31"),false)
})
test("plain chat remains available on an unpositioned thread",()=>{
  assert.equal(resumeMode({view:"31",plain:true}),"对话")
  assert.equal(resumeMode({view:"31"}),"查询")
  assert.equal(resumeMode(),"自动")
})

test("a new draft resets both view and focus without changing other drafts or saved threads",()=>{
  const book={
    views:{"new:0":"31","new:5":"auto"},
    newFocus:{"new:0":"1:3:5000","new:5":7},
    threads:[{id:"thread",view:"31",focus:"1:3:5000"}],
  }
  const previous=structuredClone(book)
  const fields=resetDraftScope(book,"new:0")
  assert.deepEqual(fields,{
    views:{"new:0":"author","new:5":"auto"},
    newFocus:{"new:0":"auto","new:5":7},
  })
  assert.deepEqual(book,previous)
  assert.deepEqual(resolveComposerScope(fields.views["new:0"],null,[]),
    {restricted:false,lineId:undefined,ready:true})
})

test("a book with no draft maps can start a conversation",()=>{
  assert.deepEqual(resetDraftScope({},"new:0"),
    {views:{"new:0":"author"},newFocus:{"new:0":"auto"}})
})

test("automatic scope accepts only a uniquely assigned event",()=>{
  assert.deepEqual(resolveComposerScope("auto",3,[31]),{restricted:true,lineId:31,ready:true})
  for(const [moment,possible] of [[null,[]],[null,[31]],[3,[]],[3,[31,19]],["1:3:5000",[31]]]){
    assert.deepEqual(resolveComposerScope("auto",moment,possible),
      {restricted:true,lineId:undefined,ready:false})
  }
})

test("a shared event and an interval allow explicit choices within the available lines",()=>{
  for(const lineId of [31,19]){
    assert.deepEqual(resolveComposerScope(String(lineId),3,[31,19]),{restricted:true,lineId,ready:true})
  }
  assert.deepEqual(resolveComposerScope("31","1:3:5000",[31]),{restricted:true,lineId:31,ready:true})
})

test("a missing position, stale line or unknown view never falls back to author",()=>{
  for(const [view,moment,possible] of [["31",null,[31]],["31",3,[19]],["31","1:3:5000",[]],["unknown",3,[31]]]){
    const scope=resolveComposerScope(view,moment,possible)
    assert.equal(scope.restricted,true)
    assert.equal(scope.ready,false)
  }
})
