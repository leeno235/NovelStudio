import {test} from "node:test"
import assert from "node:assert/strict"
import {formatTerms} from "../src/ruleConditions.ts"

const a={op:"fact",text:"日出"}
const b={op:">=",slot:2,field:"水位",value:"8",unit:"米"}
const c={op:"text",text:"真心悔过",reason:"动机待核对"}
const roles=[{name:"东站"},{name:"西站"}]
test("comparison shows its own role, units and original grouping",()=>{
  const any={op:"or",args:[a,b]}
  const except={op:"not",args:[c]}
  const result=formatTerms([{op:"and",args:[any,except]}],roles)
  assert.equal(result.label,"（（日出 或 西站的水位 ≥ 8米） 且 非（「真心悔过」））")
  assert.deepEqual(result.notes,["「真心悔过」需结合原文判断，动机待核对"])
  assert.notEqual(result.label,formatTerms([{op:"or",args:[a,{op:"and",args:[b,except]}]}],roles).label)
})
test("legacy strings and disjoint exceptions remain readable",()=>{
  assert.deepEqual(formatTerms(["阵雨","浓雾"],roles,"或"),{label:"阵雨 或 浓雾",notes:[]})
  assert.equal(formatTerms([{op:"!=",slot:1,field:"水质",value:"优"}],roles).label,"东站的水质 ≠ 优")
})
