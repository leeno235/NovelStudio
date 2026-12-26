import {test} from "node:test"
import assert from "node:assert/strict"
import {available,bulkChoices,selectItems,selectionKey,conditionApproval,ruleApprovals} from "../src/candidateSelection.ts"

const items=["下棋","爬山","共同节点","金","银","已采纳"].map((id,i)=>({
  id,attribute:i<2?"爱好":"其他",status:i===5?"applied":"ready",
  group_id:i===3||i===4?"交换":"",depends_on:i===3||i===4?["共同节点"]:[]
}))
test("independent choices, partial adoption and explicit clearing",()=>{
  const ids=selectItems(items,selectItems(items,[],"下棋",true),"爬山",true)
  assert.deepEqual(ids,["下棋","爬山"])
  assert.deepEqual(selectItems(items,ids,"下棋",false),["爬山"])
  assert.equal(available(items).length,5)
  assert.deepEqual(selectItems(items,[],"已采纳",true),[])
})
test("group both transfers and show dependencies before adding them",()=>{
  assert.deepEqual(selectItems(items,[],"金",true),["金","银"])
  const both=selectItems(items,["爬山"],"金",true,true)
  assert.deepEqual(both,["爬山","金","银","共同节点"])
  assert.deepEqual(selectItems(items,both,"银",false),["爬山","共同节点"])
})
test("bulk selection leaves interpretations, changes and every dependent row out",()=>{
  const list=[items[0],{...items[1],status:"review",review_fields:["取值"]},
    {...items[2],operation:"merge"},items[3],items[4],
    {id:"链",status:"ready",depends_on:["金"]},{id:"新值",status:"ready",depends_on:[],group_id:"联动"},
    {id:"旧值",status:"ready",depends_on:[],group_id:"联动",operation:"retract"}]
  assert.deepEqual(bulkChoices(list),["下棋"])
  assert.deepEqual(selectItems(list,[],"爬山",true),["爬山"])
  assert.deepEqual(selectItems(list,["爬山"],"爬山",false),[])
})
test("review and removal approvals are distinct and must match the current preview exactly",()=>{
  const rows=[{id:"a",review_fields:["主体"]},{id:"b",operation:"retract"},{id:"c",operation:"merge"}]
  for(const [interpretations,removals] of [[[],["b","c"]],[["a"],[]],[["a"],["b","b"]],[["b"],["a","c"]],[["a","d"],["b","c"]]])
    assert.equal(ruleApprovals(rows,[],[],[],interpretations,removals),null)
  assert.deepEqual(ruleApprovals(rows,[],[],[],["a"],["c","b"]),{
    approved_interpretation_ids:["a"],approved_removal_ids:["b","c"]})
})
test("stale previews never match a new task, revision or subset",()=>{
  const key=selectionKey("a",1,["下棋","爬山"])
  assert.equal(key,selectionKey("a",1,["爬山","下棋"]))
  for(const [task,rev,ids] of [["a",2,["下棋","爬山"]],["b",1,["下棋","爬山"]],["a",1,["下棋"]]])
    assert.notEqual(key,selectionKey(task,rev,ids))
  assert.notEqual(key,selectionKey("a",1,["下棋","爬山"],["爬山"]))
})

test("missing triggers and original text need independent approvals for the current preview",()=>{
  const rows=[
    {id:"both",status:"ready",requires_condition_approval:true,triggerless_effects:[1,3]},
    {id:"text",status:"ready",requires_condition_approval:true},
    {id:"open",status:"ready",triggerless_effects:[2]},
    {id:"ordinary",status:"ready",triggerless_effects:[]}
  ]
  const text=["both","text"], triggers=["both","open"]
  for(const invalid of [[],["both"],["open","open"],["both","other"],available(rows)])
    assert.equal(ruleApprovals(rows,text,invalid),null)
  assert.equal(ruleApprovals(rows,[],triggers),null)
  assert.equal(ruleApprovals(rows,text,text),null)
  assert.deepEqual(ruleApprovals(rows,text,["open","both"]),
    {approved_condition_ids:text,approved_triggerless_ids:triggers})
  assert.deepEqual(ruleApprovals([rows[2]],[],["open"]),{approved_triggerless_ids:["open"]})
  assert.deepEqual(ruleApprovals([rows[1]],["text"],[]),{approved_condition_ids:["text"]})
  assert.deepEqual(ruleApprovals([rows[3]],[],[]),{})
  assert.equal(ruleApprovals([rows[1]],["text"],["both"]),null)
})

test("select all cannot grant permission to store conditions as text",()=>{
  const rows=items.slice(0,3).map((item,i)=>({...item,requires_condition_approval:i!==0}))
  assert.equal(available(rows).length,3)
  assert.equal(conditionApproval(rows,[]),null)
  assert.equal(conditionApproval(rows,["爬山"]),null)
  assert.equal(conditionApproval(rows,["爬山","爬山"]),null)
  assert.equal(conditionApproval(rows,["爬山","共同节点","下棋"]),null)
  assert.deepEqual(conditionApproval(rows,["共同节点","爬山"]),["爬山","共同节点"])
  assert.deepEqual(conditionApproval([rows[0]],[]),[])
})
