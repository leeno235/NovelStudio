import {test} from "node:test"
import assert from "node:assert/strict"
import {available,selectItems,selectionKey} from "../src/candidateSelection.ts"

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
test("stale previews never match a new task, revision or subset",()=>{
  const key=selectionKey("a",1,["下棋","爬山"])
  assert.equal(key,selectionKey("a",1,["爬山","下棋"]))
  for(const [task,rev,ids] of [["a",2,["下棋","爬山"]],["b",1,["下棋","爬山"]],["a",1,["下棋"]]])
    assert.notEqual(key,selectionKey(task,rev,ids))
})
