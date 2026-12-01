"""Deterministic official-financial screen; not AI or an investment recommendation."""
from datetime import date

def screen(candidates, as_of):
    ranked=[];covered=0
    for c in candidates:
        f=c.get('annualFinancials',{});m=f.get('metrics',{});ys=f.get('years',[])
        if f.get('status')!='annual_facts' or len(ys)!=3:continue
        covered+=1
        a,b,z=ys
        # No ranking based on article count, prices or fame. Explicit transparent gates.
        if not(m['revenueCagrPct']>0 and m['revenueYoYPct']>0 and m['marginChangePp']>0 and z['operating']>0 and z['ocf']>0 and z['net']>0):continue
        md=c.get('marketDaily',{});value={}
        if c['market']=='KR' and f['currency']=='KRW' and md.get('status')=='ok' and type(md.get('marketCapKRW')) is int and md['marketCapKRW']>0:
            try:
                age=(date.fromisoformat(as_of[:10])-date.fromisoformat(md['asOfDate'])).days
                if 0<=age<=7:value={'asOf':md['asOfDate'],'marketCapKRW':md['marketCapKRW'],'marketCapToAnnualSales':round(md['marketCapKRW']/z['revenue'],2),'marketCapToAnnualNetIncome':round(md['marketCapKRW']/z['net'],2),'note':'시총/연간 연결 순이익 단순비율; 지배주주 순익 PER 또는 적정가 아님'}
            except (ValueError,KeyError,TypeError):pass
        flags=[]
        if z['liabilities']>b['liabilities']:flags.append('총부채 증가(차입금 증가와 동일하지 않음)')
        if z['ocf']<b['ocf']:flags.append('영업현금흐름 감소')
        if z['ocf']<z['net']:flags.append('영업현금흐름이 순이익보다 작음')
        ranked.append({'code':c['code'],'name':c['name'],'market':c['market'],'theme':c.get('theme',''),'status':'financial_screen_only','annualFinancials':f,'valuationObservation':value,'riskFlags':flags,'missing':['최신 분기 실적·수주잔고·고객','산업 성장·거시 전달 경로','경쟁사 대비 가치·희석·수급','AI 독립 반증·최종 판단']})
    # Rank within each market only, avoiding comparisons across currencies/market conditions.
    rows=[]
    for m in ('KR','US'):
        a=[x for x in ranked if x['market']==m]
        a.sort(key=lambda x:(-x['annualFinancials']['metrics']['marginChangePp'],-x['annualFinancials']['metrics']['revenueYoYPct'],x['code']))
        rows.extend(a[:3])
    return {'schema':'snowball.financial_screen.v391','status':'observed' if covered else 'unavailable','covered':covered,'universe':len(candidates),'eligible':len(ranked),'items':rows,'rule':'매출 2년 CAGR 및 최근 연간 증가, 영업이익률 개선, 최근 연간 영업이익·순익·영업CF 양수. 시장별 영업이익률 개선폭·매출 증가율 순. 뉴스 배점 0.','asOf':as_of,'recommendations':[]}
