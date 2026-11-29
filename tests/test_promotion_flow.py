from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import promotion
from web_session import DesktopSession


class PromotionFlowTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.data = Path(self.temp.name)
        self.platform = Mock(base_url="https://school.example/SIMtrade/")
        self.plan = dict(origin=self.platform.base_url,id="preview1",kind="ads",account="student",
                         role="exporter",cost="",items=[dict(target=k,subject=k,body="正文") for k in ("A","B")])

    def test_resume_ambiguous_publication_on_new_preview(self):
        attempted = []
        def publish(platform, account, role, item, before_submit):
            attempted.append(item["target"])
            item["_ad_prior"] = ["old"]
            before_submit()
            if item["target"] == "B":
                raise OSError("回执丢失")
            return "学校回执 A"
        with patch("promotion.publish_ad",side_effect=publish):
            with self.assertRaisesRegex(ValueError,"第 2/2"):
                promotion.execute(self.platform,self.data,self.plan,Mock())
            retry = deepcopy(self.plan)
            retry["id"] = "preview2"
            retry["items"][1].pop("_ad_prior")
            with patch("promotion.lookup_published_ad",return_value="学校回执 B") as check:
                promotion.execute(self.platform,self.data,retry,Mock())
                self.assertEqual(check.call_args.args[-1]["_ad_prior"],["old"])
        self.assertEqual(attempted,["A","B"])

    def test_continue_other_mailboxes_after_one_fails(self):
        log = Mock()
        with patch("promotion.read_all_unread",side_effect=[3,ValueError("断开"),2]) as read:
            with self.assertRaisesRegex(ValueError,"5 封.*B"):
                promotion.read_mailboxes(self.platform,[(a,"factory") for a in "ABC"],
                                         {"factory":"工厂"},log)
            self.assertEqual(read.call_count,3)

    def test_missing_mail_receipt_does_not_block_other_recipients_or_resend(self):
        plan = deepcopy(self.plan)
        plan["kind"] = "mail"
        attempts = []
        def submit(session,item,before_submit):
            before_submit()
            attempts.append(item["target"])
            if item["target"] == "A":
                raise ValueError("发件箱未见回执")
            return "发件箱已核实 B"
        with patch("promotion.send_promotion_mail",side_effect=submit):
            with self.assertRaisesRegex(ValueError,"1/2"):
                promotion.execute(self.platform,self.data,plan,Mock())
            with patch("promotion.lookup_promotion_mail",return_value="发件箱已核实 A"):
                promotion.execute(self.platform,self.data,plan,Mock())
        self.assertEqual(attempts,["A","B"])

    def test_preview_must_be_current_and_can_execute_only_once(self):
        s = DesktopSession(self.data)
        s.accounts, s.platform = ["student"], self.platform
        request = {"account":"student","role":"exporter","kind":"ads","count":2}
        with patch("promotion.prepare_ads",return_value=(self.plan["items"],"预计费用")):
            old = s.dispatch("promotion-preview",request)
            current = s.dispatch("promotion-preview",request)
        with self.assertRaises(ValueError):
            s.dispatch("promotion-run",{"id":old["id"]})
        with patch.object(s,"run") as start:
            s.dispatch("promotion-run",{"id":current["id"]})
            with self.assertRaises(ValueError):
                s.dispatch("promotion-run",{"id":current["id"]})
        self.assertEqual(start.call_count,1)

    def test_only_logged_in_contacts_excluding_sending_mailbox(self):
        s = DesktopSession(self.data)
        s.accounts, s.platform = ["A","B"], self.platform
        self.platform.profile.return_value={"txtB0327":"shop@simtrade"}
        result=s.dispatch("promotion-contacts",{"account":"A","role":"exporter","recipient_role":"exporter"})
        self.assertEqual(result["recipients"],["shop@simtrade"])
        self.platform.profile.assert_called_once_with("B","exporter")
        with self.assertRaises(ValueError):
            s.dispatch("promotion-contacts",{"account":"C","role":"exporter"})

    def test_company_introduction_preview_uses_sender_profile(self):
        self.platform.profile.return_value={"txtB0306":"Acme Trading"}
        plan=promotion.prepare(self.platform,"student","exporter",{
            "kind":"mail","recipients":["buyer@simtrade","BUYER@simtrade"],
            "subject":"来自{company}的来函","body":"您好，欢迎与{company}洽谈。"})
        self.assertEqual(promotion.preview(plan)["items"],[
            {"target":"buyer@simtrade","subject":"来自Acme Trading的来函","body":"您好，欢迎与Acme Trading洽谈。"}])
