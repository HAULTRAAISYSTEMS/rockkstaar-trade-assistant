/* Evidence tools use deterministic arithmetic; no unsupported AI claims. */
(function(root){
'use strict';
const finite = x => x !== null && x !== '' && x !== undefined && Number.isFinite(Number(x));
function scenario(a){
 const names=['price','eps','return','years','multiple','dilution','bear','base','bull'];
 if(names.some(k=>!finite(a[k])))throw Error('Enter a number in every assumption.');
 const v=Object.fromEntries(names.map(k=>[k,Number(a[k])]));
 if(v.price<=0||v.eps<=0||v.multiple<=0||v.years<1||v.years>30||!Number.isInteger(v.years)||v.return<=-100||v.return>100||v.dilution<=-100||v.dilution>100||[v.bear,v.base,v.bull].some(g=>g<=-100||g>200))throw Error('Use positive price, EPS and P/E, 1–30 whole years, and growth/return/dilution assumptions within the stated model range (above −100%; growth ≤200%, return/dilution ≤100%).');
 const requiredEPS=v.price*Math.pow(1+v.return/100,v.years)/v.multiple;
 const requiredGrowth=(Math.pow(requiredEPS/v.eps,1/v.years)*(1+v.dilution/100)-1)*100;
 const cases=['bear','base','bull'].map(name=>{const eps=v.eps*Math.pow((1+v[name]/100)/(1+v.dilution/100),v.years);const price=eps*v.multiple;return {name,eps,price,annualReturn:(Math.pow(price/v.price,1/v.years)-1)*100};});
 if(![requiredEPS,requiredGrowth,...cases.flatMap(c=>[c.eps,c.price,c.annualReturn])].every(Number.isFinite))throw Error('These assumptions exceed the model’s numerical range.');
 return {requiredEPS,requiredGrowth,cases};
}
function safeURL(value){if(typeof value!=='string'||!value.trim()||!(/^(https?:\/\/|\/(?!\/))/.test(value.trim())))return '';value=value.trim();try{const u=new URL(value, 'https://tradestaar.invalid');return ['https:','http:'].includes(u.protocol)&&!u.username ? (String(value).startsWith('/')?String(value):u.href):'';}catch(_){return '';}}
function datedEvents(snapshot){
 const rows=[]; const seen=new Set();
 (snapshot.news||[]).forEach(n=>rows.push({title:n.headline||n.title,date:n.published_at||n.published||n.datetime,source:n.source||'News source',url:n.url,kind:'News'}));
 ((snapshot.filing_signals||{}).recent_filings||[]).forEach(f=>rows.push({title:`${f.form} filing${f.period_end?' · period '+f.period_end:''}`,date:f.filed,source:'SEC EDGAR',url:f.url,kind:'Filing'}));
 return rows.filter(r=>{if(!r.title)return false;const key=safeURL(r.url)||r.title.trim().toLowerCase();if(seen.has(key))return false;seen.add(key);return true;}).map(r=>{let d=r.date;if(typeof d==='number')d=Number.isFinite(d)&&Math.abs(d*1000)<=8640000000000000?new Date(d*1000).toISOString():null;const ms=Date.parse(d);return {...r,date:Number.isFinite(ms)?new Date(ms).toISOString():null};}).sort((a,b)=>(b.date||'').localeCompare(a.date||''));
}
function replay(events, records, cutoff){
 if(!/^\d{4}-\d{2}-\d{2}$/.test(cutoff)||!Number.isFinite(Date.parse(cutoff)))throw Error('Choose a valid date.');
 return {events:events.filter(r=>r.date&&r.date.slice(0,10)<=cutoff),records:records.filter(r=>r.created_at&&r.created_at.slice(0,10)<=cutoff&&r.updated_at&&r.updated_at.slice(0,10)<=cutoff&&r.source_date&&r.source_date<=cutoff)};
}
function quoteComparison(company, benchmark){
 if(!finite(company.change_pct)||!finite(benchmark.c)||!finite(benchmark.pc)||Number(benchmark.pc)<=0||!benchmark.t||!company.quote_as_of)return null;
 const a=Date.parse(company.quote_as_of),b=Number(benchmark.t)*1000;
 if(!Number.isFinite(b)||Math.abs(b)>8640000000000000||Number(benchmark.c)<=0)return null;
 // Compare timestamps within the same UTC date and within 30 minutes;
 // never subtract a current quote from another day's close.
 if(!Number.isFinite(a)||new Date(a).toISOString().slice(0,10)!==new Date(b).toISOString().slice(0,10)||Math.abs(a-b)>1800000)return null;
 const change=(Number(benchmark.c)/Number(benchmark.pc)-1)*100;
 return {change,excess:Number(company.change_pct)-change};
}
const logic={scenario,safeURL,datedEvents,replay,quoteComparison};
if(typeof module!=='undefined'&&module.exports)module.exports=logic;
if(typeof document==='undefined')return;
const lab=document.getElementById('lab');if(!lab||!lab.dataset.ticker)return;
const ticker=lab.dataset.ticker;
const $=id=>document.getElementById(id);
const esc=x=>String(x??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const num=(n,d=1)=>finite(n)?Number(n).toLocaleString(undefined,{maximumFractionDigits:d}):'—';
const money=(n,s='$')=>{if(!finite(n))return '—';const v=Number(n),a=Math.abs(v);const unit=a>=1e12?'T':a>=1e9?'B':a>=1e6?'M':a>=1e3?'K':'';const div={T:1e12,B:1e9,M:1e6,K:1e3,'':1}[unit];return (v<0?'−':'')+s+num(a/div,2)+unit;};
const pct=n=>finite(n)?`${Number(n)>0?'+':''}${num(n,2)}%`:'—';
const link=(url,label)=>safeURL(url)?`<a href="${esc(safeURL(url))}" target="_blank" rel="noopener noreferrer">${esc(label)} ↗</a>`:esc(label);
const card=(title,body)=>`<article class="lab-card"><h3>${esc(title)}</h3>${body}</article>`;
const empty=t=>`<p class="lab-empty">${esc(t)}</p>`;
const state={};let notebook={records:[],watchlist:[],memory:[]};let period='quarter',active='brief',stopped=false,privateError='',editing=null;
const timers=new Set();
function later(fn,ms){const t=setTimeout(()=>{timers.delete(t);if(!stopped)fn();},ms);timers.add(t);}
function info(part){const s=state[part];if(!s)return empty('Loading this section…');if(s.status!=='ready')return empty(s.message||'Loading this section independently. You can use the other tools now.');return '';}
function stamp(part){const s=state[part];return s?`<p class="lab-muted">${s.stale?'Cached result · ':''}${s.refreshing?'Updating · ':''}Fetched ${esc(s.fetched_at||'time unavailable')}${s.message?' · '+esc(s.message):''}. Provider timestamps and reporting periods may be earlier.</p>`:'';}
async function fetchPart(part,force=false,attempt=0){
 try{const r=await fetch(`/api/company-lab/${encodeURIComponent(ticker)}/${part}${force?'?refresh=1':''}`,{cache:'no-store'});if(r.status===401){state[part]={status:'error',message:'Please sign in again to load your research.'};render();return;}if(!r.ok&&r.status!==202)throw Error('Request failed');state[part]=await r.json();render();if((state[part].status==='loading'||state[part].status==='busy'||state[part].refreshing)&&attempt<40)later(()=>fetchPart(part,false,attempt+1),2000);else if(state[part].status==='loading'||state[part].status==='busy'){state[part].message='This source is still taking longer than expected. Use Refresh to check again.';render();}}
 catch(_){state[part]={status:'error',message:'This section could not connect. Use Refresh to retry.'};render();}
}
async function loadNotebook(){try{const r=await fetch('/api/company-lab-records',{cache:'no-store'});if(!r.ok)throw Error();notebook=await r.json();privateError='';}catch(_){privateError='Your private notes could not load. Sign in again or retry; nothing has been deleted.';}render();}
function value(part){return state[part]?.data||{};}
function currentRecords(kind){return (notebook.records||[]).filter(r=>r.ticker===ticker&&(!kind||r.kind===kind));}
function quote(){const q=value('snapshot').valuation||{};const p=value('snapshot').profile||{};$('lab-name').textContent=p.company_name||value('financials').company_name||ticker;$('lab-sector').textContent=[p.sector,p.industry].filter(Boolean).join(' · ')||'Industry information unavailable';$('lab-quote').innerHTML=`${money(q.price)} <span>${pct(q.change_pct)}</span><small>${esc(q.source||'Quote unavailable')} · ${esc(q.quote_as_of||'timestamp unavailable')}</small>`;if(!$('model-price').value&&finite(q.price))$('model-price').value=q.price;whatItDoes(p);}
function whatItDoes(p){try{whatItDoesInner(p);}catch(e){const box=$('lab-what');if(box)box.hidden=true;}}
function whatItDoesInner(p){const box=$('lab-what');if(!box)return;const short=((value('snapshot').business||{}).description||'').trim(),full=String((p&&p.description)||'').replace(/\s+/g,' ').trim();if(!short){box.hidden=true;return;}const text=$('lab-what-text'),more=$('lab-what-more'),long=full.length>short.length+40;let open=false;const paint=()=>{text.textContent=open?full:short;text.className=open?'is-open':'';more.textContent=open?'Show less':'Read more';more.setAttribute('aria-expanded',String(open));};box.hidden=false;more.hidden=!long;more.onclick=()=>{open=!open;paint();};paint();}
const GLOSSARY=[
 ['revenue','Sales earned from customers before expenses. Compare growth with the same period a year earlier, then ask whether pricing, volume, or acquisitions drove it.'],
 ['gross profit','Revenue less the direct cost of producing goods or services. Compare gross margin across comparable periods; sector accounting differs.'],
 ['operating income','Profit from operations before financing costs and taxes. Check whether revenue growth is translating into operating leverage.'],
 ['net income','The bottom-line accounting profit. Compare it with operating cash flow and investigate large one-time gains or charges.'],
 ['earnings per share','Profit allocated to each diluted share. Check share-count changes, stock splits, and whether the figure is annual, quarterly, or TTM.'],
 ['eps','Profit per diluted share. Compare only matching periods, currencies, and split bases.'],
 ['operating activities','Cash generated or used by operations, including working-capital movements. Quarterly filings often report cumulative year-to-date cash flow.'],
 ['operating cash','Cash generated by operations. Compare its period and trend with net income; a working-capital swing can temporarily boost it.'],
 ['free cash','Operating cash flow less cash purchases of property and equipment. It is a derived measure; check both inputs and matching periods.'],
 ['property','Property and equipment supports operations. Purchases on the cash-flow statement represent capital spending; a balance-sheet amount is an asset snapshot.'],
 ['capital expenditures','Cash invested in property and equipment. Separate expansion spending from maintenance where the company discloses it.'],
 ['assets','Resources recorded on the balance sheet at a specific date. Book value is not necessarily market value.'],
 ['liabilities','Obligations at the balance-sheet date. Examine maturities, interest costs, and the cash available to meet them.'],
 ['debt','Borrowed capital. Compare net debt and maturities with sustainable cash generation; do not equate total liabilities with debt.'],
 ['equity','Assets less liabilities under the applicable accounting rules. Buybacks and accumulated losses can make equity small or negative.'],
 ['cash','Check the exact line: cash balances are snapshots, while cash-flow entries measure movement over a period. Restricted cash may not be freely available.'],
 ['goodwill','An acquisition-related accounting asset. Ask whether acquired businesses are earning adequate returns and whether impairment risk is growing.'],
 ['shares','The weighted-average share count used in earnings-per-share calculations. Rising shares can dilute per-share growth.']
];
function explain(label){const key=label.toLowerCase();return GLOSSARY.find(([k])=>key.includes(k))?.[1]||'Read this line in the filing alongside its reporting period and accounting notes. Compare like-for-like periods; a single value does not establish business quality.';}
function table(title,headers,rows){return `<h3>${esc(title)}</h3><div class="lab-table-wrap" role="region" aria-label="${esc(title)}" tabindex="0"><table class="lab-table"><thead><tr><th>Line item</th>${headers.map(h=>`<th>${esc(h)}</th>`).join('')}</tr></thead><tbody>${rows.map(r=>`<tr><td><details><summary>${esc(r.label)}</summary><p>${esc(explain(r.label))}</p></details>${r.period_start?`<span class="lab-range">${esc(r.period_start)} – ${esc(r.period_end)}</span>`:''}${r.ytd_value?`<span class="lab-range">Year to date ${esc(r.ytd_start)} – ${esc(r.period_end)}: ${esc(r.ytd_value)}</span>`:''}</td>${r.values.map(v=>`<td>${esc(v??'—')}</td>`).join('')}</tr>`).join('')}</tbody></table></div>`;}
function brief(){
 const f=value('financials'), business=value('snapshot').business||{};
 const businessNode=$('lab-business-overview');
 const quality=document.createElement('a');
 quality.href=lab.dataset.mcffUrl;
 quality.className='lab-badge';
 quality.textContent='M.C.F.F. · '+(business.quality||'Insufficient evidence');
 const notes=Object.fromEntries(['moat','future'].map(key=>[key,{
   ...business.notes?.[key], observations:f.business_notes?.[key]?.observations
 }]));
 window.renderBusinessOverview?.(businessNode,{...business,history:f.business_history,notes},lab.dataset.mcffUrl);
 window.renderReportCard?.($('lab-report-card'),f.report_card,ticker);
 businessNode.prepend(quality);
 let html='';
 if(f.sections?.length){html=f.sections.map(x=>card(x.name,`<div class="lab-big">${num(x.earned)} <small>/ ${num(x.possible)}</small></div><p>Filing-based tests passed in this category.</p><div class="lab-bar"><i style="width:${x.possible?Math.max(0,Math.min(100,x.earned/x.possible*100)):0}%"></i></div>`)).join('');}
 else html=card('Financial evidence',info('financials')||empty(f.error||'Scorecard unavailable.'));
 $('lab-brief-content').innerHTML=html;
}
function releaseCard(r){const m=v=>v==null?null:(v<0?'-':'')+'$'+(Math.abs(v)>=1e9?(Math.abs(v)/1e9).toFixed(2)+'B':Math.abs(v)>=1e6?(Math.abs(v)/1e6).toFixed(0)+'M':Math.abs(v).toLocaleString());const cells=[['Revenue',m(r.revenue)],[r.net_income!=null&&r.net_income<0?'Net loss':'Net income',m(r.net_income)],['Diluted EPS',r.eps_diluted==null?null:(r.eps_diluted<0?'-':'')+'$'+Math.abs(r.eps_diluted).toFixed(2)]].filter(c=>c[1]);return `<div class="lab-release" role="status"><span class="lab-kicker">NEW RESULTS ANNOUNCED · ${esc(r.filed)}</span><p>${esc(ticker)} released earnings on ${esc(r.filed)}. The statements below still show the last 10-Q/10-K; they update when the company files its next one.</p>${cells.length?`<div class="lab-release-figs">${cells.map(c=>`<div><small>${esc(c[0])}</small><b>${esc(c[1])}</b></div>`).join('')}</div>`:''}<small>From the company's press release (8-K Exhibit 99.1), unaudited · ${link(r.url,'Read the release')}</small></div>`;}
function financials(){const d=value(period);let html=info(period);if(!html){if(period==='quarter'){const rl=d.release?releaseCard(d.release):'';if(!d.available)html=rl+empty(d.error||'Quarterly filing data is unavailable. Try Annual.');else html=rl+`<p>Latest available quarter: <strong>${esc(d.period_end)}</strong> · filed ${esc(d.filed||'date unavailable')} · ${link(d.url,'SEC filing')}</p><p class="lab-muted">USD. Income and cash flows cover the quarter; balances are snapshots. 10-Q cash flows are filed year to date, so the quarter is that figure less the prior 10-Q's (the year-to-date total is shown beneath). Exact periods appear beneath each line.</p>`+(d.statements||[]).map(s=>table(`${s.title} · ${s.basis}`,s.periods,s.rows)).join('');}
 else if(period==='financials'){html=`<p>Annual statements · ${esc(d.currency||'reporting currency')} · newest first. Scroll sideways for older years.</p>`+(d.statements||[]).map(s=>table(s.title,s.periods,s.rows)).join('');const h=d.history||[];if(h.length>1&&finite(h[0].revenue_num)&&finite(h[1].revenue_num)&&h[1].revenue_num>0)html=card('Annual revenue change',`<div class="lab-big">${pct((h[0].revenue_num/h[1].revenue_num-1)*100)}</div><p>${esc(h[1].period_end)} → ${esc(h[0].period_end)}. This measures reported annual growth, not the latest quarter.</p>`)+html;if(!d.statements?.length)html=empty(d.error||'Annual statements are unavailable.');}
 else {if(!d.computed)html=empty(d.message||'Four comparable quarters were not available. TTM is not estimated from a single quarter.');else html=`<p>TTM computed from four comparable quarterly reports ending ${esc(d.period_end||'date unavailable')}. Values use the provider’s reported units; do not compare currencies without checking the filing.</p>`+table('Trailing twelve months',[d.period_end||'TTM'],[['Revenue','ttm_revenue'],['Net income','ttm_net_income'],['Operating cash flow','ttm_ocf'],['Capital expenditures','ttm_capex'],['Free cash flow','ttm_fcf']].map(([label,k])=>({label,values:[money(d[k],'')]})));}
 html+=stamp(period);} $('lab-financial-content').innerHTML=html;}
function eventsHTML(events){return events.length?events.map(e=>`<article class="lab-event"><time>${esc(e.date?e.date.slice(0,16).replace('T',' '):'Publication date unavailable')} · ${esc(e.source)}</time><span class="lab-badge">${esc(e.kind)}</span><h3>${link(e.url,e.title)}</h3></article>`).join(''):empty('No matching dated events are available. This does not establish that nothing happened.');}
function move(){const s=value('snapshot'),q=s.valuation||{},b=value('benchmarks');let html=info('snapshot');if(!html){html='<div class="lab-grid">'+card(`${ticker} reported change`,`<div class="lab-big">${pct(q.change_pct)}</div><small>Quote as of ${esc(q.quote_as_of||'unavailable')}.</small>`);['SPY','QQQ'].forEach(t=>{const c=quoteComparison(q,b[t]||{});html+=card(`${t} comparison`,c?`<div class="lab-big">${pct(c.change)}</div><p>${ticker} minus ${t}: ${num(c.excess,2)} percentage points. A relative move is evidence of divergence, not proof of its cause.</p>`:'<p>Comparable quote timestamps are unavailable. No relative-performance claim is made.</p>');});html+='</div>'+card('The investigation',`<p><strong>Confirmed:</strong> dated filings and headlines below are available records.</p><p><strong>Possible drivers:</strong> inspect earnings, guidance, company disclosures and broader market moves. Read the original source before assigning a cause.</p><p><strong>Unknown:</strong> these sources cannot establish why every investor traded. No causal explanation has been verified automatically.</p>`)+eventsHTML(datedEvents(s).slice(0,12))+stamp('snapshot');} $('lab-move-content').innerHTML=html;}
function valuation(){
 const snapshot=value('snapshot'), p=snapshot.primary_valuation, v=snapshot.valuation||{};
 const entry=`<div class="lab-actions"><a href="${esc(lab.dataset.primaryUrl)}">Open primary valuation ↗</a></div>`;
 const display=p&&finite(p.value)
   ? `<div class="lab-big">${money(p.value)} <small>per share</small></div><p>${esc(p.method_label)} · ${esc(p.class||'Price comparison pending')}</p>
      <p>Bear / bull ${money(p.bear)} / ${money(p.bull)} · Market ${money(p.price)}</p>
      <small>${p.price_as_of?'Quote '+esc(p.price_as_of)+' · ':''}Financials through ${esc(p.as_of||'unavailable')}</small>`
   : '<p>Open the valuation workbench to calculate the estimate from the latest available financials.</p>';
 $('lab-primary-valuation').innerHTML=card('Primary valuation',display+entry);
 $('lab-valuation-context').innerHTML=(v.rows||[]).length?'<details class="lab-card"><summary>Market multiples and ratios</summary><div class="lab-grid">'+v.rows.slice(0,6).map(r=>card(r.label,`<div class="lab-big">${esc(r.value)}</div><p>${esc(r.note||'Provider valuation metric')}</p>`)).join('')+'</div>'+ (v.notice?`<p>${esc(v.notice)}</p>`:'')+'</details>':'';
}
function earnings(){const e=value('earnings');let html=info('earnings');if(!html){const rows=(e.rows||[]).filter(r=>r.period).sort((a,b)=>String(b.period).localeCompare(String(a.period)));html=rows.length?table('Reported EPS versus analyst consensus',['Actual EPS','Estimated EPS','Difference'],rows.map(r=>({label:`Period ${r.period}`,values:[num(r.actual,2),num(r.estimate,2),finite(r.actual)&&finite(r.estimate)?num(r.actual-r.estimate,2):'—']})))+`<p class="lab-muted">${esc(e.source)}. EPS is shown in provider-reported per-share units. The period is not the announcement date. Consensus history may be revised; this is not a point-in-time backtest.</p>`:empty(e.message||'Earnings comparisons are unavailable.');html+=stamp('earnings');}const next=(value('snapshot').earnings||[])[0];if(next)html=card('Next calendar entry',`<div class="lab-big">${esc(next.date)}</div><p>${esc(next.time_label)} · ${esc(next.source)} · estimated; confirm with investor relations.</p>`)+html;$('lab-earnings-content').innerHTML=html;}
function recordCards(kind){const rows=currentRecords(kind);if(privateError)return empty(privateError);if(!rows.length)return empty('No records yet. Add a claim and attach evidence to start.');return rows.map(r=>card(r.title,`<span class="lab-badge">${esc(r.basis==='disclosed'?'Source attached':'Your interpretation')}</span><span class="lab-badge">${esc(r.status.replaceAll('_',' '))}</span><p>${esc(r.detail)}</p>${r.counter?`<p><strong>Disconfirming evidence to watch:</strong> ${esc(r.counter)}</p>`:''}${r.source_url?`<p>${link(r.source_url,'Original source')} · ${esc(r.source_date||'date unavailable')}</p>`:''}${r.due_date?`<small>Review by ${esc(r.due_date)}</small>`:''}${r.evidence?`<p><strong>Your review:</strong> ${esc(r.evidence)} ${link(r.review_url,'Review source')}</p>`:''}<div class="lab-actions"><button data-edit="${r.id}">Review / edit</button><button class="lab-secondary" data-delete="${r.id}">Remove</button></div>`)).join('');}
function business(){const s=value('snapshot'),f=value('financials');$('lab-business-content').innerHTML='<div class="lab-grid">'+card('Business',`<p>${esc(s.profile?.description||'Business description unavailable.')}</p>`)+card('Industry context',`<div class="lab-big">${esc(s.profile?.sector||f.sector||'Unclassified')}</div><p>${esc(s.profile?.industry||f.industry||'Industry unavailable')}</p><small>Industry membership does not prove a customer, supplier, or revenue relationship.</small>`)+card('Build the money trail','<p>Add connections such as “customer demand → product sales,” “supplier → production capacity,” or “capital spending → future capacity.” Record the mechanism and link the disclosure.</p>')+'</div>';$('lab-relationships').innerHTML=recordCards('relationship');}
function thesis(){const h=value('financials').history||[];let prompts=['Which customer behavior or competitive advantage supports your growth assumption?','What valuation or business change would invalidate your thesis?'];if(h.length>1&&finite(h[0].revenue_num)&&finite(h[1].revenue_num))prompts.push(`Annual revenue changed from ${money(h[1].revenue_num,value('financials').currency_symbol||'')} (${h[1].period_end}) to ${money(h[0].revenue_num,value('financials').currency_symbol||'')} (${h[0].period_end}). Does that support your original growth claim?`);if(h[0]&&finite(h[0].net_income_num)&&finite(h[0].fcf_num))prompts.push(`Latest annual net income is ${money(h[0].net_income_num,value('financials').currency_symbol||'')} and free cash flow is ${money(h[0].fcf_num,value('financials').currency_symbol||'')}. What explains the difference?`);
 $('lab-challenge').innerHTML=card('Questions that challenge conviction',`<p>These are investigation prompts, not an AI verdict.</p><ol>${prompts.map(p=>`<li>${esc(p)}</li>`).join('')}</ol>`);$('lab-theses').innerHTML=recordCards('thesis');$('lab-memory').innerHTML='<h3>From your Research Memory</h3>'+((notebook.memory||[]).filter(r=>r.ticker===ticker).map(r=>card(r.headline,`<p>${esc(r.why_it_matters)}</p><small>Your saved conclusion—not independently verified evidence.</small>`)).join('')||empty('No existing Research Memory cards for this ticker.'));}
function exposures(){if(privateError){$('lab-exposures').innerHTML=empty(privateError);return;}const groups=Object.create(null);(notebook.watchlist||[]).forEach(r=>{(groups[r.sector]??=[]).push(r.ticker);});const tags=Object.create(null);(notebook.records||[]).filter(r=>r.kind==='exposure').forEach(r=>{const k=r.category.trim().toLowerCase();(tags[k]??=new Set()).add(r.ticker);});$('lab-exposures').innerHTML='<h3>Tracked-company sector groups</h3><div class="lab-grid">'+(Object.entries(groups).map(([sector,ts])=>card(sector,`<div class="lab-big">${ts.length} companies</div><p>${ts.map(esc).join(' · ')}</p><small>Cached classifications; no portfolio allocation implied.</small>`)).join('')||empty('Track companies in Watchlists to see shared sectors.'))+'</div><h3>Your shared economic exposures</h3><div class="lab-grid">'+(Object.entries(tags).map(([tag,ts])=>card(tag,`<p>${[...ts].map(esc).join(' · ')}</p><small>User-labeled exposure; review the underlying evidence.</small>`)).join('')||empty('Add exposure tags to connect companies to shared demand drivers.'))+'</div><h3>This company’s exposure evidence</h3><div class="lab-grid">'+recordCards('exposure')+'</div>';}
function renderReplay(){const cutoff=$('lab-replay-date').value;if(!cutoff)return;try{const r=replay(datedEvents(value('snapshot')),currentRecords(),cutoff);$('lab-replay-content').innerHTML=`<p class="lab-muted">${r.events.length} dated source records and ${r.records.length} unchanged private records in the currently available dataset. Undated events are excluded; articles may have been updated after publication.</p>`+eventsHTML(r.events)+r.records.map(n=>card(n.title,`<p>${esc(n.detail)}</p><small>Recorded ${esc(n.created_at)} · source ${esc(n.source_date)}</small>`)).join('');}catch(e){$('lab-replay-content').textContent=e.message;}}
function render(){quote();const ready=Object.values(state).filter(s=>s.status==='ready').length;const failed=Object.values(state).filter(s=>s.status==='error').length;$('lab-status').textContent=`${ready} of 6 data sections loaded${failed?' · '+failed+' unavailable':''}. Data may be delayed; inspect timestamps. Refresh reloads sources without blocking the workspace.`;brief();financials();move();valuation();earnings();business();thesis();$('lab-promises-list').innerHTML=recordCards('promise');exposures();renderReplay();}
function editor(kind,r=null){editing=r;const f=$('lab-record-form');f.reset();for(const el of f.elements){if(el.name)el.value=r?.[el.name]??({ticker,kind,basis:'interpretation',status:'unreviewed'}[el.name]||'');}$('lab-editor-title').textContent=r?'Review your evidence':`New ${kind}`;$('lab-editor-error').textContent='';$('lab-editor').showModal();f.elements.title.focus();}
lab.addEventListener('click',async e=>{const b=e.target.closest('button');if(!b)return;if(b.dataset.tab){active=b.dataset.tab;document.querySelectorAll('#lab .lab-panel').forEach(p=>p.hidden=p.id!=='lab-'+active);document.querySelectorAll('[data-tab]').forEach(x=>x.setAttribute('aria-pressed',String(x===b)));history.replaceState(null,'','#'+active);}if(b.dataset.period){period=b.dataset.period;document.querySelectorAll('[data-period]').forEach(x=>x.setAttribute('aria-pressed',String(x===b)));financials();}if(b.dataset.create)editor(b.dataset.create);if(b.dataset.edit){const r=notebook.records.find(r=>r.id===b.dataset.edit);if(r)editor(r.kind,r);}if(b.dataset.delete&&confirm('Remove this private research record?')){try{const r=await fetch('/api/company-lab-records/'+b.dataset.delete,{method:'DELETE',headers:{'X-CSRFToken':document.querySelector('meta[name="csrf-token"]')?.content||''}});if(!r.ok)throw Error();await loadNotebook();}catch(_){$('lab-status').textContent='Could not remove the record. Please retry.';}}});
$('lab-model').addEventListener('submit',e=>{e.preventDefault();try{const a={};['price','eps','return','years','multiple','dilution','bear','base','bull'].forEach(k=>a[k]=$('model-'+k).value);const r=scenario(a);$('lab-model-result').innerHTML=card('The growth your assumptions require',`<div class="lab-big">${pct(r.requiredGrowth)} / year</div><p>Required net-income growth before dilution to reach your return assumption: EPS ${num(r.requiredEPS,2)} at the end of year ${esc(a.years)}.</p><details><summary>Show the math</summary><p>Required final EPS = starting price × (1 + annual return)^years ÷ ending P/E. Required earnings growth = (final EPS ÷ starting EPS)^(1 ÷ years) × (1 + dilution) − 1. Dividends excluded.</p></details>`)+ '<div class="lab-grid">'+r.cases.map(c=>card(c.name.toUpperCase(),`<div class="lab-big">${num(c.price,2)}</div><p>Scenario price in the same currency as your inputs. EPS ${num(c.eps,2)} · annualized price return ${pct(c.annualReturn)}.</p>`)).join('')+'</div>';}catch(err){$('lab-model-result').textContent=err.message;}});
$('lab-record-form').addEventListener('submit',async e=>{e.preventDefault();const b=$('lab-save');b.disabled=true;try{const payload=Object.fromEntries(new FormData(e.target));const r=await fetch('/api/company-lab-records',{method:'POST',headers:{'Content-Type':'application/json','X-CSRFToken':document.querySelector('meta[name="csrf-token"]')?.content||''},body:JSON.stringify(payload)});const d=await r.json();if(!r.ok)throw Error(d.error||'Could not save.');$('lab-editor').close();await loadNotebook();}catch(err){$('lab-editor-error').textContent=err.message||'Could not save this record.';}finally{b.disabled=false;}});
$('lab-cancel').onclick=()=>$('lab-editor').close();
$('lab-replay-date').value=new Date().toISOString().slice(0,10);$('lab-replay-date').max=$('lab-replay-date').value;$('lab-replay-date').onchange=renderReplay;
const parts=['snapshot','quarter','financials','benchmarks','earnings','ttm'];
$('lab-refresh').onclick=()=>{for(const t of timers)clearTimeout(t);timers.clear();parts.forEach(p=>fetchPart(p,true));loadNotebook();};
window.addEventListener('pagehide',()=>{stopped=true;timers.forEach(clearTimeout);});
// Deep links from search: #report-card, #shares, #history, #peers open the Brief tab and scroll there once loaded.
const JUMP={'report-card':'lab-report-card','shares':'rc-shares','history':'lab-business-overview','peers':'rc-peers'};
const TABS=['brief','financials','move','price','earnings','map','promises','thesis','exposure','replay'];
let jumpRun=0;
// Deep links (#report-card, #shares, #history, #peers) open the Brief tab and
// scroll once the section has loaded. Runs on load, when the hash changes,
// and when search calls it for the page that's already open.
function labJump(wanted){
 const run=++jumpRun;
 const selected=document.querySelector(`[data-tab="${TABS.includes(wanted)?wanted:'brief'}"]`);if(selected)selected.click();
 if(!JUMP[wanted])return;
 history.replaceState(null,'','#'+wanted);   // the tab click wrote #brief; keep the deep link so refresh returns here
 let tries=0;const go=()=>{if(run!==jumpRun)return;
 // The report card fills in after the financials load. Once it has painted
 // (a card or a message), a section it doesn't have falls back to the card.
 const card=document.getElementById('lab-report-card');const painted=card&&(card.querySelector('.rc-card')||(card.textContent.trim()&&!/Loading/.test(card.textContent)));
 let el=document.getElementById(JUMP[wanted]);
 if(wanted==='history'&&el){const d=el.closest('details');if(d)d.open=true;const h=el.querySelector('details[data-business-section=history]');if(h){h.open=true;el=h;}}
 if(!el&&painted)el=card;
 const ready=el&&el.offsetHeight&&(wanted==='history'?el.matches('details[data-business-section=history]'):painted);
 if(ready)el.scrollIntoView({behavior:'smooth',block:'start'});
 else if(++tries<40)setTimeout(go,500);
 else (el&&el.offsetHeight?el:card)?.scrollIntoView({behavior:'smooth',block:'start'});};setTimeout(go,150);
}
root.labJump=labJump;
labJump(location.hash.slice(1));
root.addEventListener('hashchange',()=>labJump(location.hash.slice(1)));
parts.forEach(p=>fetchPart(p));loadNotebook();
})(typeof window==='undefined'?globalThis:window);
