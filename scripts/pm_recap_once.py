import sys, os, pathlib, requests
from datetime import datetime
from zoneinfo import ZoneInfo
def send(text, path, label):
    if datetime.now(ZoneInfo('America/New_York')).date().isoformat() != '2026-12-22' or os.environ['GITHUB_RUN_ATTEMPT'] != '1':
        raise RuntimeError('Expired one-off delivery')
    token, chat = [os.environ[k].strip() for k in ('TELEGRAM_BOT_TOKEN','TELEGRAM_CHAT_ID')]
    assert token and chat and text.strip() and len(text.encode('utf-16-le')) < 8000 and path.stat().st_size > 0
    for method in ('sendMessage','sendDocument'):
        payload = {'chat_id':chat}
        files = None
        if method == 'sendMessage':
            payload['text'] = text
        else:
            payload['caption'] = label
            files = {'document':(path.name,path.read_bytes(),'text/csv')}
        try:
            response = requests.post('https://api.telegram.org/bot'+token+'/'+method,data=payload,files=files,timeout=60)
            data = response.json()
        except Exception:
            raise RuntimeError('No confirmed response, check delivery before retry') from None
        if not (response.ok and data.get('ok') and data['result'].get('message_id')):
            raise RuntimeError(f'{method} failed HTTP {response.status_code}')
        print(method, 'accepted by Telegram', flush=True)
from scripts import realtime_premarket_scan as pm
import pandas as pd
import json, csv, math
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from datetime import timedelta

cuts = [datetime(2026,12,22,h,m,tzinfo=pm.US_EASTERN) for h,m in [(4,5),(7,0)]]
def observe(symbol):
    base = [dict(ticker=symbol,cut_kst=c.astimezone(pm.KST).strftime('%H:%M'),decision='NO_DATA') for c in cuts]
    try:
        t = pm.yf.Ticker(symbol)
        intra = t.history(period='1d',interval='5m',prepost=True,auto_adjust=True)
        if intra.empty or intra.index.tz is None:
            return base
        views = [pm.premarket_bars(intra.loc[intra.index<=c-timedelta(minutes=5)],c) for c in cuts]
        if all(v.empty for v in views):
            return base
        hist = t.history(period='1y',interval='1d',auto_adjust=True)
        hist = hist.loc[hist.index.date < cuts[0].date()]
        if hist.empty or hist.index[-1].date() != pm.last_close(cuts[0]):
            return base
        prev = float(hist.Close.iloc[-1])
        if not (0 < prev < math.inf):
            return base
        for rec,c,v in zip(base,cuts,views):
            if v.empty: continue
            price = float(v.Close.iloc[-1])
            volume = float(v.Volume.sum())
            vwap = float((((v.High+v.Low+v.Close)/3)*v.Volume).sum()/volume) if volume else price
            op = float(v.Open.iloc[0])
            m = dict(pm_asof_et=v.index[-1].isoformat(), pm_open=op, pm_high=float(v.High.max()),
                     pm_low=float(v.Low.min()), pm_close=price, pm_vwap=vwap, prev_close=prev,
                     prev_high=float(hist.High.iloc[-1]), gap_pct=(op/prev-1)*100, change_pct=(price/prev-1)*100,
                     market_cap=0,pm_volume_yf=volume,pm_volume_effective=volume,pm_volume_tv=0,
                     pm_volume_source='yfinance' if volume>0 else 'none')
            pm._apply_effective_volume_metrics(m)
            rec.update(m,decision='PRICE_ONLY',reason='no_confirmed_volume')
            if not volume: continue
            floor = pm._premarket_min_dollar_floor(c,dollar_floor_early=pm.DEFAULT_DOLLAR_FLOOR_EARLY,
                         dollar_floor_mid=pm.DEFAULT_DOLLAR_FLOOR_MID,dollar_floor_late=pm.DEFAULT_DOLLAR_FLOOR_LATE)
            if floor <= m['effective_dollar_volume'] < 3*floor:
                try:
                    shares=t.get_shares_full(start='2026-11-22',end='2026-12-22')
                    shares=shares[shares.index.date < c.date()]
                    m['market_cap']=float(shares.iloc[-1])*prev
                except Exception: pass
            bar = pd.DataFrame([dict(Open=op,High=m['pm_high'],Low=m['pm_low'],Close=price,Volume=volume)],
                               index=[pd.Timestamp(c.date(),tz=hist.index.tz)])
            cache[symbol] = (pd.concat([hist,bar]),m)
            rec['reason']='scan_error'
            result = pm._build_pm_scanner_row(symbol, pm.DEFAULT_BIAS_MODE, min_dollar_volume=floor,run_at_kst=c.astimezone(pm.KST))
            if result.get('ok'):
                rec.update(decision='WATCH',reason='historical_screen_pass')
            else:
                rec['reason']=result.get('skip_reason')
    except Exception as exc:
        for rec in base:
            if rec['decision']=='NO_DATA': rec['reason']=type(exc).__name__
    finally:
        cache.pop(symbol,None)
    return base

cache={}
def collect(i):
    pm.fetch_and_synthesize_daily=lambda s:cache[s]
    symbols=pm.build_scan_universe(universe_profile='default')['tickers']
    batch=pm.split_tickers_for_shard(symbols,6,i)
    with ThreadPoolExecutor(max_workers=8) as pool:
        records=[r for pair in pool.map(observe,batch) for r in pair]
    print('tickers',len(batch),'with prices',sum('pm_asof_et' in r for r in records))
    Path(f'part{i}.json').write_text(json.dumps([len(symbols),records],allow_nan=False))

def merge():
    parts=[json.loads(Path(f'inputs/part{i}.json').read_text()) for i in range(6)]
    size=parts[0][0]
    assert all(n==size for n,_ in parts) and size>0
    allrows=[r for _,rs in parts for r in rs]
    lines=['미국 12/22 장전 두 회차 복기 · 실시간 신호 아님','전일 종가 대비 장전 5분봉 기준입니다. 18시 회차는 첫 5분봉 마감으로 대체했습니다.','당시 거래량이 확인되지 않는 종목은 가격 비교에만 포함했습니다.']
    for c in cuts:
        key=c.astimezone(pm.KST).strftime('%H:%M')
        rows=[r for r in allrows if r['cut_kst']==key]
        assert len(rows)==size==len(set(r['ticker'] for r in rows))
        valid=[r for r in rows if 'pm_asof_et' in r]
        assert all(300<=(c-datetime.fromisoformat(r['pm_asof_et'])).total_seconds()<=1200 for r in valid)
        confirmed=[r for r in valid if r['pm_volume_yf']>0]
        matches=[r for r in confirmed if r['decision']=='WATCH']
        lines+=['',f'{key} 한국 · {c:%H:%M} 뉴욕',f'대상 {size:,} · 가격 확인 {len(valid):,} · 거래량 확인 {len(confirmed):,}']
        print(key,pm.Counter(r.get('reason') for r in rows).most_common(8))
        if not valid:
            lines+=['해당 시점의 시세 부족으로 판단 보류']
            continue
        lines += [f'장전 조건 통과 {len(matches)}개' if confirmed else '거래량 기반 순위 산출 불가']
        pool=matches or valid
        if not matches: lines+=['아래는 가격 변동 참고용이며 유동성 검증을 통과한 후보가 아닙니다.']
        for direction,sign in [('상승',1),('하락',-1)]:
            top=sorted((r for r in pool if sign*r['change_pct']>0 and r['prev_close']>=5),key=lambda r:-sign*r['change_pct'])[:5]
            lines+=[direction+' (전일 $5 이상)  '+(', '.join(f"{r['ticker']} {r['change_pct']:+.2f}%" for r in top) or '해당 없음')]
    report='\n'.join(lines)
    print(report)
    assert any('pm_asof_et' in r for r in allrows)
    path=Path('premarket_20261222_KST_1805_2100.csv')
    with path.open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(dict.fromkeys(k for r in allrows for k in r)))
        w.writeheader()
        w.writerows(allrows)
    send(report,path,'미국 12/22 장전 복기 • PRICE_ONLY 가격 참고 / WATCH 조건 통과 / NO_DATA 시세 부족')
if __name__=='__main__':
    collect(int(sys.argv[1])) if len(sys.argv)>1 else merge()
