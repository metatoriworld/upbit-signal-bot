import json,time,datetime,urllib.request,urllib.parse,urllib.error,os,threading,math
request_lock=threading.Lock()
next_request=0.0
BASE="https://api.upbit.com/v1"
def get(path,retries=3):
 global next_request
 for attempt in range(retries):
  try:
   with request_lock:
    time.sleep(max(0,next_request-time.monotonic()))
    next_request=time.monotonic()+0.16
   req=urllib.request.Request(BASE+path,headers={"User-Agent":"TurtleScanner/1.0","Accept":"application/json"})
   with urllib.request.urlopen(req,timeout=9) as resp:return json.load(resp)
  except urllib.error.HTTPError as e:
   if e.code==418:
    with request_lock:next_request=max(next_request,time.monotonic()+60)
    raise
   if e.code not in (429,500,502,503,504) or attempt==retries-1:raise
   with request_lock:next_request=max(next_request,time.monotonic()+2**(attempt+1))
  except Exception:
   if attempt==retries-1:raise
   time.sleep(2**attempt)
def atr(c):
 tr=[max(x['high_price']-x['low_price'],abs(x['high_price']-c[i+1]['trade_price']),abs(x['low_price']-c[i+1]['trade_price'])) for i,x in enumerate(c[:-1])][::-1]
 if len(tr)<20:return None
 n=sum(tr[:20])/20
 for v in tr[20:]:n=(19*n+v)/20
 return n
def strategy_levels(prior, today):
 # Actual completed daily candles, newest first; never use the live candle.
 if not prior or prior[0]["candle_date_time_utc"][:10] != (datetime.date.fromisoformat(today)-datetime.timedelta(days=1)).isoformat():
  return {}
 closes=[float(x["trade_price"]) for x in reversed(prior)]
 if any(not (0<x<float("inf")) for x in closes):return {}
 out={}
 if len(closes)>=16:
  changes=[b-a for a,b in zip(closes,closes[1:])]
  gain=sum(max(x,0) for x in changes[:14])/14
  loss=sum(max(-x,0) for x in changes[:14])/14
  def value(g,l):return 50.0 if g==0 and l==0 else 100.0 if l==0 else 100-100/(1+g/l)
  prev=value(gain,loss);cur=prev
  for delta in changes[14:]:
   prev=cur
   gain=(13*gain+max(delta,0))/14
   loss=(13*loss+max(-delta,0))/14
   cur=value(gain,loss)
  out.update(rsi14=cur,rsi14_prev=prev)
 if len(closes)>=21:
  out.update(ma5=sum(closes[-5:])/5,ma20=sum(closes[-20:])/20,ma5_prev=sum(closes[-6:-1])/5,ma20_prev=sum(closes[-21:-1])/20)
 if len(closes)>=20:
  mean=sum(closes[-20:])/20
  sd=(sum((x-mean)**2 for x in closes[-20:])/20)**0.5
  out.update(bb_upper=mean+2*sd,bb_lower=mean-2*sd,bb_mid=mean)
 high=float(prior[0]["high_price"]);low=float(prior[0]["low_price"])
 if high>=low>0:out["prev_range"]=high-low
 return out
markets=[m for m in get("/market/all?is_details=false") if m["market"].startswith("KRW-")]
prices={}
for start in range(0,len(markets),70):
 for t in get("/ticker?markets="+urllib.parse.quote(",".join(m["market"] for m in markets[start:start+70]),safe=",-")):prices[t["market"]]=t
 time.sleep(.3)
today=datetime.datetime.now(datetime.timezone.utc).date().isoformat()
print("Starting market baseline scan for UTC trading day", today, "markets", len(markets), flush=True)
results=[];errors=[]
from concurrent.futures import ThreadPoolExecutor,as_completed
def scan_one(m):
 try:
  c=get("/candles/days?"+urllib.parse.urlencode({"market":m["market"],"count":200,"to":today+"T00:00:00Z"}))
  prior=sorted((x for x in c if x["candle_date_time_utc"][:10]<today),key=lambda x:x["candle_date_time_utc"],reverse=True)
  # Reject gaps rather than inventing candles or using stale references.
  contiguous=[]
  for i,x in enumerate(prior):
   if x["candle_date_time_utc"][:10]!=(datetime.date.fromisoformat(today)-datetime.timedelta(days=i+1)).isoformat():break
   vals=[float(x[k]) for k in ("high_price","low_price","trade_price","opening_price")]
   if not all(math.isfinite(v) and v>0 for v in vals) or not vals[1]<=min(vals[2:])<=max(vals[2:])<=vals[0]:break
   contiguous.append(x)
  prior=contiguous
  if len(prior)<5:return None
  high=max(x["high_price"] for x in prior[:55]) if len(prior)>=55 else None
  high5=max(x["high_price"] for x in prior[:5])
  high20=max(x["high_price"] for x in prior[:20]) if len(prior)>=20 else None
  low5=min(x["low_price"] for x in prior[:5])
  low55=min(x["low_price"] for x in prior[:55]) if len(prior)>=55 else None
  low10=min(x["low_price"] for x in prior[:10]) if len(prior)>=10 else None
  low20=min(x["low_price"] for x in prior[:20]) if len(prior)>=20 else None
  ticker=prices.get(m["market"])
  if not ticker:return None
  price=ticker["trade_price"]
  if not price:return None
  distance=(high-price)/high*100 if high else None
  return {"baseline_day":today,"completed_days":len(prior),"strategies":strategy_levels(prior,today),"name":m["korean_name"],"market":m["market"],"price":price,"liveAt":ticker.get("trade_timestamp",0),"changeRate":ticker.get("signed_change_rate",0)*100,"changePrice":ticker.get("signed_change_price",0),"volume24":ticker.get("acc_trade_price_24h",0),"high":high,"high20":high20,"high5":high5,"low5":low5,"low55":low55,"low10":low10,"low20":low20,"n":atr(prior) if len(prior)>=21 else None,"dist":round(distance,4) if distance is not None else None,"state":"break" if high and price>high else "near" if distance is not None and 0<=distance<=3 else "wait"}
 except Exception as e:
  return ("error",m["market"]+": "+str(e))
with ThreadPoolExecutor(max_workers=4) as pool:
 for future in as_completed([pool.submit(scan_one,m) for m in markets]):
  value=future.result()
  if isinstance(value,dict):results.append(value)
  elif isinstance(value,tuple):errors.append(value[1])
if len(results)<max(5,int(len(markets)*0.85)):raise RuntimeError("Too few results, refusing to overwrite valid data: "+str(errors[:5]))
if any("high5" not in x or not isinstance(x["high5"],(int,float)) or x["high5"]<=0 for x in results):
 raise RuntimeError("5-day breakout reference missing; refusing to publish")
if datetime.datetime.now(datetime.timezone.utc).date().isoformat()!=today:raise RuntimeError("Daily boundary crossed; retry next scan")
with open("data.json","w",encoding="utf-8") as f:json.dump({"updated_at":datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=9))).isoformat(),"levels_day":today,"atr_method":"wilder20","strategy_version":1,"baseline_version":2,"count":len(markets),"markets":[{"market":m["market"],"name":m["korean_name"],"price":prices.get(m["market"],{}).get("trade_price"),"liveAt":prices.get(m["market"],{}).get("trade_timestamp"),"changeRate":prices.get(m["market"],{}).get("signed_change_rate",0)*100} for m in markets],"results":results,"errors":len(errors),"missing":[m["market"] for m in markets if m["market"] not in {x["market"] for x in results}]},f,ensure_ascii=False,separators=(",",":"))
print("Scanned",len(results),"of",len(markets),"errors",len(errors),"baseline day",today,flush=True)
if errors:print("Sample scan failures:",errors[:10],flush=True)
