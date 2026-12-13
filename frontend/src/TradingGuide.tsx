import { useState } from 'react'
import { strategies, translateStrategy, type Lesson } from './types'

const terms:Record<string,string> = {
  盈亏比:'计划盈利与计划亏损的比值。净盈亏比 1.5 表示每承担 1 USDT 风险，目标扣费后赚 1.5 USDT。历史盈亏比按平均盈利和平均亏损计算。',
  '99% CVaR':'把模拟结果从差到好排列，最差 1% 路径的平均损失。实际亏损仍可能更大。',
  资金费率:'永续合约多空双方定期结算的费率。正值时多头付给空头，负值时相反。',
  保本止损:'将止损移到能覆盖入场和退出成本的价位。行情跳空或滑点仍可能造成亏损。',
  市场广度:'观察池中价格站上日线均线的比例。比例越高，参与上涨的币种越多。缺失均线的币种不计入分母。',
  滑点:'实际成交价与预期价的差距。100 个基点相当于 1%。',
}

export function Hint({term,explain}:{term:string;explain?:string}) {
  const [open,setOpen] = useState(false)
  return <span className="hint"><button type="button" aria-label={'了解'+term} aria-expanded={open}
    onClick={()=>setOpen(!open)} onBlur={()=>setOpen(false)}>?</button>
    <span className={open?'tip visible':'tip'} role="tooltip">{explain || terms[term]}</span></span>
}

export function Strategy({id}:{id:string}) {
  const [name,explain] = strategies[id] ?? [id]
  return <>{name}{explain && <Hint term={name} explain={explain}/>}</>
}

export function LessonCard({lesson}:{lesson?:Lesson}) {
  return lesson ? <details className="lesson"><summary>AI 复盘小课 · {lesson.verdict}</summary>
    <small>{lesson.source==='ai'?'模型解读':'按结算指标复盘'}</small>
    <p>{translateStrategy(lesson.why_pnl)}</p><p className="green">{translateStrategy(lesson.strategy_takeaway)}</p></details> : null
}
