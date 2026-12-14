#!/usr/bin/env python3
"""First-party funnel counts: completed dates, anonymous sessions, server receipts."""
import argparse
import collections
import datetime as dt
import json
import os
from pathlib import Path
import subprocess

SGT = dt.timezone(dt.timedelta(hours=8))
REMOTE = r'''
import json,pathlib,sqlite3
root=pathlib.Path('/opt/wenshucha-seo/state/funnel')
meta=root/'tracking-state.json'
events=root/'events.jsonl'
qa=root/'qa-events.jsonl'
def rows(path):
 out=[]
 if path.exists():
  for line in path.open():
   try:out.append(json.loads(line))
   except ValueError:pass
 return out
leads=[]
for p in pathlib.Path('/opt/wenshucha-leads/report').glob('*.json'):
 try:
  r=json.loads(p.read_text());leads.append({k:r.get(k) for k in ['id','received_at','funnel','kind','bot','self']})
 except ValueError:pass
for r in rows(pathlib.Path('/opt/mcp-applications/applications.jsonl')):
 leads.append({'id':r.get('id'),'received_at':r.get('ts'),'funnel':r.get('funnel'),'kind':'mcp','bot':r.get('bot'),'self':r.get('self'),'security_status':r.get('security_status')})
enterprise=None
enterprise_path=pathlib.Path('/var/lib/wsc-project-inquiries/inquiries.sqlite3')
if enterprise_path.is_file():
 try:
  with sqlite3.connect(enterprise_path.as_uri()+'?mode=ro',uri=True,timeout=3) as db:
   enterprise=list(db.execute("SELECT date(created_at, '+8 hours'),project,count(*) FROM inquiries WHERE qa=0 GROUP BY 1,2"))
 except sqlite3.Error:pass
print(json.dumps({'meta':json.loads(meta.read_text()) if meta.exists() else None,'events':rows(events),'qa':rows(qa),'receipts':leads,'enterprise_daily':enterprise}))
'''

def fetch():
    command = ["python3", "-"] if Path("/opt/wenshucha-seo/state/funnel").exists() else ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", "root@114.132.74.235", "python3 -"]
    r = subprocess.run(command, input=REMOTE, text=True, capture_output=True, timeout=45)
    if r.returncode:
        raise RuntimeError("funnel evidence unavailable")
    return json.loads(r.stdout)

def day(value):
    return dt.datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(SGT).date()

def product_ctas(events, started, target):
    """Classify only explicit new static-site surface semantics, never guess history."""
    buckets = collections.defaultdict(set)
    paths = collections.defaultdict(lambda: collections.defaultdict(set))
    for event in events:
        name, path = event.get('event'), event.get('path', '')
        product = None
        if name == 'cta_mcp':
            product = 'mcp'
        elif name == 'cta_search':
            before_rollout = not started or dt.datetime.fromisoformat(event['received_at'].replace('Z', '+00:00')) < dt.datetime.fromisoformat(started.replace('Z', '+00:00'))
            if before_rollout or event.get('site') != 'www':
                product = 'legacy_or_ambiguous'
            else:
                product = {'inline': 'research_intro', 'report': 'research_app', 'detail': 'classic_search'}.get(event.get('surface'), 'legacy_or_ambiguous')
        if product:
            buckets[product].add(event['sid'])
            paths[product][path].add(event['sid'])
    status = 'unmeasured' if not started or day(started) > target else ('partial_first_day' if day(started) == target else 'observed')
    counts = {key: len(buckets[key]) for key in ('research_intro', 'research_app', 'classic_search', 'mcp', 'legacy_or_ambiguous')}
    if status == 'unmeasured':
        for key in ('research_intro', 'research_app', 'classic_search'):
            counts[key] = None
    return {'research_cta_tracking_started_at': started, 'status': status,
            'session_counts': counts,
            'entry_path_sessions': {key: {p: len(sids) for p, sids in values.items()} for key, values in paths.items()},
            'research_registered_source': None, 'research_inquiries': None, 'research_payments': None}

def summarize(data, target):
    meta = data.get("meta") or {}
    started = meta.get("started_at")
    if not started or day(started) > target:
        return {"date": str(target), "status": "unmeasured", "started_at": started, "counts": None, "rates": None}
    groups = collections.defaultdict(set)
    sources = collections.defaultdict(lambda: collections.defaultdict(set))
    seen = set()
    times = collections.defaultdict(lambda: collections.defaultdict(list))
    accepted = []
    for event in data.get("events", []):
        if event.get("qa") or event.get("self") or event.get("bot") or day(event["received_at"]) != target: continue
        eid = event.get("eid")
        if eid in seen: continue
        seen.add(eid)
        sid, name, source = event.get("sid"), event.get("event"), event.get("source", "other")
        if not sid: continue
        accepted.append(event)
        groups[name].add(sid); sources[source][name].add(sid)
        times[sid][name].append(dt.datetime.fromisoformat(event['received_at'].replace('Z','+00:00')).timestamp())
    receipts = [r for r in data.get("receipts", []) if r.get("received_at") and day(r["received_at"]) == target and r.get("security_status") != "quarantined" and not (r.get("funnel") or {}).get("qa") and not r.get("bot") and not r.get("self")]
    receipts = list({(r.get('kind'), r.get('id')) if r.get('id') else ('legacy', i): r for i, r in enumerate(receipts)}.values())
    receipt_sids = {r["funnel"]["sid"] for r in receipts if (r.get("funnel") or {}).get("sid")}
    groups["lead_received"].update(receipt_sids)
    for r in receipts:
        ctx = r.get("funnel") or {}
        if ctx.get("sid"):
            sources[ctx.get("source", "other")]["lead_received"].add(ctx["sid"])
            times[ctx['sid']]['lead_received'].append(dt.datetime.fromisoformat(r['received_at'].replace('Z','+00:00')).timestamp())
    landing = groups["page_view"]
    progression = {sid: min(times[sid]['page_view']) for sid in landing}
    stages = []
    for event_name in ['search_success','fulltext_open','lead_received']:
        next_stage = {}
        for sid, prior in progression.items():
            later = [when for when in times[sid][event_name] if when >= prior]
            if later: next_stage[sid] = min(later)
        progression = next_stage; stages.append(set(progression))
    search, read, lead = stages
    counts = {"landing_sessions": len(landing), "search_success_sessions": len(search), "fulltext_open_sessions": len(read), "search_to_read_to_lead_sessions": len(lead), "search_empty_sessions": len(groups["search_empty"]), "search_error_sessions": len(groups["search_error"]), "fulltext_partial_sessions": len(groups["fulltext_partial"]), "mcp_cta_sessions": len(groups["cta_mcp"]), "report_cta_sessions": len(groups["cta_report"]), "report_demand_start_sessions": len(groups["lead_start"]), "report_demand_receipts": sum(r.get('kind') == 'report' for r in receipts), "mcp_demand_receipts": sum(r.get('kind') == 'mcp' for r in receipts), "demand_sessions": len(groups["lead_received"]), "contact_click_sessions": len(groups["contact_email"] | groups["contact_phone"])}
    def rate(a, b): return round(a / b, 4) if b else None
    return {"date": str(target), "status": "partial_first_day" if day(started) == target else "observed", "started_at": started, "counts": counts, "rates": {"landing_to_search": rate(len(search), len(landing)), "search_to_fulltext": rate(len(read), len(search)), "fulltext_to_demand": rate(len(lead), len(read))}, "products": product_ctas(accepted, meta.get('research_cta_tracking_started_at'), target), "source_session_counts": {k: {name: len(v) for name, v in values.items()} for k, values in sources.items()}, "limits": ["anonymous sessions are not identified people", "contact clicks are not submitted demands", "submitted demands are not paid orders", "old MCP receipts without funnel context remain unattributed", "cross-day sessions are counted within each day; no historical conversion baseline exists", "cookies blocked or deleted can break cross-domain joins", "research app funnel_daily includes QA and cannot prove cross-site signup attribution or payment"]}

def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--json", action="store_true"); ap.add_argument("--date"); ap.add_argument("--input"); ap.add_argument("--qa-sid"); args = ap.parse_args()
    data = json.loads(Path(args.input).read_text()) if args.input else fetch()
    if args.qa_sid:
        found = [r for r in data.get("qa", []) if r.get("sid") == args.qa_sid]
        print(json.dumps({"sid": args.qa_sid, "events": dict(collections.Counter(r["event"] for r in found))})); return
    target = dt.date.fromisoformat(args.date) if args.date else dt.datetime.now(SGT).date() - dt.timedelta(days=1)
    result = summarize(data, target)
    enterprise = data.get('enterprise_daily')
    project_ids = ('legal-data-integration', 'judgment-data-entry')
    deployment_start = dt.date(2026, 12, 14)
    result['enterprise_receipts'] = None
    # The enterprise forms went live partway through 2026-11-30.
    if isinstance(enterprise, list) and target >= dt.date(2026, 11, 30):
        today = {project: count for stamp, project, count in enterprise if stamp == target.isoformat()}
        result['enterprise_receipts'] = {project: today.get(project, 0) for project in project_ids}
        result['enterprise_receipts']['legal-data-integrators'] = (
            today.get('legal-data-integrators', 0) if target >= deployment_start else None
        )
    result['local_deployment_inquiry_coverage'] = (
        'unknown' if result['enterprise_receipts'] is None or target < deployment_start
        else 'partial_first_day' if target == deployment_start
        else 'observed'
    )
    if args.json: print(json.dumps(result, ensure_ascii=False)); return
    if result["status"] == "unmeasured":
        print("*🧭 昨日轉化漏斗:* 尚未開始量測，不能報0或比較轉化率。")
        print("*📨 已接入的表單回執:* 此日期尚未建立統一量測，數量未知。")
        return
    c = result["counts"]
    partial = "（上線首日，僅涵蓋上線後時段）" if result["status"] == "partial_first_day" else ""
    print(f"*🧭 昨日經典檢索漏斗{partial}:* 埋點進站 {c['landing_sessions']} → 成功檢索 {c['search_success_sessions']} → 展開庫內正文 {c['fulltext_open_sessions']} → 需求提交 {c['search_to_read_to_lead_sessions']}（同訪次鏈，與像素 PV 分開）")
    mcp_sources = {source: counts.get("cta_mcp", 0) for source, counts in result["source_session_counts"].items() if counts.get("cta_mcp", 0)}
    source_text = "、".join(f"{source} {n}" for source, n in sorted(mcp_sources.items(), key=lambda x: (-x[1], x[0]))) or "無已記錄點擊"
    print(f"*🔌 昨日 MCP 入口:* {c['mcp_cta_sessions']} 訪次點擊接入／申請入口（{source_text}）；機構申請 {c['mcp_demand_receipts']} 筆。入口點擊不等於工具調用；獨立 Key 首調與付款未接入本報表，記未知。")
    products = result['products']
    pc = products['session_counts']
    if products['status'] == 'unmeasured' or day(products['research_cta_tracking_started_at']) > target:
        print('*🔎 類案研究入口:* 此日期尚未有可區分目的地的埋點，不能將舊 cta_search 猜成研究導流。')
    else:
        print(f"*🔎 分產品入口:* 研究介紹 {pc['research_intro']}、研究應用 {pc['research_app']} 訪次；經典檢索 {pc['classic_search']}、MCP {pc['mcp']}。各項為獨立去重點擊，非完整轉化鏈；研究註冊來源、微信詢單與收款未知。")
    print(f"*📨 昨日已接入的表單回執:* 研究報告 {c['report_demand_receipts']} 筆 · MCP 機構申請 {c['mcp_demand_receipts']} 筆（去重並排除已知測試、自訪和爬蟲）。")
    receipts = result['enterprise_receipts']
    scope = '（首日只涵蓋上線後）' if target == dt.date(2026, 11, 30) else ''
    if receipts is None:
        print("*📨 企業項目詢價台帳:* 此日期資料未知。")
    else:
        deployment = receipts['legal-data-integrators']
        if deployment is None:
            deployment_text = '未知（表單未上線）'
        else:
            coverage = '（首日部分時段）' if target == deployment_start else ''
            deployment_text = f'{deployment} 筆{coverage}'
        print(f"*📨 昨日企業項目詢價{scope}:* 本地部署 {deployment_text} · 法律資料接入 {receipts[project_ids[0]]} 筆 · 裁判文書自動錄入 {receipts[project_ids[1]]} 筆（正式台帳，已排除 QA）。")
    print("_微信、電話及未入台帳的詢單與付款仍未知。_")
    print(f"_部分正文 {c['fulltext_partial_sessions']} 訪次 · 檢索失敗 {c['search_error_sessions']} 訪次；聯絡點擊／需求提交都不代表付費。_")

if __name__ == "__main__":
    try: main()
    except (OSError, ValueError, RuntimeError, subprocess.TimeoutExpired):
        print("*🧭 轉化漏斗:* 資料讀取失敗，狀態未知，不報0。")
        raise SystemExit(2)
