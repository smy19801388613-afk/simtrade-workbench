'use strict';
const workbenchPromotions = (function promotionModule() {
  const modes = {ads: '发布广告', mail: '群发邮件', unread: '读取未读邮件'};
  const mailSubject = '公司介绍与业务合作';
  const mailBody = '您好！\n\n我是{company}的业务联系人，想了解贵司近期的采购或供货需求。如果有正在洽谈的商品，欢迎发来品名、规格和预计数量，我们可以进一步商量价格和交期。\n\n期待您的来信。\n{company}';

  function form(accounts) {
    return `<section id="promotion-workspace" class="panel">
      <div class="fields promo-sender">
        <label class="field"><span>学校账号</span><select id="promo-account" data-lock>${accounts.map(id=>option(id,id)).join('')}</select></label>
        <label class="field"><span>角色</span><select id="promo-role" data-lock>${Object.entries(roleName).map(([id,label])=>option(id,label)).join('')}</select></label>
      </div>
      <fieldset class="promo-modes"><legend class="sr-promo">选择操作</legend>
        ${Object.entries(modes).map(([id,label])=>`<label><input type="radio" name="promo-mode" value="${id}" ${id==='ads'?'checked':''}><span>${label}</span></label>`).join('')}
      </fieldset>
      <form data-mode="ads">
        <div class="fields">
          <label class="field"><span>广告条数</span><input name="count" type="number" min="1" max="1000" step="1" value="1" required data-lock></label>
          <label class="field"><span>指定商品货号（可选）</span><input name="products" placeholder="多个货号用空格或逗号分隔" data-lock></label>
        </div>
        <p class="hint">货号留空时，从学校完整商品目录轮换选品。</p>
        <details class="server-box" id="promo-directory"><summary>浏览学校商品目录</summary>
          <label class="field"><span>搜索商品</span><input type="search" id="promo-search" placeholder="输入货号或商品名称"></label>
          <label class="field"><span>匹配商品</span><select id="promo-matches" size="5"></select></label>
          <div class="btn-row"><button type="button" class="btn secondary small" id="promo-add">添加到指定货号</button><button type="button" class="btn secondary small" id="promo-reload" hidden>重新加载</button><span class="hint" id="promo-found" role="status"></span></div>
        </details>
        <details class="server-box"><summary>自定义广告文案</summary>
          <label class="field"><span>广告标题</span><input name="subject" placeholder="留空时按商品生成" data-lock></label>
          <label class="field"><span>广告正文</span><textarea name="body" rows="4" placeholder="留空时按商品生成" data-lock></textarea></label>
          <p class="hint">可插入 {product} 商品名称、{code} 货号、{n} 广告序号。</p>
        </details>
        <div class="form-foot"><span class="hint">预览中可核对每条广告和发布费用。</span><button class="btn primary" data-lock>预览广告</button></div>
      </form>
      <form data-mode="mail" hidden>
        <div class="fields">
          <label class="field wide"><span>收件人站内邮箱</span><textarea name="recipients" rows="3" placeholder="每行一个邮箱，也可以用空格或逗号分隔" required data-lock></textarea></label>
          <div class="btn-row wide"><label for="promo-contact-role">已连接账号的</label>
            <select id="promo-contact-role" class="filter" data-lock><option value="importer">进口商</option><option value="exporter">出口商</option><option value="factory">工厂</option></select>
            <button type="button" id="promo-add-contacts" class="btn secondary small" data-lock>加入收件人</button>
          </div>
          <label class="field wide"><span>邮件主题</span><input name="subject" value="${esc(mailSubject)}" required data-lock></label>
          <label class="field wide"><span>邮件正文</span><textarea name="body" rows="6" required data-lock>${esc(mailBody)}</textarea></label>
        </div>
        <div class="form-foot"><span class="hint">每位收件人会收到一封单独的邮件。</span><button class="btn primary" data-lock>预览群发邮件</button></div>
      </form>
      <form data-mode="unread" hidden>
        <label class="field"><span>读取范围</span><select name="scope" data-lock><option value="all">全部 ${accounts.length} 个已连接账号的三种角色</option><option value="one">仅当前选定的账号和角色</option></select></label>
        <div class="form-foot"><span class="hint">逐封打开未读邮件，更新学校收件箱的已读状态。</span><button class="btn primary" data-lock>一键读完未读邮件</button></div>
      </form>
      <p class="hint" id="promo-status" role="status"></p>
    </section>`;
  }

  function splitList(value) {
    return [...new Set(value.trim().split(/[\s,，;；、]+/u).filter(Boolean))];
  }

  function previewDialog(preview, run) {
    const ads = preview.kind === 'ads';
    const items = preview.items;
    const quantity = `${items.length} ${ads?'条广告':'封邮件'}`;
    const actor = esc(preview.account) + ' · ' + esc(roleName[preview.role]);
    const itemOptions = items.map((item,i)=>option(i,`${i+1}. ${item.target}`)).join('');
    const fee = preview.cost ? `<p>预计费用：${esc(preview.cost)}</p>` : '';
    const content = `<div class="promo-review">
      <p>${actor} · ${quantity}</p>${fee}
      <label class="field"><span>${ads?'按商品查看文案':'按收件人查看邮件'}</span><select id="promo-review-index">${itemOptions}</select></label>
      <h3 id="promo-review-subject"></h3><p id="promo-review-body"></p>
    </div>`;
    ask(ads?'确认发布广告':'确认群发邮件',content,(ads?'发布 ':'发送 ')+quantity,run);
    const choose = byId('promo-review-index');
    function showItem() {
      const item = items[Number(choose.value)];
      byId('promo-review-subject').textContent = item.subject;
      byId('promo-review-body').textContent = item.body;
    }
    choose.addEventListener('change',showItem);
    showItem();
  }

  function mount(root) {
    const account = byId('promo-account'), role = byId('promo-role');
    const directory = byId('promo-directory'), search = byId('promo-search'), matches = byId('promo-matches');
    const found = byId('promo-found'), add = byId('promo-add'), reload = byId('promo-reload'), status = byId('promo-status');
    const sender = ()=>({account:account.value,role:role.value});
    const forms = [...root.querySelectorAll('form[data-mode]')];
    const productsField = forms.find(f=>f.dataset.mode==='ads').elements.products;
    const mailForm = forms.find(f=>f.dataset.mode==='mail');
    let catalog = null, catalogRequest = 0, requested = false;
    const isCurrent = (f)=>root.isConnected && !f.hidden && page==='promotion';
    function filterCatalog() {
      const query = search.value.trim().toLowerCase();
      const products = (catalog || []).filter(p=>(p.id+' '+p.name).toLowerCase().includes(query));
      matches.innerHTML = products.map(p=>option(p.id,p.id+' · '+p.name)).join('');
      if (products.length) matches.selectedIndex=0;
      add.disabled = products.length===0;
      found.textContent = products.length ? `匹配 ${products.length} 种商品` : '未找到匹配的商品。';
    }
    async function loadCatalog() {
      const number = ++catalogRequest;
      catalog=null;
      matches.replaceChildren(); add.disabled=true; reload.hidden=true;
      found.textContent='正在读取学校商品目录…';
      try {
        const result = await request('promotion-catalog',sender());
        if (!root.isConnected || number!==catalogRequest) return;
        catalog=result.products;
        filterCatalog();
      } catch (e) {
        if (!root.isConnected || number!==catalogRequest) return;
        found.textContent=e.message; reload.hidden=false;
      }
    }
    directory.addEventListener('toggle',()=>{if (directory.open && !catalog) loadCatalog();});
    reload.addEventListener('click',loadCatalog);
    search.addEventListener('input',()=>{if(catalog) filterCatalog();});
    add.addEventListener('click',()=>{
      if (!matches.value) return;
      productsField.value = [...new Set([...splitList(productsField.value), matches.value])].join(', ');
      found.textContent = '已选择 '+splitList(productsField.value).length+' 种商品。';
    });
    for (const control of [account,role]) control.addEventListener('change',()=>{
      catalogRequest++; catalog=null; search.value=''; status.textContent='';
      if (directory.open) loadCatalog();
    });
    byId('promo-add-contacts').addEventListener('click',async()=>{
      if (busy() || requested) return;
      const identity=sender(), recipientRole=byId('promo-contact-role').value;
      requested=true;status.textContent='正在读取已连接账号的站内邮箱…';
      try {
        const result=await request('promotion-contacts',{...identity,recipient_role:recipientRole});
        if (!isCurrent(mailForm) || account.value!==identity.account || role.value!==identity.role || byId('promo-contact-role').value!==recipientRole) return;
        const field=mailForm.elements.recipients;
        const existing=splitList(field.value), seen=new Set(existing.map(s=>s.toLowerCase()));
        let added=0;
        for (const address of result.recipients) {
          if (!seen.has(address.toLowerCase())) {seen.add(address.toLowerCase());existing.push(address);added++;}
        }
        field.value=existing.join('\n');
        feedback(added?'已加入 '+added+' 个收件邮箱，可在列表中修改。':'没有可新增的收件邮箱。');
      } catch(e) {if(isCurrent(mailForm)) feedback(e.message,true);}
      finally {requested=false;status.textContent='';}
    });
    root.querySelector('.promo-modes').addEventListener('change',event=>{
      for (const f of forms) f.hidden = f.dataset.mode!==event.target.value;
      status.textContent='';
    });

    for (const f of forms) f.addEventListener('submit', async event=>{
      event.preventDefault();
      if (busy() || requested || !isCurrent(f) || !f.reportValidity()) return;
      const kind = f.dataset.mode;
      if (kind==='unread') {
        await mutate('read-unread', f.elements.scope.value==='all'?{all:true}:sender(), '正在打开学校收件箱…');
        return;
      }
      const payload = {...sender(), kind, subject:f.elements.subject.value.trim(), body:f.elements.body.value.trim()};
      if (kind==='ads') {
        payload.count = Number(f.elements.count.value);
        payload.products = splitList(f.elements.products.value);
      } else {
        payload.recipients = splitList(f.elements.recipients.value);
        if (!payload.recipients.length) {feedback('请输入收件人的站内邮箱。',true);return;}
      }
      requested = true;
      status.textContent = '正在准备预览…';
      const original = new URLSearchParams(new FormData(f)).toString();
      try {
        const preview = await request('promotion-preview',payload);
        if (!isCurrent(f)) return;
        if (account.value!==payload.account || role.value!==payload.role || new URLSearchParams(new FormData(f)).toString()!==original) {
          feedback('内容已改动，请重新预览。');return;
        }
        if (preview.kind!==kind || preview.account!==payload.account || preview.role!==payload.role || !preview.id || !preview.items?.length) {
          throw new Error('预览与所选账号或内容不符，请重新预览。');
        }
        feedback();
        previewDialog(preview,()=>mutate('promotion-run',{id:preview.id},kind==='ads'?'正在发布广告…':'正在逐封发送邮件…'));
      } catch (e) {if (isCurrent(f)) feedback(e.message,true);}
      finally {requested=false;status.textContent='';}
    });
  }

  return {form,mount};
})();
