import { lazy, Suspense, useEffect, useRef } from 'react'
import type { ReactNode } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Activity, BookOpen, ChevronRight, Star, X } from 'lucide-react'
import { Link, useSearchParams } from 'react-router-dom'
import { fmtIndexPct, fmtPrice, fmtStockPct, pctClass, quoteAge } from '@/components/dashboard/shared'
import { api, type AlertEvent } from '@/lib/api'
import { cnDateTimeFromUtc } from '@/lib/format'
import { cnToday, klineMinuteQueryOptions } from '@/lib/kline'
import { QK } from '@/lib/queryKeys'
import { signalOutcome } from './signalOutcome'

const Intraday = lazy(() => import('@/components/StockIntradayChart').then(m => ({ default: m.StockIntradayChart })))
const ALERT_LIMIT = 500
const tabs = [
  { id: 'market', label: '盯盘', icon: Activity },
  { id: 'watch', label: '自选', icon: Star },
  { id: 'review', label: '复盘', icon: BookOpen },
] as const
const action = 'min-h-11 rounded-btn px-3 text-xs font-medium text-accent hover:bg-elevated'
const note = 'py-3 text-sm text-muted'
const symbolPattern = /^[A-Z0-9]+\.(SH|SZ|BJ)$/
const datePattern = /^\d{4}-\d{2}-\d{2}$/

function alertTime(ts: number) {
  const time = new Date(ts)
  return Number.isFinite(time.getTime()) ? cnDateTimeFromUtc(time.toISOString()) : ''
}

function Panel({ title, aside, children }: { title: string; aside?: ReactNode; children: ReactNode }) {
  return (
    <section className="min-w-0 rounded-xl border border-border bg-surface px-4 py-3">
      <div className="flex flex-wrap items-center justify-between gap-x-2 gap-y-1">
        <h2 className="text-sm font-semibold text-foreground">{title}</h2>
        {aside}
      </div>
      {children}
    </section>
  )
}

function QueryNote({ pending, error, empty, retry }: {
  pending: boolean; error: boolean; empty: string; retry: () => void
}) {
  if (pending) return <p className={note} role="status">加载中…</p>
  if (error) return <div role="alert" className="flex items-center gap-2 text-sm text-danger">
    加载失败<button type="button" className={action} onClick={retry}>重试</button>
  </div>
  return <p className={note}>{empty}</p>
}

function AlertList({ alerts, onOpen }: {
  alerts: AlertEvent[]; onOpen: (symbol: string, date: string, event?: AlertEvent) => void
}) {
  return <ul className="mt-2 divide-y divide-border">
    {alerts.map((item, index) => {
      const time = alertTime(item.ts)
      const symbol = item.symbol
      const openable = symbol && symbolPattern.test(symbol) && time
      const content = <>
        <div className="flex min-w-0 items-start justify-between gap-3">
          <span className="break-words font-medium">{item.name || symbol || item.rule_name || '监控告警'}</span>
          <time className="shrink-0 font-mono text-xs text-muted">{time.slice(11, 19) || '—'}</time>
        </div>
        <p className="mt-1 break-words text-xs text-secondary">{item.rule_name && symbol ? `${item.rule_name} · ` : ''}{item.message}</p>
        {(item.price != null || item.change_pct != null) && <p className="mt-1 text-xs text-muted">
          触发价 {fmtPrice(item.price)} <span className={pctClass(item.change_pct)}>{fmtStockPct(item.change_pct)}</span>
        </p>}
      </>
      return <li key={`${item.ts}:${item.rule_id}:${symbol}:${index}`}>
        {openable ? <button type="button" className="flex min-h-14 w-full items-center gap-2 py-2.5 text-left text-sm"
          onClick={() => onOpen(symbol, time.slice(0, 10), item)}>
          <div className="min-w-0 flex-1">{content}</div>
          <ChevronRight className="h-4 w-4 shrink-0 text-muted" aria-hidden />
        </button> : <div className="py-2.5 text-sm">{content}</div>}
      </li>
    })}
  </ul>
}

function StockDetail({ symbol, date, event, trading, onClose }: {
  symbol: string; date: string; event?: AlertEvent; trading: boolean; onClose: () => void
}) {
  const live = trading && date === cnToday()
  const minute = useQuery(klineMinuteQueryOptions(symbol, date, live))
  const stamp = event ? alertTime(event.ts) : ''
  const finished = date < cnToday() || (date === cnToday() && alertTime(Date.now()).slice(11, 16) >= '15:30')
  const outcome = stamp && !live ? signalOutcome(minute.data, date, stamp, finished) : null
  const lastBar = minute.data?.date === date ? minute.data.rows.at(-1) : undefined
  return <Panel title={event?.name || minute.data?.name || symbol} aside={
    <button type="button" className={action} aria-label="关闭分时" onClick={onClose}><X className="h-4 w-4" /></button>
  }>
    <p className="text-xs text-muted">{symbol} · {date}</p>
    {event && <p className="mt-2 text-sm">触发 {stamp.slice(11)} · {fmtPrice(event.price)}</p>}
    {lastBar && <p className="mt-1 text-xs text-secondary">分时 {lastBar.datetime.slice(11, 16)} · {fmtPrice(lastBar.close)}</p>}
    {outcome && <p className="mt-2 text-xs text-secondary">
      {outcome.touch}{outcome.minutes != null && ` · 约 ${outcome.minutes} 分钟后`}
      {outcome.sealed == null ? ' · 收盘状态待确认' : outcome.sealed ? ' · 收盘涨停' : ' · 收盘未涨停'}
    </p>}
    {minute.isError
      ? <QueryNote pending={false} error empty="" retry={() => void minute.refetch()} />
      : <Suspense fallback={<p className={note}>分时加载中…</p>}>
        <Intraday symbol={symbol} date={date} height={270} renderer="lightweight" refetchIntervalMs={live ? 15_000 : undefined} />
      </Suspense>}
  </Panel>
}

export function MobilePage() {
  const [params, setParams] = useSearchParams()
  const scrollArea = useRef<HTMLDivElement>(null)
  const tab = tabs.find(item => item.id === params.get('view'))?.id ?? 'market'
  const today = cnToday()
  const requestedDate = params.get('date')
  const pickedDate = requestedDate && datePattern.test(requestedDate) && requestedDate <= today ? requestedDate : undefined
  const symbol = params.get('symbol') ?? ''
  const alerts = useQuery({
    queryKey: QK.mobileAlerts(ALERT_LIMIT),
    queryFn: () => api.alertsList({ days: 7, limit: ALERT_LIMIT }),
    enabled: tab !== 'watch' || params.has('signal'),
    refetchInterval: 30_000,
  })
  const latestMarket = useQuery({
    queryKey: QK.overviewMarket(), queryFn: () => api.overviewMarket(), refetchInterval: 30_000,
  })
  const tradeDay = latestMarket.data?.as_of
  const reviewDay = pickedDate || tradeDay
  const archiveMarket = useQuery({
    queryKey: QK.overviewMarket(reviewDay || undefined),
    queryFn: () => api.overviewMarket(reviewDay || undefined),
    enabled: tab === 'review' && !!reviewDay,
  })
  const watchlist = useQuery({
    queryKey: QK.watchlistEnriched(), queryFn: () => api.watchlistEnriched(), enabled: tab === 'watch',
  })
  const reports = useQuery({
    queryKey: QK.reviewReports, queryFn: api.reviewReportsList, enabled: tab === 'review',
  })
  const clock = alertTime(Date.now()).slice(11, 16)
  const auction = useQuery({
    queryKey: QK.auctionBenchmark(today), queryFn: () => api.auctionBenchmark(today),
    enabled: tab === 'market' && clock >= '09:26' && clock < '10:00'
      && ![0, 6].includes(new Date(`${today}T00:00:00Z`).getUTCDay()),
    staleTime: 60_000,
    refetchInterval: query => query.state.data?.trade_date === today && query.state.data.items?.length ? false : 60_000,
  })
  const market = latestMarket.data
  const trading = !!market?.quote_status.is_trading_hours
  const archive = archiveMarket.data?.as_of === reviewDay ? archiveMarket.data : undefined
  const dayReport = reports.data?.reports.find(report => report.as_of === reviewDay)
  const allAlerts = alerts.data?.alerts ?? []
  const signal = params.get('signal')
  const rule = params.get('rule')
  const selectedAlert = allAlerts.find(event => String(event.ts) === signal && event.symbol === symbol
    && (!rule || event.rule_id === rule))
  const detailDate = (selectedAlert ? alertTime(selectedAlert.ts).slice(0, 10) : pickedDate) || (trading ? today : tradeDay)
  const dayAlerts = allAlerts.filter(event => alertTime(event.ts).startsWith(tab === 'review' ? reviewDay ?? '-' : today))
  useEffect(() => {
    if (scrollArea.current) scrollArea.current.scrollTop = 0
  }, [tab, symbol, detailDate, signal, rule])

  const openStock = (code: string, date: string, event?: AlertEvent) => {
    const next = new URLSearchParams(params)
    next.set('symbol', code)
    next.set('date', date)
    if (event) next.set('signal', String(event.ts))
    else next.delete('signal')
    if (event?.rule_id) next.set('rule', event.rule_id)
    else next.delete('rule')
    setParams(next)
  }
  const closeStock = () => {
    const next = new URLSearchParams(params)
    next.delete('symbol')
    next.delete('signal')
    next.delete('rule')
    if (tab !== 'review') next.delete('date')
    setParams(next, { replace: true })
  }

  return <div className="mx-auto flex h-full min-w-0 max-w-xl flex-col bg-base text-foreground">
    <header className="flex shrink-0 items-center justify-between gap-2 border-b border-border bg-surface py-1 pl-14 pr-3 lg:pl-4">
      <h1 className="truncate text-base font-semibold">手机工作台</h1>
      <Link to="/" className={`${action} flex shrink-0 items-center`}>桌面看板</Link>
    </header>
    <div ref={scrollArea} className="min-h-0 flex-1 space-y-3 overflow-y-auto overscroll-contain px-3 py-3">
      {symbolPattern.test(symbol) && detailDate && <StockDetail key={`${symbol}:${detailDate}`} symbol={symbol}
        date={detailDate} event={selectedAlert} trading={trading} onClose={closeStock} />}
      {tab === 'market' && <>
        <Panel title="最新信号" aside={<span className="text-xs text-muted">{today}</span>}>
          {dayAlerts.length ? <AlertList alerts={dayAlerts.slice(0, 12)} onOpen={openStock} />
            : <QueryNote pending={alerts.isPending} error={alerts.isError} empty="今天暂无触发记录" retry={() => void alerts.refetch()} />}
        </Panel>
        <Panel title="市场快照" aside={<span className="text-xs text-muted">
          {trading ? `交易时段 · 行情延迟 ${quoteAge(market?.quote_status.quote_age_ms)}` : market?.as_of || '非交易时段'}
        </span>}>
          {market?.indices.length ? <div className="mt-3 grid grid-cols-2 gap-2">
            {market.indices.map(index => <div key={index.symbol} className="rounded-lg bg-elevated p-2 text-xs">
              <p className="truncate text-secondary">{index.name || index.symbol}</p>
              <p className={`mt-1 font-mono ${pctClass(index.change_pct)}`}>{fmtIndexPct(index.change_pct)}</p>
            </div>)}
          </div> : <QueryNote pending={latestMarket.isPending} error={latestMarket.isError} empty="暂无指数行情" retry={() => void latestMarket.refetch()} />}
          {!!market?.concept_rank.leading.length && <div className="mt-3 border-t border-border pt-2">
            <h3 className="text-xs font-medium text-secondary">强势概念</h3>
            {market.concept_rank.leading.slice(0, 3).map(item => <div key={item.name} className="mt-2 flex justify-between gap-2 text-sm">
              <span className="min-w-0 break-words">{item.name}</span><span className={pctClass(item.avg_pct)}>{fmtStockPct(item.avg_pct)}</span>
            </div>)}
          </div>}
        </Panel>
        {auction.isEnabled && <Panel title="竞价榜单">
          {auction.data?.trade_date === today && auction.data.items?.length
            ? <ul className="mt-2 divide-y divide-border">{auction.data.items.slice(0, 6).map(item => <li key={item.thscode}>
              <button type="button" className="flex min-h-11 w-full justify-between gap-2 py-2 text-left text-sm"
                disabled={!symbolPattern.test(item.thscode)} onClick={() => openStock(item.thscode, today)}>
                <span className="break-words">{item.name || item.thscode}</span>
                <span className={pctClass(item.auction_pct)}>{fmtIndexPct(item.auction_pct)}</span>
              </button>
            </li>)}</ul>
            : <QueryNote pending={auction.isPending} error={auction.isError} empty="暂无今日竞价榜单" retry={() => void auction.refetch()} />}
        </Panel>}
      </>}
      {tab === 'watch' && <Panel title="自选股" aside={<span className="text-xs text-muted">{watchlist.data?.as_of}</span>}>
        {watchlist.data?.rows.length ? <ul className="divide-y divide-border">{watchlist.data.rows.map(row => {
          const savedDate = row.asset_type && row.asset_type in (watchlist.data.dates ?? {})
            ? watchlist.data.dates?.[row.asset_type as 'stock' | 'etf' | 'index'] : watchlist.data.as_of
          const date = trading && row.rt_price != null ? today : savedDate
          const pct = row.rt_pct ?? row.change_pct
          return <li key={row.symbol}><button type="button" className="flex min-h-14 w-full items-center justify-between gap-3 text-left"
            disabled={!date || !symbolPattern.test(row.symbol)} onClick={() => date && openStock(row.symbol, date)}>
            <span className="min-w-0 break-words text-sm">{row.rt_name || row.name || row.symbol}<small className="block text-xs text-muted">{row.symbol}</small></span>
            <span className="shrink-0 text-right font-mono text-xs">{fmtPrice(row.rt_price ?? row.raw_close ?? row.close)}<span className={`block ${pctClass(pct)}`}>{fmtStockPct(pct)}</span></span>
          </button></li>
        })}</ul> : <QueryNote pending={watchlist.isPending} error={watchlist.isError} empty="暂无自选行情" retry={() => void watchlist.refetch()} />}
      </Panel>}
      {tab === 'review' && <>
        <Panel title="市场复盘" aside={<label className="text-xs text-muted">
          <span className="sr-only">复盘日期</span>
          <input aria-label="复盘日期" type="date" value={reviewDay ?? ''} max={today}
            className="min-h-11 max-w-full rounded-btn border border-border bg-base px-2 text-sm text-foreground"
            onChange={event => setParams({ view: 'review', ...(event.target.value ? { date: event.target.value } : {}) })} />
        </label>}>
          {archive ? <div className="mt-2 space-y-1 text-sm text-secondary">
            <p>上涨 {archive.breadth.up} · 下跌 {archive.breadth.down} · 涨停 {archive.limit.limit_up}</p>
            <p>最高 {archive.limit.max_boards} 板 · {archive.concept_rank.leading[0]?.name ?? '暂无主线数据'}</p>
          </div> : <QueryNote pending={latestMarket.isPending || archiveMarket.isFetching}
            error={latestMarket.isError || archiveMarket.isError} empty="该日期暂无市场数据" retry={() => void (reviewDay ? archiveMarket.refetch() : latestMarket.refetch())} />}
          {dayReport ? <details className="mt-3 border-t border-border pt-2 text-sm">
            <summary className="flex min-h-11 cursor-pointer items-center text-accent">查看 AI 复盘</summary>
            <p className="whitespace-pre-wrap break-words text-secondary">{dayReport.content || dayReport.summary}</p>
          </details> : <QueryNote pending={reports.isPending} error={reports.isError} empty="该日期暂无 AI 复盘归档" retry={() => void reports.refetch()} />}
        </Panel>
        <Panel title="信号回看" aside={<span className="text-xs text-muted">最近 7 天内最多 {ALERT_LIMIT} 条</span>}>
          {dayAlerts.length ? <AlertList alerts={dayAlerts} onOpen={openStock} />
            : <QueryNote pending={alerts.isPending} error={alerts.isError} empty="该日期暂无可回看的信号" retry={() => void alerts.refetch()} />}
        </Panel>
      </>}
    </div>
    <nav aria-label="手机工作台" className="grid shrink-0 grid-cols-3 border-t border-border bg-surface pb-[env(safe-area-inset-bottom)]">
      {tabs.map(({ id, label, icon: Icon }) => <Link key={id} to={id === 'market' ? '/mobile' : `/mobile?view=${id}`}
        aria-current={tab === id ? 'page' : undefined}
        className={`flex min-h-14 flex-col items-center justify-center gap-1 text-xs ${tab === id ? 'font-semibold text-accent' : 'text-muted'}`}>
        <Icon className="h-4 w-4" aria-hidden />{label}
      </Link>)}
    </nav>
  </div>
}
