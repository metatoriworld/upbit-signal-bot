"""Scheduled Telegram alert bot. Public market data only; never places orders."""
import base64, datetime as dt, hashlib, json, math, os, pathlib, sys, urllib.parse, urllib.request, time, re
KST=dt.timezone(dt.timedelta(hours=9))
def day(): return dt.datetime.now(dt.timezone.utc).date().isoformat()
def clock(): return dt.datetime.now(KST).strftime("%Y-%m-%d %H:%M:%S")
def fmt(x): return "-" if x is None else f"{x:,.8f}".rstrip("0").rstrip(".")
def threshold(initial, prior, low): return max(initial, prior, low)
def request(url, payload=None):
    req=urllib.request.Request(url,data=None if payload is None else json.dumps(payload).encode(),headers={"Content-Type":"application/json","Accept":"application/json","User-Agent":"TurtleScheduled/1.0"})
    with urllib.request.urlopen(req,timeout=15) as r: return json.load(r)
def market(s):
    s=s.upper()
    return s if s.startswith("KRW-") else "KRW-"+s
def number(s):
    v=float(s.replace(",",""))
    if not math.isfinite(v) or v<=0: raise ValueError()
    return v
def ticker(codes):
    result={}
    for i in range(0,len(codes),70):
        try:
            url="https://api.upbit.com/v1/ticker?markets="+urllib.parse.quote(",".join(codes[i:i+70]),safe=",-")
            for row in request(url): result[row["market"]]=float(row["trade_price"])
        except Exception:
            print("Upbit ticker batch unavailable; missing prices will be skipped.")
        time.sleep(.2)
    return result
def evaluate(state, levels, prices, today, send):
    for m,pos in state["positions"].items():
        l=levels.get(m)
        if l:
            new=threshold(pos["initial"],pos["stop"],l["low20"])
            if new>pos["stop"]:
                send(f"🟡 청산 기준 상향\n{m}\n{fmt(pos['stop'])} → {fmt(new)}원")
                pos["stop"]=new
        p=prices.get(m)
        if p is not None and p<=pos["stop"] and not pos.get("warned"):
            send(f"🔴 청산 신호\n{m}\n매수가: {fmt(pos['entry'])}원\n감지 가격: {fmt(p)}원\n청산 기준: {fmt(pos['stop'])}원\n수익률: {(p/pos['entry']-1)*100:+.2f}% (수수료 제외)\n{clock()}\n직접 매도 후 /종료 {m[4:]}\n자동 주문 없음")
            pos["warned"]=True
    state["signals"]={m:d for m,d in state["signals"].items() if d==today}
    for m,l in levels.items():
        p=prices.get(m)
        if p is not None and p>l["high"] and state["signals"].get(m)!=today:
            send(f"🐢 55일 신고가 돌파\n{l['name']} ({m})\n감지 가격: {fmt(p)}원\n55일 최고가: {fmt(l['high'])}원\nATR(20): {fmt(l['n'])}원\n예상 초기 손절가: {fmt(p-2*l['n'])}원\n{clock()}\n주기 조회 기준 / 실제 주문 없음")
            state["signals"][m]=today
def command(text,state,levels,prices,send):
    a=text.split()
    if not a:return
    cmd=a[0].split("@")[0].lower()
    if cmd in ("/start","/도움","/help"):
        send("🐢 터틀 알림기\n/매수 O 1691 — 실제 매수가 등록\n/보유 — 보유 종목 확인\n/종료 O — 추적 종료\n/상태 — 분석 상태\n5분 예약 실행 (지연 가능). 실제 주문 없음.")
    elif cmd in ("/매수","/buy"):
        if len(a)!=3:send("사용법: /매수 O 1691");return
        m=market(a[1])
        try:e=number(a[2])
        except ValueError:send("매수가는 양수로 입력하세요.");return
        if m in state["positions"]:send("이미 등록된 종목입니다.");return
        l=levels.get(m)
        if not l or l["n"]<=0:send("오늘의 분석 기준이 없습니다. 다음 실행 후 다시 등록하세요.");return
        initial=e-2*l["n"]
        stop=threshold(initial,initial,l["low20"])
        state["positions"][m]={"entry":e,"initial":initial,"stop":stop,"warned":False}
        send(f"✅ 매수 등록\n{m}\n매수가: {fmt(e)}원\nATR: {fmt(l['n'])}원\n초기 손절: {fmt(initial)}원\n청산 기준: {fmt(stop)}원\n실제 주문 없음")
    elif cmd in ("/종료","/close"):
        if len(a)!=2:send("사용법: /종료 O");return
        m=market(a[1])
        if m not in state["positions"]:send("등록되지 않은 종목입니다.");return
        del state["positions"][m]
        send(f"✅ {m} 추적 종료. 신고가 감시는 유지됩니다.")
    elif cmd in ("/보유","/positions"):
        if not state["positions"]:send("등록된 보유 종목 없음")
        for m,p in state["positions"].items():
            send(f"{m}\n매수가: {fmt(p['entry'])}원\n현재가: {fmt(prices.get(m))}원\n청산 기준: {fmt(p['stop'])}원")
    elif cmd in ("/상태","/status"):
        send(f"분석 기준: {len(levels)}종목\n가격 조회: {len(prices)}종목\n등록: {len(state['positions'])}종목\n{clock()}\n주기 감시 / 실시간 아님")
    else:send("명령어: /도움")
def fresh_state():return {"offset":0,"positions":{},"signals":{}}
def main():
    from cryptography.fernet import Fernet
    candidates=set(re.findall(r"(?<![0-9])[0-9]{5,}:[A-Za-z0-9_-]{30,}(?![A-Za-z0-9_-])",os.environ.get("TELEGRAM_BOT_TOKEN","")))
    if len(candidates)!=1:raise RuntimeError("No unique complete Telegram bot token found.")
    token=candidates.pop()
    owner=int(os.environ.get("TELEGRAM_CHAT_ID","0"))
    if not token or owner<=0:raise RuntimeError("Configure both private Telegram secrets.")
    cipher=Fernet(base64.urlsafe_b64encode(hashlib.sha256(("turtle-state-v1:"+token).encode()).digest()))
    path=pathlib.Path(".alert-cache/state.enc")
    if path.exists():
        state=json.loads(cipher.decrypt(path.read_bytes()))
    elif os.environ.get("INITIALIZE")=="true":
        state=fresh_state()
    else:
        raise RuntimeError("State unavailable; use manual initialization only if no positions need recovery.")
    before=json.dumps(state,sort_keys=True)
    def tg(method,payload):
        try:
            r=request("https://api.telegram.org/bot"+token+"/"+method,payload)
            if not r.get("ok"):raise ValueError()
            return r["result"]
        except Exception:raise RuntimeError("Telegram request failed") from None
    def send(message):
        tg("sendMessage",{"chat_id":owner,"text":message})
        time.sleep(1.05)
    snapshot=json.loads(pathlib.Path("data.json").read_text())
    today=day()
    rows=snapshot.get("results",[])
    levels={r["market"]:r for r in rows} if snapshot.get("levels_day")==today else {}
    prices=ticker(sorted(set(r["market"] for r in rows)|set(state["positions"])))
    if not path.exists():
        send("✅ 터틀 주기 감시 시작. /도움 또는 /상태 를 입력하세요. 5분 예약이며 실제 실행은 지연될 수 있습니다.")
    updates=tg("getUpdates",{"offset":state["offset"],"timeout":0,"allowed_updates":["message"]})
    for u in updates:
        msg=u.get("message",{})
        if msg.get("chat",{}).get("id")==owner and msg.get("chat",{}).get("type")=="private" and isinstance(msg.get("text"),str):
            command(msg["text"],state,levels,prices,send)
        state["offset"]=max(state["offset"],u["update_id"]+1)
    evaluate(state,levels,prices,today,send)
    changed=not path.exists() or before!=json.dumps(state,sort_keys=True)
    if changed:
        path.parent.mkdir(parents=True,exist_ok=True)
        path.write_bytes(cipher.encrypt(json.dumps(state).encode()))
    with open(os.environ["GITHUB_OUTPUT"],"a") as f:f.write("changed="+str(changed).lower()+"\n")
    print("Scheduled check finished.")
if __name__=="__main__":
    if "--self-test" in sys.argv:
        s=fresh_state(); out=[]; l={"KRW-O":{"name":"O","high":1690,"low20":567,"n":114.05}}
        evaluate(s,l,{"KRW-O":1218},"2026-11-29",out.append);assert not out
        evaluate(s,l,{"KRW-O":1691},"2026-11-29",out.append);assert len(out)==1
        evaluate(s,l,{"KRW-O":1700},"2026-11-29",out.append);assert len(out)==1
        command("/매수 O 1691",s,l,{},out.append)
        assert abs(s["positions"]["KRW-O"]["stop"]-1462.9)<1e-8
        l["KRW-O"]["low20"]=1500
        evaluate(s,l,{"KRW-O":1490},"2026-11-29",out.append)
        assert s["positions"]["KRW-O"]["stop"]==1500 and s["positions"]["KRW-O"]["warned"]
        l["KRW-O"]["low20"]=1300
        evaluate(s,l,{"KRW-O":1600},"2026-11-29",out.append)
        assert s["positions"]["KRW-O"]["stop"]==1500
        command("/종료 O",s,l,{},out.append);assert not s["positions"]
        print("Scheduled strategy self-test passed.")
    else:
        try:main()
        except Exception as e:
            print("Scheduled check failed:",str(e) if isinstance(e,RuntimeError) else type(e).__name__)
            sys.exit(1)
