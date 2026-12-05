import json,datetime as dt,time,urllib.request,urllib.parse,urllib.error,concurrent.futures,threading,math
END=dt.date(2026,12,5); START=END-dt.timedelta(days=365)
INITIAL=100000.; FEE=.0005; SLIP=.001; RISK=.01
lock=threading.Lock(); nxt=0.
def get(path):
 global nxt
 for i in range(4):
  try:
   with lock:
    time.sleep(max(0,nxt-time.monotonic())); nxt=time.monotonic()+.14
   req=urllib.request.Request('https://api.upbit.com/v1'+path,headers={'User-Agent':'TradeOneBacktest/1.0'})
   with urllib.request.urlopen(req,timeout=15) as r:return json.load(r)
  except Exception:
   if i==3:raise
   time.sleep(2**i)
def candles(m,to,count=200):
 return get('/candles/days?'+urllib.parse.urlencode({'market':m,'count':count,'to':str(to)+'T00:00:00Z'}))
def load(m):
 # Check for any candle before the cohort start, rather than counting recent bars.
 if candles(m,START,1):return None
 a=candles(m,END)
 if not a:return None
 earliest=dt.date.fromisoformat(a[-1]['candle_date_time_utc'][:10])
 if len(a)==200 and earliest>START:a+=candles(m,earliest)
 bars={dt.date.fromisoformat(x['candle_date_time_utc'][:10]):(float(x['opening_price']),float(x['high_price']),float(x['low_price']),float(x['trade_price'])) for x in a}
 bars={d:v for d,v in bars.items() if START<=d<END and all(math.isfinite(p) and p>0 for p in v) and v[2]<=min(v[0],v[3])<=max(v[0],v[3])<=v[1]}
 if not bars:return None
 return bars
def levels(b):
 out={};hist=[];atr=None;tr=[]
 for d,v in sorted(b.items()):
  if hist and d-hist[-1][0]!=dt.timedelta(days=1):hist=[];tr=[];atr=None
  if len(hist)>=55 and atr is not None:out[d]=(max(x[1][1] for x in hist[-55:]),min(x[1][2] for x in hist[-20:]),atr)
  if hist:
   prev=hist[-1][1][3];t=max(v[1]-v[2],abs(v[1]-prev),abs(v[2]-prev));tr.append(t)
   if len(tr)==20:atr=sum(tr)/20
   elif atr is not None:atr=(19*atr+t)/20
  hist.append((d,v))
 return out
def run(series):
 refs={m:levels(b) for m,b in series.items()};cash=INITIAL;held=None;trades=[];equity=[];signals=0;ambiguous=0;missing_held_days=0
 d=START
 while d<END:
  eligible=[m for m,b in series.items() if d in refs[m] and d in b and b[d][1]>refs[m][d][0]]
  signals+=len(eligible)
  if held:
   m,qty,cost,entry,stop,opened,last=held
   v=series[m].get(d)
   if not v:missing_held_days+=1
   else:
    if d in refs[m]:stop=max(stop,refs[m][d][1])
    if v[2]<=stop or v[0]<=stop:
     px=min(v[0],stop)*(1-SLIP);proceeds=qty*px*(1-FEE);cash+=proceeds;trades.append({'market':m,'entry_day':str(opened),'exit_day':str(d),'pnl':round(proceeds-cost,2),'reason':'stop'});held=None
    else:held=(m,qty,cost,entry,stop,opened,v[3])
  elif eligible:
   # Multiple same-day breakouts cannot be time-ordered with daily OHLC.
   if len(eligible)>1:ambiguous+=1
   m=sorted(eligible)[0];o,h,l,c=series[m][d];high,low,n=refs[m][d];entry=max(o,high)*(1+SLIP);stop=max(low,entry-2*n)
   if 0<stop<entry:
    loss=1-stop*(1-SLIP)*(1-FEE)/(entry*(1+FEE))
    budget=min(cash,cash*RISK/loss)
    if budget>=5000:
     qty=budget/(entry*(1+FEE));cash-=budget
     if l<=stop: # Conservative ambiguity: assume stop occurs after breakout.
      px=stop*(1-SLIP);proceeds=qty*px*(1-FEE);cash+=proceeds;trades.append({'market':m,'entry_day':str(d),'exit_day':str(d),'pnl':round(proceeds-budget,2),'reason':'same_day_stop'})
     else:held=(m,qty,budget,entry,stop,d,c)
  equity.append(cash+(held[1]*held[6]*(1-SLIP)*(1-FEE) if held else 0))
  d+=dt.timedelta(days=1)
 peak=INITIAL;mdd=0
 for e in equity:peak=max(peak,e);mdd=max(mdd,1-e/peak)
 final=equity[-1];wins=sum(t['pnl']>0 for t in trades)
 return {'initial_krw':INITIAL,'final_krw':round(final,2),'return_pct':round((final/INITIAL-1)*100,2),'max_drawdown_pct':round(mdd*100,2),'closed_trades':len(trades),'wins':wins,'win_rate_pct':round(100*wins/len(trades),2) if trades else None,'signal_days_market_count':signals,'ambiguous_multiple_signal_days':ambiguous,'missing_held_days':missing_held_days,'open_position':held[0] if held else None,'trades':trades}
markets=[x['market'] for x in get('/market/all?is_details=false') if x['market'].startswith('KRW-')]
series={};errors={}
with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
 jobs={pool.submit(load,m):m for m in markets}
 for f in concurrent.futures.as_completed(jobs):
  m=jobs[f]
  try:
   b=f.result()
   if b:series[m]=b
  except Exception as e:errors[m]=str(e)
result={'start':str(START),'end_exclusive':str(END),'universe_current_krw':len(markets),'new_coins':len(series),'eligible_coins':sum(bool(levels(b)) for b in series.values()),'errors':errors,'listing_proxy':'first available KRW daily candle; currently listed markets only; excludes delisted assets','assumptions':'single position, 55/20 ATR20 risk 1%, no pyramiding, daily OHLC conservative same-day stops, deterministic alphabetical tie-break, no same-day reentry','result':run(series)}
print(json.dumps(result,ensure_ascii=False,indent=2),flush=True)
with open('backtest-new-coins-result.json','w',encoding='utf-8') as f:json.dump(result,f,ensure_ascii=False,indent=2)
