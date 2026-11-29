"""24/7 public-market Turtle alert worker. No exchange trading keys or orders."""
import datetime as dt
import json
import math
import os
import sqlite3
import threading
import time
import urllib.request
import urllib.parse
import sys
import uuid
import re

BASE = "https://api.upbit.com/v1"
KST = dt.timezone(dt.timedelta(hours=9))
def day():
    return dt.datetime.now(dt.timezone.utc).date().isoformat()
def clock():
    return dt.datetime.now(KST).strftime("%Y-%m-%d %H:%M:%S")
def fmt(x):
    return f"{x:,.8f}".rstrip("0").rstrip(".") if x is not None else "-"
def request(url, data=None, timeout=12):
    req = urllib.request.Request(url, data=None if data is None else json.dumps(data).encode(), headers={"User-Agent":"TurtleAlerts/1.0","Content-Type":"application/json","Accept":"application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.load(r)
def up(path):
    return request(BASE + path)
def levels(candles, current_day):
    prior = [x for x in candles if x["candle_date_time_utc"][:10] < current_day]
    if len(prior) < 55:
        return None
    n = sum(max(x["high_price"]-x["low_price"], abs(x["high_price"]-prior[i+1]["trade_price"]), abs(x["low_price"]-prior[i+1]["trade_price"])) for i,x in enumerate(prior[:20]))/20
    return {"high":max(x["high_price"] for x in prior[:55]),"low":min(x["low_price"] for x in prior[:20]),"n":n,"day":current_day}
def trailing(previous, initial, low):
    return max(previous, initial, low)
def crossed(price, high):
    return price > high

if "--self-test" in sys.argv:
    cs = [{"candle_date_time_utc":(dt.date(2026,11,28)-dt.timedelta(days=i)).isoformat()+"T00:00:00","high_price":999 if i==0 else 50,"low_price":30,"trade_price":40} for i in range(60)]
    l = levels(cs,"2026-11-28")
    assert l == {"high":50,"low":30,"n":20,"day":"2026-11-28"}
    assert crossed(51,50) and not crossed(50,50)
    assert trailing(40,40,30)==40 and trailing(40,40,45)==45 and trailing(45,40,35)==45
    print("Strategy self-tests passed.")
    sys.exit(0)

_tokens=set(re.findall(r"(?<![0-9])[0-9]{5,}:[A-Za-z0-9_-]{30,}(?![A-Za-z0-9_-])",os.environ.get("TELEGRAM_BOT_TOKEN","")))
if len(_tokens)!=1:
    sys.exit("Set one complete TELEGRAM_BOT_TOKEN privately in server environment.")
TOKEN=_tokens.pop()
def tg(method, payload):
    try:
        r=request("https://api.telegram.org/bot"+TOKEN+"/"+method,payload,timeout=40)
        if not r.get("ok"):
            raise RuntimeError("Telegram rejected request")
        return r["result"]
    except Exception:
        # Never include token-bearing URL in logs.
        raise RuntimeError("Telegram request failed") from None

if "--chat-id" in sys.argv:
    for u in tg("getUpdates",{"timeout":0}):
        m=u.get("message",{})
        if m.get("chat",{}).get("type")=="private":
            print("Private chat ID:",m["chat"]["id"])
    sys.exit(0)
try:
    OWNER=int(os.environ["TELEGRAM_CHAT_ID"])
    if OWNER <= 0: raise ValueError()
except (KeyError,ValueError):
    sys.exit("Set TELEGRAM_CHAT_ID to your own positive private chat ID.")
import websocket
DB=os.environ.get("TURTLE_DB","state/turtle.sqlite3")
os.makedirs(os.path.dirname(os.path.abspath(DB)),exist_ok=True)
db=sqlite3.connect(DB,check_same_thread=False)
lock=threading.RLock()
db.executescript("""
CREATE TABLE IF NOT EXISTS positions(market TEXT PRIMARY KEY, entry REAL NOT NULL, initial REAL NOT NULL, stop REAL NOT NULL, warned REAL, created TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS signals(market TEXT PRIMARY KEY, level REAL NOT NULL, day TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS outbox(id INTEGER PRIMARY KEY AUTOINCREMENT, body TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS history(id INTEGER PRIMARY KEY AUTOINCREMENT, market TEXT, entry REAL, exit_price REAL, closed TEXT);
""")
db.commit()
L={}
P={}
NAMES={}
connected=False

def enqueue(msg):
    db.execute("INSERT INTO outbox(body) VALUES (?)",(msg,))
def sender():
    while True:
        with lock:
            row=db.execute("SELECT id,body FROM outbox ORDER BY id LIMIT 1").fetchone()
        if not row:
            time.sleep(.3)
            continue
        try:
            tg("sendMessage",{"chat_id":OWNER,"text":row[1]})
            with lock,db:
                db.execute("DELETE FROM outbox WHERE id=?",(row[0],))
            time.sleep(1.1)
        except Exception:
            print("Telegram send failed; retrying.",flush=True)
            time.sleep(10)

def evaluate(m,p,source="체결"):
    with lock,db:
        P[m]=p
        l=L.get(m)
        if l and l["day"]==day() and crossed(p,l["high"]):
            old=db.execute("SELECT level,day FROM signals WHERE market=?",(m,)).fetchone()
            if not old or old[1]!=l["day"]:
                enqueue(f"🐢 55일 신고가 돌파 감지\n{NAMES.get(m,m)} ({m})\n감지 가격: {fmt(p)}원\n55일 기준: {fmt(l['high'])}원\nATR(20): {fmt(l['n'])}원\n예상 초기 손절: {fmt(p-2*l['n'])}원\n20일 최저: {fmt(l['low'])}원\n시각: {clock()}\n{source} 기준 / 실제 주문 없음")
                db.execute("INSERT OR REPLACE INTO signals VALUES (?,?,?)",(m,l["high"],l["day"]))
        pos=db.execute("SELECT stop,warned FROM positions WHERE market=?",(m,)).fetchone()
        if pos and p<=pos[0] and pos[1] is None:
            enqueue(f"🔴 청산 기준 도달\n{m}\n현재가: {fmt(p)}원\n청산 기준: {fmt(pos[0])}원\n시각: {clock()}\n직접 매도 후 /종료 {m[4:]}\n자동 주문 없음")
            db.execute("UPDATE positions SET warned=? WHERE market=?",(pos[0],m))
        # One alert per continuous breach; rearm only after recovery.
        elif pos and p>pos[0] and pos[1] is not None:
            db.execute("UPDATE positions SET warned=NULL WHERE market=?",(m,))

def refresh():
    global NAMES
    while True:
        target=day()
        try:
            markets={m["market"]:m["korean_name"] for m in up("/market/all?is_details=false") if m["market"].startswith("KRW-")}
            with lock:
                NAMES=markets
            for m in markets:
                if day()!=target:
                    break
                with lock:
                    if L.get(m,{}).get("day")==target:
                        continue
                try:
                    candles=up("/candles/days?market="+urllib.parse.quote(m)+"&count=80")
                    l=levels(candles,target)
                    if l:
                        with lock,db:
                            L[m]=l
                            pos=db.execute("SELECT initial,stop FROM positions WHERE market=?",(m,)).fetchone()
                            if pos:
                                stop=trailing(pos[1],pos[0],l["low"])
                                if stop>pos[1]:
                                    db.execute("UPDATE positions SET stop=?,warned=NULL WHERE market=?",(stop,m))
                                    enqueue(f"🟡 청산가 상향\n{m}\n{fmt(pos[1])} → {fmt(stop)}원\n시각: {clock()}")
                            p=P.get(m)
                        if p is not None:
                            evaluate(m,p,"기준 갱신 시 마지막 수신가")
                except Exception:
                    print("Candle refresh failed:",m,flush=True)
                time.sleep(.18)
            print("Daily levels ready:",sum(x["day"]==target for x in L.values()),flush=True)
        except Exception:
            print("Market refresh failed",flush=True)
        time.sleep(60)

def market_code(s):
    s=s.upper()
    return s if s.startswith("KRW-") else "KRW-"+s
def command(msg):
    parts=msg.strip().split()
    if not parts:
        return
    cmd=parts[0].split("@")[0].lower()
    with lock,db:
        if cmd in ("/start","/help","/도움"):
            enqueue("🐢 터틀 감시봇\n/매수 BTC 60000 — 실제 매수가 등록\n/종료 BTC [실제 매도가] — 보유 감시 종료\n/보유 — 등록 종목과 청산가\n/상태 — 연결 및 분석 상태\n영문 /buy /close /positions /status 도 지원\n실제 거래 주문은 실행하지 않습니다.")
        elif cmd in ("/매수","/buy"):
            if len(parts)!=3:
                enqueue("사용법: /매수 BTC 60000");return
            m=market_code(parts[1])
            try:
                entry=float(parts[2].replace(",",""))
                if not math.isfinite(entry) or entry<=0:raise ValueError()
            except ValueError:
                enqueue("매수가는 양수로 입력하세요.");return
            l=L.get(m)
            if not l or l["day"]!=day() or l["n"]<=0:
                enqueue("해당 종목의 오늘 분석값이 아직 없습니다. 잠시 후 다시 등록하세요.");return
            if db.execute("SELECT 1 FROM positions WHERE market=?",(m,)).fetchone():
                enqueue("이미 등록된 종목입니다. 중복 매수 등록을 막았습니다.");return
            initial=entry-2*l["n"]
            stop=trailing(initial,initial,l["low"])
            db.execute("INSERT INTO positions VALUES (?,?,?,?,NULL,?)",(m,entry,initial,stop,clock()))
            enqueue(f"✅ 매수 등록\n{m}\n실제 매수가: {fmt(entry)}원\nATR(20): {fmt(l['n'])}원\n초기 손절가: {fmt(initial)}원\n20일 최저가: {fmt(l['low'])}원\n적용 청산가: {fmt(stop)}원\n실제 거래 주문 없음")
            if m in P:evaluate(m,P[m],"등록 시 마지막 수신가")
        elif cmd in ("/종료","/close"):
            if len(parts) not in (2,3):
                enqueue("사용법: /종료 BTC [실제 매도가]");return
            m=market_code(parts[1])
            pos=db.execute("SELECT entry FROM positions WHERE market=?",(m,)).fetchone()
            if not pos:
                enqueue("등록된 보유 종목이 아닙니다.");return
            exitp=None
            if len(parts)==3:
                try:
                    exitp=float(parts[2].replace(",",""))
                    if not math.isfinite(exitp) or exitp<=0:raise ValueError()
                except ValueError:
                    enqueue("매도가는 양수로 입력하세요.");return
            db.execute("INSERT INTO history(market,entry,exit_price,closed) VALUES (?,?,?,?)",(m,pos[0],exitp,clock()))
            db.execute("DELETE FROM positions WHERE market=?",(m,))
            enqueue(f"✅ {m} 보유 감시 종료. 신고가 감시는 유지됩니다.")
        elif cmd in ("/보유","/positions"):
            rows=db.execute("SELECT market,entry,stop FROM positions ORDER BY market").fetchall()
            if not rows:enqueue("등록된 보유 종목이 없습니다.")
            for m,e,s in rows:
                enqueue(f"{m}\n매수가 {fmt(e)}원 / 현재가 {fmt(P.get(m))}원\n청산 기준 {fmt(s)}원")
        elif cmd in ("/상태","/status"):
            enqueue(f"감시 상태: {'연결' if connected else '재연결 대기'}\n원화마켓: {len(NAMES)}\n오늘 기준 계산: {sum(l['day']==day() for l in L.values())}\n{clock()}")
        else:
            enqueue("명령어를 확인하려면 /도움 을 입력하세요.")

def commands():
    while True:
        try:
            with lock:
                r=db.execute("SELECT value FROM meta WHERE key='offset'").fetchone()
            updates=tg("getUpdates",{"offset":int(r[0]) if r else 0,"timeout":25,"allowed_updates":["message"]})
            for u in updates:
                m=u.get("message",{})
                with lock:
                    if m.get("chat",{}).get("id")==OWNER and m.get("chat",{}).get("type")=="private" and isinstance(m.get("text"),str):
                        command(m["text"])
                    with db:
                        db.execute("INSERT OR REPLACE INTO meta VALUES ('offset',?)",(str(u["update_id"]+1),))
        except Exception:
            print("Telegram polling failed; retrying.",flush=True)
            time.sleep(5)

def stream():
    global connected
    while True:
        ws=None
        try:
            with lock: codes=sorted(NAMES)
            if not codes:
                time.sleep(1);continue
            ws=websocket.create_connection("wss://api.upbit.com/websocket/v1",timeout=20)
            ws.send(json.dumps([{"ticket":str(uuid.uuid4())},{"type":"trade","codes":codes},{"format":"DEFAULT"}]))
            connected=True
            print("Upbit stream connected:",len(codes),flush=True)
            # Reconnect periodically so new listings are subscribed.
            start=time.monotonic()
            while time.monotonic()-start<900:
                try:
                    msg=json.loads(ws.recv())
                except websocket.WebSocketTimeoutException:
                    ws.ping();continue
                if "error" in msg:raise RuntimeError("Stream error")
                if msg.get("code") and "trade_price" in msg:
                    evaluate(msg["code"],float(msg["trade_price"]))
        except Exception:
            print("Upbit connection interrupted; retrying.",flush=True)
        finally:
            connected=False
            if ws:
                try:ws.close()
                except Exception:pass
        time.sleep(3)

if __name__=="__main__":
    for f in (sender,commands,refresh):
        threading.Thread(target=f,daemon=True).start()
    stream()
