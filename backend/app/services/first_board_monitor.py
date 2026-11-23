"""按分钟读取一次本地分区，给监控轮注入首板前置条件。"""

from datetime import datetime

import polars as pl

from app.strategy import first_board


class FirstBoardMonitor:
    def __init__(self) -> None:
        self._bucket: datetime | None = None

    def inject(self, enriched, raw, extra, repo, minute_refresh, sectors, now: datetime) -> pl.DataFrame:
        empty = enriched.with_columns(pl.lit(False).alias(name) for name in first_board.LABELS)
        bucket = now.replace(second=0, microsecond=0)
        if self._bucket == bucket or extra is None or not minute_refresh or not minute_refresh.is_healthy() or not sectors:
            return empty
        self._bucket = bucket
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
        picks = first_board.candidates(raw, extra, enriched, prior, now)
        if picks.is_empty():
            return empty
        # 用同一轮已按时间戳剔除停牌旧快照的实时截面，避免昨日行情冒充共振。
        universe = enriched.join(raw.select("symbol"), on="symbol", how="semi")
        picks = first_board.sector_strength(picks, universe, sectors.stock_groups())
        if picks.is_empty():
            return empty
        minute = repo.get_minute_batch(picks["symbol"].to_list(), now.date())
        selected = first_board.confirm(picks, minute, now)
        if selected.is_empty():
            return empty
        rows = []
        for row in selected.iter_rows(named=True):
            signal = first_board.ALERT if row[first_board.ALERT] else first_board.WATCH
            rows.append({"symbol": row["symbol"], **{name: row[name] for name in first_board.LABELS},
                         "_first_board_message": first_board.details(row, signal, now),
                         "_first_board_price": row["raw_price"],
                         "_first_board_pct": row["raw_price"] / row["prev_close"] - 1,
                         "_first_board_score": row["first_board_score"]})
        return enriched.join(pl.DataFrame(rows), on="symbol", how="left").with_columns(
            pl.col(name).fill_null(False) for name in first_board.LABELS
        )
