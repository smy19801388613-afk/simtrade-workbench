import unittest
from html import escape
from threading import RLock
from urllib.parse import urlsplit, parse_qs

from live_platform import Page, PlatformError
from promotion_ads import ad_catalog, lookup_published_ad, prepare_ads, publish_ad


class School:
    """Student-facing pages with a paid submit and a separately readable own board."""
    root = "https://school.example/simtrade/"
    base_url = root
    role = "factory"
    def __init__(self):
        self.lock = RLock()
        self.fee = "8000.00"
        self.home = self.page("home.aspx", '<a href="MapB.aspx"></a><a href="query_first.aspx"></a>')
        self.publications = {}
        self.lose_reply = False
        self.hide_board = False
        self.bad_form = False

    def page(self, path, body):
        return Page(self.root + path, "<form method='post'>" + body + "</form>")

    def session(self, acct, role):
        assert (acct, role) == ("demo", self.role)
        return self

    def get(self, url):
        path = urlsplit(url)
        name = path.path.rsplit("/", 1)[-1]
        if name == "Adv.aspx" and path.query:
            detail = self.publications[parse_qs(path.query)["no"][0]]
            return self.page(name, "".join(
                f'<input name="{k}" value="{escape(v)}" disabled>' for k, v in detail.items()))
        if name == "Adv.aspx":
            return self.page(name, '<input name="txtA0303"><input name="txtA0305">'
                             '<select name="txtA0310"><option value="产品">产品广告</option></select>'
                             '<select name="txtA0311"><option value="01001">01001</option>'
                             '<option value="99999">99999</option></select><textarea name="txtA0304"></textarea>'
                             + ('' if self.bad_form else '<input name="btnOk" type="image">'))
        if name == "Query_Product.aspx":
            return self.products(1)
        if name == "ADBoard.aspx":
            return self.page(name, '<select name="selClass"><option value="0">全部</option>'
                                   '<option value="3">我的发布</option></select>')
        contents = {
            "MapB.aspx": '<a href="ShowPopUp.aspx?p3=AD"></a>',
            "ShowPopUp.aspx": '<a href="Adv.aspx"></a><a href="ADBoard.aspx"></a>',
            "query_first.aspx": '<a href="Query_Product.aspx"></a><a href="Query_Other.aspx"></a>',
            "Query_Other.aspx": f"<table><tr><td>发布广告</td><td>RMB {self.fee}</td><td>广告费用(次)</td></tr></table>",
        }
        return self.page(name, contents[name])

    def products(self, n):
        code, name = ("01001","洋菇罐头") if n == 1 else ("99999","其他目录商品")
        return self.page("Query_Product.aspx", '<select name="currentpage"><option value="1">1</option>'
                         '<option value="2">2</option></select>'
                         f"<p>产品名称： {name} 英文名称： Product name 商品编号： {code} 海关代码： 01001111</p>")

    def post(self, page, event, fields):
        if event == "currentpage":
            return self.products(int(fields[event]))
        if event == "selClass":
            assert fields == {"selClass":"3"}
            return self.page("ADBoard.aspx", '<select name="selClass"><option selected value="3">我的发布</option></select>'
                                   + ("" if self.hide_board else
                                      "".join(f'<a href="Adv.aspx?no={n}">广告</a>' for n in self.publications)))
        assert event == "btnOk" and page.url.endswith("/Adv.aspx")
        self.publications[str(len(self.publications)+1)] = fields.copy()
        if self.lose_reply:
            raise PlatformError("连接中断。")
        return self.page("Adv.aspx", "发布成功")


class PromotionAdsTests(unittest.TestCase):
    def setUp(self):
        self.school = School()
        self.args = (self.school, "demo", "factory")

    def draft(self):
        return prepare_ads(*self.args, 1, ["99999"], "{product} {code}", "请联系。")[0][0]

    def test_catalogue_all_pages_and_offered_goods(self):
        self.assertEqual(ad_catalog(*self.args), [{"id":"01001","name":"洋菇罐头"},
                                                  {"id":"99999","name":"其他目录商品"}])
        items, cost = prepare_ads(*self.args, 4, [], "采购第{n}批：{code}", "请联系。")
        self.assertEqual({i["code"] for i in items[:2]}, {"01001","99999"})
        self.assertEqual(items[0]["code"], items[2]["code"])
        self.assertEqual(prepare_ads(*self.args, 4, [], "采购第{n}批：{code}", "请联系。")[0], items)
        self.assertIn("32,000.00", cost)
        self.assertEqual(self.school.publications, {})

    def test_changed_fee_or_control_blocks_before_submission(self):
        item = self.draft()
        self.school.fee = "200"
        with self.assertRaises(PlatformError):
            publish_ad(*self.args, item, before_submit=lambda: self.fail("fee changed"))
        self.school.fee = "8000.00"
        self.school.bad_form = True
        with self.assertRaises(PlatformError):
            publish_ad(*self.args, item, before_submit=lambda: self.fail("missing button"))
        self.assertFalse(self.school.publications)

    def test_existing_identical_publication_and_lost_response(self):
        item = self.draft()
        self.assertIn("99999", publish_ad(*self.args, item))
        second = self.draft()
        self.school.lose_reply = True
        checkpoints = []
        def checkpoint():
            checkpoints.append(second["_ad_prior"][:])
            self.assertEqual(len(self.school.publications),1)
        self.assertIn("99999", publish_ad(*self.args, second, before_submit=checkpoint))
        self.assertEqual(len(checkpoints[0]),1)
        self.assertIn("99999", lookup_published_ad(*self.args, second))
        self.school.publications["3"] = self.school.publications["2"].copy()
        self.assertIsNone(lookup_published_ad(*self.args, second))
        del self.school.publications["2"], self.school.publications["3"]
        self.assertIsNone(lookup_published_ad(*self.args, second))

    def test_unconfirmed_lost_reply_can_be_reconciled_later(self):
        item = self.draft()
        self.school.lose_reply = self.school.hide_board = True
        with self.assertRaisesRegex(PlatformError, "连接中断"):
            publish_ad(*self.args, item)
        self.assertIsNone(lookup_published_ad(*self.args, item))
        self.school.hide_board = False
        self.assertIn("99999", lookup_published_ad(*self.args, item))
        self.assertEqual(len(self.school.publications), 1)


if __name__ == "__main__":
    unittest.main()
