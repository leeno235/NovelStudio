"""R09 and R10 • Evaluate expressions separately from the interpretation of prose."""
from copy import deepcopy
from itertools import product
from unittest import TestCase

from backend.app.relations import Relation
from backend.tests.test_relations import effect, parse, record, role


def fact(text):
    return {"op":"fact", "text":text}


def group(op, *args):
    return {"op":op, "args":list(args)}


def sample(*when, **options):
    row = record(role("1", "见证", 11), role("2", "承受", 12, "target"))
    row["effects"] = [effect(row, "2", "可能变化", when=list(when), **options)]
    return parse(row)


class ExpressionTests(TestCase):
    def test_r09_single_alternative_with_an_independent_requirement(self):
        for a,b,c in [("听见钟声","看见蓝烟","守门人尚未返回"), ("解冰","涨潮","灯塔有人")]:
            r = sample(group("or", fact(a), fact(b)), only_if=[fact(c)])
            for signals in ((a,), (b,), (b,a)):
                known = {(r.key, term): True for term in (*signals,c)}
                self.assertEqual(r.applicable(known), r.effects)
                del known[r.key,c]
                self.assertEqual(r.evaluate(known), (None,))
                self.assertFalse(r.applicable(known))
            self.assertEqual(r.evaluate({(r.key,c):True,(r.key,a):False,(r.key,b):False}), (False,))
            other = r.key.model_copy(update={"version":2})
            self.assertFalse(r.applicable({(other,a):True, (r.key,c):True}))

    def test_three_valued_truth_tables_and_negation(self):
        a,b = fact("a"),fact("b")
        vals = True,False,None
        tables = {"and":[True,False,None,False,False,False,None,False,None],
                  "or":[True,True,True,True,False,None,True,None,None]}
        for op, table in tables.items():
            r = sample(group(op,a,b))
            for (x,y),wanted in zip(product(vals,repeat=2),table,strict=True):
                self.assertIs(r.evaluate({(r.key,"a"):x,(r.key,"b"):y})[0],wanted)
        r = sample(group("not",a))
        for given,wanted in zip(vals,(False,True,None),strict=True):
            self.assertIs(r.evaluate({(r.key,"a"):given})[0],wanted)
        self.assertEqual(r.evaluate({(r.key,"a"):1}), (None,))

    def test_grouping_projection_and_exceptions(self):
        a,b,c = map(fact,"abc")
        r = sample(group("and",group("or",a,b),c))
        other = sample(group("or",a,group("and",b,c)))
        known = {(r.key,"a"):True,(r.key,"c"):False}
        self.assertEqual(r.evaluate(known), (False,))
        self.assertEqual(other.evaluate(known), (True,))
        r.check_projection(sample(group("and",c,group("or",b,a))).model_dump_json())
        with self.assertRaises(ValueError):
            r.check_projection(other.model_dump_json())
        veto = sample(a,unless=[group("or",b,c)])
        self.assertEqual(veto.evaluate(known),(None,))
        self.assertEqual(veto.evaluate({**known,(r.key,"b"):True}),(False,))
        self.assertEqual(veto.evaluate({**known,(r.key,"b"):False}),(True,))
        necessary = sample(only_if=[a])
        self.assertEqual(necessary.evaluate(known),(None,))
        self.assertFalse(necessary.applicable(known))

    def test_exact_comparisons_no_casting_unknown_or_wrong_slot(self):
        for op, result in {">":False,">=":True,"<":False,"<=":True,"==":True,"!=":False}.items():
            r=sample(dict(op=op,slot=1,field="水位",value="0.20",unit="米"))
            self.assertEqual(r.evaluate({(r.key,"1","水位"):"0.2米"}),(result,))
            self.assertEqual(r.evaluate({(r.key,"2","水位"):"0.2米"}),(None,))
            for value in [False,"0.2","20厘米","0.2米左右",None,"NaN米"]:
                self.assertEqual(r.evaluate({(r.key,"1","水位"):value}),(None,))
        r=sample(dict(op="!=",slot=1,field="阵营",value="中立"))
        self.assertEqual(r.evaluate({(r.key,"1","阵营"):"中立"}),(False,))
        self.assertEqual(r.evaluate({}),(None,))
        self.assertEqual(r.evaluate({(r.key,"1","阵营"):"盟军"}),(True,))
        r=sample(dict(op=">",slot=1,field="积分",value=100))
        self.assertEqual(r.evaluate({(r.key,"1","积分"):"101"}),(True,))

    def test_r10_text_is_local_unknown_immutable_even_if_supplied_true(self):
        text = dict(op="text",text="真心悔过",reason="需要判断内心")
        r = sample(group("or",text,fact("日出")))
        self.assertEqual(r.evaluate({(r.key,"真心悔过"):True}),(None,))
        self.assertEqual(r.evaluate({(r.key,"日出"):True}),(True,))
        self.assertEqual(r, Relation.model_validate_json(r.model_dump_json()))
        legacy = sample("日出", condition_text="真心悔过")
        self.assertFalse(legacy.applicable({(legacy.key,"日出"):True}))

    def test_reject_foreign_slots_unsupported_nodes_and_resource_excess(self):
        a=fact("晴")
        deep=deepcopy(a)
        for _ in range(10):
            deep=group("not",deep)
        wide=group("or",*[group("and",*[a]*8)]*9)
        for bad in (group("or",a),group("and"),group("not",a,a),deep,wide,
                    dict(op="call",text="execute"),dict(op="text",text="主观"),
                    {**a,"approved":True},dict(op=">",slot=3,field="水位",value=1),
                    dict(op="<",slot=1,field="水位",value=True),
                    dict(op=">",slot=1,field="水位",value="未知"),
                    dict(op="==",slot=1,field="",value=""),
                    dict(op="not",args=[{"op":"custom"}])):
            with self.subTest(op=bad["op"]), self.assertRaises(ValueError):
                sample(bad)

    def test_nested_expressions_against_sql_three_valued_logic(self):
        import sqlite3
        from contextlib import closing
        a,b,c,d = map(fact,"abcd")
        r = sample(group("and",group("or",a,b),group("not",c)),unless=[d])
        with closing(sqlite3.connect(":memory:")) as db:
            for values in product([True,False,None],repeat=4):
                # Independent oracle with fixed SQL, no generated queries.
                expected = db.execute("SELECT (? OR ?) AND NOT ? AND NOT ?", values).fetchone()[0]
                known = {(r.key,k):v for k,v in zip("abcd",values,strict=True)}
                self.assertIs(r.evaluate(known)[0],None if expected is None else bool(expected))
                self.assertEqual(bool(r.applicable(known)),expected==1)
