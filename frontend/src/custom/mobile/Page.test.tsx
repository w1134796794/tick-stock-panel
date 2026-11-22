// @vitest-environment jsdom
import { act } from 'react'
import { createRoot } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { expect, it, vi } from 'vitest'
import { MobilePage } from './Page'
import { signalOutcome } from './signalOutcome'

const fixtures = vi.hoisted(() => {
  const date = '2026-11-17'
  const ts = Date.parse(`${date}T10:00:14+08:00`)
  return { date, ts, minute: vi.fn() }
})

vi.mock('@/lib/api', () => ({
  api: {
    alertsList: async () => ({ alerts: [{
      ts: fixtures.ts, symbol: '600000.SH', name: '浦发银行', message: '冲板预警', price: 10.8,
    }] }),
    overviewMarket: async () => ({
      as_of: fixtures.date, quote_status: { is_trading_hours: false }, indices: [],
      breadth: { up: 1, down: 2 }, limit: { limit_up: 1, max_boards: 2 }, concept_rank: { leading: [] },
    }),
    reviewReportsList: async () => ({ reports: [] }),
    watchlistEnriched: async () => ({ rows: [] }),
    klineMinute: fixtures.minute,
  },
}))

vi.mock('@/components/StockIntradayChart', () => ({ StockIntradayChart: () => <div>分时图</div> }))

function minuteData(highs: [string, number][]) {
  return {
    date: fixtures.date, symbol: '600000.SH', prev_close: 10, asset_type: 'stock' as const,
    source: 'local_partial' as const, price_limit: { rate: 0.1, limit_up: 11, limit_down: 9, source: 'rule' as const },
    rows: highs.map(([minute, high]) => ({
      datetime: `${fixtures.date} ${minute}:00`, open: 10, high, low: 10, close: 10, volume: 1, amount: 10,
    })),
  }
}

it('opens the signal’s dated minute chart on demand and switches to the watchlist', async () => {
  fixtures.minute.mockResolvedValue(minuteData([['10:01', 11]]))
  const host = document.createElement('div')
  document.body.append(host)
  const root = createRoot(host)
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  vi.stubGlobal('IS_REACT_ACT_ENVIRONMENT', true)
  const settle = async () => {
    for (let i = 0; i < 5; i++) await act(async () => { await new Promise(resolve => setTimeout(resolve, 0)) })
  }
  try {
    await act(async () => root.render(<QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[`/mobile?view=review&date=${fixtures.date}`]}><MobilePage /></MemoryRouter>
    </QueryClientProvider>))
    await settle()
    expect(fixtures.minute).not.toHaveBeenCalled()
    expect(host.textContent).toContain('市场复盘')
    const alert = [...host.querySelectorAll('button')].find(button => button.textContent?.includes('冲板预警'))
    expect(alert).toBeDefined()
    await act(async () => alert?.click())
    await settle()
    expect(fixtures.minute).toHaveBeenCalledWith('600000.SH', fixtures.date, false)
    expect(host.textContent).toContain('约 1 分钟后')
    expect(host.textContent).toContain('收盘状态待确认')
    const watchTab = host.querySelector<HTMLAnchorElement>('a[href="/mobile?view=watch"]')
    await act(async () => watchTab?.click())
    await settle()
    expect(watchTab?.getAttribute('aria-current')).toBe('page')
    expect(host.textContent).toContain('暂无自选行情')
    expect(host.querySelector('[aria-label="关闭分时"]')).toBeNull()
  } finally {
    await act(async () => root.unmount())
    client.clear()
    host.remove()
    vi.unstubAllGlobals()
  }
})

it('keeps the touch order unknown when it falls in the trigger minute', () => {
  const data = minuteData([['10:00', 11], ['10:01', 11]])
  expect(signalOutcome(data, fixtures.date, `${fixtures.date} 10:00:14`, true)).toEqual({
    touch: '触发所在分钟触板 · 先后待确认', sealed: null, minutes: null,
  })
})
