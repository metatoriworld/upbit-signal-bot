"""Scheduled Turtle alerts. Public market data only; no exchange orders."""
import os
import re
import sys
import time

from alert_state import StateStore, fresh_state
from turtle_market import APIError, Upbit, clock, fmt, positive, request, trading_day


def threshold(initial, prior, low):
    return max(initial, prior, low)


def market(symbol):
    symbol = symbol.upper()
    return symbol if symbol.startswith("KRW-") else "KRW-" + symbol


def token_from_env():
    candidates = set(re.findall(r"(?<![0-9])[0-9]{5,}:[A-Za-z0-9_-]{30,}(?![A-Za-z0-9_-])",
                                os.environ.get("TELEGRAM_BOT_TOKEN", "")))
    if len(candidates) != 1:
        raise RuntimeError("TELEGRAM_BOT_TOKEN: copy one complete current BotFather token into the secret.")
    return candidates.pop()


class Telegram:
    def __init__(self, token, owner):
        self.token, self.owner = token, owner

    def api(self, method, payload=None):
        try:
            result = request("https://api.telegram.org/bot" + self.token + "/" + method,
                             payload or {}, service="Telegram " + method)
        except APIError as error:
            if error.status in (401, 404):
                raise RuntimeError("Telegram authentication failed (401/404). Replace TELEGRAM_BOT_TOKEN with the current BotFather token.") from None
            if error.status == 409:
                raise RuntimeError("Telegram 409: stop the other worker/webhook using this bot.") from None
            raise
        if not result.get("ok"):
            raise RuntimeError("Telegram rejected " + method)
        return result["result"]

    def check(self):
        self.api("getMe")
        chat = self.api("getChat", {"chat_id": self.owner})
        if chat.get("id") != self.owner or chat.get("type") != "private":
            raise RuntimeError("TELEGRAM_CHAT_ID must identify the owner's private chat.")
        if self.api("getWebhookInfo").get("url"):
            raise RuntimeError("This bot has an active webhook. Stop it before running the scheduled worker.")

    def send(self, body):
        self.api("sendMessage", {"chat_id": self.owner, "text": body})
        time.sleep(1.1)


def label(market_code, levels, position=None):
    name = levels.get(market_code, {}).get("name") or (position or {}).get("name", market_code[4:])
    return f"{name} ({market_code})"


def evaluate(state, levels, prices, today, send, detected=None, entries=True):
    stamp = detected or clock()
    current = {m: level for m, level in levels.items() if level.get("day") == today}
    for m, pos in state["positions"].items():
        level = current.get(m)
        if level:
            new = threshold(pos["initial"], pos["stop"], level["low20"])
            if new > pos["stop"]:
                send(f"🟡 청산 기준 상향\n{label(m, levels, pos)}\n{fmt(pos['stop'])} → {fmt(new)}원\n갱신 감지: {stamp}")
            pos["stop"] = new
            pos["levels_day"] = today
        price = prices.get(m)
        if price is not None and price <= pos["stop"] and not pos.get("warned"):
            send(f"🔴 청산 신호\n{label(m, levels, pos)}\n실제 매수가: {fmt(pos['entry'])}원\n"
                 f"현재 가격: {fmt(price)}원\n청산 기준가: {fmt(pos['stop'])}원\n"
                 f"현재 수익률: {(price / pos['entry'] - 1) * 100:+.2f}% (수수료 제외)\n"
                 f"청산 감지 시각: {stamp}\n직접 매도 후 /종료 {m[4:]}\n자동 주문 없음")
            pos["warned"] = True
    if not entries:
        return
    state["signals"] = {m: d for m, d in state["signals"].items() if d == today}
    for m, level in current.items():
        price = prices.get(m)
        if price is not None and price > level["high"] and state["signals"].get(m) != today:
            send(f"🐢 55일 최고가 돌파\n{label(m, levels)}\n현재 가격: {fmt(price)}원\n"
                 f"직전 55일 최고가: {fmt(level['high'])}원\nATR(20·Wilder): {fmt(level['n'])}원\n"
                 f"예상 초기 손절가: {fmt(price - 2 * level['n'])}원\n돌파 감지 시각: {stamp}\n"
                 "주기 조회로 발견한 시각이며 최초 돌파 시각과 다를 수 있습니다.\n자동 주문 없음")
            state["signals"][m] = today


def command(text, state, levels, prices, send, today=None):
    args = text.split()
    if not args:
        return
    today = today or trading_day()
    cmd = args[0].split("@")[0].lower()
    if cmd in ("/start", "/도움", "/help"):
        send("🐢 터틀 트레이딩 알림기\n전체 KRW 마켓 · 55일 돌파 · ATR(20)\n"
             "/매수 BTC 100000000 — 실제 매수 등록\n/보유 — 보유 및 청산 기준\n/종료 BTC — 추적 종료\n"
             "/상태 — 분석 상태\n한글 명령은 메시지로 직접 입력하세요.\n"
             "영문 /buy /positions /close /status 도 지원합니다.\n"
             "5분 예약 실행이며 지연될 수 있습니다. 기준일은 오전 9시에 변경됩니다.\n실제 매수·매도는 직접 진행하세요.")
    elif cmd in ("/매수", "/buy"):
        if len(args) != 3:
            send("사용법: /매수 BTC 100000000")
            return
        m = market(args[1])
        try:
            entry = positive(args[2])
        except ValueError:
            send("매수가는 0보다 큰 숫자로 입력하세요.")
            return
        if m in state["positions"]:
            send("이미 등록된 종목입니다. 기존 매수가와 청산 기준을 유지합니다.")
            return
        level = levels.get(m)
        if not level or level.get("day") != today or level["n"] <= 0:
            send("해당 KRW 종목의 오늘 기준을 계산할 수 없습니다. 종목 코드와 상장 이력을 확인하고 다음 실행 후 다시 등록하세요.")
            return
        initial = entry - 2 * level["n"]
        stop = threshold(initial, initial, level["low20"])
        state["positions"][m] = {"name": level["name"], "entry": entry, "atr_entry": level["n"],
                                 "initial": initial, "stop": stop, "warned": False,
                                 "created": clock(), "levels_day": today}
        send(f"✅ 매수 등록\n{label(m, levels)}\n실제 매수가: {fmt(entry)}원\n"
             f"ATR(20·Wilder): {fmt(level['n'])}원\n초기 손절가: {fmt(initial)}원\n"
             f"직전 20일 최저가: {fmt(level['low20'])}원\n적용 청산 기준가: {fmt(stop)}원\n자동 주문 없음")
    elif cmd in ("/종료", "/close"):
        if len(args) != 2:
            send("사용법: /종료 BTC")
            return
        m = market(args[1])
        if m not in state["positions"]:
            send("등록된 보유 종목이 아닙니다.")
            return
        del state["positions"][m]
        send(f"✅ {m} 보유 추적 종료. 전체 종목 돌파 감시는 계속됩니다.")
    elif cmd in ("/보유", "/positions"):
        if not state["positions"]:
            send("등록된 보유 종목이 없습니다.")
        for m, pos in state["positions"].items():
            freshness = "오늘 기준" if pos.get("levels_day") == today else "갱신 대기 · 기존 기준 유지"
            send(f"{label(m, levels, pos)}\n실제 매수가: {fmt(pos['entry'])}원\n"
                 f"현재 가격: {fmt(prices.get(m))}원\n초기 손절가: {fmt(pos['initial'])}원\n"
                 f"청산 기준가: {fmt(pos['stop'])}원\n{freshness}\n"
                 + ("청산 알림 발송됨 · 직접 매도 후 /종료" if pos.get("warned") else "청산 기준 감시 중"))
    elif cmd in ("/상태", "/status"):
        count = sum(level.get("day") == today for level in levels.values())
        send(f"원화마켓: {state.get('market_count', 0)}종목\n오늘 기준 계산: {count}종목\n"
             f"가격 조회: {len(prices)}종목\n보유: {len(state['positions'])}종목\n"
             f"기준 없음/조회 실패: {state.get('unavailable_count', 0)}종목\n{clock()}\n"
             "5분 예약 감시 · 실시간 아님 · 55일 이력 부족 종목은 신호 제외"
             + ("\n⚠️ 종목 목록 갱신 실패 · 기존 목록으로 감시 중" if state.get("market_list_failed") else ""))
    else:
        send("명령어 안내: /도움")


def process_updates(updates, owner, state, levels, prices, send, today):
    for update in sorted(updates, key=lambda u: u["update_id"]):
        if update["update_id"] < state["offset"]:
            continue
        msg = update.get("message", {})
        chat = msg.get("chat", {})
        if (chat.get("id") == owner and chat.get("type") == "private"
                and msg.get("from", {}).get("id") == owner and isinstance(msg.get("text"), str)):
            command(msg["text"], state, levels, prices, send, today)
        state["offset"] = update["update_id"] + 1


def refresh(upbit, state, today):
    try:
        names = upbit.markets()
        if not names:
            raise APIError("Upbit market list")
        state["market_list_failed"] = False
        state["market_names"] = names
    except APIError:
        # A discovery failure must not suspend existing exit monitoring.
        names = state.get("market_names") or {
            m: pos.get("name", m[4:]) for m, pos in state["positions"].items()}
        state["market_list_failed"] = True
        print("Market discovery unavailable; monitoring known markets and holdings.")
    state["market_count"] = len(names)
    current = {}
    ordered = sorted(names, key=lambda m: (m not in state["positions"], m))
    started = time.monotonic()
    for m in ordered:
        old = state["levels"].get(m)
        if old and old.get("day") == today:
            current[m] = {**old, "name": names[m]}
            continue
        if time.monotonic() - started > 180:
            continue
        try:
            level = upbit.levels(m, today)
            if level:
                current[m] = {**level, "name": names[m]}
        except (APIError, ValueError, KeyError):
            print("Daily data unavailable:", m)
    state["levels"] = current
    state["unavailable_count"] = len(names) - len(current)
    return current, names


def drain_outbox(state, store, send, limit=100):
    # Persist offsets/positions/latches/outbox before delivery or the next poll.
    store.save(state)
    try:
        for index in range(min(limit, len(state["outbox"]))):
            send(state["outbox"][0])
            state["outbox"].pop(0)
            if (index + 1) % 10 == 0:
                store.save(state)
    finally:
        store.save(state)


def main(check_config=False, check_token=False):
    token = token_from_env()
    if check_token:
        Telegram(token, 0).api("getMe")
        print("Telegram bot token verified. No messages sent.")
        return
    try:
        owner = int(os.environ["TELEGRAM_CHAT_ID"])
        if owner <= 0:
            raise ValueError()
    except (KeyError, ValueError):
        raise RuntimeError("Set TELEGRAM_CHAT_ID to your positive private chat ID.") from None
    telegram = Telegram(token, owner)
    telegram.check()
    if check_config:
        print("Telegram authentication and private chat verified. No signals sent.")
        return
    store = StateStore(token, owner, os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_TOKEN"])
    state = store.load(initialize=os.environ.get("INITIALIZE") == "true")
    store.save(state)
    upbit = Upbit()
    today = trading_day()
    levels, names = refresh(upbit, state, today)
    if trading_day() != today:
        store.save(state)
        raise RuntimeError("Daily boundary crossed during analysis; the next run will refresh the new day.")
    prices = upbit.prices(names)
    for m in set(state["positions"]) - set(names):
        prices.update(upbit.prices([m]))
    updates = telegram.api("getUpdates", {"offset": state["offset"], "timeout": 0, "limit": 100,
                                           "allowed_updates": ["message"]})
    if trading_day() != today:
        store.save(state)
        raise RuntimeError("Daily boundary crossed; commands remain pending until the next run.")
    enqueue = state["outbox"].append
    if not state.get("started_notice"):
        enqueue("✅ 터틀 주기 감시를 시작했습니다. /보유 또는 /상태 로 확인하세요.\n5분 예약 실행 · 지연 가능 · 실제 자동 주문 없음")
        state["started_notice"] = True
    evaluate(state, levels, {}, today, enqueue, entries=False)
    process_updates(updates, owner, state, levels, prices, enqueue, today)
    evaluate(state, levels, prices, today, enqueue)
    drain_outbox(state, store, telegram.send)
    print(f"Check complete: {len(levels)} levels, {len(prices)} prices, {len(state['outbox'])} queued notifications.")


if __name__ == "__main__":
    if "--self-test" in sys.argv:
        import unittest
        result = unittest.TextTestRunner().run(unittest.defaultTestLoader.discover("tests"))
        sys.exit(0 if result.wasSuccessful() else 1)
    try:
        main(check_config="--check-config" in sys.argv, check_token="--check-token" in sys.argv)
    except Exception as error:
        print(str(error) if isinstance(error, RuntimeError) else "Worker failed: " + type(error).__name__)
        sys.exit(1)
