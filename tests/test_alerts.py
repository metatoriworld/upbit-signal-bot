import base64
import copy
import datetime as dt
import json
import pathlib
import tempfile
import unittest
from unittest.mock import Mock, patch

from alert_state import StateStore, fresh_state
from scheduled_alert import (Telegram, command, drain_outbox, evaluate, process_updates, refresh)
from turtle_market import APIError, KST, calculate_levels, trading_day

DAY = "2026-11-29"


def level(high=100, low=60, atr=10, day=DAY):
    return {"KRW-BTC": {"name": "비트코인", "day": day, "high": high, "low20": low, "n": atr}}


def candles(count=60):
    end = dt.date.fromisoformat(DAY)
    return [{"candle_date_time_utc": (end - dt.timedelta(days=i)).isoformat() + "T00:00:00",
             "high_price": 110, "low_price": 90, "trade_price": 100}
            for i in range(1, count + 1)]


class Indicators(unittest.TestCase):
    def test_live_candle_and_56th_day_excluded_from_high(self):
        rows = candles()
        rows[55]["high_price"] = 900
        rows.append({"candle_date_time_utc": DAY + "T00:00:00", "high_price": 9999, "low_price": 1, "trade_price": 2})
        result = calculate_levels(list(reversed(rows)), DAY)
        self.assertEqual((result["high"], result["low20"]), (110, 90))

    def test_twentieth_day_included_twenty_first_excluded(self):
        rows = candles()
        rows[19]["low_price"] = 70
        rows[20]["low_price"] = 1
        self.assertEqual(calculate_levels(rows, DAY)["low20"], 70)

    def test_55_days_required(self):
        self.assertIsNone(calculate_levels(candles(54), DAY))
        self.assertIsNotNone(calculate_levels(candles(55), DAY))

    def test_wilder_smoothing_and_gap_true_range(self):
        rows = candles(55)
        rows[0].update(high_price=150, low_price=140, trade_price=145)
        self.assertAlmostEqual(calculate_levels(rows, DAY)["n"], (19 * 20 + 50) / 20)

    def test_missing_day_does_not_extend_55_day_window(self):
        rows = candles(60)
        rows[55]["high_price"] = 999
        rows.pop(1)
        self.assertEqual(calculate_levels(rows, DAY)["high"], 110)

    def test_daily_boundary_is_09_kst_not_midnight(self):
        before = dt.datetime(2026, 11, 29, 8, 59, 59, tzinfo=KST)
        after = before + dt.timedelta(seconds=1)
        self.assertEqual(trading_day(before), "2026-11-28")
        self.assertEqual(trading_day(after), DAY)


class Strategy(unittest.TestCase):
    def setUp(self):
        self.state, self.out = fresh_state(), []

    def buy(self):
        command("/매수 btc 100", self.state, level(), {}, self.out.append, DAY)

    def test_entry_strict_and_one_per_trading_day_across_restart(self):
        evaluate(self.state, level(), {"KRW-BTC": 100}, DAY, self.out.append)
        self.assertEqual(self.out, [])
        evaluate(self.state, level(), {"KRW-BTC": 101}, DAY, self.out.append)
        self.state = json.loads(json.dumps(self.state))
        evaluate(self.state, level(), {"KRW-BTC": 102}, DAY, self.out.append)
        self.assertEqual(len(self.out), 1)
        evaluate(self.state, level(day="2026-11-30"), {"KRW-BTC": 102}, "2026-11-30", self.out.append)
        self.assertEqual(len(self.out), 2)

    def test_stop_never_falls_below_initial_or_prior(self):
        self.buy()
        pos = self.state["positions"]["KRW-BTC"]
        self.assertEqual(pos["initial"], 80)
        for low, expected in ((50, 80), (85, 85), (70, 85), (95, 95)):
            evaluate(self.state, level(low=low), {"KRW-BTC": 100}, DAY, self.out.append)
            self.assertEqual(pos["stop"], expected)
            self.assertEqual(pos["initial"], 80)

    def test_exit_at_equality_and_latched_until_close(self):
        self.buy()
        self.out.clear()
        evaluate(self.state, level(), {"KRW-BTC": 80}, DAY, self.out.append)
        evaluate(self.state, {}, {"KRW-BTC": 79}, DAY, self.out.append)
        self.assertEqual(len(self.out), 1)
        for text in ("비트코인", "실제 매수가: 100", "현재 가격: 80", "청산 기준가: 80", "-20.00%", "KST"):
            self.assertIn(text, self.out[0])
        self.assertIn("KRW-BTC", self.state["positions"])

    def test_missing_fresh_levels_keeps_exit_monitor_but_rejects_entry(self):
        self.buy()
        self.out.clear()
        evaluate(self.state, level(low=99, day="2026-11-28"), {"KRW-BTC": 80}, DAY, self.out.append)
        self.assertEqual(self.state["positions"]["KRW-BTC"]["stop"], 80)
        self.assertEqual(len(self.out), 1)
        other = fresh_state()
        command("/매수 BTC 100", other, level(day="2026-11-28"), {}, self.out.append, DAY)
        self.assertEqual(other["positions"], {})

    def test_invalid_prices_and_duplicate_registration(self):
        for value in ("nan", "inf", "-1", "0", "문자"):
            command("/매수 BTC " + value, self.state, level(), {}, self.out.append, DAY)
        self.assertFalse(self.state["positions"])
        self.buy()
        command("/buy KRW-BTC 200", self.state, level(), {}, self.out.append, DAY)
        self.assertEqual(self.state["positions"]["KRW-BTC"]["entry"], 100)
        command("/종료 BTC", self.state, level(), {}, self.out.append, DAY)
        self.assertFalse(self.state["positions"])

    def test_foreign_users_and_group_messages_ignored_and_offset_preserved(self):
        def update(i, chat, sender, kind="private", text="/매수 BTC 100"):
            return {"update_id": i, "message": {"chat": {"id": chat, "type": kind}, "from": {"id": sender}, "text": text}}
        updates = [update(10, 999, 999), update(11, 123, 123, "group"),
                   update(12, 123, 999), update(13, 123, 123)]
        process_updates(updates, 123, self.state, level(), {}, self.out.append, DAY)
        self.assertEqual(len(self.out), 1)
        self.assertEqual(self.state["offset"], 14)
        process_updates([update(13, 123, 123, text="/종료 BTC")], 123, self.state, level(), {}, self.out.append, DAY)
        self.assertIn("KRW-BTC", self.state["positions"])

    def test_refresh_retries_failed_market_without_recomputing_good_cache(self):
        upbit = Mock()
        upbit.markets.return_value = {"KRW-BTC": "비트코인", "KRW-ETH": "이더리움"}
        self.state["levels"] = level()
        upbit.levels.side_effect = APIError("Upbit", 429)
        result, _ = refresh(upbit, self.state, DAY)
        self.assertEqual(set(result), {"KRW-BTC"})
        upbit.levels.assert_called_once_with("KRW-ETH", DAY)

    def test_market_discovery_failure_keeps_held_markets(self):
        self.buy()
        upbit = Mock()
        upbit.markets.side_effect = APIError("Upbit", 503)
        upbit.levels.return_value = level()["KRW-BTC"]
        result, names = refresh(upbit, self.state, DAY)
        self.assertEqual(set(names), {"KRW-BTC"})
        self.assertEqual(set(result), {"KRW-BTC"})
        self.assertTrue(self.state["market_list_failed"])

    def test_stop_refresh_then_commands_then_exit_evaluation(self):
        self.buy()
        self.out.clear()
        evaluate(self.state, level(low=85), {}, DAY, self.out.append, entries=False)
        command("/보유", self.state, level(), {"KRW-BTC": 85}, self.out.append, DAY)
        self.assertIn("청산 기준가: 85", self.out[-1])
        command("/종료 BTC", self.state, level(), {}, self.out.append, DAY)
        evaluate(self.state, level(), {"KRW-BTC": 80}, DAY, self.out.append)
        self.assertFalse(any("🔴" in msg for msg in self.out))


class Persistence(unittest.TestCase):
    def store(self, token="test-token"):
        with patch.dict("os.environ", {"STATE_ENCRYPTION_KEY": ""}):
            return StateStore(token, 123, "example/repo", "fake-github-token")

    def test_wrong_key_and_owner_cannot_reset_state(self):
        a, b = self.store(), self.store("different-token")
        state = fresh_state()
        state["owner"] = 123
        raw = a.cipher.encrypt(json.dumps(state).encode())
        with self.assertRaisesRegex(RuntimeError, "NOT reset"):
            b.decrypt(raw)
        a.owner = 999
        with self.assertRaisesRegex(RuntimeError, "owner differs"):
            a.decrypt(raw)

    def test_existing_legacy_cache_migrates_positions(self):
        store = self.store()
        old = {"offset": 42, "signals": {"KRW-BTC": DAY},
               "positions": {"KRW-BTC": {"entry": 100, "initial": 80, "stop": 90, "warned": True}}}
        store.api = Mock(side_effect=APIError("GitHub state", 404))
        with tempfile.TemporaryDirectory() as directory:
            file = pathlib.Path(directory) / "state.enc"
            file.write_bytes(store.cipher.encrypt(json.dumps(old).encode()))
            state = store.load(initialize=True, legacy_path=str(file))
        self.assertEqual(state["positions"], old["positions"])
        self.assertEqual(state["offset"], 42)
        self.assertEqual(state["version"], 2)

    def test_missing_state_requires_explicit_first_start(self):
        store = self.store()
        store.api = Mock(side_effect=APIError("GitHub state", 404))
        with self.assertRaisesRegex(RuntimeError, "No saved state"):
            store.load(legacy_path="/does-not-exist")
        self.assertEqual(store.load(initialize=True, legacy_path="/does-not-exist")["positions"], {})

    def test_missing_file_on_existing_branch_never_reinitialized(self):
        store = self.store()
        store.api = Mock(side_effect=[{}, APIError("GitHub state", 404)])
        with self.assertRaisesRegex(RuntimeError, "Recovery required"):
            store.load(initialize=True)

    def test_save_uses_expected_sha_and_does_not_swallow_conflict(self):
        store = self.store()
        store.branch_exists, store.sha = True, "old-sha"
        store.api = Mock(side_effect=APIError("GitHub state", 409))
        with self.assertRaises(APIError):
            store.save(fresh_state())
        self.assertEqual(store.api.call_args.args[1]["sha"], "old-sha")
        self.assertIsNone(store.previous)

    def test_initial_publish_is_atomic_and_existing_ciphertext_restores(self):
        store = self.store()
        state = fresh_state()
        state["owner"] = 123
        state["positions"] = {"KRW-BTC": {"entry": 100, "initial": 80, "stop": 85}}
        store.api = Mock(side_effect=[{"sha": "blob"}, {"sha": "tree"}, {"sha": "commit"}, {}])
        store.save(state)
        calls = store.api.call_args_list
        self.assertEqual(calls[-1].args[0], "/git/refs")
        self.assertEqual(calls[2].args[1]["parents"], [])
        raw = base64.b64decode(calls[0].args[1]["content"])
        self.assertNotIn(b"KRW-BTC", raw)
        restored = self.store()
        restored.api = Mock(side_effect=[{}, {"sha": "blob", "content": base64.b64encode(raw).decode()}])
        self.assertEqual(restored.load()["positions"], state["positions"])

    def test_existing_state_ignores_initialize_flag(self):
        store = self.store()
        state = fresh_state()
        state["offset"] = 999
        raw = store.cipher.encrypt(json.dumps(state).encode())
        store.api = Mock(side_effect=[{}, {"sha": "blob", "content": base64.b64encode(raw).decode()}])
        self.assertEqual(store.load(initialize=True)["offset"], 999)

    def test_persist_before_send_and_retry_only_unsent_items(self):
        state = fresh_state()
        state["outbox"] = ["one", "two"]
        snapshots, sent = [], []
        store = Mock()
        store.save.side_effect = lambda s: snapshots.append(copy.deepcopy(s))
        def send(body):
            self.assertTrue(snapshots)
            if body == "two":
                raise APIError("Telegram", 503)
            sent.append(body)
        with self.assertRaises(APIError):
            drain_outbox(state, store, send)
        self.assertEqual(sent, ["one"])
        self.assertEqual(snapshots[-1]["outbox"], ["two"])
        drain_outbox(state, store, sent.append)
        self.assertEqual(sent, ["one", "two"])

    def test_no_delivery_if_state_save_fails(self):
        state = fresh_state()
        state["outbox"] = ["one"]
        store, send = Mock(), Mock()
        store.save.side_effect = APIError("GitHub state", 503)
        with self.assertRaises(APIError):
            drain_outbox(state, store, send)
        send.assert_not_called()

    def test_telegram_auth_error_never_contains_token(self):
        token = "not-a-real-secret-token"
        with patch("scheduled_alert.request", side_effect=APIError("Telegram", 401)):
            with self.assertRaises(RuntimeError) as caught:
                Telegram(token, 123).api("getMe")
        self.assertIn("authentication failed", str(caught.exception))
        self.assertNotIn(token, str(caught.exception))


if __name__ == "__main__":
    unittest.main()
