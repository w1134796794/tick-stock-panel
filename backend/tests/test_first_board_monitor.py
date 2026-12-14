from datetime import datetime, timedelta
from types import SimpleNamespace

import polars as pl
import pytest

from app.market_time import CN_TZ, cn_now
from app.services import alert_store
from app.services.first_board_monitor import FirstBoardMonitor
from app.strategy import first_board, monitor_rules
from app.strategy.monitor import MonitorRuleEngine


def _quotes(now, *, highs=(10.6, 11.2, 11.0, 10.6)):
    symbols = ["600001.SH", "300001.SZ", "600002.SH", "600003.SH"]
    raw = pl.DataFrame({"symbol": symbols, "close": [10.6, 11.2, 10.6, 10.6], "high": list(highs),
                        "amount": [100e6] * 4, "volume": [96000] * 4,
                        "quote_ts": [int(now.timestamp() * 1000)] * 4})
    extra = pl.DataFrame({"symbol": symbols, "prev_close": [10.0] * 4})
    enriched = pl.DataFrame({"symbol": symbols, "close": [21.2, 22.4, 21.2, 21.2],
                             "limit_up_price": [10.995, 11.995, 10.995, 10.995],
                             "change_pct": [0.06, 0.12, 0.06, 0.06]})
    prior = pl.DataFrame({"symbol": symbols, "consecutive_limit_ups": [0, 0, 0, 1], "amount": [200e6] * 4})
    return raw, extra, enriched, prior


def _earlier(raw):
    return raw.with_columns((pl.col("close") - 0.1).alias("close"), pl.lit(90e6).alias("amount"),
                            pl.lit(86500).alias("volume"), (pl.col("quote_ts") - 120000).alias("quote_ts"))


def _minute(symbol, now):
    cutoff = now.replace(second=0, microsecond=0, tzinfo=None)
    return pl.DataFrame({"symbol": [symbol] * 6, "datetime": [cutoff - timedelta(minutes=n) for n in (6, 5, 4, 3, 2, 1)],
                        "close": [20.6, 20.7, 20.8, 20.9, 21.0, 21.2], "volume": [100, 100, 100, 200, 200, 200],
                        "amount": [104000.0] * 3 + [208000.0] * 3})


def test_before_first_touch_and_different_boards():
    now = datetime(2026, 11, 23, 10, 4, 8, tzinfo=CN_TZ)
    raw, extra, enriched, prior = _quotes(now)
    picks = first_board.candidates(raw, extra, enriched, prior, now)
    assert picks["symbol"].to_list() == ["600001.SH", "300001.SZ"]
    assert picks["progress"].to_list() == pytest.approx([0.60, 0.60])
    assert first_board.candidates(raw, extra, enriched, prior, now + timedelta(seconds=31)).is_empty()
    quotes = raw.with_columns(enriched["change_pct"])
    joined = first_board.sector_strength(picks, quotes, [("共振板块", set(enriched["symbol"]))], _earlier(raw))
    assert joined["peers"].to_list() == [3, 3]
    minute = _minute("600001.SH", now)
    assert first_board.confirm(joined, minute, now)[0][first_board.ALERT].to_list() == [True]
    assert first_board.confirm(joined, minute.slice(1), now)[0].is_empty()
    assert first_board.confirm(joined, minute, now + timedelta(minutes=3))[0].is_empty()
    incomplete = minute.with_columns((pl.col("datetime") + timedelta(minutes=1)).alias("datetime"))
    assert first_board.confirm(joined, incomplete, now)[0].is_empty()
    watch = joined.with_columns(pl.lit(0.45).alias("progress"))
    assert first_board.confirm(watch, minute, now)[0][first_board.WATCH].to_list() == [True]


def test_feed_monitor_rules_and_restore_dedup_after_restart(tmp_path):
    now = cn_now().replace(hour=10, minute=4, second=8)
    raw, extra, enriched, prior = _quotes(now)
    evaluator = FirstBoardMonitor()
    history = pl.concat([
        prior.with_columns(pl.lit(now.date() - timedelta(days=1)).alias("date")),
        prior.with_columns(pl.lit(now.date()).alias("date"), pl.lit(1, dtype=pl.Int64).alias("consecutive_limit_ups")),
    ])
    repo = SimpleNamespace(get_enriched_latest=lambda: (history.tail(prior.height), now.date()),
                           get_enriched_history=lambda *_: history,
                           get_minute_batch=lambda *_: _minute("600001.SH", now))
    sectors = SimpleNamespace(stock_groups=lambda: [("共振板块", set(enriched["symbol"]))])
    available = SimpleNamespace(is_healthy=lambda: True)
    evaluator.inject(enriched, _earlier(raw), extra, repo, available, sectors, now - timedelta(minutes=2))
    evaluated = evaluator.inject(enriched, raw, extra, repo, available, sectors, now)
    rule = {"id": "preboard", "name": "首板前置·冲板预警", "type": "signal", "scope": "all",
            "conditions": [{"field": first_board.ALERT, "op": "truth"}], "webhook_channels": ["feishu"]}
    monitor_rules.validate(rule)
    with pytest.raises(ValueError, match="首板前置"):
        monitor_rules.validate({**rule, "asset_type": "etf"})

    def make_engine():
        engine = MonitorRuleEngine()
        engine.set_data_dir(tmp_path)
        engine.set_rules([rule])
        return engine

    engine = make_engine()
    events = engine.evaluate(evaluated)
    assert len(events) == 1
    event = events[0]
    assert event["symbol"] == "600001.SH"
    assert event["price"] == 10.6
    assert event["change_pct"] == pytest.approx(0.06)
    assert "进度 60%" in event["message"]
    assert "同步加速 3 只" in event["message"]
    assert "成交 1000 万" in event["message"]
    assert "盘口未核验" in event["message"]
    assert not engine.evaluate(evaluated)
    alert_store.append_many(tmp_path, events)
    assert not make_engine().evaluate(evaluated)
    assert not evaluator.inject(enriched, raw, extra, repo, available, sectors, now)[first_board.ALERT].any()
    assert not FirstBoardMonitor().inject(enriched, raw, extra, repo, None, sectors, now)[first_board.ALERT].any()


def test_late_pre_limit_alert_without_minute_persistence():
    start = datetime(2026, 12, 1, 10, 0, 8, tzinfo=CN_TZ)
    monitor = FirstBoardMonitor()
    _, _, market, prior = _quotes(start)
    repo = SimpleNamespace(get_enriched_latest=lambda: (prior, start.date() - timedelta(days=1)))
    sectors = SimpleNamespace(stock_groups=lambda: [("共振板块", set(market["symbol"]))])
    for minutes, price, volume in [(0, 10.60, 100000), (2, 10.70, 120000), (4, 10.83, 150000)]:
        now = start + timedelta(minutes=minutes)
        raw, extra, enriched, _ = _quotes(now, highs=(10.85, 11.2, 11, 10.6))
        raw = raw.with_columns(
            pl.when(pl.col("symbol") == "600001.SH").then(price).otherwise(pl.col("close") - (4 - minutes) * 0.03).alias("close"),
            pl.lit(volume).alias("volume"), pl.lit(volume * 100 * 10.40).alias("amount"),
        )
        result = monitor.inject(enriched, raw, extra, repo, None, sectors, now)
        if minutes < 4:
            assert not result[first_board.ALERT].any()
    hit = result.filter(pl.col(first_board.ALERT))
    assert hit["symbol"].to_list() == ["600001.SH"]
    assert "进度 83%" in hit["_first_board_message"][0]
    assert "实时快照确认" in hit["_first_board_message"][0]
    blocked = raw.with_columns(pl.lit(11.0).alias("high"))
    assert "600001.SH" not in first_board.candidates(blocked, extra, enriched, prior, now)["symbol"].to_list()

def test_alert_requires_live_breadth_turnover_and_near_high():
    now = cn_now()
    raw, extra, enriched, prior = _quotes(now)
    picks = first_board.candidates(raw, extra, enriched, prior, now).head(1)
    quotes = raw.with_columns(enriched["change_pct"])
    members = set(raw["symbol"])
    groups = [("热点", members)]
    old = _earlier(raw)
    assert first_board.sector_strength(picks, quotes, groups, pl.DataFrame()).is_empty()
    # 只有候选和一只同行在涨，其他同行尽管全天强势却已走平。
    flat = old.with_columns(raw["close"] - pl.Series([0.1, 0.1, 0.0, 0.0]))
    assert first_board.sector_strength(picks, quotes, groups, flat).is_empty()
    thin = old.with_columns(pl.lit(96e6).alias("amount"))
    assert first_board.sector_strength(picks, quotes, groups, thin).is_empty()
    broad = [("宽板块", members | {str(i) for i in range(20)})]
    assert first_board.sector_strength(picks, quotes, broad, old).is_empty()
    assert first_board.sector_strength(picks, quotes, broad + groups, old)["sector"][0] == "热点"
    for price, high in [(10.6, 10.7), (10.55, 10.55)]:
        weak = raw.head(1).with_columns(pl.lit(price).alias("close"), pl.lit(high).alias("high"))
        assert first_board.candidates(weak, extra, enriched, prior, now).is_empty()
    watch = picks.with_columns(pl.lit(0.45).alias("progress"))
    assert first_board.sector_strength(watch, quotes, groups, pl.DataFrame()).height == 1


def test_complete_weak_minutes_cannot_fall_back_to_strong_snapshots():
    now = cn_now().replace(hour=10, minute=4)
    raw, extra, enriched, prior = _quotes(now)
    picks = first_board.candidates(raw, extra, enriched, prior, now).head(1)
    old = _earlier(raw)
    picks = first_board.sector_strength(picks, raw.with_columns(enriched["change_pct"]),
                                        [("热点", set(raw["symbol"]))], old)
    four = old.with_columns(pl.lit(82000).alias("volume"))
    assert first_board.confirm_snapshots(picks, raw, old, four).height == 1
    weak = _minute("600001.SH", now).with_columns(pl.lit(100).alias("volume"), pl.lit(104000.0).alias("amount"))
    selected, missing = first_board.confirm(picks, weak, now)
    assert selected.is_empty() and missing.is_empty()
    _, missing = first_board.confirm(picks, weak.slice(1), now)
    assert missing.height == 1
