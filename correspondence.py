"""Student mailboxes, promotional correspondence and post-settlement confirmations."""
from decimal import Decimal
from html import escape, unescape
from html.parser import HTMLParser
from pathlib import Path
import re
from urllib.parse import parse_qs, unquote_to_bytes, urljoin, urlsplit

from live_platform import PlatformError, _menu_link
from settlement import _exclusive, _Journal


class _Text(HTMLParser):
    def __init__(self, raw):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.feed(raw)

    def handle_starttag(self, tag, attrs):
        if tag in ("br", "div", "p", "li", "tr"):
            self.parts.append("\n")

    def handle_data(self, value):
        self.parts.append(value)

    def value(self):
        return re.sub(r"\n{3,}", "\n\n", "".join(self.parts)).strip()


def _box(session, sent):
    home = session.get(_menu_link(session.home, "mail/home.aspx"))
    mails = session.get(_menu_link(home, "Mails.aspx"))
    return session.post(mails, "btnSendBox" if sent else "btnInBox")


def _entries(box, *, sent):
    grid = re.search(r"""<table\b[^>]*\bid=["']MailGrid["'][^>]*>""", box.html, re.I)
    if not grid:
        # A truly empty folder may render no data grid.
        if re.search(r"共有\s*0\s*封邮件", box.text):
            return []
        raise PlatformError("邮件列表缺少可识别的表格。")
    result = []
    target = "newmail.aspx" if sent else "readmail.aspx"
    # WebForms can put the paging controls in a nested table.
    table_depth = 1
    for tag in re.finditer(r"</?table\b[^>]*>", box.html[grid.end():], re.I):
        table_depth += -1 if tag[0].startswith("</") else 1
        if not table_depth:
            break
    if table_depth:
        raise PlatformError("邮件列表表格不完整。")
    table = box.html[grid.end():grid.end()+tag.start()]
    rows = re.findall(r"<tr\b[^>]*>(.*?)</tr>", table, re.I | re.S)
    subject_column = None
    for row in rows:
        cells = [_Text(c).value() for c in re.findall(r"<t[dh]\b[^>]*>(.*?)</t[dh]>", row, re.I | re.S)]
        if not re.search(r"""\bname\s*=\s*["']d["']""", row, re.I):
            if "主题" in cells:
                subject_column = cells.index("主题")
            continue
        links = [urljoin(box.url, unescape(u)) for u in re.findall(r"""\bhref\s*=\s*["']([^"']+)""", row, re.I)]
        links = {u for u in links if urlsplit(u).path.lower().endswith("/" + target)}
        if len(links) != 1:
            raise PlatformError("邮件列表行未提供唯一的邮件入口。")
        url = links.pop()
        ids = parse_qs(urlsplit(url).query).get("id", [])
        if len(ids) != 1 or not ids[0].isdigit():
            raise PlatformError("平台未返回有效邮件编号。")
        aliases = [c for c in cells if c.lower().endswith("@simtrade")]
        flag = re.search(r"""src\s*=\s*["'](?:\./)?images/([01])\.gif["']""", row, re.I)
        result.append({"id": ids[0], "url": url, "alias": aliases[0] if len(aliases) == 1 else "",
                       "subject": cells[subject_column] if subject_column is not None and subject_column < len(cells) else None,
                       "unread": flag[1] == "0" if flag else None})
    if len({x["id"] for x in result}) != len(result):
        raise PlatformError("邮件列表含重复编号。")
    return result


def _mail_fields(page):
    fields = page.fields
    if not all(k in fields for k in ("E0110", "E0109", "E0106", "tbContent")):
        raise PlatformError("无法识别邮件详情页。")
    return {"subject": fields["E0110"], "contract": fields["E0109"], "recipient": fields["E0106"],
            "sender": fields.get("E0104", ""), "body": _Text(fields["tbContent"]).value()}


class _PageLinks(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.links = []
        self.anchor = None
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "a" and attrs.get("href"):
            self.anchor = (attrs["href"], [attrs.get("title") or "", attrs.get("aria-label") or ""])
        if tag == "img" and self.anchor:
            self.anchor[1].append(attrs.get("alt") or "")

    def handle_data(self, data):
        if self.anchor:
            self.anchor[1].append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self.anchor:
            self.links.append(self.anchor)
            self.anchor = None


def _next_page(session, page, number):
    links = _PageLinks(page.html).links
    for labels in ({"下一页", "下页", "next", "next page", ">", "›"}, {str(number)}):
        for href, fragments in links:
            if not labels.intersection(t.strip().lower() for t in fragments):
                continue
            event = re.fullmatch(r"""javascript:\s*__doPostBack\(\s*['"]([^'"]+)['"]\s*,\s*['"]([^'"]*)['"]\s*\)\s*;?""",
                                 href, re.I)
            if event and event[1] in page.events and re.match(r"^(?:MailGrid(?:\$|:|$)|btnNext(?:Page)?$)", event[1], re.I):
                return session.post(page, event[1], argument=event[2])
            target = urlsplit(urljoin(page.url, href))
            current = urlsplit(page.url)
            if ((target.scheme, target.netloc, target.path) == (current.scheme, current.netloc, current.path)
                    and any(k.lower() in {"page", "pageindex", "pageno", "pagenum"} for k in parse_qs(target.query))):
                return session.get(target.geturl())
    for control in page.submit_controls:
        if control.lower() in {"btnnext", "btnnextpage"}:
            return session.post(page, control)
    raise PlatformError("邮件总数超过当前列表，未找到可核对的下一页入口。")


def _mailbox_entries(session, sent):
    page = _box(session, sent)
    total = re.search(r"共有\s*(\d+)\s*封邮件", page.text)
    if not total:
        raise PlatformError("邮件列表未显示总封数，请刷新邮箱后重试。")
    expected = int(total[1])
    found = {}
    number = 1
    while True:
        batch = _entries(page, sent=sent)
        if any(entry["id"] in found for entry in batch):
            raise PlatformError("翻页时邮件列表发生变化，请刷新邮箱后重试。")
        found.update((e["id"], e) for e in batch)
        if len(found) == expected:
            return list(found.values())
        if not batch or len(found) > expected:
            raise PlatformError("邮箱总封数与列表不一致，请刷新邮箱后重试。")
        number += 1
        page = _next_page(session, page, number)


def read_all_unread(session):
    """Open only unread mail, then verify against a fresh scan of the mailbox."""
    opened = set()
    with session.lock:
        while True:
            entries = _mailbox_entries(session, False)
            if any(e["unread"] is None for e in entries):
                raise PlatformError("出现无法识别的邮件状态，请核对收件箱图标。")
            unread = [e for e in entries if e["unread"]]
            if not unread:
                return len(opened)
            if any(e["id"] in opened for e in unread):
                raise PlatformError("打开邮件后学校仍显示未读，请核对收件箱。")
            for entry in unread:
                page = session.get(entry["url"])
                _mail_fields(page)
                session.post(page, "btnCancel")
                opened.add(entry["id"])


def read_inbox(session, limit=20):
    """Open and read up to limit actual messages in the order shown by the inbox."""
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 0:
        raise ValueError("读取封数需为非负整数。")
    if not limit:
        return []
    with session.lock:
        box = _box(session, False)
        messages = []
        for entry in _entries(box, sent=False)[:limit]:
            page = session.get(entry["url"])
            message = _mail_fields(page)
            session.post(page, "btnCancel")
            messages.append(dict(message, id=entry["id"], was_unread=entry["unread"]))
        return messages


def prepare_promotion_mail(recipients, subject, body):
    if isinstance(recipients, str):
        recipients = re.findall(r"[^\s,;，；、]+", recipients)
    if not isinstance(recipients, (list, tuple)) or not recipients:
        raise ValueError("请填写收件人的完整站内邮箱。")
    if not isinstance(subject, str) or not subject.strip() or any(ord(c) < 32 for c in subject):
        raise ValueError("请填写单行邮件主题。")
    subject = subject.strip()
    if len(subject.encode("utf-16-le")) > 160:
        raise ValueError("邮件主题超过学校的 80 字符限制。")
    if not isinstance(body, str) or not body.strip():
        raise ValueError("请填写推销或公司介绍正文。")
    body = body.replace("\r\n", "\n").replace("\r", "\n").strip()
    targets = {}
    for raw in recipients:
        if not isinstance(raw, str) or not re.fullmatch(r"[a-zA-Z0-9._-]+@simtrade", raw.strip(), re.I | re.ASCII):
            raise ValueError("收件人须为完整的站内邮箱，如 student12@simtrade。")
        target = raw.strip().lower()
        targets[target] = {"target": target, "subject": subject, "body": body}
    return list(targets.values())


def _lookup_promotion(session, item):
    body = " ".join(item["body"].split())
    for entry in _mailbox_entries(session, True):
        if entry["alias"] and entry["alias"].lower() != item["target"]:
            continue
        # The school abbreviates long subjects in the grid; the detail is authoritative.
        listed = entry["subject"]
        if listed and listed != item["subject"] and not listed.endswith(("...", "…")):
            continue
        message = _mail_fields(session.get(entry["url"]))
        if (message["recipient"].strip().lower() == item["target"] and not message["contract"].strip()
                and message["subject"] == item["subject"] and " ".join(message["body"].split()) == body):
            return "发件箱已核对，邮件编号 " + entry["id"]
    return None


def lookup_promotion_mail(session, item):
    with session.lock:
        return _lookup_promotion(session, item)


class MailRejected(PlatformError):
    """The school explicitly rejected the send, and the sent folder has no matching mail."""


class MailDeliveryUnconfirmed(PlatformError):
    """Submission started but the sent folder did not establish its outcome."""


_MAIL_REJECTION = re.compile(
    r"(?:收件人|收信人|接收人|邮件地址|邮箱|用户|账号|帐号).{0,100}?"
    r"(?:不存在|无效|未注册|不正确|有误|错误|不能为空)|"
    r"(?:找不到|未找到|无此)(?:该|此)?(?:收件人|收信人|邮件地址|邮箱|用户|账号|帐号)|"
    r"(?:发送失败|投递失败|已拒收|拒绝接收|拒绝投递|禁止发送)|"
    r"(?:unknown recipient|invalid (?:recipient|email address)|no such (?:user|mailbox))",
    re.I)


def _explicit_mail_rejection(message):
    for clause in re.split(r"[，,；;。！？!?]", message):
        if _MAIL_REJECTION.search(clause) and not re.search(r"是否|可能|或许|如果|若|不确定", clause):
            return True
    return False


def _mail_notices(page):
    """Extract the server's response without treating form validation scripts or mail subjects as receipts."""
    notices = []
    encoded = re.findall(r"(?:^|&)errmsg=([^&]+)", urlsplit(page.url).query, re.I)
    for script in page.scripts:
        # Compose and mailbox pages include many alerts inside button handlers.
        if re.search(r"\b(?:function\b|(?:if|switch)\s*\()", script):
            continue
        notices.extend(m[2] for m in re.finditer(r"""\balert\s*\(\s*(["'])([^\r\n]*?)\1\s*\)""", script, re.I))
        encoded.extend(re.findall(r"""[?&]errmsg=([^'"&\s)]+)""", unescape(script), re.I))
    for raw in encoded:
        raw = re.sub(r"%u([0-9a-fA-F]{4})", lambda m: chr(int(m[1], 16)), raw, flags=re.I)
        raw = raw.encode("utf-16-le", errors="surrogatepass").decode("utf-16-le", errors="replace")
        octets = unquote_to_bytes(raw.replace("+", " "))
        try:
            notices.append(octets.decode("utf8"))
        except UnicodeDecodeError:
            notices.append(octets.decode("gb18030", errors="replace"))
    for tag in re.finditer(r"""<(span|div|label)\b[^>]*\bid=["'](?:lblError(?:Message)?|lblErrMsg|errMsg|valSummary)["'][^>]*>(.*?)</\1>""",
                           page.html, re.I | re.S):
        notices.append(_Text(tag[2]).value())
    # Some school error pages display just the notice and a return button.
    if not notices and not page.form_action and not page.scripts and "MailGrid" not in page.html:
        if _MAIL_REJECTION.search(page.text) and len(page.text) <= 220:
            notices.append(page.text)
    cleaned = [" ".join(msg.split())[:220] for msg in notices if msg.strip()]
    return list(dict.fromkeys(cleaned))


def send_promotion_mail(session, item, *, before_submit=lambda: None):
    item, = prepare_promotion_mail([item["target"]], item["subject"], item["body"])
    with session.lock:
        existing = _lookup_promotion(session, item)
        if existing:
            return existing
        form = session.post(_box(session, True), "btnCreate")
        if not {"E0106", "E0110", "E0109", "tbContent"} <= form.fields.keys() or "btnSend" not in form.events:
            raise PlatformError("写信表单缺少收件人、主题、合同号或发送按钮。")
        content = "<p>" + escape(item["body"]).replace("\n", "<br>") + "</p>"
        fields = {"E0106": item["target"], "E0110": item["subject"], "E0109": "", "tbContent": content}
        before_submit()
        notices = []
        try:
            response = session.post(form, "btnSend", fields)
        except (OSError, PlatformError) as exc:
            detail = f"未取得发送回执（{exc}）。"
        else:
            notices = _mail_notices(response)
            detail = "学校回执：" + " / ".join(notices) + "。" if notices else ""
        try:
            verified = _lookup_promotion(session, item)
        except (OSError, PlatformError) as exc:
            raise MailDeliveryUnconfirmed(f"投递结果待核对。{detail}发件箱核对失败：{exc}") from exc
        if verified:
            return verified
        rejected = next((notice for notice in notices if _explicit_mail_rejection(notice)), None)
        if rejected:
            raise MailRejected("学校明确拒收，发件箱未见该邮件。学校回执：" + rejected)
        raise MailDeliveryUnconfirmed("投递结果待核对。"+detail+"发件箱尚未找到该邮件。")


def _compose(case):
    ct = case["contract"]
    amount = Decimal(str(case["amount_usd"]))
    if case["currency"] != "USD" or not amount.is_finite() or amount <= 0:
        raise ValueError("结算金额或币种不匹配。")
    if case.get("claim_settled"):
        detail = "We have also recorded that your insurance claim for this shipment was settled."
    elif case.get("goods_delivered") and case.get("sale_done"):
        detail = "Your import records confirm that the goods were collected and sold."
    else:
        raise ValueError("尚未核实交货或理赔结果。")
    subject = f"{ct} settlement confirmation"
    parts = [f"Dear {case['buyer']['person_en']},",
             f"We confirm receipt of USD {amount:,.2f} under contract {ct}. {detail}",
             f"Kind regards,\n{case['seller']['person_en']}\n{case['seller']['company_en']}"]
    html = "".join("<p>" + escape(p).replace("\n", "<br>") + "</p>" for p in parts)
    return subject, html


def _find_sent(session, ct, alias, subject, content):
    matches = []
    expected = " ".join(_Text(content).value().split())
    for entry in _mailbox_entries(session, True):
        if entry["alias"] and entry["alias"].lower() != alias.lower():
            continue
        message = _mail_fields(session.get(entry["url"]))
        if message["recipient"].lower() != alias.lower() or message["contract"] != ct:
            continue
        if message["subject"] == subject:
            if " ".join(message["body"].split()) != expected:
                raise PlatformError("已有同合同、同主题但正文不同的邮件，请核对发件箱。")
            matches.append({"id": entry["id"], "contract": ct, "recipient": alias, "subject": subject})
        elif re.search(r"(?:settlement confirmation|settlement and payment|payment and delivery records|结算确认|结案确认)",
                       message["subject"], re.I):
            raise PlatformError("发件箱已有本合同的结算确认记录，请核对原邮件。")
    if len(matches) > 1:
        raise PlatformError("发件箱有多封相同的结案函，请核对。")
    return matches[0] if matches else None


def send_closing(platform, job, state_dir):
    """Send one optional closing to this job's confirmed importer; reconcile uncertain sends read-only."""
    case = job["case"]
    ct = case["contract"]
    if job.get("stage") != "completed" or case.get("status") != "completed" or not case.get("settlement_done"):
        raise ValueError("须先完成双方合同并核实结汇。")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,60}", ct):
        raise ValueError("合同号不能用于本地回执。")
    seller, buyer = case["seller_account"], case["buyer_account"]
    if {seller, buyer} - set(job["accounts"]):
        raise ValueError("邮件双方须为当前任务已配置的交易对手。")
    sender = platform.session(seller, "exporter")
    alias = platform.profile(buyer, "importer").get("txtB0327", "")
    if alias.lower() != (buyer + "2@simtrade").lower():
        raise PlatformError("进口商资料页未能核对收件人的站内邮箱。")
    subject, content = _compose(case)
    journal_path = Path(state_dir) / ("closing-" + ct + ".json")
    journal_path.parent.mkdir(parents=True, exist_ok=True)
    with _exclusive(journal_path.with_suffix(".lock")), sender.lock:
        journal = _Journal(journal_path, case)
        if journal.done("send"):
            return dict(status="sent_readback", **journal.data["steps"]["send"]["receipt"])

        def lookup():
            return _find_sent(sender, ct, alias, subject, content)

        if "send" not in journal.data["steps"]:
            existing = lookup()
            if existing:
                return dict(status="sent_readback", **journal.run("send", lambda: existing))
            form = sender.post(_box(sender, True), "btnCreate")
            if not {"E0106", "E0110", "E0109", "tbContent"} <= form.fields.keys() or "btnSend" not in form.events:
                raise PlatformError("写信表单缺少收件人、主题、合同号或发送按钮。")
        def send():
            sender.post(form, "btnSend", {"E0106": alias, "E0110": subject, "E0109": ct, "tbContent": content})
            verified = lookup()
            if not verified:
                raise PlatformError("发件箱尚未找到该结案函，已保留待核对记录。")
            return verified

        receipt = journal.run("send", send, reconcile=lookup)
        return dict(status="sent_readback", **receipt)
