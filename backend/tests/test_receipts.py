import unittest

from backend.app.grounding import completed_holders, normalize
from backend.app.setting_ai import ExtractedSetting


class ReceiptTests(unittest.TestCase):
    names = {"白帆": {"人物"}, "方青": {"人物"}, "水晶": {"世界观"}, "短笛": {"世界观"}}
    a = "白帆把水晶交给方青，方青已收下"
    b = "方青将短笛转交给白帆，白帆已经签收"

    def test_two_receipts_not_four_candidates(self):
        pairs = [ExtractedSetting(subject=obj, attribute="持有人", value=person)
                 for obj in ("水晶", "短笛") for person in ("白帆", "方青")]
        items = normalize(pairs, self.a+"。同时，"+self.b, "世界观", self.names, "核对位置")
        self.assertEqual([(i.subject,i.attribute,i.value,i.clarification) for i in items], [
            ("水晶","持有人","方青","核对位置"), ("短笛","持有人","白帆","核对位置")])
        self.assertEqual(completed_holders(self.b+"；"+self.a, self.names), {"短笛":"白帆","水晶":"方青"})

    def test_no_inference_for_ambiguous_or_incomplete_evidence(self):
        for text in ("如果"+self.a, self.a+"？", self.a.replace("方青已","白帆已"),
                     self.a+"。"+self.a, self.a.split("，")[0], self.a+"。另一件物品丢了"):
            with self.subTest(text=text):
                self.assertIsNone(completed_holders(text, self.names))
        self.assertIsNone(completed_holders(self.a, {**self.names,"水晶":{"人物","世界观"}}))
