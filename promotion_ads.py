"""Preview product advertisements and verify each submission on the student's own ad board."""
from decimal import Decimal
from hashlib import sha256
import re
from time import monotonic
from urllib.parse import parse_qsl, urlencode, urlsplit

from live_platform import PlatformError, ROLES, _menu_link


def _open_desk(session):
    site_map = session.get(_menu_link(session.home, ROLES[session.role][2]))
    return session.get(_menu_link(site_map, "ShowPopUp.aspx", p3="AD"))


def _query_home(session):
    return session.get(_menu_link(session.home, "query_first.aspx"))


def _options(page, name):
    return next((control.get("options", []) for control in page.controls
                 if control.get("name") == name), [])


def _form_products(form):
    codes = dict.fromkeys(o["value"] for o in _options(form, "txtA0311")
                          if re.fullmatch(r"[0-9]{5}", o.get("value", "")))
    if not codes or "产品" not in {o.get("value") for o in _options(form, "txtA0310")}:
        raise PlatformError("学校广告表单没有可用的产品广告或商品编号。")
    return codes


def _catalogue(session, form):
    codes = _form_products(form)
    cache = getattr(session, "_promotion_catalogue", None)
    if cache and monotonic() < cache[0] and cache[1].keys() == codes.keys():
        return cache[1]
    page = session.get(_menu_link(_query_home(session), "Query_Product.aspx"))
    names = {}
    pages = [o["value"] for o in _options(page, "currentpage") if o["value"] != "1"]
    for number in [None, *pages]:
        if number:
            page = session.post(page, "currentpage", {"currentpage": number})
        for name, code in re.findall(r"产品名称\s*[：:]\s*(.*?)\s*英文名称\s*[：:].*?商品编号\s*[：:]\s*([0-9]{5})\b", page.text):
            if code in codes and name.strip():
                names[code] = name.strip()
    result = {code: names.get(code, "货号 " + code) for code in codes}
    session._promotion_catalogue = (monotonic() + 300, result)
    return result


def ad_catalog(platform, account, role):
    session = platform.session(account, role)
    with session.lock:
        form = session.get(_menu_link(_open_desk(session), "Adv.aspx"))
        return [{"id": k, "name": v} for k, v in _catalogue(session, form).items()]


def _fee(session):
    page = session.get(_menu_link(_query_home(session), "Query_Other.aspx"))
    fees = {Decimal(amount.replace(",", "")) for amount in
            re.findall(r"发布广告\s+RMB\s*([\d,]+(?:\.\d+)?)\s+广告费用", page.text)}
    if len(fees) != 1:
        raise PlatformError("未能从学校的其它费用表核实每条广告费。")
    return fees.pop()


_COPY = {
    "exporter": [
        ("{product}出口询价", "我们欢迎有关{product}（货号 {code}）的询价。请在来信中注明数量和目的港，我们会按您的需求确认报价和交期。"),
        ("{product}包装与运输洽谈", "采购{product}（货号 {code}）时如有包装或运输要求，欢迎来信说明。我们可以一起核对装箱安排和交付条件。"),
    ],
    "factory": [
        ("{product}供货洽谈", "我厂欢迎洽谈{product}（货号 {code}）的供货业务。请发来采购数量、包装要求和期望交期，以便核对生产安排。"),
        ("{product}采购规格沟通", "如需{product}（货号 {code}）的产品资料，欢迎来信。请附上所需规格和数量，方便我们准备对应的供货方案。"),
    ],
    "importer": [
        ("{product}采购询价", "我司希望与可供应{product}（货号 {code}）的企业联系。请提供可供数量、报价条件和预计交期，便于我们评估采购安排。"),
        ("征集{product}供应资料", "欢迎供应{product}（货号 {code}）的企业来信介绍产品。请注明主要规格、包装方式及起订量，方便后续洽谈。"),
    ],
}


def prepare_ads(platform, account, role, count, products, subject="", body=""):
    if type(count) is not int or count < 1:
        raise ValueError("广告条数须为正整数。")
    if not isinstance(products, (list, tuple)) or not all(isinstance(p, str) for p in products):
        raise ValueError("请从学校商品目录选择货号。")
    if role not in _COPY:
        raise ValueError("请选择出口商、进口商或工厂。")
    if not isinstance(subject, str) or not isinstance(body, str):
        raise ValueError("广告标题和正文应为文字。")
    session = platform.session(account, role)
    with session.lock:
        form = session.get(_menu_link(_open_desk(session), "Adv.aspx"))
        catalogue = _catalogue(session, form)
        fee = _fee(session)
    pool = list(dict.fromkeys(products))
    if any(code not in catalogue for code in pool):
        raise ValueError("所选货号不在当前学校的广告表单中，请刷新目录。")
    if not pool:
        pool = sorted(catalogue, key=lambda code: sha256(
            f"{session.base_url}|{account}|{role}|{code}".encode("utf-8")).digest())
    items = []
    for idx in range(count):
        code = pool[idx % len(pool)]
        name = catalogue[code]
        default_subject, default_body = _COPY[role][(idx // len(pool)) % len(_COPY[role])]
        fields = {"{product}": name, "{code}": code, "{n}": str(idx+1)}
        def render(text):
            return re.sub(r"\{(?:product|code|n)\}", lambda m: fields[m.group()], text)
        title = render(subject.strip() or default_subject)
        if len(title) > 200:
            raise ValueError("学校广告标题最多 200 个字符，请缩短标题。")
        items.append({"target": f"{code} {name}", "subject": title, "body": render(body.strip() or default_body),
                      "code": code, "fee_rmb": str(fee)})
    return items, f"每条 RMB {fee:,.2f}，共 RMB {fee * count:,.2f}（外币账户按学校汇率折算）"


def _own_links(session, desk):
    board = session.get(_menu_link(desk, "ADBoard.aspx"))
    values = [o["value"] for o in _options(board, "selClass") if o.get("text", "").strip() == "我的发布"]
    if len(values) != 1:
        raise PlatformError("广告角缺少「我的发布」筛选。")
    mine = values[0]
    page = session.post(board, "selClass", {"selClass": mine})
    links = {}
    numbers = [o["value"] for o in _options(page, "ctrPages:pages") if o["value"] != "1"]
    for number in [None, *numbers]:
        if number:
            page = session.post(page, "ctrPages$pages", {"selClass": mine, "ctrPages:pages": number})
        if page.fields.get("selClass") != mine:
            raise PlatformError("未能核实当前广告角属于「我的发布」。")
        for url in page.urls:
            entry = urlsplit(url)
            if entry.path.lower().endswith("/adv.aspx") and entry.query:
                key = urlencode(sorted(parse_qsl(entry.query, keep_blank_values=True)))
                links[sha256(key.encode()).hexdigest()] = url
    return links


def _value(page, name):
    if name in page.fields:
        return page.fields[name]
    control = next((c for c in page.controls if c.get("name") == name), {})
    return next((o.get("value", "") for o in control.get("options", []) if "selected" in o),
                control.get("value", ""))


def _lookup(session, desk, item):
    prior = item.get("_ad_prior")
    if not isinstance(prior, list):
        return None
    links = _own_links(session, desk)
    matches = []
    for key in links.keys() - set(prior):
        detail = session.get(links[key])
        if (_value(detail, "txtA0303") == item["subject"]
                and _value(detail, "txtA0304").splitlines() == item["body"].splitlines()
                and _value(detail, "txtA0311") == item["code"]):
            matches.append(key)
    if len(matches) == 1:
        return "已在「我的发布」核对广告标题、正文及货号 " + item["code"]
    return None


def lookup_published_ad(platform, account, role, item):
    session = platform.session(account, role)
    with session.lock:
        return _lookup(session, _open_desk(session), item)


def publish_ad(platform, account, role, item, *, before_submit=lambda: None):
    session = platform.session(account, role)
    with session.lock:
        if _fee(session) != Decimal(item["fee_rmb"]):
            raise PlatformError("学校广告费用已变动，请重新预览。")
        desk = _open_desk(session)
        item["_ad_prior"] = sorted(_own_links(session, desk))
        form = session.get(_menu_link(desk, "Adv.aspx"))
        code = item["code"]
        if code not in _form_products(form):
            raise PlatformError("学校广告表单已移除所选商品。")
        fields = {"txtA0303": item["subject"], "txtA0304": item["body"], "txtA0305": code,
                  "txtA0310": "产品", "txtA0311": code}
        if "btnOk" not in form.events or not fields.keys() <= form.fields.keys():
            raise PlatformError("学校广告表单的可填写字段或发布按钮发生变化。")
        before_submit()
        try:
            response = session.post(form, "btnOk", fields)
        except (PlatformError, OSError):
            # A timeout can occur after the school has already charged this entry.
            result = _lookup(session, desk, item)
            if result:
                return result
            raise
        result = _lookup(session, desk, item)
        if not result:
            msg = " ".join(response.messages)
            raise PlatformError("请在广告角「我的发布」核对回执。" + msg[:180])
        return result
