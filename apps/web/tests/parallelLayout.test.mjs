import {test} from "node:test"
import assert from "node:assert/strict"
import {parallelLayout} from "../src/parallelLayout.ts"

function layout(ids,layers,edges){
  const board={
    storylines:[{id:31,name:"外港"},{id:19,name:"内城"}],
    events:ids.map((storyline_ids,i)=>({id:i+1,storyline_ids,title:"同名事件"})),layers,edges,
  }
  const saved=JSON.stringify(board)
  const chart=parallelLayout(board)
  assert.equal(JSON.stringify(board),saved)
  return chart
}

test("one joint node between two independently ordered lanes",()=>{
  const edges=[[1,3],[2,4],[3,5],[4,5],[5,6],[5,7],[6,8],[7,9]]
  const {places,links,columns}=layout([[31],[19],[31],[19],[31,19],[31],[19],[31],[19]],
    [[2,1],[3,4],[5],[7,6],[8,9]],edges)
  assert.equal(columns,5)
  assert.equal(places.size,9)
  assert.deepEqual([...places.values()].filter(p=>p.lanes.length===2),[{column:2,row:.5,lanes:[31,19]}])
  assert.deepEqual([1,3,5,6,8].map(id=>places.get(id).row),[0,0,.5,0,0])
  assert.deepEqual([2,4,5,7,9].map(id=>places.get(id).row),[1,1,.5,1,1])
  assert.deepEqual(links.map(l=>[l.from,l.to]).sort(),edges.sort())
  assert.ok(links.every(l=>l.direct))
})

test("a known cross-line order never creates a shared point or a selectable interval",()=>{
  const {places,links}=layout([[31],[19],[31],[19]],[[1],[2],[3],[4]],[[1,2],[2,3],[3,4]])
  assert.deepEqual([...places.values()].map(p=>p.row),[0,1,0,1])
  assert.deepEqual(links,[{from:1,to:3,lane:31,direct:false},{from:2,to:4,lane:19,direct:false}])
})

test("placing independent events and unassigned events creates no links",()=>{
  const {places,links}=layout([[31],[31],[19],[]],[[1,2,3,4]],[])
  assert.notEqual(places.get(1).column,places.get(2).column)
  assert.equal(places.get(4).row,2)
  assert.deepEqual(links,[])
})

test("two adjacent encounters still have distinct paths",()=>{
  const {links}=layout([[31,19],[31,19]],[[1],[2]],[[1,2]])
  assert.deepEqual(links.map(l=>l.lane),[31,19])
})
