#!/usr/bin/env python3
"""Scheduled PUBLIC NEWS discovery only; not an investment recommender.

No portfolio info, user login, securities account, API keys, or personal data.
No recommendations are generated until independent official/financial/flow gates exist.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone, timedelta
from email.utils import parsedate_to_datetime
import html
import json
import os
from pathlib import Path
import re
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlencode, urlparse
from urllib.request import Request, urlopen
import xml.etree.ElementTree as ET

from official_filings import enrich, enrich_financials
from financial_screen_v391 import screen
from three_track_pipeline import build_tracks
from market_daily import enrich_market
from legacy_flow_reuse import enrich_legacy_flow
from source_quality_v342 import describe

ROOT = Path(__file__).resolve().parents[1]
UNIVERSE = ROOT / "automation" / "scout_universe.json"
OUTPUT = ROOT / "docs" / "ai_discovery_feed.json"
HISTORY = ROOT / "docs" / "ai_discovery_history.json"
ACTION = re.compile(r"수주|공급계약|납품|양산|매출|영업이익|증설|생산|상용화|허가|승인|투자|실적|수출|계약|원전|반도체|로봇|방산|production|contract|earnings|orders|approval|revenue|manufactur|partnership|factory|shipment|award|expansion|guidance", re.I)
RUMOR = re.compile(r"찌라시|루머|소문|추측|\brumou?r(?:ed|ing|s)?\b|unconfirmed|unverified|speculation", re.I)
XML_TAG = re.compile(r"<[^>]*>")


def utcnow():
    return datetime.now(timezone.utc)


def clean(x):
    return html.unescape(XML_TAG.sub("", x or "")).strip()


def normalize(x):
    return re.sub(r"[\s·._\-–—＆&()（）]", "", (x or "").lower())


def matching(title, company):
    aliases = company.get("aliases") or [company["name"]]
    if company["code"] == "011790":
        return bool(re.search(r"(?<![A-Za-z0-9])SKC(?![A-Za-z0-9])", title, re.I))
    return any(normalize(a) in normalize(title) for a in aliases if len(normalize(a)) >= 3)


def parse_item(el, company, now):
    title = clean(el.findtext("title"))
    url = (el.findtext("link") or "").strip()
    pubdate = (el.findtext("pubDate") or "").strip()
    src = el.find("source")
    publisher = clean(src.text if src is not None else "") or "출처 미확인"
    try:
        when = parsedate_to_datetime(pubdate)
        if not when.tzinfo:
            when = when.replace(tzinfo=timezone.utc)
        when = when.astimezone(timezone.utc)
    except (ValueError, TypeError, OverflowError):
        return None
    if not (now - timedelta(days=120) <= when <= now + timedelta(hours=12)):
        return None
    if not matching(title, company) or not ACTION.search(title) or RUMOR.search(title):
        return None
    parsed = urlparse(url)
    if parsed.scheme != "https" or not parsed.hostname or len(url)>850:
        return None
    publisher_site = (src.attrib.get("url") or "") if src is not None else ""
    if not publisher_site.startswith("https://") or len(publisher_site) > 400:
        publisher_site = ""
    rec = {"title": title[:240], "url": url, "date": when.date().isoformat(),
           "publisher": publisher[:90], "publisherSite": publisher_site}
    rec.update(describe(rec))
    return rec


def fetch_one(company, now, *, opener=urlopen):
    """Regular public news + optional independent-blog index query.

    A blog hit is not intrinsically trustworthy. Lack of Google News blog indexing
    is NOT interpreted as evidence that independent research does not exist.
    """
    alias = company.get("aliases", [company["name"]])[0]
    queries = [f'"{alias}" when:90d',
               f'"{alias}" (site:blog.naver.com OR site:tistory.com OR site:substack.com) when:90d']
    hits, seen, received, blog_error = [], set(), 0, None
    regular_error = None
    successes = 0
    for idx, query in enumerate(queries):
        url = 'https://news.google.com/rss/search?' + urlencode({
            'q': query, 'hl': 'ko' if company['market'] == 'KR' else 'en-US',
            'gl': 'KR' if company['market'] == 'KR' else 'US',
            'ceid': 'KR:ko' if company['market'] == 'KR' else 'US:en'
        })
        req = Request(url, headers={'User-Agent': 'SNOWBALL/1.0 (public news research)',
                                    'Accept': 'application/rss+xml,application/xml'})
        try:
            with opener(req, timeout=12) as response:
                raw = response.read(600001)
                if len(raw) > 600000: raise ValueError('RSS_RESPONSE_TOO_LARGE')
            root = ET.fromstring(raw)
            if root.tag != 'rss' or root.find('channel') is None: raise ValueError('INVALID_RSS')
            items = root.findall('.//channel/item')[:45]
            successes += 1
            received += len(items)
            for item in items:
                rec = parse_item(item, company, now)
                if rec is None: continue
                key = (rec['publisher'].casefold(), rec['title'].casefold())
                if key in seen: continue
                seen.add(key)
                hits.append(rec)
        except Exception as exc:
            if idx == 0: regular_error = exc
            else: blog_error = type(exc).__name__
    if not successes: raise regular_error or RuntimeError('ALL_QUERIES_FAILED')
    hits.sort(key=lambda x:x['date'],reverse=True)
    # V341 incorrectly required two publishers and two distinct dates just to show a watch.
    qualified = bool(hits)
    return {'code': company['code'], 'name': company['name'], 'market': company['market'],
            'theme': company['theme'], 'searchStatus': 'ok', 'received': received,
            'matches': len(hits), 'stage': 'news_signal' if qualified else 'insufficient',
            'evidence': hits[:8], 'regularQueryStatus': 'error' if regular_error else 'queried', 'blogQueryStatus': 'error' if blog_error else 'queried',
            'sourceCounts': {
                'independent_blog': sum(x['sourceType'] == 'independent_blog' for x in hits),
                'broker_research': sum(x['sourceType'] == 'broker_research' for x in hits),
                'other': sum(x['sourceType'] not in ('independent_blog','broker_research') for x in hits),
            }}

def scan(now=None, *, opener=urlopen, universe=None, pause=0.4):
    now = now or utcnow()
    universe = universe if universe is not None else json.loads(UNIVERSE.read_text(encoding='utf-8'))
    candidates, errors = [], []
    def collect(company):
        try:
            return fetch_one(company, now, opener=opener), None
        except Exception as exc:
            kind = type(exc).__name__
            return {'code': company['code'], 'name': company['name'], 'market': company['market'], 'theme': company['theme'], 'searchStatus': 'error', 'received': 0, 'matches': 0, 'stage': 'unavailable', 'evidence': [], 'error': kind}, {'code':company['code'],'type':kind}
        finally:
            if pause: time.sleep(pause)
    # Existing source, bounded concurrency; test runs preserve deterministic order.
    with ThreadPoolExecutor(max_workers=4 if pause else 1) as pool:
        for row, error in pool.map(collect, universe):
            candidates.append(row)
            if error: errors.append(error)
    ok = sum(c['searchStatus'] == 'ok' for c in candidates)
    status = 'error' if ok == 0 else 'partial' if errors else 'ok'
    # Offline-safe official evidence: never promotes articles into verified recommendations.
    candidates = enrich(candidates, now, opener=opener, environ=os.environ)
    official_ok = sum(c['official']['status'] == 'ok' for c in candidates)
    official_missing = sum(c['official']['status'] == 'not_configured' for c in candidates)
    official_errors = sum(c['official']['status'] == 'error' for c in candidates)
    identifier_missing = sum(c['official']['status'] == 'identifier_missing' for c in candidates)
    filing_count = sum(len(c['official']['filings']) for c in candidates)
    market_summary, candidates = enrich_market(candidates, now, opener=opener, environ=os.environ)
    flow_summary, candidates = enrich_legacy_flow(candidates, now)
    if status == 'error' and market_summary.get('coveredKoreanStocks',0)>0: status='partial'
    # Bound duplicate evidence before track expansion; preserve at least one item per observed source row.
    while len(json.dumps(candidates,ensure_ascii=False,separators=(',',':')).encode('utf-8'))>350000:
        eligible=[c for c in candidates if len(c.get('evidence') or [])>1]
        if not eligible: break
        max(eligible,key=lambda c:len(json.dumps(c['evidence'],ensure_ascii=False)))['evidence'].pop()
    candidates = enrich_financials(candidates, now, opener=opener, environ=os.environ)
    finance_screen = screen(candidates, now.isoformat(timespec='seconds').replace('+00:00', 'Z'))
    if status == 'error' and finance_screen['covered'] > 0: status='partial'
    # Keep public payload bounded: detailed annual facts are needed only for screened names.
    for c in candidates: c.pop('annualFinancials',None)
    tracks = build_tracks(candidates, now.isoformat(timespec='seconds').replace('+00:00', 'Z'))
    source_counts = {k:0 for k in ('independent_blog','broker_research','professional_or_general_media','corporate','unknown')}
    for candidate in candidates:
        for article in candidate.get('evidence') or []:
            category = article.get('sourceType') or 'unknown'
            source_counts[category if category in source_counts else 'unknown'] += 1
    health = {
        'engineVersion': 'V368-SERVER', 'feedPublication': 'generated_not_yet_remote_verified',
        'rankedThemesTop3Count': len(tracks['rankedThemesTop3']),
        'themeRankingStatus': 'ranked' if tracks['rankedThemesTop3'] else ('collection_failed' if status == 'error' else 'no_observed_themes'),
        'candidateSelectionStatus': 'selected' if sum(tracks['preliminaryPicks']['counts'].values()) else ('collection_failed' if ok == 0 else 'no_eligible_evidence'),
        'verifiedRecommendationStatus': 'financial_and_independent_review_not_connected',
        'allNewsQueriesFailed': ok == 0,
        'observedThemes': len(tracks['leaderThemes']),
        'preliminaryMedia': len(tracks['preliminaryPicks']['selected']['media']),
        'preliminaryAI': len(tracks['preliminaryPicks']['selected']['independent']),
        'verifiedRecommendations': 0,
    }
    return {'schema': 'snowball.ai_discovery.v1', 'generatedAt': now.isoformat(timespec='seconds').replace('+00:00', 'Z'),
            'status': status, 'scanned': len(universe), 'completed': ok, 'publicationHealth': health,
            'newsSignalCount': sum(c['stage'] == 'news_signal' for c in candidates),
            'researchSourceKinds': ['professional_or_general_media','broker_research','independent_blog','corporate'],
            'sourceObservations': source_counts,
            'scope': 'curated_public_news_seeds_KR_US_with_blog_index_queries_not_full_market',
            'officialChecked': official_ok, 'officialNotConfigured': official_missing,
            'officialFilingCount': filing_count, 'officialErrorCount': official_errors,
            'officialIdentifierMissing': identifier_missing, 'flowStatus': flow_summary['status'], 'legacyFlowSummary': flow_summary,
            'marketDailySummary': market_summary,
            'verification': 'NEWS_AND_OFFICIAL_FILINGS_UNREVIEWED', 'verifiedRecommendations': [],
            'candidates': candidates, 'errors': errors,
            'financialScreenV391': finance_screen, 'analysisTracks': tracks, 'recommendationReview': tracks['recommendationReview'],
            'preliminaryPicks': tracks['preliminaryPicks'],
            'note': '뉴스·공시·거래대금(선택적)과 기존 앱 수급 캐시 요약(선택적)을 관찰. 캐시 수급은 출처 재검증 전이며 재무·선반영·수급 확정 검증 전. 투자 추천 아님.'}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--output', default=str(OUTPUT))
    ap.add_argument('--universe', default=str(UNIVERSE))
    ap.add_argument('--history', default=str(HISTORY))
    ap.add_argument('--no-pause', action='store_true', help='For local/mock tests only')
    args = ap.parse_args()
    universe = json.loads(Path(args.universe).read_text(encoding='utf-8'))
    data = scan(universe=universe, pause=0 if args.no_pause else 0.4)
    hp = Path(args.history)
    try:
        history = json.loads(hp.read_text(encoding='utf-8'))
        if not isinstance(history, list): history = []
    except (OSError, ValueError):
        history = []
    latest_ranks = (data.get('analysisTracks') or {}).get('rankedThemesTop3') or []
    previous = (history[-1].get('rankedThemesTop3') or []) if history else []
    prev_by_theme = {str(row.get('theme')):row for row in previous}
    for row in latest_ranks:
        prior = prev_by_theme.get(str(row.get('theme')))
        if prior and isinstance(prior.get('score'),(int,float)):
            row['previousScore'] = prior['score']
            row['scoreDelta'] = row['score'] - prior['score']
            row['previousRank'] = prior.get('rank')
            row['previousGeneratedAt'] = history[-1].get('at')
        else:
            row['scoreDelta'] = None
    data['analysisTracks']['rankingHistoryStatus'] = 'prior_scan_available' if previous else 'first_ranked_scan'
    # The published JSON must be written AFTER computing score deltas.
    path = Path(args.output); path.parent.mkdir(parents=True, exist_ok=True)
    payload=json.dumps(data,ensure_ascii=False,separators=(',',':')).encode('utf-8')
    if len(payload)>760000: raise ValueError('PUBLIC_FEED_EXCEEDS_SAFE_ANDROID_PAYLOAD_LIMIT')
    tmp = path.with_suffix('.tmp'); tmp.write_bytes(payload); tmp.replace(path)
    history.append({'at': data['generatedAt'], 'status': data['status'], 'scanned': data['scanned'],
                    'completed': data['completed'], 'newsSignals': data['newsSignalCount'],
                    'sourceObservations': data.get('sourceObservations',{}),
                    'rankedThemesTop3': [{'theme':r['theme'],'score':r['score'],'rank':r['rank']} for r in latest_ranks]})
    hp.parent.mkdir(parents=True, exist_ok=True)
    hp.write_text(json.dumps(history[-120:], ensure_ascii=False, indent=2), encoding='utf-8')
    print(f"{data['generatedAt']} scanned={data['scanned']} successful={data['completed']} status={data['status']}")
    # Fail loudly if every query failed; keep diagnostic output but don't pretend zero articles means zero candidates.
    return 1 if data['status'] == 'error' else 0


if __name__ == '__main__':
    raise SystemExit(main())
