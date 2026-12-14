"""首板前置信号。实时价决定涨停进度，分钟线或连续快照确认量价。"""

from datetime import datetime, timedelta

import polars as pl

from app.market_time import CN_TZ
from app.strategy.intraday_features import build_feature_frame

WATCH = "signal_first_board_watch"
ALERT = "signal_first_board_alert"
LABELS = {WATCH: "首板前置·提前观察", ALERT: "首板前置·冲板预警"}
WATCH_END = 0.50 - 1e-9
ALERT_PROGRESS = 0.60 - 1e-9
MIN_VOLUME_RATIO = 1.5
MIN_AMOUNT_2M = 5_000_000
MIN_BREADTH = 0.15


def uses_first_board(rule: dict) -> bool:
    return any(c.get("op") == "truth" and c.get("field") in LABELS for c in rule.get("conditions", []) if isinstance(c, dict))


def candidates(raw: pl.DataFrame, extra: pl.DataFrame, enriched: pl.DataFrame,
               prior: pl.DataFrame, now: datetime) -> pl.DataFrame:
    """使用交易所原始价判断进度和盘中是否曾触板。"""
    needed = (
        (raw, {"symbol", "close", "high"}), (extra, {"symbol", "prev_close"}),
        (enriched, {"symbol", "limit_up_price"}),
        (prior, {"symbol", "consecutive_limit_ups", "amount"}),
    )
    if any(not columns <= set(frame.columns) for frame, columns in needed):
        return pl.DataFrame()
    tick = pl.col("quote_ts").cast(pl.Int64, strict=False) if "quote_ts" in raw.columns else pl.lit(None, dtype=pl.Int64)
    observed = int(now.timestamp() * 1000)
    return (
        raw.select("symbol", pl.col("close").alias("raw_price"), pl.col("high").alias("raw_high"), tick.alias("quote_ts"))
        .join(extra.select("symbol", "prev_close"), on="symbol", how="inner")
        .join(enriched.select("symbol", "limit_up_price"), on="symbol", how="inner")
        .join(prior.select("symbol", "consecutive_limit_ups", pl.col("amount").alias("prior_amount")), on="symbol", how="inner")
        .filter((pl.col("consecutive_limit_ups") == 0) & (pl.col("prior_amount") > 0)
                & pl.col("prev_close").is_finite() & (pl.col("prev_close") > 0)
                & pl.col("raw_price").is_finite() & (pl.col("raw_price") <= pl.col("raw_high"))
                & (pl.col("raw_high") < pl.col("limit_up_price"))
                & (pl.col("quote_ts").is_null() | pl.col("quote_ts").is_between(observed - 30_000, observed + 5_000)))
        # 引擎判定列含 0.005 容差，恢复交易所生效价用于显示和计算进度。
        .with_columns((pl.col("limit_up_price") + 0.005).round(2).alias("limit_price"))
        .filter(pl.col("limit_price") > pl.col("prev_close"))
        .with_columns(((pl.col("raw_price") - pl.col("prev_close"))
                       / (pl.col("limit_price") - pl.col("prev_close"))).alias("progress"))
        .filter(pl.col("progress").is_between(0.35 - 1e-9, 0.90 + 1e-9))
        .filter((pl.col("progress") < WATCH_END)
                | ((pl.col("progress") >= ALERT_PROGRESS)
                   & (pl.col("raw_price") >= pl.col("raw_high") * 0.994)))
    )


def sector_strength(picks: pl.DataFrame, quotes: pl.DataFrame, sectors: list[tuple[str, set[str]]],
                    two_ago: pl.DataFrame) -> pl.DataFrame:
    """观察只看当日涨幅，冲板还要求同一板块的其他股票同步加速。"""
    if picks.is_empty() or "change_pct" not in quotes.columns:
        return pl.DataFrame()
    active = set(quotes.filter(pl.col("change_pct").is_finite() & (pl.col("change_pct") >= 0.02))["symbol"])
    rising = set()
    if not two_ago.is_empty() and "amount" in quotes.columns:
        recent = (
            quotes.join(two_ago.select("symbol", pl.col("close").alias("old_price"),
                                        pl.col("amount").alias("old_amount")), on="symbol")
            .filter((pl.col("old_price") > 0) & (pl.col("old_amount") >= 0))
            .select("symbol", (pl.col("close") / pl.col("old_price") - 1).alias("move_2m"),
                    (pl.col("amount") - pl.col("old_amount")).alias("amount_2m"))
            .filter(pl.col("move_2m").is_finite() & pl.col("amount_2m").is_finite())
        )
        rising = set(recent.filter((pl.col("move_2m") >= 0.003) & (pl.col("amount_2m") > 0))["symbol"])
        picks = picks.join(recent, on="symbol", how="left").filter(
            (pl.col("progress") < WATCH_END)
            | ((pl.col("move_2m") >= 0.006) & (pl.col("amount_2m") >= MIN_AMOUNT_2M))
        )
    else:
        picks = picks.filter(pl.col("progress") < WATCH_END)
    if picks.is_empty():
        return pl.DataFrame()
    symbols = set(picks["symbol"])
    alerts = set(picks.filter(pl.col("progress") >= ALERT_PROGRESS)["symbol"])
    best = {}
    for name, members in sectors:
        group = members & symbols
        if not group:
            continue
        strong = members & active
        accelerating = strong & rising
        for symbol in group:
            peers = len(strong) - (symbol in strong)
            moving = len(accelerating) - (symbol in accelerating)
            strength = peers / max(1, len(members) - 1)
            if peers < 2 or (symbol in alerts and (strength < MIN_BREADTH or moving < 2)):
                continue
            if symbol not in best or strength > best[symbol][0]:
                best[symbol] = (strength, name, peers, moving)
    if not best:
        return pl.DataFrame()
    return picks.join(pl.DataFrame([
        {"symbol": symbol, "strength": value[0], "sector": value[1], "peers": value[2], "moving": value[3]}
        for symbol, value in best.items()
    ]), on="symbol", how="inner")


def confirm(picks: pl.DataFrame, minute: pl.DataFrame, now: datetime) -> tuple[pl.DataFrame, pl.DataFrame]:
    """返回分钟命中和数据不足的候选，完整分钟线否决后不再走快照。"""
    if picks.is_empty() or minute.is_empty():
        return pl.DataFrame(), picks
    wall = now.astimezone(CN_TZ).replace(tzinfo=None)
    cutoff = wall.replace(second=0, microsecond=0)
    frame = build_feature_frame(minute, cutoff=cutoff)
    if frame.is_empty():
        return pl.DataFrame(), picks
    features = (
        frame.filter((pl.col("date") == wall.date()) & ((pl.col("datetime").dt.hour() >= 13) == (wall.hour >= 13)))
        .with_columns(pl.col("datetime").shift(5).over("symbol").alias("sixth_bar"),
                      (pl.col("price") / pl.col("price").shift(3).over("symbol") - 1).alias("acceleration"))
        .unique("symbol", keep="last", maintain_order=True)
        .filter(pl.col("datetime") >= cutoff - timedelta(minutes=2))
    )
    complete = (
        ((pl.col("datetime") - pl.col("sixth_bar")) == timedelta(minutes=5))
        & pl.col("vol_ratio_3m_today").is_finite()
        & pl.col("acceleration").is_finite()
    )
    valid = features.filter(pl.col("vwap").is_finite() & (pl.col("vwap") > 0)).select(
        "symbol", "vwap", "vol_ratio_3m_today", "acceleration", complete.fill_null(False).alias("complete")
    )
    covered = picks.join(valid, on="symbol").filter((pl.col("progress") < WATCH_END) | pl.col("complete"))
    missing = picks.join(covered.select("symbol"), on="symbol", how="anti")
    # 分钟收盘是复权口径，金额/成交量的分时均价是原始价口径。
    return (
        covered.filter(pl.col("raw_price") > pl.col("vwap"))
        .with_columns(
            (pl.col("progress") < WATCH_END).alias(WATCH),
            ((pl.col("progress") >= ALERT_PROGRESS)
             & pl.col("vol_ratio_3m_today").is_finite() & (pl.col("vol_ratio_3m_today") >= MIN_VOLUME_RATIO)
             & pl.col("acceleration").is_finite() & (pl.col("acceleration") >= 0.006)).fill_null(False).alias(ALERT),
        )
        .filter(pl.col(WATCH) | pl.col(ALERT))
        .with_columns((
            35 * (pl.col("strength") / 0.30).clip(0, 1)
            + 30 * (pl.col("vol_ratio_3m_today") / 3).clip(0, 1)
            + 25 * (pl.col("acceleration") / 0.02).clip(0, 1)
            + 10 * (pl.col("prior_amount") / 1e9).clip(0, 1)
        ).alias("first_board_score"))
        .with_columns(pl.lit("分钟K确认").alias("confirmation"))
        .sort(["first_board_score", "symbol"], descending=[True, False], nulls_last=True)
    ), missing


def confirm_snapshots(picks: pl.DataFrame, current: pl.DataFrame,
                      two_ago: pl.DataFrame, four_ago: pl.DataFrame) -> pl.DataFrame:
    """从实时累计量额差值确认连续两分钟走强，成交量单位为手。"""
    if picks.is_empty() or any(frame.is_empty() for frame in (current, two_ago, four_ago)):
        return pl.DataFrame()
    return (
        picks.join(current.select("symbol", "volume", "amount"), on="symbol")
        .join(two_ago.select("symbol", pl.col("volume").alias("volume_2"), pl.col("close").alias("price_2")), on="symbol")
        .join(four_ago.select("symbol", pl.col("volume").alias("volume_4")), on="symbol")
        .filter((pl.col("volume_2") > pl.col("volume_4")) & (pl.col("volume") > pl.col("volume_2"))
                & (pl.col("price_2") > 0) & (pl.col("amount") > 0)
                & (pl.col("raw_price") > pl.col("amount") / (pl.col("volume") * 100)))
        .with_columns(((pl.col("volume") - pl.col("volume_2")) / (pl.col("volume_2") - pl.col("volume_4"))).alias("ratio"),
                      (pl.col("raw_price") / pl.col("price_2") - 1).alias("acceleration"))
        .filter(pl.col("ratio").is_finite() & pl.col("acceleration").is_finite())
        .with_columns((pl.col("progress") < WATCH_END).alias(WATCH),
                      ((pl.col("progress") >= ALERT_PROGRESS) & (pl.col("ratio") >= MIN_VOLUME_RATIO)
                       & (pl.col("acceleration") >= 0.006)).alias(ALERT))
        .filter(pl.col(WATCH) | pl.col(ALERT))
        .with_columns((35 * (pl.col("strength") / 0.30).clip(0, 1) + 30 * (pl.col("ratio") / 3).clip(0, 1)
                       + 25 * (pl.col("acceleration") / 0.02).clip(0, 1)
                       + 10 * (pl.col("prior_amount") / 1e9).clip(0, 1)).alias("first_board_score"),
                      pl.lit("实时快照确认").alias("confirmation"))
    )


def details(row: dict, signal: str, now: datetime) -> str:
    quote_ts = row["quote_ts"]
    time = datetime.fromtimestamp(quote_ts / 1000, CN_TZ) if quote_ts is not None else now
    time_label = "行情" if quote_ts is not None else "扫描"
    remaining = (row["limit_price"] - row["raw_price"]) / row["raw_price"]
    evidence = ""
    if signal == ALERT:
        evidence = (f" · 强势占比 {row['strength']:.0%}，同步加速 {row['moving']} 只"
                    f" · 近2分钟涨 {row['move_2m']:.2%}，成交 {row['amount_2m'] / 1e4:.0f} 万")
    return (f"{LABELS[signal]} · 触发价 {row['raw_price']:.2f} · 进度 {row['progress']:.0%}"
            f" · 距涨停 {remaining:.2%} · {time_label} {time:%H:%M:%S}"
            f" · {row['sector']}有 {row['peers']} 只同板块股票走强{evidence} · {row['confirmation']} · 盘口未核验")
