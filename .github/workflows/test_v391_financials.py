from pathlib import Path
from datetime import datetime,timezone
from urllib.parse import parse_qs,urlsplit
from io import BytesIO
import sys,json
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'automation'))
from official_filings import dart_financials,sec_financials,DART_TAGS,SEC_TAGS
from financial_screen_v391 import screen
now=datetime(2026,12,1,tzinfo=timezone.utc)
def mock_dart(req,timeout):
 y=int(parse_qs(urlsplit(req.full_url).query)['bsns_year'][0]);i=y-2023
 vals={'revenue':100+30*i,'operating':10+10*i,'net':8+5*i,'ocf':15+5*i,'liabilities':40+i}
 return BytesIO(json.dumps({'status':'000','list':[{'account_id':tags[0],'sj_div':'CF' if k=='ocf' else 'BS' if k=='liabilities' else 'IS','currency':'KRW','rcept_no':'20260330000001','account_detail':'-','thstrm_amount':str(vals[k])} for k,tags in DART_TAGS.items()]}).encode())
f=dart_financials('00000001','a'*40,2025,opener=mock_dart)
assert f['years'][2]['revenue']==160 and f['metrics']['revenueCagrPct']==26.49
assert f['metrics']['marginChangePp']==3.37
facts={}
for k,tags in SEC_TAGS.items():
 arr=[]
 for i,y in enumerate(range(2023,2026)):
  z={'form':'10-K','accn':f'0000000001-{str(y+1)[-2:]}-000001','end':f'{y}-12-31','filed':f'{y+1}-02-28','val':f['years'][i][k]}
  if k!='liabilities':z['start']=f'{y}-01-01'
  arr.append(z)
 facts[tags[0]]={'units':{'USD':arr}}
g=sec_financials(1,now,opener=lambda *a,**k:BytesIO(json.dumps({'cik':1,'facts':{'us-gaap':facts}}).encode()),agent='test')
assert g['metrics']==f['metrics']
rows=[{'code':'000001','market':'KR','name':'synthetic finance only','annualFinancials':f,'marketDaily':{'status':'ok','asOfDate':'2026-12-01','marketCapKRW':1600},'evidence':[]},{'code':'NEWS','market':'US','name':'news only','evidence':[{'title':'positive headline'}]*100}]
r=screen(rows,now.isoformat());assert len(r['items'])==1 and r['items'][0]['code']=='000001' and r['items'][0]['valuationObservation']['marketCapToAnnualSales']==10 and r['recommendations']==[]
assert screen([rows[1]],now.isoformat())['items']==[]
print('PASS V391: DART/SEC synthetic annual facts, deterministic ratios, news-only excluded, no recommendation')
