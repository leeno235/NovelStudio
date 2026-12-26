import {after, before, test} from "node:test"
import assert from "node:assert/strict"
import {fileURLToPath} from "node:url"
import {createElement} from "react"
import {renderToStaticMarkup} from "react-dom/server"
import {createServer} from "vite"

let server, CandidateReview, RulePreview
before(async()=>{
  server=await createServer({
    root:fileURLToPath(new URL("../",import.meta.url)),
    server:{middlewareMode:true,hmr:false,watch:null},
    optimizeDeps:{noDiscovery:true},logLevel:"error"
  })
  const review=await server.ssrLoadModule("/src/CandidateReview.tsx")
  CandidateReview=review.CandidateReview
  RulePreview=review.RulePreview
})
after(async()=>{await server?.close()})

function render(overrides){
  const data={task_id:"task",thread_id:"thread",revision:1,status:"completed",questions:[],items:[],
    notices:[],receipts:[],paths:[],warnings:[],...overrides}
  return renderToStaticMarkup(createElement(CandidateReview,{data,active:true,base:"",context:{focus_event:null}}))
}
const row={id:"rule",subject:"交班",section:"世界观",attribute:"关系规则",operation:"rule",status:"ready",
  depends_on:[],before:[],source_refs:[],actor_ids:[1,2]}
const roles=[{name:"乐师",role:"旁听者",use:"observer"},{name:"信使",role:"离开者",use:"target"}]
const effect=(result,targets)=>({result,targets,when:[],only_if:[],unless:[]})
const show=(effects,items=[])=>render({status:"active",items:[{...row,rule:{roles,effects}},...items]})

test("receipts distinguish source evidence, unbound relations and old receipts",()=>{
  const base={subject:"并行",operation:"rule",value:"新搭档的依据"}
  const html=render({receipts:[{submission_id:"one",item_results:[
    {...base,item_id:"one",definition_meaning:"两人同行",definition_version:2,definition_evidence:"最初的说明"},
    {...base,item_id:"two",definition_version:null},
    {...base,item_id:"legacy"}
  ]}]})
  assert.match(html,/新搭档的依据.*沿用释义.*第 2 版.*两人同行.*最初的说明/)
  assert.equal(html.match(/未绑定释义/g)?.length,1)
})

test("definition selection shows original evidence and a new interpretation requires a choice",async()=>{
  const a={ref:"关系1",meaning:"共担费用",version:1,evidence:"旧记录甲"}
  const b={ref:"关系2",meaning:"共享记忆",version:1,evidence:"旧记录乙"}
  const item={...row,definition_options:[a,b],definition:b,rule:{roles,effects:[]}}
  const html=renderToStaticMarkup(createElement(RulePreview,{row:item,disabled:false}))
  assert.match(html,/沿用已确认释义.*共享记忆/)
  assert.match(html,/旧记录乙/)
  assert.doesNotMatch(html,/旧记录甲|<select/)
  globalThis.sessionStorage={getItem:()=>JSON.stringify([item.id])}
  try{
    const candidate=render({status:"active",items:[{...item,definition:undefined,requires_definition_choice:true,
      rule:{...item.rule,meaning:"补充解释"}}]})
    assert.match(candidate,/请选择如何处理同名释义/)
    assert.match(candidate,/共担费用.*共享记忆.*补充解释.*暂不绑定释义/)
    assert.match(candidate,/disabled="">预览所选/)
  }finally{delete globalThis.sessionStorage}
  const {selectionKey}=await server.ssrLoadModule("/src/candidateSelection.ts")
  const key=ref=>selectionKey("task",1,[row.id],[],[],[{item_id:row.id,definition_ref:ref}])
  assert.equal(new Set([key(a.ref),key(b.ref),key(null),key("new")]).size,4)
})

test("the selected rule offers independent target checkboxes and never offers an observer",()=>{
  const readers=[...roles,{name:"掌柜",role:"接班人",use:"participant"}]
  const first={...effect("信使醒来时提醒信使",[2]),outcome:{action:"提醒",content:"信使",value:true}}
  const items=[{...row,rule:{roles:readers,effects:[first,effect("接任",[2])]}}]
  assert.doesNotMatch(render({status:"active",items}),/调整作用对象/)
  globalThis.sessionStorage={getItem:()=>JSON.stringify([row.id])}
  try{
    const html=render({status:"active",items})
    const sets=html.match(/<fieldset[^>]*>[\s\S]*?<\/fieldset>/g)??[]
    assert.equal(sets.length,2)
    for(const [n,group] of sets.entries()){
      assert.match(group,new RegExp("第\\s*"+(n+1)+"\\s*项.*作用对象"))
      assert.match(group,/checked="".*信使/)
      assert.match(group,/掌柜/)
      assert.doesNotMatch(group,/乐师/)
    }
    assert.match(sets[0],/重复.*作用内容/)
    assert.doesNotMatch(sets[1],/重复.*作用内容/)
    assert.doesNotMatch(render({items}),/调整作用对象/)
  }finally{delete globalThis.sessionStorage}
})

test("target edits affect only one clause, keep a stable preview key and can be undone",async()=>{
  const {selectionKey,changeTargets}=await server.ssrLoadModule("/src/candidateSelection.ts")
  const key=edits=>selectionKey("task",1,["rule"],[],edits)
  const first={item_id:"rule",effect:1,targets:[2,3]}
  const second={item_id:"rule",effect:2,targets:[1]}
  const edits=changeTargets([second],first,[2])
  assert.notEqual(key([second]),key(edits))
  assert.equal(key(edits),key([first,second]))
  assert.notEqual(key(edits),key([second,{...first,omit_repeated_content:true}]))
  assert.deepEqual(changeTargets(edits,{...first,targets:[2]},[2]),[second])
  assert.deepEqual(changeTargets([],first,[3,2]),[])
  assert.deepEqual(changeTargets([],{...first,targets:[]},[2])[0].targets,[])
})

test("linking a missing title needs its own approval separate from condition approvals",async()=>{
  const {ruleApprovals}=await server.ssrLoadModule("/src/candidateSelection.ts")
  const linked={...row,model_excerpt:"开市后信使到场",value:"班令。开市后信使到场",requires_condition_approval:true,
    rule:{roles,effects:[effect("到场",[2])]}}
  assert.equal(ruleApprovals([linked],[row.id],[]),null)
  assert.equal(ruleApprovals([linked],[],[],[row.id]),null)
  assert.deepEqual(ruleApprovals([linked],[row.id],[],[row.id]),{approved_quote_ids:[row.id],approved_condition_ids:[row.id]})
  const html=renderToStaticMarkup(createElement(RulePreview,{row:linked,disabled:false}))
  assert.match(html,/模型摘录.*开市后信使到场/)
  assert.match(html,/名称.*同一条规则/)
  assert.equal(html.match(/type="checkbox"/g).length,2)
})

test("the candidate shows exactly the numbered effects that have no trigger, including exceptions",()=>{
  const effects=[
    effect("离场",[2]),
    {...effect("回信",[2]),only_if:[{op:"fact",text:"已读信"}]},
    {...effect("取书",[2]),unless:[{op:"fact",text:"闭馆"}]}
  ]
  const html=render({status:"active",items:[{...row,rule:{roles,effects},triggerless_effects:[1,3]}]})
  assert.match(html,/第\s*1\s*项未设触发条件/)
  assert.doesNotMatch(html,/第\s*2\s*项未设触发条件/)
  assert.match(html,/第\s*3\s*项未设触发条件/)
  assert.match(html,/必要条件.*已读信/)
  assert.match(html,/例外.*闭馆/)
  assert.match(html,/核对原文.*补充.*按原文保留/)
  assert.equal(html.match(/type="checkbox"/g)?.length,1)
})

test("the preview has separate unchecked permissions per rule, not per effect",()=>{
  const effects=[effect("离场",[2]),{...effect("回信",[2]),condition_text:"心悦诚服"},
    {...effect("取书",[2]),unless:[{op:"fact",text:"闭馆"}]}]
  const mixed={...row,rule:{roles,effects},requires_condition_approval:true,triggerless_effects:[1,3]}
  const preview=(item,approved=false,triggerlessApproved=false)=>renderToStaticMarkup(
    createElement(RulePreview,{row:item,disabled:false,approved,triggerlessApproved,onApproval:()=>{}}))
  const html=preview(mixed)
  assert.equal(html.match(/type="checkbox"/g)?.length,2)
  assert.doesNotMatch(html,/ checked/)
  assert.match(html,/第\s*1、3\s*项.*不设触发条件/)
  assert.match(html,/例外仍/)
  for(const text of [true,false]){
    const labels=preview(mixed,text,!text).match(/<label>.*?<\/label>/g)
    assert.equal(labels.find(l=>l.includes("按原文")).includes("checked"),text)
    assert.equal(labels.find(l=>l.includes("不设触发条件")).includes("checked"),!text)
  }
  const preserved=preview({...mixed,triggerless_effects:[]})
  assert.equal(preserved.match(/type="checkbox"/g)?.length,1)
  assert.doesNotMatch(preserved,/不设触发条件/)
  assert.match(preserved,/同意按原文保存这条规则/)
  const simple=preview({...row,rule:{roles,effects:[effects[0]]},triggerless_effects:[1]})
  assert.equal(simple.match(/type="checkbox"/g)?.length,1)
  assert.match(simple,/按无条件规则处理/)
  assert.doesNotMatch(simple,/例外仍|同意按原文/)
})

test("each conditional action shows its own content, direction and three-valued conclusion",()=>{
  const duties=[...roles,{name:"主编",role:"编审",use:"participant"}]
  const effects=[["封面",true],["内页",false],["附录",null]].map(([content,value])=>({
    ...effect(content+"交给信使",[2]),outcome:{source:3,action:"交给",content,value}
  }))
  const html=render({status:"active",items:[{...row,rule:{roles:duties,effects}}]})
  const clauses=html.split('class="nsClause"').slice(1)
  for(const [i,truth] of ["成立","明确不成立","未定"].entries()){
    assert.match(clauses[i],/主编 → 信使/)
    assert.match(clauses[i],/动作.*交给/)
    assert.ok(clauses[i].includes("作用内容　"+effects[i].outcome.content))
    assert.ok(clauses[i].includes("规则结论　"+truth))
  }
  assert.doesNotMatch(show([effect("离场",[2])]),/规则结论|作用内容/)
})

test("a missing target on a second result cannot silently become an assignment",()=>{
  const html=show([effect("离场",[2]),effect("旁听",[])])
  assert.match(html,/role="alert"/)
  assert.match(html,/第\s*2\s*项.*作用对象/)
  assert.doesNotMatch(html,/信使 · 旁听|type="checkbox"/)
  const other=show([effect("离场",[2]),effect("旁听",[])],[{...row,id:"other",operation:"add"}])
  assert.match(other,/待核对 · 1 项/)
  assert.equal(other.match(/type="checkbox"/g)?.length,1)
})
test("the preview renderer discloses changes to redundant model fields",()=>{
  const html=render({status:"active",items:[{...row,rule_notes:["信使兼任作用对象，请核对方向。"],
    rule:{roles,effects:[effect("离场",[2])]}}]})
  assert.match(html,/role="alert">信使兼任作用对象，请核对方向。/)
})
test("a sole inferred recipient is disclosed and explicit recipients do not carry that label",()=>{
  const inferred=show([effect("离场",[])])
  assert.match(inferred,/信使 · 离场/)
  assert.match(inferred,/唯一作用对象/)
  assert.match(inferred,/type="checkbox"/)
  const explicit=show([effect("出发",[2]),effect("送达",[2])])
  assert.doesNotMatch(explicit,/唯一作用对象|role="alert"/)
  assert.match(explicit,/信使 · 送达/)
})
test("no candidates is visible even in older completed replies, without a save action",()=>{
  const empty=render({})
  assert.match(empty,/role="status"/)
  assert.match(empty,/未生成.*候选/)
  assert.doesNotMatch(empty,/本轮已完成|确认采纳所选|预览所选/)
  assert.match(render({read_only:true}),/只读/)
})
test("read-only answers keep attribution in closed details, outside the text and actions",()=>{
  const html=render({read_only:true,sources:["[人物 命题#17] 程絮 · 专长 = 航海"]})
  assert.match(html,/role="status"[^>]*>只读</)
  assert.match(html,/<details><summary>参考设定 · 1<\/summary>.*命题#17/)
  assert.doesNotMatch(html,/本轮只读|未生成候选|确认采纳所选|预览所选/)
  assert.doesNotMatch(render({read_only:true}),/参考设定/)
  assert.match(render({read_only:true,notices:["请检查范围"]}),/请检查范围/)
})
test("cancellations, questions and successful receipts do not look like empty failures",()=>{
  for(const data of [{status:"cancelled"},{status:"active",questions:[{id:"1",text:"谁负责？"}]},
     {receipts:[{submission_id:"one",item_results:[{item_id:"1",subject:"试验",operation:"add",value:"已处理"}]}]}]){
    assert.doesNotMatch(render(data),/未生成.*候选/)
  }
})
