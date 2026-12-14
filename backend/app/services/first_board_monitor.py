"""按分钟评估首板前置条件，仅保留最近四分钟的实时快照。"""

from datetime import datetime, timedelta

import polars as pl

from app.strategy import first_board


class FirstBoardMonitor:
    def __init__(self) -> None:
        self._bucket: datetime | None = None
        self._snapshots: dict[datetime, pl.DataFrame] = {}

    def inject(self, enriched, raw, extra, repo, minute_refresh, sectors, now: datetime) -> pl.DataFrame:
        empty = enriched.with_columns(pl.lit(False).alias(name) for name in first_board.LABELS)
        bucket = now.replace(second=0, microsecond=0)
        if self._bucket == bucket or extra is None or not sectors:
            return empty
        self._bucket = bucket
        fresh = raw
        if "quote_ts" in raw.columns:
            observed = int(now.timestamp() * 1000)
            fresh = raw.filter(pl.col("quote_ts").is_null() | pl.col("quote_ts").is_between(observed - 30_000, observed + 5_000))
        self._snapshots = {at: frame for at, frame in self._snapshots.items()
                           if bucket - timedelta(minutes=4) <= at < bucket}
        if {"symbol", "close", "volume", "amount"} <= set(fresh.columns):
            self._snapshots[bucket] = fresh.select("symbol", "close", "volume", "amount")
        prior, prior_date = repo.get_enriched_latest()
        if prior_date is None:
            return empty
        if prior_date >= now.date():
            # 盘中重启时最新缓存可能含正在形成的今日分区，只读取历史缓存里的前一根日线。
            history = repo.get_enriched_history(now.date(), 2)
            if history is None or "date" not in history.columns:
                return empty
            completed = history.filter(pl.col("date") < now.date())
            prior = completed.filter(pl.col("date") == completed["date"].max()) if not completed.is_empty() else completed
        picks = first_board.candidates(fresh, extra, enriched, prior, now)
        if picks.is_empty():
            return empty
        # 用同一轮已按时间戳剔除停牌旧快照的实时截面，避免昨日行情冒充共振。
        columns = ["symbol", "close", "amount"] if "amount" in fresh.columns else ["symbol", "close"]
        universe = fresh.select(columns).join(extra.select("symbol", "prev_close"), on="symbol")
        universe = universe.filter(pl.col("prev_close") > 0).with_columns(
            (pl.col("close") / pl.col("prev_close") - 1).alias("change_pct")
        )
        two_ago = self._snapshots.get(bucket - timedelta(minutes=2), pl.DataFrame())
        picks = first_board.sector_strength(picks, universe, sectors.stock_groups(), two_ago)
        if picks.is_empty():
            return empty
        selected = pl.DataFrame()
        if minute_refresh and minute_refresh.is_healthy():
            minute = repo.get_minute_batch(picks["symbol"].to_list(), now.date())
            selected, picks = first_board.confirm(picks, minute, now)
        snapshot_picks = first_board.confirm_snapshots(
            picks, self._snapshots.get(bucket, pl.DataFrame()),
            two_ago,
            self._snapshots.get(bucket - timedelta(minutes=4), pl.DataFrame()),
        )
        signals = [frame for frame in (selected, snapshot_picks) if not frame.is_empty()]
        if not signals:
            return empty
        rows = []
        for row in pl.concat(signals, how="diagonal_relaxed").iter_rows(named=True):
            signal = first_board.ALERT if row[first_board.ALERT] else first_board.WATCH
            rows.append({"symbol": row["symbol"], **{name: row[name] for name in first_board.LABELS},
                         "_first_board_message": first_board.details(row, signal, now),
                         "_first_board_price": row["raw_price"],
                         "_first_board_pct": row["raw_price"] / row["prev_close"] - 1,
                         "_first_board_score": row["first_board_score"]})
        return enriched.join(pl.DataFrame(rows), on="symbol", how="left").with_columns(
            pl.col(name).fill_null(False) for name in first_board.LABELS
        )
