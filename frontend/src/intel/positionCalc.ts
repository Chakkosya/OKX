import type { Direction } from './types'

export interface PositionInput {
  capital: number
  maxLossPct: number
  entry: number
  stop: number
  leverage: number
  direction: Direction
  exposureMultiplier: number
  target?: number
  contractSize?: number
}

export function calculatePosition(input: PositionInput) {
  const { capital, maxLossPct, entry, stop, leverage, direction, exposureMultiplier, target, contractSize } = input
  if (![capital, maxLossPct, entry, stop, leverage].every(Number.isFinite)
    || capital <= 0 || maxLossPct <= 0 || maxLossPct > 100 || entry <= 0 || stop <= 0 || leverage < 1) {
    return { error: '请填写有效的资金、价格、亏损比例（大于 0%、至多 100%）和杠杆（至少 1 倍）。' } as const
  }

  const sign = direction === 'LONG' ? 1 : -1
  const distance = (entry - stop) * sign
  if (distance <= 0) {
    return { error: direction === 'LONG' ? '做多止损价必须低于入场价。' : '做空止损价必须高于入场价。' } as const
  }
  if (target !== undefined && (target <= 0 || (target - entry) * sign <= 0)) {
    return { error: direction === 'LONG' ? '做多目标价必须高于入场价。' : '做空目标价必须低于入场价。' } as const
  }
  if (contractSize !== undefined && contractSize <= 0) {
    return { error: '每张合约的面值必须大于 0。' } as const
  }

  const riskBudget = capital * maxLossPct / 100
  const maxNotional = Math.min(riskBudget / (distance / entry), capital * leverage)
  const notional = maxNotional * Math.min(1, Math.max(0, exposureMultiplier))
  const quantity = notional / entry
  const lots = contractSize === undefined ? null : quantity / contractSize
  const maintenanceMargin = 0.005
  const liquidation = Math.max(0, entry * (1 - sign / leverage) / (1 - sign * maintenanceMargin))
  const liquidatesBeforeStop = notional > 0 && (stop - liquidation) * sign <= 0
  const warnings: string[] = []
  if (notional === 0) warnings.push('当前建议仓位为零，先空仓观望。')
  if (leverage >= 10) warnings.push('杠杆达到 10 倍及以上，小幅逆向波动也可能触发强平。')
  if (liquidatesBeforeStop) warnings.push('预计会先强平再触发止损，请降低杠杆或缩短止损距离。')
  const rewardToRisk = target === undefined ? null : (target - entry) * sign / distance
  if (rewardToRisk !== null && rewardToRisk < 2) warnings.push('目标收益低于止损金额的 2 倍，请衡量这笔交易是否值得。')
  const twiceRiskTarget = entry + sign * 2 * distance

  return {
    notional,
    margin: notional / leverage,
    quantity,
    // Decimal contract sizes can put a whole lot just below its integer in binary arithmetic.
    contracts: lots === null ? null : Math.floor(lots + Number.EPSILON * lots),
    liquidation,
    riskAtStop: quantity * distance,
    twiceRiskTarget: twiceRiskTarget > 0 ? twiceRiskTarget : null,
    rewardToRisk,
    warnings,
  } as const
}
