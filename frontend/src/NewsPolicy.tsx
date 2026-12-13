export type NewsSettings = {
  news_blackout_enabled: boolean
  news_emergency_exit: boolean
  news_blackout_hours: number
}

export function NewsPolicy({config, disabled, onChange}: {
  config: Partial<NewsSettings>
  disabled: boolean
  onChange: (changes: Partial<NewsSettings>) => void
}) {
  const mode = config.news_blackout_enabled === false ? 'notify' : config.news_emergency_exit ? 'exit' : 'pause'
  return <>
    <label>高危新闻处理
      <select value={mode} disabled={disabled} onChange={event => onChange({
        news_blackout_enabled: event.target.value !== 'notify',
        news_emergency_exit: event.target.value === 'exit',
      })}>
        <option value="notify">仅提醒，不暂停开仓、不平仓</option>
        <option value="pause">暂停新开仓（默认）</option>
        <option value="exit">暂停新开仓并退出持仓</option>
      </select>
    </label>
    <label>新闻告警有效期（小时）
      <input type="number" min={1} max={24} step="any" required disabled={disabled}
        value={config.news_blackout_hours ?? 6}
        onChange={event => onChange({news_blackout_hours:Number(event.target.value)})}/>
    </label>
    <small className={mode === 'exit' ? 'red' : 'muted'}>
      {mode === 'notify' ? '保留告警和已开启的推送，新闻不会自动撤销入场或退出持仓。' :
        mode === 'exit' ? '生效中的高危新闻会撤销剩余入场，并触发剧本持仓退出。' :
          '生效中的高危新闻会暂停新开仓并撤销剩余入场，已有仓位继续管理。'}
      已忽略的新闻不触发上述动作。
    </small>
  </>
}
