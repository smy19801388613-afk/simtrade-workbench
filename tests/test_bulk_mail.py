from html import escape
from threading import RLock
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from correspondence import (MailDeliveryUnconfirmed, MailRejected, lookup_promotion_mail, prepare_promotion_mail,
                            read_all_unread, send_promotion_mail)
from live_platform import Page, PlatformError


class Mailbox:
    """One student mailbox with a two-row ASP.NET pager and optional lost send receipt."""
    url = "https://school.example/simtrade/mail/Mails.aspx"

    def __init__(self):
        self.lock = RLock()
        self.inbox = {1: True, 2: False, 3: True}
        self.opened = []
        self.sent = {}
        self.lose_reply = False
        self.block_mark_read = False
        self.send_response = None
        self.deliver = True

    def box(self, sent, number=1):
        folder = self.sent if sent else self.inbox
        start = 2 * (number - 1)
        rows = []
        tag = "NewMail" if sent else "ReadMail"
        for key in list(folder)[start:start + 2]:
            link = f"{tag}.aspx?id={key}"
            if sent:
                m = folder[key]
                alias, subject, icon = m["E0106"], m["E0110"], ""
                if len(subject) > 40:
                    subject = subject[:40]+"..."
            else:
                alias, subject = "person2@simtrade", "Hello"
                icon = f'<img src="images/{int(not folder[key])}.gif">'
            rows.append(f'<tr><td>{icon}</td><td><input name="d"></td>'
                        f'<td><a href="{link}">{escape(alias)}</a></td>'
                        f'<td><a href="{link}">{escape(subject)}</a></td></tr>')
        pager = ""
        if start+2 < len(folder):
            pager = """<tr><td><table><tr><td><a href="javascript:__doPostBack('MailGrid','Page$Next')">下一页</a></td></tr></table></td></tr>"""
        page = Page(self.url, f'共有 {len(folder)} 封邮件<table id="MailGrid">'
                    '<tr><td>图片</td><td>选择</td><td>用户</td><td>主题</td></tr>'
                    + pager + "".join(rows) + "</table>")
        page.sent, page.number = sent, number
        return page

    def get(self, url):
        key = int(parse_qs(urlsplit(url).query)["id"][0])
        if "NewMail" in url:
            return SimpleNamespace(fields=self.sent[key])
        self.opened.append(key)
        if not self.block_mark_read:
            self.inbox[key] = False
        return SimpleNamespace(fields={"E0106":"me", "E0110":"Hello", "E0109":"", "tbContent":"Hi"})

    def post(self, page, event, fields=None, argument=""):
        if event == "MailGrid" and argument == "Page$Next":
            return self.box(page.sent, page.number+1)
        if event == "btnCancel":
            return self.box(False)
        if event == "btnCreate":
            return SimpleNamespace(fields=dict.fromkeys(("E0106", "E0110", "E0109", "tbContent")), events={"btnSend"})
        if event == "btnSend":
            if self.deliver:
                self.sent[len(self.sent)+1] = fields
            if self.lose_reply:
                raise PlatformError("发送回执丢失")
            return self.send_response or self.box(True)
        raise AssertionError(event)


class BulkMailTests(TestCase):
    def setUp(self):
        self.mail = Mailbox()
        mock_box = patch("correspondence._box", lambda session, sent: session.box(sent))
        mock_box.start()
        self.addCleanup(mock_box.stop)
        self.item, = prepare_promotion_mail("partner2@simtrade", "Company introduction"+"!"*40,
                                           "Hello,\nWe supply products <by request> & samples.")

    def test_unread_across_pages_and_repeat(self):
        self.assertEqual(read_all_unread(self.mail), 2)
        self.assertEqual(read_all_unread(self.mail), 0)
        self.assertEqual(self.mail.opened, [1, 3])

    def test_empty_and_unconfirmed_read(self):
        self.mail.inbox = {}
        self.assertEqual(read_all_unread(self.mail), 0)
        self.mail.inbox[4] = True
        self.mail.block_mark_read = True
        with self.assertRaisesRegex(PlatformError, "仍显示未读"):
            read_all_unread(self.mail)

    def test_prepare_validates_all_recipients_and_deduplicates(self):
        rows = prepare_promotion_mail("a1@simtrade；b2@simtrade A1@SIMTRADE", "hi", "hello")
        self.assertEqual([r["target"] for r in rows], ["a1@simtrade", "b2@simtrade"])
        with self.assertRaises(ValueError):
            prepare_promotion_mail(["ok1@simtrade","outside@example.org"], "hi", "hello")
        with self.assertRaisesRegex(ValueError, "80"):
            prepare_promotion_mail("ok1@simtrade", "🌐"*41, "hello")

    def test_verify_recipients_on_next_page_and_no_second_send(self):
        for i in (1, 2):
            self.mail.sent[i] = {"E0106":"other@simtrade", "E0110":"hi", "E0109":"", "tbContent":"Hi"}
        self.mail.lose_reply = True
        submitted = []
        def mark():
            submitted.append(len(self.mail.sent))
        result = send_promotion_mail(self.mail, self.item, before_submit=mark)
        self.assertIn("3", result)
        self.assertEqual(lookup_promotion_mail(self.mail, self.item), result)
        self.assertEqual(send_promotion_mail(self.mail, self.item, before_submit=mark), result)
        self.assertEqual(submitted, [2])
        self.assertEqual(len(self.mail.sent), 3)
        self.assertIn("&lt;by request&gt; &amp;", self.mail.sent[3]["tbContent"])
        self.assertEqual(self.mail.sent[3]["E0109"], "")

    def test_abort_at_commit_boundary(self):
        def interrupted():
            raise OSError("存档失败")
        with self.assertRaisesRegex(OSError, "存档失败"):
            send_promotion_mail(self.mail, self.item, before_submit=interrupted)
        self.assertEqual(self.mail.sent, {})

    def test_rejection_retains_school_alert_and_sent_folder_has_priority(self):
        self.mail.send_response = Page(self.mail.url, "<script>alert('收件人邮箱不存在！');</script>")
        self.mail.deliver = False
        with self.assertRaisesRegex(MailRejected, "收件人邮箱不存在！"):
            send_promotion_mail(self.mail, self.item)
        self.mail.deliver = True
        self.assertIn("编号 1", send_promotion_mail(self.mail, self.item))

    def test_server_error_query_and_validation_code_are_distinct(self):
        self.mail.deliver = False
        self.mail.send_response = Page(self.mail.url + "?ErrMsg=%u6536%u4EF6%u4EBA%u4E0D%u5B58%u5728", "")
        with self.assertRaisesRegex(MailRejected, "收件人不存在"):
            send_promotion_mail(self.mail, self.item)
        self.mail.send_response = Page(self.mail.url, "<script>function check(){alert('邮箱不存在');}</script>")
        with self.assertRaises(MailDeliveryUnconfirmed) as failure:
            send_promotion_mail(self.mail, self.item)
        self.assertNotIn("邮箱不存在", str(failure.exception))

    def test_unknown_server_receipt_and_failed_post_are_unconfirmed(self):
        self.mail.deliver = False
        self.mail.send_response = Page(self.mail.url, '<span id="lblError">请联系管理员核对该邮件。</span>')
        with self.assertRaisesRegex(MailDeliveryUnconfirmed, "请联系管理员核对该邮件"):
            send_promotion_mail(self.mail, self.item)
        self.mail.send_response = Page(self.mail.url, "<script>alert('请核对收件人是否不存在。');</script>")
        with self.assertRaisesRegex(MailDeliveryUnconfirmed, "是否不存在"):
            send_promotion_mail(self.mail, self.item)
        self.mail.lose_reply = True
        with self.assertRaisesRegex(MailDeliveryUnconfirmed, "发送回执丢失"):
            send_promotion_mail(self.mail, self.item)
