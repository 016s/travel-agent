import { PERIODS } from './itinerary'
import type { Itinerary, Period, Source } from './itinerary'

const PERIOD_LABEL: Record<Period, string> = { morning: '上午', afternoon: '下午', evening: '晚上' }
const SOURCE_LABEL: Record<Source, string> = {
  map: '地图数据',
  weather: '天气服务',
  model: '模型知识',
}

export default function ItineraryPanel({ itinerary }: { itinerary: Itinerary | null }) {
  if (!itinerary) {
    return (
      <aside className="itinerary itinerary-empty" aria-label="行程面板">
        <p>还没有行程。告诉我你想去哪里,我会先给你一版草稿。</p>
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
      <header>
        <h2>{itinerary.destination}行程</h2>
        {summary.length > 0 && (
          <p className="itinerary-summary">
            {summary.map((s) => (
              <span key={s}>{s}</span>
            ))}
          </p>
        )}
      </header>
      {itinerary.assumptions.length > 0 && (
        <section aria-label="待确认的假设" className="itinerary-assumptions">
          <h3>我做了这些假设,请确认或告诉我要改哪里</h3>
          <ul>
            {itinerary.assumptions.map((a, i) => (
              <li key={`${i}-${a}`}>{a}</li>
            ))}
          </ul>
        </section>
      )}
      {itinerary.days.map((day) => (
        <section key={day.day} aria-label={`第 ${day.day} 天`} className="itinerary-day">
          <h3>
            第 {day.day} 天{day.date && <small>{day.date}</small>}
          </h3>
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
                    <span className={`source source-${item.source}`}>{SOURCE_LABEL[item.source]}</span>
                  </li>
                )),
            )}
          </ul>
        </section>
      ))}
    </aside>
  )
}
