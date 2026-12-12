/* Next Dollar · Split and Journal tabs (formerly Capital Deployment). Never executes brokerage trades.
   Amount and candidates come from the shared question at the top of the page. */
(function(){
'use strict';
const form=document.getElementById('capital-form');if(!form)return;
const $=id=>document.getElementById(id);
const esc=x=>String(x??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const money=n=>n==null?'—':Number(n).toLocaleString('en-US',{style:'currency',currency:'USD'});
let latest=null;
const secTicker=$('capital-sec-ticker'),secInspect=$('capital-sec-inspect'),secRoot=$('capital-sec-evidence');
if(secInspect&&secTicker&&secRoot){
 const inspect=()=>{
  const symbol=secTicker.value.trim().toUpperCase();
  if(!/^[A-Z][A-Z0-9.\\-]{0,9}$/.test(symbol)){
   secRoot.textContent='Enter a valid company ticker.';return;
  }
  window.TradestaarFinancialContract?.render(secRoot,symbol);
 };
 secInspect.addEventListener('click',inspect);
 secTicker.addEventListener('keydown',e=>{if(e.key==='Enter'){e.preventDefault();inspect();}});
}

form.addEventListener('submit',async e=>{
 e.preventDefault();
 const status=$('capital-status');status.textContent='Analyzing connected holdings and M.C.F.F. research…';
 const tickers=[...document.querySelectorAll('#cands input:checked')].map(x=>x.value).slice(0,12);
 const amount=($('nd-amount')||{}).value;
 if(!amount){status.textContent='Enter an amount at the top first.';return}
 if(!tickers.length){status.textContent='Pick at least one candidate.';return}
 const data={amount,portfolio_id:form.dataset.portfolio?Number(form.dataset.portfolio):null,position_limit:form.elements.position_limit.value,
 sector_limit:form.elements.sector_limit.value,cash_reserve:form.elements.cash_reserve.value,
 existing_cash:form.elements.existing_cash.checked,tickers,
 return_objective:form.elements.return_objective?form.elements.return_objective.value:undefined};
 try{
 const r=await WA.api('/api/wealth/capital/rank','POST',data);
 if(!r.ok){status.textContent=r.error||'Analysis unavailable';return}
 latest=r;status.textContent=r.verdict;
 $('capital-results').innerHTML='<p class="lab-muted">Portfolio value: '+money(r.portfolio_value)+' · '+(r.assumed_new_money?'New contribution':'Existing cash')+'</p>'+
 (r.objective_note?'<p class="lab-muted">'+esc(r.objective_note)+'</p>':'')+
 (r.warnings||[]).map(x=>'<p class="lab-negative">'+esc(x)+'</p>').join('')+
 r.rows.map(x=>'<article class="lab-comparison" style="margin:10px 0"><div style="display:flex;justify-content:space-between;gap:12px"><b>'+esc(x.ticker)+'</b><b class="nd-score">'+ (x.score==null?'Unscored':x.score+'/100')+'</b></div>'+
 '<p>'+esc(x.score_label||'Research score')+' · '+esc(x.status||'Unverified')+' · '+(x.eligible?'ELIGIBLE':'NOT ELIGIBLE')+' · Evidence coverage '+x.coverage_pct+'%</p>'+
 '<p>Position weight: '+(x.weight_before_pct==null?'Unknown':x.weight_before_pct+'%')+' → '+(x.weight_after_pct==null?'Unknown':x.weight_after_pct+'%')+' · Sector after: '+(x.sector_after_pct==null?'Unknown':x.sector_after_pct+'%')+'</p>'+
 '<p>Valuation: '+(x.valuation_verified?esc(x.zone||'Not available'):'UNVERIFIED — open M.C.F.F. to verify valuation')+' · Quote date: '+esc(x.valuation_as_of||'unknown')+'</p>'+ '<p>Maximum deployment within configured concentration limits: '+money(x.max_allocation)+'</p>'+
 (x.zone_name?'<p>Zone: <b>'+esc(x.zone_name)+'</b> · deploy '+Math.round((x.zone_deploy_share||0)*100)+'% of the room'+(x.zone_allocation!=null?' = '+money(x.zone_allocation):'')+'</p>':'')+
 (x.expected_return!=null?'<p>Expected annualized return '+(x.expected_return*100).toFixed(1)+'% ('+esc(x.expected_return_basis)+') · '+(x.meets_objective?'meets':'below')+' your '+(x.return_objective*100).toFixed(0)+'% objective</p>':'<p class="lab-muted">Expected return withheld: needs a current intrinsic value with Moderate+ confidence.</p>')+
 (x.intrinsic?'<p>Intrinsic '+money(x.intrinsic.value)+' · Market '+money(x.intrinsic.price)+' · '+esc(x.intrinsic.class||'Comparison pending')+
  (x.intrinsic.margin_of_safety==null?'':' · '+(x.intrinsic.margin_of_safety*100).toFixed(1)+'% margin of safety')+
  ' · M.C.F.F. '+esc(x.intrinsic.quality)+'</p>':'')+
 '<p class="lab-muted">Moat '+(x.components.quality??'—')+' · Financials '+(x.components.financials??'—')+' · Growth '+(x.components.growth??'—')+' · Valuation '+(x.components.valuation??'—')+' · Confidence '+(x.components.confidence??'—')+' · Return '+(x.components['return']??'—')+' · Diversification '+(x.components.diversification==null?'—':Math.round(x.components.diversification))+'</p>'+
 '<details><summary style="cursor:pointer;color:#ff9da4">'+(x.blocks||[]).length+' eligibility checks need attention</summary>'+(x.blocks||[]).map(b=>'<p class="lab-negative">'+esc(b)+'</p>').join('')+'</details>'+
 '<button class="lab-button" type="button" data-journal-ticker="'+esc(x.ticker)+'">Journal this candidate</button></article>').join('');
 const exposure=r.exposure||{};
 const section=document.createElement('section');section.className='lab-comparison';section.style.margin='16px 0';
 const heading=document.createElement('h3');heading.textContent='Portfolio Intelligence 2.0';section.append(heading);
 const description=document.createElement('p');description.className='lab-muted';description.textContent='Verified sector coverage: '+(exposure.coverage_pct??0)+'%. Unverified ETFs and industries are not assigned to a sector.';section.append(description);
 const modeled=r.intrinsic_exposure||{};
 if(modeled.covered_pct>0){
 const valuation=document.createElement('p');valuation.className='lab-muted';
 valuation.textContent=(modeled.overvalued_pct*100).toFixed(1)+'% potentially overvalued · '+(modeled.covered_pct*100).toFixed(1)+'% intrinsic valuation coverage by invested value';
 section.append(valuation);
 }
 (exposure.holdings||[]).forEach(h=>{const line=document.createElement('div');line.style.margin='8px 0';const label=document.createElement('span');label.textContent=h.ticker+' · '+(h.weight_pct??'—')+'% · '+(h.industry||'Industry unverified');line.append(label);const track=document.createElement('div');track.style.cssText='height:7px;background:#183543;border-radius:9px;overflow:hidden;margin-top:4px';const fill=document.createElement('div');fill.style.cssText='height:100%;background:#68dce7;border-radius:9px;width:'+Math.max(0,Math.min(100,h.weight_pct||0))+'%';track.append(fill);line.append(track);section.append(line)});
 const plans=document.createElement('h4');plans.textContent='Compare allocation plans';section.append(plans);
 const budget=document.createElement('p');budget.className='lab-muted';
 budget.textContent=money(r.allocation_budget)+' available to allocate after the selected cash reserve.';
 section.append(budget);
 const planGrid=document.createElement('div');planGrid.className='nd-plan-grid';
 (r.allocation_plans||[]).forEach(plan=>{
  const card=document.createElement('div');card.className='nd-plan-card';
  card.dataset.allocation=plan.deployed ? (Object.keys(plan.allocations).length > 1 ? 'split' : 'single') : 'cash';
  const title=document.createElement('strong');title.textContent=plan.name;
  const split=document.createElement('p');
  split.textContent=Object.entries(plan.allocations||{}).map(([ticker,amount])=>ticker+' '+money(amount)).join(' · ')||'All funds held in cash';
  const meter=document.createElement('progress');meter.max=r.amount;meter.value=plan.deployed;
  meter.setAttribute('aria-label',plan.name+' amount deployed');
  const total=document.createElement('small');total.textContent=money(plan.deployed)+' invested · '+money(plan.cash_remaining)+' retained';
  card.append(title,split,meter,total);planGrid.append(card);
 });
 section.append(planGrid);
 const look=r.etf_lookthrough||{};
 const lt=document.createElement('details');const ltTitle=document.createElement('summary');
 ltTitle.textContent='ETF holdings look-through · '+(look.portfolio_lookthrough_coverage_pct||0)+'% of portfolio covered';lt.append(ltTitle);
 const ltNote=document.createElement('p');ltNote.className='lab-muted';ltNote.textContent=look.configured?'Dated issuer/provider holdings snapshots; not a live feed.':'No verified ETF holdings source configured. Sector exposures remain unverified.';lt.append(ltNote);
 (look.funds||[]).forEach(f=>{const line=document.createElement('p');line.textContent=f.ticker+' · '+f.source+' · '+f.as_of+' · '+f.coverage_pct+'% of fund holdings covered';lt.append(line)});
 Object.entries(look.sector_exposure_pct||{}).forEach(([sector,pct])=>{const line=document.createElement('p');line.textContent=sector+': '+pct+'% of whole portfolio (verified ETF portion only)';lt.append(line)});
 (look.identity_warnings||[]).forEach(w=>{const p=document.createElement('p');p.textContent='Identity check: '+w;lt.append(p)});
 (look.overlap||[]).forEach(o=>{const p=document.createElement('p');p.textContent='Overlap '+o.ticker+': '+money(o.direct_value)+' direct + '+money(o.indirect_value)+' via ETFs ('+o.combined_weight_pct+'% combined)';lt.append(p)});
 Object.entries(look.feed_errors||{}).forEach(([t,e])=>{const p=document.createElement('p');p.textContent=t+' issuer feed unavailable: '+e;lt.append(p)});
 const refresh=document.createElement('p');refresh.textContent=look.refresh_policy||'Issuer refresh status unavailable';lt.append(refresh);
 Object.entries(look.feed_statuses||{}).forEach(([t,status])=>{const p=document.createElement('p');p.textContent=t+': '+status.replaceAll('_',' ');lt.append(p)});
 const spcx=r.security_identity&&r.security_identity.SPCX;
 if(spcx){const p=document.createElement('p');p.textContent='SPCX · '+spcx.issuer+' · '+spcx.security+' · '+(spcx.verified?'Broker CUSIP verified':'Broker CUSIP not verified');lt.append(p)}
 section.append(lt);
 const monitor=document.createElement('details');const title=document.createElement('summary');title.textContent='Data reliability monitor · '+(r.data_quality||[]).filter(c=>c.status!=='current').length+' items need review';monitor.append(title);
 (r.data_quality||[]).forEach(c=>{const el=document.createElement('p');el.className='lab-muted';el.textContent=(c.ticker?c.ticker+' · ':'')+c.category+': '+c.detail;monitor.append(el)});section.append(monitor);
 $('capital-results').prepend(section);
 $('capital-results').querySelectorAll('[data-journal-ticker]').forEach(b=>b.addEventListener('click',()=>{
 $('capital-journal').elements.ticker.value=b.dataset.journalTicker;
 $('capital-journal').elements.amount.value=r.amount;
 if(window.NDTabs)window.NDTabs.show('journal');
 $('capital-journal').elements.thesis.focus();
 }));
 }catch(err){status.textContent='Analysis temporarily unavailable.'}
});
async function loadJournal(){
 try{const r=await WA.api('/api/wealth/capital/journal');if(!r.ok)return;
 $('journal-list').innerHTML=(r.decisions||[]).map(x=>'<article class="lab-comparison" style="margin:10px 0"><b>'+esc(x.ticker)+' · '+esc(x.decision)+' · '+money(x.amount)+'</b><p>'+esc(x.thesis)+'</p><p class="lab-muted">Risk: '+esc(x.risk)+' · Invalidation: '+esc(x.invalidation)+'</p><small>Recorded '+esc(String(x.created_at||'').slice(0,10))+' · Review '+esc(x.review_date||'not scheduled')+'</small></article>').join('')||'<p class="wa-note">No decisions recorded yet.</p>';
 }catch(err){$('journal-status').textContent='Journal temporarily unavailable.'}
}
$('capital-journal').addEventListener('submit',async e=>{
 e.preventDefault();const f=e.target,data=Object.fromEntries(new FormData(f));
 const row=latest?.rows?.find(x=>x.ticker===data.ticker.toUpperCase());
 data.evidence={mode:'balanced',analysis_at:new Date().toISOString(),candidate:row||null,
 portfolio_value:latest?.portfolio_value??null,assumed_new_money:latest?.assumed_new_money??null};
 try{const r=await WA.api('/api/wealth/capital/journal','POST',data);
 $('journal-status').textContent=r.ok?'Decision recorded. No trade placed.':r.error||'Save failed';
 if(r.ok)loadJournal()}catch(err){$('journal-status').textContent='Unable to save decision.'}
});
const secLoad=$('sec-unified-load');
if(secLoad)secLoad.addEventListener('click',async()=>{
 const status=$('sec-unified-status'),root=$('sec-unified-results');
 secLoad.disabled=true;status.textContent='Retrieving verified SEC filings…';root.replaceChildren();
 try{
  const response=await fetch('/api/wealth/financial-intelligence/SPCX',{credentials:'same-origin'});
  if(!response.ok)throw Error('SEC service unavailable');
  const payload=await response.json();
  status.textContent='Source: '+payload.source+' · '+payload.status+' · scoring withheld until full verification';
  for(const [name,metric] of Object.entries(payload.dashboard.metrics||{})){
   const card=document.createElement('article');card.className='lab-comparison';
   const title=document.createElement('h4');title.textContent=name.replaceAll('_',' ');
   const value=document.createElement('p');
   value.textContent=metric.latest?new Intl.NumberFormat('en-US',{style:'currency',currency:'USD',maximumFractionDigits:0}).format(metric.latest.value):'Not reported';
   const source=document.createElement('small');
   source.textContent=metric.latest?metric.latest.form+' · period '+metric.latest.period_end+' · filed '+metric.latest.filed:'No verified SEC fact';
   card.append(title,value,source);root.append(card);
  }
  for(const item of payload.analysis.explanations||[]){
   const card=document.createElement('article');card.className='lab-comparison';
   const title=document.createElement('h4');title.textContent='Evidence insight · '+item.metric.replaceAll('_',' ');
   const detail=document.createElement('p');detail.textContent=item.text;
   card.append(title,detail);root.append(card);
  }
 }catch(e){status.textContent='SEC evidence unavailable. No financial figures were estimated.'}
 finally{secLoad.disabled=false}
});
loadJournal();
})();
