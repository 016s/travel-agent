import { FORECAST_WINDOW_DAYS, PERIODS } from './itinerary'
import type { Itinerary, Period, Source } from './itinerary'

const PERIOD_LABEL: Record<Period, string> = { morning: '上午', afternoon: '下午', evening: '晚上' }
const SOURCE_LABEL: Record<Source, string> = {
  map: '地图数据',
  weather: '天气服务',
  model: '模型知识',
}

const DAY_MS = 24 * 60 * 60 * 1000

/** 这天没有天气时给用户看的说明:日期还太远就告诉他什么时候能查,否则只说没有数据。 */
function weatherMissingText(date?: string): string {
  if (date) {
    const day = new Date(`${date}T00:00:00`)
    if (!Number.isNaN(day.getTime())) {
      const today = new Date()
      today.setHours(0, 0, 0, 0)
      if (Math.round((day.getTime() - today.getTime()) / DAY_MS) >= FORECAST_WINDOW_DAYS) {
        return `出行前 ${FORECAST_WINDOW_DAYS} 天内可查看预报`
      }
    }
  }
  return '暂无天气数据'
}

export default function ItineraryPanel({ itinerary }: { itinerary: Itinerary | null }) {
  if (!itinerary) {
    return (
      <aside className="itinerary itinerary-empty" aria-label="行程面板">
        <header className="panel-head">
          <h2>行程草稿</h2>
          <span className="meta">尚未生成</span>
        </header>
        <div className="canvas-empty">
          <div>
            <span className="label">Draft</span>
            <div className="rule" aria-hidden="true" />
            <p>还没有行程。告诉我你想去哪里,我会先给你一版草稿。</p>
          </div>
        </div>
      </aside>
    )
  }

  const summary = [
    itinerary.start_date,
    itinerary.travelers ? `${itinerary.travelers} 人` : null,
    itinerary.budget_level,
  ].filter(Boolean)

  return (
    <aside className="itinerary" aria-label="行程面板">
      <header className="panel-head">
        <h2>行程草稿</h2>
        <span className="meta">
          {itinerary.days.length > 0 ? `${itinerary.days.length} 天` : '草稿中'}
        </span>
      </header>
      <div className="plan">
        <div className="plan-head">
          <div>
            <h3 className="plan-title">{itinerary.destination}行程</h3>
            {summary.length > 0 && (
              <p className="plan-sub">
                {summary.map((s) => (
                  <span key={s}>{s}</span>
                ))}
              </p>
            )}
          </div>
          <span className="plan-tag">{itinerary.assumptions.length > 0 ? '待确认' : '已确认'}</span>
        </div>
        {itinerary.assumptions.length > 0 && (
          <section aria-label="待确认的假设" className="itinerary-assumptions">
            <h4>我做了这些假设,请确认或告诉我要改哪里</h4>
            <ul>
              {itinerary.assumptions.map((a, i) => (
                <li key={`${i}-${a}`}>{a}</li>
              ))}
            </ul>
          </section>
        )}
        <div className="days">
          {itinerary.days.map((day, index) => (
            <section
              key={day.day}
              aria-label={`第 ${day.day} 天`}
              className={`itinerary-day${index === 0 ? ' is-first' : ''}`}
            >
              <h4>
                第 {day.day} 天{day.date && <small>{day.date}</small>}
              </h4>
              {day.weather ? (
                <p className="day-weather" aria-label="天气预报">
                  <span>{day.weather.summary}</span>
                  {day.weather.temp_min != null && day.weather.temp_max != null && (
                    <span>{`${day.weather.temp_min}~${day.weather.temp_max}℃`}</span>
                  )}
                  {day.weather.precipitation_probability != null && (
                    <span>{`降水概率 ${day.weather.precipitation_probability}%`}</span>
                  )}
                  <span className="source source-weather">{SOURCE_LABEL.weather}</span>
                </p>
              ) : (
                <p className="day-weather day-weather-missing" aria-label="天气预报">
                  <span>{weatherMissingText(day.date)}</span>
                </p>
              )}
              <ul>
                {PERIODS.flatMap((period) =>
                  day.items
                    .filter((item) => item.period === period)
                    .map((item, i) => (
                      <li key={`${period}-${i}`} data-place={item.place} data-source={item.source}>
                        <span className="period">{PERIOD_LABEL[period]}</span>
                        <div className="item-body">
                          <strong>{item.place}</strong>
                          {item.description && <p>{item.description}</p>}
                          {(item.transport || item.travel_minutes != null) && (
                            <p className="travel">
                              {item.transport}
                              {item.transport && item.travel_minutes != null && ' · '}
                              {item.travel_minutes != null && `${item.travel_minutes} 分钟`}
                            </p>
                          )}
                        </div>
                        <span className="item-tags">
                          <span className={`source source-${item.source}`}>
                            {SOURCE_LABEL[item.source]}
                          </span>
                          {item.no_map_data && <span className="source source-nomap">无实时地图数据</span>}
                        </span>
                      </li>
                    )),
                )}
              </ul>
            </section>
          ))}
        </div>
      </div>
    </aside>
  )
}
