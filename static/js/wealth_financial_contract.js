/* Shared SEC financial evidence panel for Tradestaar research surfaces.
 * All panels read the same versioned financial-contract API.
 */
(function () {
  'use strict';
  const names = ['revenue','net_income','operating_cash_flow','assets','liabilities'];
  function amount(m) {
    if (!Number.isFinite(m.value) || !/^[A-Z]{3}(?:\/shares)?$/.test(m.unit || '')) return 'Not verified';
    const [currency, perShare] = m.unit.split('/');
    return new Intl.NumberFormat('en-US',{style:'currency',currency,currencyDisplay:'code',maximumFractionDigits:perShare?4:0}).format(m.value)+(perShare?' / share':'');
  }
  function node(tag, text, cls) {
    const el=document.createElement(tag);
    if(text!==undefined) el.textContent=String(text);
    if(cls) el.className=cls;
    return el;
  }
  async function render(root, ticker) {
    if(!root || !ticker)return;
    root.replaceChildren(node('p','Checking verified SEC financial evidence…','wa-note'));
    let data;
    try {
      const response=await fetch('/api/wealth/financial-contract/'+encodeURIComponent(ticker.toUpperCase()),{credentials:'same-origin'});
      data=await response.json();
      if(!response.ok || !data.ok)throw new Error(data.error||'No verified SEC issuer mapping');
    } catch(err) {
      root.replaceChildren(node('p','Verified SEC financial data unavailable for '+ticker.toUpperCase()+'. Existing research remains accessible.','wa-note'));
      return;
    }
    root.replaceChildren();
    const heading=node('h3','SEC Financial Evidence · '+data.ticker);
    const provenance=node('p','Source: '+(data.source||'SEC EDGAR')+' · retrieved '+(data.retrieved_at||'unknown')+' · schema '+data.schema_version,'wa-note');
    root.append(heading,provenance);
    const grid=node('div',undefined,'wa-financial-evidence-grid');
    for(const key of [...new Set([...names,...Object.keys(data.metrics||{}).filter(k=>['reported','calculated'].includes(data.metrics[k].status))])]){
      const m=(data.metrics||{})[key]||{};
      const card=node('article',undefined,'wa-financial-evidence-card');
      card.append(node('strong',m.label||key.replaceAll('_',' ')));
      card.append(node('p',['reported','calculated'].includes(m.status)?amount(m):'Not verified'));
      if(['reported','calculated'].includes(m.status)){
        card.append(node('small','Period '+m.period_end+' · Filed '+m.filed+' · '+m.form));
        card.append(node('small','Freshness: '+(m.freshness?.status||'unknown')+' · '+m.tag));
        card.append(node('small','Evidence: '+(m.evidence_status||'unknown')+' · '+m.status));
        if(m.warning)card.append(node('small',m.warning));
        const p=m.provenance||{}, d=node('details');
        d.append(node('summary','Source & calculation'));
        for(const [label,value] of Object.entries({'Period kind':m.period_kind,'Period start':m.period_start,'Accounting basis':m.accounting_basis,'Unit':m.unit,'Accession':m.accession,'Retrieved':m.retrieved_at,'Source':p.source,'Calculation':m.transformation})) {
          if(value!=null && value!=='')d.append(node('p',label+': '+(typeof value==='object'?JSON.stringify(value):value),'wa-note'));
        }
        try {
          const url=new URL(p.filing_url);
          if(url.protocol==='https:' && url.hostname==='www.sec.gov' && url.pathname.startsWith('/Archives/edgar/data/')){
            const a=node('a','Open SEC filing');a.href=url.href;a.target='_blank';a.rel='noopener noreferrer';d.append(a);
          }
        } catch(_) {}
        card.append(d);
      } else card.append(node('small','No verified SEC fact available'));
      grid.append(card);
    }
    root.append(grid,node('p','Reported figures are not a valuation or an M.C.F.F. buy signal.','wa-note'));
  }
  window.TradestaarFinancialContract = Object.freeze({render});
  function boot(){
    document.querySelectorAll('[data-sec-contract-ticker]').forEach(root=>{
      render(root,root.dataset.secContractTicker);
    });
  }
  if(document.readyState==='loading')document.addEventListener('DOMContentLoaded',boot);
  else boot();
})();
