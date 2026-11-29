"""Preview and execute a student's advertising and mailbox tasks."""
from hashlib import sha256
import json
from pathlib import Path
from secrets import token_urlsafe

from correspondence import MailRejected, lookup_promotion_mail, prepare_promotion_mail, read_all_unread, send_promotion_mail
from pipeline import read, run_lock, write
from promotion_ads import ad_catalog, lookup_published_ad, prepare_ads, publish_ad


def prepare(platform, account, role, form):
    kind = form.get("kind")
    if kind == "ads":
        count = form.get("count")
        if type(count) is not int or not 1 <= count <= 1000:
            raise ValueError("广告条数须为 1–1000。")
        items, cost = prepare_ads(platform, account, role, count, form.get("products", []),
                                  form.get("subject", ""), form.get("body", ""))
    elif kind == "mail":
        title, body = form.get("subject"), form.get("body")
        if any(isinstance(text,str) and "{company}" in text for text in (title,body)):
            profile = platform.profile(account,role)
            company = (profile.get("txtB0306") or profile.get("txtB0307") or "").strip()
            if not company:
                raise ValueError("角色资料缺少公司名称，请填写邮件署名或更新公司资料。")
            title = title.replace("{company}",company) if isinstance(title,str) else title
            body = body.replace("{company}",company) if isinstance(body,str) else body
        items = prepare_promotion_mail(form.get("recipients"), title, body)
        cost = ""
    else:
        raise ValueError("请选择发布广告或发送推广邮件。")
    if not items:
        raise ValueError("本批没有可办理的项目。")
    return dict(id=token_urlsafe(18), kind=kind, account=account, role=role, origin=platform.base_url,
                items=items, cost=cost)


def preview(plan):
    return {**{k:plan[k] for k in ("id","kind","account","role","cost")},
            "items":[{k:item[k] for k in ("target","subject","body")} for item in plan["items"]]}


def _digest(value):
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def execute(platform, data, plan, report):
    """Reopening an unfinished identical preview continues from confirmed receipts."""
    if plan["origin"] != platform.base_url:
        raise ValueError("账号会话已变更，请重新预览。")
    mail = plan["kind"] == "mail"
    account, role = plan["account"], plan["role"]
    public_items = preview(plan)["items"]
    scope = [platform.base_url, account, role, plan["kind"]]
    root = Path(data)/"推广回执"
    journal = root/(_digest([scope, public_items])+".json")
    session = platform.session(account, role)
    with run_lock(data):
        log = read(journal) if journal.is_file() else {}
        if not log or (log.get("complete") and log["id"] != plan["id"]):
            log = {"id":plan["id"], "complete":False, "receipts":{}}
            write(journal,log)
        unresolved = []
        for idx,item in enumerate(plan["items"]):
            key = str(idx)
            if key in log["receipts"]:
                report(idx+1, f"{item['target']} 已核实办理。")
                continue
            # The marker is shared across previews containing the same item. A changed
            # recipient list must not retransmit an item with a lost school response.
            marker = root/"待核对"/(_digest([scope, public_items[idx]])+".json")
            def before_submit():
                write(marker, {"journal":journal.name, "row":key, "batch":log["id"],
                               "prior":item.get("_ad_prior")})
            try:
                if marker.exists():
                    pending = read(marker)
                    previous_path = root/pending["journal"]
                    previous = read(previous_path) if previous_path.exists() else {}
                    if (previous.get("id") == pending["batch"] and
                            pending["row"] in previous.get("receipts",{})):
                        marker.unlink()
                if marker.exists():
                    if not mail:
                        item["_ad_prior"] = pending["prior"]
                    receipt = (lookup_promotion_mail(session,item) if mail else
                               lookup_published_ad(platform,account,role,item))
                    if not receipt:
                        raise ValueError("上次提交的回执尚未核实，请先查看学校的发件箱或已发布广告。")
                    if previous_path != journal and previous.get("id") == pending["batch"]:
                        previous["receipts"][pending["row"]] = str(receipt)
                        write(previous_path,previous)
                elif mail:
                    receipt = send_promotion_mail(session,item,before_submit=before_submit)
                else:
                    receipt = publish_ad(platform,account,role,item,before_submit=before_submit)
                if not receipt:
                    raise ValueError("未能核实学校回执。")
                log["receipts"][key] = str(receipt)
                write(journal,log)
                marker.unlink(missing_ok=True)
                report(idx+1,f"{item['target']} · {receipt}")
            except MailRejected as exc:
                marker.unlink(missing_ok=True)
                unresolved.append(item["target"])
                report(idx+1,f"{item['target']} 学校拒绝发送：{exc}")
            except Exception as exc:
                if mail and marker.exists():
                    unresolved.append(item["target"])
                    report(idx+1,f"{item['target']} 未核实发送：{exc}")
                    continue
                raise ValueError(f"第 {idx+1}/{len(public_items)} 项 {item['target']} 暂停。"
                                 f"本批已核实 {len(log['receipts'])} 项。{exc}") from exc
        if unresolved:
            raise ValueError(f"已核实 {len(log['receipts'])}/{len(public_items)} 封。"
                             f"尚未核实 {len(unresolved)} 封，请查看逐项日志。")
        log["complete"] = True
        write(journal,log)
        report(len(public_items),f"本批共 {len(public_items)} 项，均已核实。")


def read_mailboxes(platform, scopes, labels, report):
    total = 0
    failures = []
    for index,(account,role) in enumerate(scopes,1):
        label = account+" "+labels[role]
        try:
            count = read_all_unread(platform.session(account,role))
            total += count
            report(index,f"{label} 已读 {count} 封。")
        except Exception as exc:
            failures.append(label)
            report(index, f"{label} 读取中断。{exc}")
    summary = f"已完成的邮箱共读取 {total} 封未读邮件。"
    if failures:
        raise ValueError(summary+"请重试这些邮箱："+"、".join(failures))
    report(len(scopes),summary)
