import json,time,datetime,urllib.request,urllib.parse,os
BASE="https://api.upbit.com/v1"
def get(path,retries=2):
 for attempt in range(retries):
  try:
   req=urllib.request.Request(BASE+path,headers={"User-Agent":"TurtleScanner/1.0","Accept":"application/json"})
   with urllib.request.urlopen(req,timeout=9) as resp:return json.load(resp)
  except Exception as e:
   if attempt==retries-1:raise
   time.sleep(0.8*(attempt+1))
def atr(c):
 tr=[max(x['high_price']-x['low_price'],abs(x['high_price']-c[i+1]['trade_price']),abs(x['low_price']-c[i+1]['trade_price'])) for i,x in enumerate(c[:-1])][::-1]
 if len(tr)<20:return None
 n=sum(tr[:20])/20
 for v in tr[20:]:n=(19*n+v)/20
 return n
markets=[m for m in get("/market/all?is_details=false") if m["market"].startswith("KRW-")]
prices={}
for start in range(0,len(markets),70):
 for t in get("/ticker?markets="+urllib.parse.quote(",".join(m["market"] for m in markets[start:start+70]),safe=",-")):prices[t["market"]]=t
 time.sleep(.3)
today=datetime.datetime.now(datetime.timezone.utc).date().isoformat()
results=[];errors=[]
from concurrent.futures import ThreadPoolExecutor,as_completed
def scan_one(m):
 try:
  c=get("/candles/days?market="+m["market"]+"&count=200")
  prior=[x for x in c if x["candle_date_time_utc"][:10]<today]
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
  return {"name":m["korean_name"],"market":m["market"],"price":price,"liveAt":ticker.get("trade_timestamp",0),"changeRate":ticker.get("signed_change_rate",0)*100,"changePrice":ticker.get("signed_change_price",0),"volume24":ticker.get("acc_trade_price_24h",0),"high":high,"high20":high20,"high5":high5,"low5":low5,"low55":low55,"low10":low10,"low20":low20,"n":atr(prior) if len(prior)>=21 else None,"dist":round(distance,4) if distance is not None else None,"state":"break" if high and price>high else "near" if distance is not None and 0<=distance<=3 else "wait"}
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
with open("data.json","w",encoding="utf-8") as f:json.dump({"updated_at":datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=9))).isoformat(),"levels_day":today,"atr_method":"wilder20","count":len(markets),"results":results,"errors":len(errors)},f,ensure_ascii=False,separators=(",",":"))
print("Scanned",len(results),"of",len(markets),"errors",len(errors))
