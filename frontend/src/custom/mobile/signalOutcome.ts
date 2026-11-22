import type { api } from '@/lib/api'
import { getLimitPrices } from '@/lib/intraday-chart'

type MinuteData = Awaited<ReturnType<typeof api.klineMinute>>

export function signalOutcome(data: MinuteData | undefined, date: string, triggeredAt: string, closed: boolean) {
  if (data?.date !== date || !data.price_limit || data.price_limit.no_limit
    || data.asset_type === 'index' || !data.prev_close || !data.rows.length) {
    return { touch: '分时或涨停价数据不足', sealed: null, minutes: null }
  }
  const { limitUp } = getLimitPrices(data.prev_close, data.price_limit, data.asset_type)
  const atLimit = (price: number) => Number.isFinite(price) && price >= limitUp - 1e-6
  const rows = data.rows.filter(row => row.datetime.slice(0, 10) === date)
    .map(row => ({ ...row, minute: row.datetime.slice(11, 16) }))
    .sort((a, b) => a.minute.localeCompare(b.minute))
  const clockMinute = (value: string) => Number(value.slice(0, 2)) * 60 + Number(value.slice(3, 5))
  const triggerMinute = triggeredAt.slice(11, 16)
  const touched = rows.find(row => row.minute > triggerMinute && atLimit(row.high))
  const final = rows.at(-1)
  const complete = closed && data.source === 'local' && new Set(rows.map(row => row.minute)).size >= 240
    && (final?.minute === '15:00' || final?.minute === '14:59')
  const ambiguous = rows.some(row => row.minute === triggerMinute && atLimit(row.high))
  return {
    touch: ambiguous ? '触发所在分钟触板 · 先后待确认' : touched ? `后续观察到触板 · ${touched.minute}`
      : complete ? '后续分钟未见触板' : '后续触板待确认',
    minutes: touched && !ambiguous ? clockMinute(touched.minute) - clockMinute(triggerMinute) : null,
    sealed: complete && final && Number.isFinite(final.close) ? atLimit(final.close) : null,
  }
}
