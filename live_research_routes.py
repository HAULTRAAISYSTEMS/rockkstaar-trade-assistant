"""Flask Blueprint for Tradestaar Live Research Feed Phase 2/3/4."""
from __future__ import annotations
from flask import Blueprint, jsonify, redirect, render_template, request, session, url_for
from database import get_user_setting, set_user_setting
import research_feed as rf
import research_feed_phase2 as svc
import live_research_realtime as realtime
import live_research_search as research_search
import live_research_ondemand as ondemand
import live_research_snapshot as snapshot

# Words people search for that also happen to be tickers or the start of a
# company name ("news" -> News Corp, "now" -> ServiceNow). They stay word
# searches unless typed as $NOW.
_WORDS={'news','earnings','guidance','upgrade','downgrade','dividend','buyback','ipo','merger','acquisition',
        'layoffs','ai','cloud','chips','chip','bank','banks','energy','oil','fed','rates','inflation','now','all',
        'it','on','a','for','are','be','so','go','see','big','cash','sec','filing','filings','insider','analyst',
        'beat','miss','sale','sales','deal','tech','growth','value','price','target','report','results','data'}

def ticker_from_text(text):
    """A ticker for what was typed, or None. "$x" or an exact ticker wins;
    otherwise a company name the typed words start (at least 4 letters)."""
    raw=str(text or '').strip()
    if not raw or len(raw)>40: return None
    forced=raw.startswith('$');word=raw.lstrip('$').strip()
    if not word or (not forced and word.casefold() in _WORDS): return None
    token=word.upper()
    try:
        if len(word.split())==1 and token.replace('.','').replace('-','').isalnum() and len(token)<=6:
            t,_n=research_search.resolve_company(token)
            if t==token: return t
            if forced: return None
        if forced or len(word)<4: return None
        t,name=research_search.resolve_company(word)
        if t and name and str(name).casefold().startswith(word.casefold()): return t
    except Exception:
        return None
    return None

def create_live_research_blueprint(*, require_admin, current_user, tracked_tickers):
    bp=Blueprint('live_research',__name__)
    def actor(): return current_user() or {'id':session.get('user_id'),'is_admin':session.get('is_admin',0)}
    def uid():
        u=actor()
        if not u or not u.get('id'): raise rf.ResearchPermissionError('authenticated user required')
        return int(u['id'])
    def metrics(data):
        value=data.get('metrics') or []
        if not isinstance(value,list): raise rf.ResearchValidationError('metrics must be a list')
        return value
    def focus_ticker():
        """The one company the feed is filtered to (the search box turns a
        ticker or company name into this; see ticker_from_text)."""
        return (request.args.get('ticker') or '').strip().upper()[:10]
    def headlines_for(focus,**kw):
        """(rows, window hours, note). One company: a week, fetched now if
        nothing is stored; then without a search word that matched nothing;
        then the last 30 days, so the newest filing still shows."""
        hours=ondemand.TICKER_WINDOW_HOURS if focus else ondemand.FEED_WINDOW_HOURS;note=''
        rows=svc.list_live_headlines(max_age_hours=hours,**kw)
        if not focus or rows: return rows,hours,note
        try:
            if ondemand.ensure_fresh(focus): rows=svc.list_live_headlines(max_age_hours=hours,**kw)
        except Exception: pass
        if not rows and kw.get('search') and kw.get('ticker'):
            loose=dict(kw,search=None);rows=svc.list_live_headlines(max_age_hours=hours,**loose)
            if rows: note=f"Nothing matched \u201c{kw['search']}\u201d, so this shows every {focus} headline.";kw=loose
        if not rows:
            rows=svc.list_live_headlines(max_age_hours=ondemand.TICKER_LONG_WINDOW_HOURS,**kw)
            if rows: hours=ondemand.TICKER_LONG_WINDOW_HOURS;note=note or f"Nothing for {focus} this week; showing the last 30 days."
        return rows,hours,note
    @bp.errorhandler(rf.ResearchValidationError)
    def bad(e): return jsonify({'ok':False,'error':str(e)}),400
    @bp.errorhandler(rf.ResearchPermissionError)
    def denied(e): return jsonify({'ok':False,'error':str(e)}),403
    @bp.get('/live-research')
    def feed():
        # One search box: a ticker ("adsk", "$adsk") or a company name
        # ("autodesk") becomes the company filter; anything else stays a word
        # search. The page offers "search the word instead" when it guessed.
        q=(request.args.get('q') or '').strip()
        if q and not request.args.get('ticker') and request.args.get('literal')!='1':
            t=ticker_from_text(q)
            if t:
                args=request.args.to_dict();args.pop('q',None);args.update(ticker=t,typed=q)
                return redirect(url_for('live_research.feed',**args))
        user=uid();sort=request.args.get('sort') or 'newest';need_watch=request.args.get('watchlist')=='1' or sort=='watchlist';watched=tracked_tickers(user) if need_watch else []
        query=dict(ticker=request.args.get('ticker') or None,category=request.args.get('category') or None,sentiment=request.args.get('sentiment') or None,search=request.args.get('q') or None,watchlist_tickers=watched if request.args.get('watchlist')=='1' else None,watchlist_rank_tickers=watched,saved_by_user=user if request.args.get('saved')=='1' else None,user_id=user)
        headline_query={key:query[key] for key in ('ticker','category','sentiment','search','watchlist_tickers','watchlist_rank_tickers')}
        focus=focus_ticker()
        posts=svc.list_published(sort=sort,**query);headlines,window,headline_note=headlines_for(focus,limit=12,**headline_query)
        tickers=sorted({p['ticker'] for p in posts})
        args=request.args.to_dict();typed=args.pop('typed',None)
        clear_ticker_url=url_for('live_research.feed',**{k:v for k,v in args.items() if k not in ('ticker','literal')})
        literal_url=url_for('live_research.feed',**{**{k:v for k,v in args.items() if k!='ticker'},'q':typed,'literal':'1'}) if typed else ''
        return render_template('live_research.html',typed_word=typed,clear_ticker_url=clear_ticker_url,literal_url=literal_url,posts=posts,live_headlines=headlines,headline_window=window,headline_note=headline_note,focus_ticker=focus,sec_url=ondemand.sec_filings_url(focus) if focus else '',categories=rf.CATEGORIES,sentiments=rf.SENTIMENTS,catalyst_types=rf.CATALYST_TYPES,priorities=rf.PRIORITIES,sorts=svc.PUBLIC_SORTS,alert_prefs=svc.get_alert_preferences(user,tickers),filters=request.args,watchlist_tickers=watched)
    @bp.get('/api/live-research/headlines')
    def headlines_api():
        user=uid();watched=tracked_tickers(user) if request.args.get('watchlist')=='1' else []
        focus=focus_ticker()
        headlines,window,note=headlines_for(focus,ticker=request.args.get('ticker') or None,category=request.args.get('category') or None,sentiment=request.args.get('sentiment') or None,search=request.args.get('q') or None,watchlist_tickers=watched if request.args.get('watchlist')=='1' else None,watchlist_rank_tickers=watched,limit=request.args.get('limit',12))
        return jsonify({'ok':True,'headlines':headlines,'window_hours':window,'note':note,'refresh':ondemand.last_result(focus) if focus else None,'ticker':focus,'sec_url':ondemand.sec_filings_url(focus) if focus else ''})
    @bp.get('/api/live-research/snapshot/<ticker>')
    def snapshot_api(ticker):
        uid();t=(ticker or '').strip().upper()[:10]
        if not t or not t.replace('.','').replace('-','').isalnum(): return jsonify({'ok':False,'error':'Enter a valid ticker'}),400
        return jsonify({'ok':True,**snapshot.snapshot(t)})
    @bp.get('/api/live-research/posts')
    def posts_api():
        user=uid();sort=request.args.get('sort') or 'newest';need_watch=request.args.get('watchlist')=='1' or sort=='watchlist';watched=tracked_tickers(user) if need_watch else []
        posts=svc.list_published(ticker=request.args.get('ticker') or None,category=request.args.get('category') or None,sentiment=request.args.get('sentiment') or None,search=request.args.get('q') or None,watchlist_tickers=watched if request.args.get('watchlist')=='1' else None,watchlist_rank_tickers=watched,saved_by_user=user if request.args.get('saved')=='1' else None,user_id=user,sort=sort,limit=request.args.get('limit',50))
        tickers=sorted({p['ticker'] for p in posts})
        return jsonify({'ok':True,'posts':posts,'alert_prefs':svc.get_alert_preferences(user,tickers)})
    @bp.get('/api/live-research/updates')
    def updates_api():
        user=uid();sort=request.args.get('sort') or 'newest';need_watch=request.args.get('watchlist')=='1' or sort=='watchlist';watched=tracked_tickers(user) if need_watch else []
        posts=realtime.list_incremental(since=request.args.get('since') or None,user_id=user,ticker=request.args.get('ticker') or None,category=request.args.get('category') or None,sentiment=request.args.get('sentiment') or None,search=request.args.get('q') or None,watchlist_tickers=watched if request.args.get('watchlist')=='1' else None,watchlist_rank_tickers=watched,saved_by_user=user if request.args.get('saved')=='1' else None,sort=sort,limit=request.args.get('limit',50))
        tickers=sorted({p['ticker'] for p in posts}); cursor=max([realtime.published_cursor(p) for p in posts],default=request.args.get('since') or '')
        return jsonify({'ok':True,'posts':posts,'cursor':cursor,'alert_prefs':svc.get_alert_preferences(user,tickers)})
    @bp.post('/api/live-research/posts/<post_id>/bookmark')
    def bookmark(post_id):
        d=request.get_json(silent=True) or {}; saved=bool(d.get('saved',True)); svc.set_bookmark(uid(),post_id,saved); return jsonify({'ok':True,'saved':saved})
    @bp.put('/api/live-research/alerts/<ticker>')
    def alert(ticker):
        enabled=bool((request.get_json(silent=True) or {}).get('enabled')); svc.set_alert_preference(uid(),ticker,enabled); return jsonify({'ok':True,'ticker':rf.normalize_ticker(ticker),'enabled':enabled})
    def admin_page():
        admin=actor();status=request.args.get('status') or 'incoming'
        filters={
            'query':request.args.get('q') or None,'catalyst':request.args.get('catalyst') or None,
            'source':request.args.get('source') or None,'priority':request.args.get('priority') or None,
            'time_window':request.args.get('window') or None,'status':status,
        }
        posts=svc.list_admin_posts(admin,**filters)
        urgent=svc.list_admin_posts(admin,status='incoming',limit=8)
        urgent=[p for p in urgent if p.get('priority') in {'Critical','High'}]
        all_posts=svc.list_admin_posts(admin,limit=500)
        return render_template(
            'admin_live_research.html',posts=posts,urgent_posts=urgent,
            status_counts=svc.admin_status_counts(admin),active_status=status,
            filters={
                'status':status,'q':request.args.get('q') or '',
                'catalyst':request.args.get('catalyst') or '',
                'source':request.args.get('source') or '',
                'priority':request.args.get('priority') or '',
                'time_window':request.args.get('window') or '',
            },
            sources=sorted({p.get('source_name') for p in all_posts if p.get('source_name')}),
            categories=rf.CATEGORIES,sentiments=rf.SENTIMENTS,metric_types=rf.METRIC_TYPES,
            comparisons=rf.COMPARISONS,priorities=rf.PRIORITIES,catalyst_types=rf.CATALYST_TYPES,
            last_review_at=get_user_setting(int(admin['id']),'live_research_last_review_at',''),
        )
    bp.add_url_rule('/admin/live-research','admin_page',require_admin(admin_page),methods=['GET'])
    def research_lookup():
        result=research_search.search(request.args.get('q') or '')
        return jsonify({'ok':True,**result})
    bp.add_url_rule('/api/admin/live-research/research-search','admin_research_search',require_admin(research_lookup),methods=['GET'])
    def research_draft():
        d=request.get_json(force=True) or {}; result=research_search.create_draft_from_result(d,actor())
        return jsonify({'ok':True,**result}),201 if result.get('status')=='draft' else 200
    bp.add_url_rule('/api/admin/live-research/research-search/draft','admin_research_search_draft',require_admin(research_draft),methods=['POST'])
    def create():
        d=request.get_json(force=True) or {}; post_id=rf.create_draft(d,actor(),metrics=metrics(d))
        if d.get('publish_now'):
            if (d.get('take_origin') or 'manual')!='manual': return jsonify({'ok':False,'error':'provider/AI drafts require separate admin review before publishing','post_id':post_id}),409
            rf.publish_post(post_id,actor()); realtime.announce_published(post_id,ticker=rf.normalize_ticker(d.get('ticker')))
        return jsonify({'ok':True,'post_id':post_id}),201
    bp.add_url_rule('/api/admin/live-research/posts','admin_create',require_admin(create),methods=['POST'])
    def update(post_id):
        d=request.get_json(force=True) or {}; svc.update_post(post_id,d,actor(),metrics=metrics(d)); return jsonify({'ok':True})
    bp.add_url_rule('/api/admin/live-research/posts/<post_id>','admin_update',require_admin(update),methods=['PATCH'])
    def publish(post_id): rf.publish_post(post_id,actor()); realtime.announce_published(post_id); return jsonify({'ok':True})
    bp.add_url_rule('/api/admin/live-research/posts/<post_id>/publish','admin_publish',require_admin(publish),methods=['POST'])
    def delete(post_id): svc.delete_post(post_id,actor()); return jsonify({'ok':True})
    bp.add_url_rule('/api/admin/live-research/posts/<post_id>','admin_delete',require_admin(delete),methods=['DELETE'])
    def review(post_id,action):
        status=svc.transition_post(post_id,action,actor());return jsonify({'ok':True,'status':status})
    bp.add_url_rule('/api/admin/live-research/posts/<post_id>/<action>','admin_review',require_admin(review),methods=['POST'])
    def bulk():
        d=request.get_json(force=True) or {};result=svc.bulk_transition(d.get('post_ids'),d.get('action'),actor())
        if result['action']=='publish':
            for post in result['posts']:realtime.announce_published(post['id'],ticker=post['ticker'])
        return jsonify({'ok':True,**result})
    bp.add_url_rule('/api/admin/live-research/bulk','admin_bulk',require_admin(bulk),methods=['POST'])
    def mark_reviewed():
        timestamp=rf._now();set_user_setting(uid(),'live_research_last_review_at',timestamp);return jsonify({'ok':True,'reviewed_at':timestamp})
    bp.add_url_rule('/api/admin/live-research/review-session','admin_mark_reviewed',require_admin(mark_reviewed),methods=['POST'])
    return bp
