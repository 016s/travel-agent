import { useEffect, useState } from 'react'
import type { FormEvent, KeyboardEvent, PointerEvent as ReactPointerEvent } from 'react'

import DayRouteMap from './DayRouteMap'
import { downloadItineraryMarkdown, downloadItineraryPdf } from './exportActions'
import { FORECAST_WINDOW_DAYS, PERIODS, PERIOD_LABEL, SOURCE_LABEL } from './itinerary'
import type { Fact, Itinerary, ItemLink, ItineraryItem, Period } from './itinerary'
import { addItem, clearTravel, displayOrder, moveItem, removeItem, updateItem } from './itineraryEdit'
import type { DropTarget, ItemPatch, ItemRef, TravelPatch, When } from './itineraryEdit'
import {
  FACT_KIND_LABEL,
  USER_EDITED_LABEL,
  factProvenance,
  isWebUrl,
  linkLabel,
  periodName,
  weatherParts,
} from './itineraryText'
import { routeMapKey, useRouteMaps } from './routeMap'
import TravelRow from './TravelRow'

const DAY_MS = 24 * 60 * 60 * 1000
// 路程耗时的上限(分钟):72 小时,够用又能拦住明显打错的数字
const MAX_TRAVEL_MINUTES = 4320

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

const nameOf = (item: ItineraryItem) => item.place || '未命名条目'

/** 条目下面的「了解更多」:每个链接在新标签页里打开,点开是介绍这个地方的网页。只认 http(s) 地址
 * (javascript: 之类的绝不渲染成链接,即使数据没经过解析直接传进来);不放图片、不做预览。 */
function ItemLinks({ links }: { links: ItemLink[] | undefined }) {
  const safe = (links ?? []).filter((l) => isWebUrl(l.url))
  if (safe.length === 0) return null
  return (
    <p className="item-links">
      <span className="item-links-label">了解更多:</span>
      {safe.map((link) => (
        <a key={link.url} href={link.url} target="_blank" rel="noopener noreferrer">
          {linkLabel(link)}
        </a>
      ))}
    </p>
  )
}

/** 耗时输入框的内容是否合法:可以空着;填了就必须是 0~MAX_TRAVEL_MINUTES 的整数 */
function validMinutes(raw: string): boolean {
  const t = raw.trim()
  if (t === '') return true
  return /^\d+$/.test(t) && Number(t) <= MAX_TRAVEL_MINUTES
}

function parseMinutes(raw: string): number | null {
  const t = raw.trim()
  return t === '' ? null : Number(t)
}

/** 插入这个时段的新条目,它会排在哪个条目前面(没有就是会成为当天最后一个,路程就填不了)。
 * 和 itineraryEdit.ts 里 slotFor 的插入位置算法一致,这里只是提前算一遍给「添加条目」表单用。 */
function nextAfterInsert(dayItems: ItineraryItem[], period: Period): ItineraryItem | undefined {
  const rank = (p: Period) => PERIODS.indexOf(p)
  const sorted = displayOrder(dayItems)
  let at = 0
  sorted.forEach((item, i) => {
    if (rank(item.period) <= rank(period)) at = i + 1
  })
  return sorted[at]
}

/** 条目上的一条现实信息:有来源就带「来源」小标记(点开看网站、链接、页面日期、查询日期),
 * 没有可靠来源就标「未确认」,不显示具体数字。 */
function FactLine({ fact }: { fact: Fact }) {
  const [open, setOpen] = useState(false)
  const label = FACT_KIND_LABEL[fact.kind]
  if (fact.unconfirmed || !fact.url) {
    return (
      <p className="fact">
        <span className="fact-kind">{label}</span>
        <span className="source source-unconfirmed">未确认</span>
      </p>
    )
  }
  return (
    <div className="fact">
      <p>
        <span className="fact-kind">{label}</span>
        {fact.text}
        {fact.official && <span className="source source-official">官方</span>}
        {fact.needs_check && (
          <span className="source source-unconfirmed" title="来源的摘要里没有找到这里的数字,请点开来源核对">
            数字待核对
          </span>
        )}
        <button
          type="button"
          className="source source-link"
          aria-expanded={open}
          aria-label={`${label}的来源`}
          onClick={() => setOpen(!open)}
        >
          来源
        </button>
      </p>
      {open && (
        <p className="fact-detail">
          {fact.site_name && <span>{fact.site_name} · </span>}
          {isWebUrl(fact.url) ? (
            <a href={fact.url} target="_blank" rel="noopener noreferrer">
              {fact.url.replace(/^https?:\/\//i, '')}
            </a>
          ) : (
            <span>链接无效</span>
          )}
          <span> · {factProvenance(fact)}</span>
        </p>
      )}
    </div>
  )
}

/** 表单里的时段选择:只有上午、下午、晚上 */
function WhenField({ value, onChange }: { value: Period; onChange: (p: Period) => void }) {
  return (
    <div className="when-field">
      <select aria-label="时段" value={value} onChange={(e) => onChange(e.target.value as Period)}>
        {PERIODS.map((p) => (
          <option key={p} value={p}>
            {PERIOD_LABEL[p]}
          </option>
        ))}
      </select>
    </div>
  )
}

/** 出行方式、耗时的两个输入框,「到下一站」的说明;当天最后一站(没有下一个条目)时禁用并解释原因。
 * mode/minutes 由外层状态管理,这里只负责展示和把改动交给外层(touched 回调用来判断「有没有真的改过」:
 * 只改了地点/描述/时段、没碰这两个框时,已有的路程要原样保留,不能被悄悄重写成当前显示的值)。 */
function TravelFields({
  nextPlace,
  mode,
  minutes,
  onChange,
}: {
  nextPlace: string | undefined
  mode: string
  minutes: string
  onChange: (mode: string, minutes: string) => void
}) {
  const disabled = nextPlace === undefined
  return (
    <div className="travel-fields">
      <p className="travel-fields-hint">
        {disabled ? '这是当天最后一站,没有下一站可以填路程' : `到下一站「${nextPlace || '未命名条目'}」:`}
      </p>
      <input
        aria-label="出行方式"
        placeholder="如:地铁、步行"
        value={mode}
        disabled={disabled}
        onChange={(e) => onChange(e.target.value, minutes)}
      />
      <input
        aria-label="耗时(分钟)"
        type="number"
        min={0}
        max={MAX_TRAVEL_MINUTES}
        step={1}
        placeholder="分钟"
        value={minutes}
        disabled={disabled}
        onChange={(e) => onChange(mode, e.target.value)}
      />
    </div>
  )
}

/** 编辑一个条目的时段、地点、描述和到下一站的路程。地点不能为空(要去掉条目请用删除),描述随意。
 * 只有真的碰过出行方式、耗时这两个框,保存时才会写入路程(没碰就保持原样,不会被悄悄锁成手填)。 */
function ItemEditor({
  item,
  next,
  onSave,
  onCancel,
}: {
  item: ItineraryItem
  /** 这个条目按显示顺序的下一个条目;没有就是当天最后一站 */
  next: ItineraryItem | undefined
  onSave: (patch: ItemPatch) => void
  onCancel: () => void
}) {
  const [place, setPlace] = useState(item.place)
  const [description, setDescription] = useState(item.description)
  // 旧数据里自定义时段的条目,下拉里显示它兼容用的时段;保存后就变回普通时段
  const [when, setWhen] = useState<Period>(item.period)
  const [mode, setMode] = useState(item.travel?.mode ?? '')
  const [minutes, setMinutes] = useState(item.travel?.minutes != null ? String(item.travel.minutes) : '')
  const [travelTouched, setTravelTouched] = useState(false)
  const valid = place.trim() !== '' && validMinutes(minutes)

  function submit(e: FormEvent) {
    e.preventDefault()
    if (!valid) return
    const travel: TravelPatch | undefined = travelTouched ? { mode, minutes: parseMinutes(minutes) } : undefined
    onSave({ place: place.trim(), description: description.trim(), period: when, ...(travel && { travel }) })
  }

  return (
    <form
      className="item-editor"
      onSubmit={submit}
      onKeyDown={(e: KeyboardEvent) => e.key === 'Escape' && onCancel()}
    >
      <WhenField value={when} onChange={setWhen} />
      <input aria-label="地点" value={place} onChange={(e) => setPlace(e.target.value)} autoFocus />
      <textarea
        aria-label="描述"
        rows={2}
        value={description}
        onChange={(e) => setDescription(e.target.value)}
      />
      <TravelFields
        nextPlace={next?.place}
        mode={mode}
        minutes={minutes}
        onChange={(m, min) => {
          setMode(m)
          setMinutes(min)
          setTravelTouched(true)
        }}
      />
      <div className="item-actions">
        <button type="submit" className="btn btn-primary" disabled={!valid}>
          保存
        </button>
        <button type="button" className="btn" onClick={onCancel}>
          取消
        </button>
      </div>
    </form>
  )
}

/** 在某一天新增一个条目:选时段(上午、下午、晚上)、写标题,可以同时写正文和到下一站的路程
 * (和编辑时的空一致)。只有时段是必需的,其余都可以先空着,之后再补。 */
function AddItem({
  dayItems,
  onAdd,
}: {
  dayItems: ItineraryItem[]
  onAdd: (when: When, place: string, description: string, travel?: TravelPatch) => void
}) {
  const [open, setOpen] = useState(false)
  const [when, setWhen] = useState<Period>('morning')
  const [place, setPlace] = useState('')
  const [description, setDescription] = useState('')
  const [mode, setMode] = useState('')
  const [minutes, setMinutes] = useState('')
  const valid = validMinutes(minutes)
  const next = nextAfterInsert(dayItems, when)

  function close() {
    setOpen(false)
    setPlace('')
    setDescription('')
    setMode('')
    setMinutes('')
  }

  function submit(e: FormEvent) {
    e.preventDefault()
    if (!valid) return
    const minutesNum = parseMinutes(minutes)
    const travel: TravelPatch | undefined = mode.trim() !== '' || minutesNum != null ? { mode, minutes: minutesNum } : undefined
    // 标题和正文都可以先空着,之后再补;时段总是选着的
    onAdd({ period: when }, place.trim(), description.trim(), travel)
    close()
  }

  if (!open) {
    return (
      <button type="button" className="btn btn-add" onClick={() => setOpen(true)}>
        + 添加条目
      </button>
    )
  }
  return (
    <form
      className="item-editor add-item-form"
      onSubmit={submit}
      onKeyDown={(e: KeyboardEvent) => e.key === 'Escape' && close()}
    >
      <WhenField value={when} onChange={setWhen} />
      <input
        aria-label="地点"
        placeholder="输入行程标题,如:宽窄巷子"
        value={place}
        onChange={(e) => setPlace(e.target.value)}
        autoFocus
      />
      <textarea
        aria-label="描述"
        placeholder="输入正文,如:逛老街、喝盖碗茶"
        rows={2}
        value={description}
        onChange={(e) => setDescription(e.target.value)}
      />
      <TravelFields
        nextPlace={next?.place}
        mode={mode}
        minutes={minutes}
        onChange={(m, min) => {
          setMode(m)
          setMinutes(min)
        }}
      />
      <div className="item-actions">
        <button type="submit" className="btn btn-primary" disabled={!valid}>
          添加
        </button>
        <button type="button" className="btn" onClick={close}>
          取消
        </button>
      </div>
    </form>
  )
}

/** 正在拖动的条目:from 是被拖的条目,x/y 是指针位置,over 是指针此刻落在哪个缝隙上 */
type Drag = { from: ItemRef; x: number; y: number; over: DropTarget | null }

/** 指针下面是哪个缝隙(拖动时每个条目的上半和下半、空的一天,各有一个带 data-gap-* 的区域)。
 * 指针在某一天的范围里、但不在任何感应区上(标题旁边、条目之间的空隙、「添加条目」那里)时,
 * 按指针高度算:在哪个条目中线之上就是它前面的缝隙,都不是就是最后一个缝隙。
 * 条目最终放在哪由 moveItem 按时段范围决定(跨天时归并到那天自己的时段范围里)。 */
function gapAt(x: number, y: number): DropTarget | null {
  const hit = document.elementFromPoint?.(x, y)
  const zone = hit?.closest<HTMLElement>('[data-gap-day]')
  if (zone) return { day: Number(zone.dataset.gapDay), gap: Number(zone.dataset.gapIndex) }
  const section = hit?.closest<HTMLElement>('[data-day-index]')
  if (!section) return null
  const rows = Array.from(section.querySelector('ul')?.children ?? [])
  const above = rows.findIndex((row) => {
    const box = row.getBoundingClientRect()
    return y < box.top + box.height / 2
  })
  return { day: Number(section.dataset.dayIndex), gap: above === -1 ? rows.length : above }
}

/**
 * 行程草稿面板。传了 onChange 才能编辑(改字、删、增、拖动);不传就是只读。
 * 改动只通过 onChange 交给上层,这里不保存、不通知后端。
 * unsynced:上层告诉面板,有改动还没让助手知道,面板据此显示提示。
 * 撤销用快捷键 Ctrl+Z,由上层处理,面板上不放按钮。
 *
 * 拖动用指针事件自己实现,而不是浏览器自带的拖放:自带的拖放进行中滚轮不能滚动页面。
 */
export default function ItineraryPanel({
  itinerary,
  onChange,
  onSync,
  unsynced = false,
}: {
  itinerary: Itinerary | null
  onChange?: (next: Itinerary) => void
  /** 传了才能点"同步"(没有保存的会话、助手正在回复时不传) */
  onSync?: () => void
  unsynced?: boolean
}) {
  const [editing, setEditing] = useState<ItemRef | null>(null)
  const [drag, setDrag] = useState<Drag | null>(null)
  const [exportingPdf, setExportingPdf] = useState(false)
  const routeMaps = useRouteMaps()
  // 行程被换掉(撤销、助手推来新行程)后,正在编辑的下标可能已经指向别的条目
  const [seen, setSeen] = useState(itinerary)
  if (seen !== itinerary) {
    setSeen(itinerary)
    setEditing(null)
  }

  async function exportPdf(it: Itinerary) {
    setExportingPdf(true)
    try {
      await downloadItineraryPdf(it)
    } catch (err) {
      window.alert(err instanceof Error ? err.message : '导出 PDF 失败')
    } finally {
      setExportingPdf(false)
    }
  }

  function apply(next: Itinerary) {
    setEditing(null)
    onChange?.(next)
  }

  useEffect(() => {
    if (!drag) return
    const track = (x: number, y: number) =>
      setDrag((d) => d && { ...d, x, y, over: gapAt(x, y) })
    const onMove = (e: PointerEvent) => track(e.clientX, e.clientY)
    // 滚轮滚动时指针没动,但指针下面的内容变了,要按新位置重新找缝隙
    const onScroll = () => track(drag.x, drag.y)
    const onUp = () => {
      setDrag(null)
      if (drag.over && itinerary) apply(moveItem(itinerary, drag.from, drag.over))
    }
    const cancel = () => setDrag(null)
    const onKey = (e: globalThis.KeyboardEvent) => e.key === 'Escape' && cancel()
    document.addEventListener('pointermove', onMove)
    document.addEventListener('pointerup', onUp)
    document.addEventListener('pointercancel', cancel)
    document.addEventListener('keydown', onKey)
    window.addEventListener('scroll', onScroll, true)
    return () => {
      document.removeEventListener('pointermove', onMove)
      document.removeEventListener('pointerup', onUp)
      document.removeEventListener('pointercancel', cancel)
      document.removeEventListener('keydown', onKey)
      window.removeEventListener('scroll', onScroll, true)
    }
    // apply 只用到 onChange,放进依赖即可
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [drag, itinerary, onChange])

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

  const editable = onChange !== undefined
  const over = drag?.over ?? null

  function startDrag(e: ReactPointerEvent, from: ItemRef) {
    if (e.button !== 0) return
    e.preventDefault() // 不要在拖动时选中文字
    setEditing(null)
    setDrag({ from, x: e.clientX, y: e.clientY, over: null })
  }

  const dragged = drag ? displayOrder(itinerary.days[drag.from.day]?.items ?? [])[drag.from.index] : null

  const summary = [
    itinerary.start_date,
    itinerary.travelers ? `${itinerary.travelers} 人` : null,
    itinerary.budget_level,
  ].filter(Boolean)

  return (
    <aside className={`itinerary${drag ? ' is-dragging' : ''}`} aria-label="行程面板">
      <header className="panel-head">
        <h2>行程草稿</h2>
        <span className="meta">
          {unsynced && <span className="unsynced">有未同步的改动</span>}
          <button
            type="button"
            // 复用主按钮的两套颜色:有改动可点时醒目,没有改动时变灰,一眼看出能不能点
            className="btn btn-tool btn-primary"
            title={unsynced ? '让助手知道你在面板里的改动' : '没有未同步的改动'}
            disabled={!unsynced || !onSync}
            onClick={onSync}
          >
            同步
          </button>
          {/* 导出:鼠标放上去(或键盘聚焦)时展开两个选项,平时只占一个按钮的位置 */}
          <span className="export-menu">
            <button type="button" className="btn btn-tool" aria-haspopup="menu" disabled={exportingPdf}>
              {exportingPdf ? '导出中…' : '导出'}
            </button>
            <span className="export-options" role="menu">
              <button
                type="button"
                role="menuitem"
                title="把当前行程导出为 PDF 文件"
                onClick={() => exportPdf(itinerary)}
              >
                导出 PDF
              </button>
              <button
                type="button"
                role="menuitem"
                title="把当前行程导出为 Markdown 文件"
                onClick={() => downloadItineraryMarkdown(itinerary)}
              >
                导出 Markdown
              </button>
            </span>
          </span>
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
          {itinerary.days.map((day, dayIndex) => {
            const items = displayOrder(day.items)
            // 路线图按面板上显示的顺序发地名;状态按「目的地 + 第几天」存,换了行程就是全新的
            const places = items.map((item) => item.place.trim())
            const mapId = `${itinerary.destination}#${day.day}`
            const mapKey = routeMapKey(itinerary.destination, places)
            const dayMap = routeMaps.maps[mapId]
            const numbered = dayMap?.key === mapKey ? dayMap.result : null
            return (
              <section
                key={day.day}
                aria-label={`第 ${day.day} 天`}
                data-day-index={dayIndex}
                className={`itinerary-day${dayIndex === 0 ? ' is-first' : ''}`}
              >
                <h4>
                  第 {day.day} 天{day.date && <small>{day.date}</small>}
                </h4>
                {day.weather ? (
                  <p className="day-weather" aria-label="天气预报">
                    {weatherParts(day.weather).map((part, i) => (
                      <span key={i}>{part}</span>
                    ))}
                    <span className="source source-weather">{SOURCE_LABEL.weather}</span>
                  </p>
                ) : (
                  <p className="day-weather day-weather-missing" aria-label="天气预报">
                    <span>{weatherMissingText(day.date)}</span>
                  </p>
                )}
                {places.some(Boolean) && (
                  <DayRouteMap
                    day={day.day}
                    map={dayMap}
                    currentKey={mapKey}
                    places={places}
                    onToggle={() => routeMaps.toggle(mapId, itinerary.destination, places)}
                    onLoad={() => routeMaps.load(mapId, itinerary.destination, places)}
                    onUnavailable={() => routeMaps.interactiveFailed(mapId, itinerary.destination, places)}
                  />
                )}
                <ul>
                  {items.map((item, index) => {
                    const ref = { day: dayIndex, index }
                    const next = items[index + 1]
                    const stop = numbered?.labels[index] ?? null
                    const isEditing = editing?.day === dayIndex && editing.index === index
                    const lineTop = over?.day === dayIndex && over.gap === index
                    const lineBottom =
                      over?.day === dayIndex && over.gap === items.length && index === items.length - 1
                    const classes = [
                      editable && 'is-editable',
                      drag?.from.day === dayIndex && drag.from.index === index && 'is-dragged',
                      lineTop && 'drop-line-top',
                      lineBottom && 'drop-line-bottom',
                    ]
                      .filter(Boolean)
                      .join(' ')
                    return (
                      <li
                        key={`${dayIndex}-${index}`}
                        className={classes || undefined}
                        data-place={item.place}
                        data-source={item.source}
                      >
                        {editable && (
                          <button
                            type="button"
                            className="drag-handle"
                            aria-label={`拖动 ${nameOf(item)}`}
                            title="按住拖动,可放到任意两个条目之间"
                            disabled={isEditing}
                            onPointerDown={(e) => startDrag(e, ref)}
                          >
                            <span aria-hidden="true">⋮⋮</span>
                          </button>
                        )}
                        <span className="period">{periodName(item)}</span>
                        <div className="item-body">
                          {isEditing ? (
                            <ItemEditor
                              item={item}
                              next={next}
                              onSave={(patch) => apply(updateItem(itinerary, ref, patch))}
                              onCancel={() => setEditing(null)}
                            />
                          ) : (
                            <>
                              <div className="item-head">
                                {stop && (
                                  // 和路线图上的标记同一个编号;只在图是按当前行程画的时候才显示
                                  <span className="stop-badge" aria-label={`路线图编号 ${stop}`}>
                                    {stop}
                                  </span>
                                )}
                                {item.place ? (
                                  <strong>{item.place}</strong>
                                ) : (
                                  // 标题可以先空着:显示一个淡色的说明,免得整行只剩按钮、看不出这是个条目
                                  <strong className="untitled">未填写标题</strong>
                                )}
                              </div>
                              {item.description && <p>{item.description}</p>}
                              <TravelRow
                                item={item}
                                next={next}
                                editable={editable}
                                onEdit={() => setEditing(ref)}
                                onClear={() => apply(clearTravel(itinerary, ref))}
                              />
                              {item.facts?.map((fact, i) => (
                                <FactLine key={`${fact.kind}-${i}`} fact={fact} />
                              ))}
                              <ItemLinks links={item.links} />
                              {editable && (
                                <div className="item-actions">
                                  <button
                                    type="button"
                                    className="btn btn-sm"
                                    aria-label={`编辑 ${nameOf(item)}`}
                                    onClick={() => setEditing(ref)}
                                  >
                                    编辑
                                  </button>
                                  <button
                                    type="button"
                                    className="btn btn-sm btn-danger"
                                    aria-label={`删除 ${nameOf(item)}`}
                                    onClick={() => apply(removeItem(itinerary, ref))}
                                  >
                                    删除
                                  </button>
                                </div>
                              )}
                            </>
                          )}
                        </div>
                        <span className="item-tags">
                          {item.user_edited ? (
                            // 用户改过的内容出自用户,不再标地图/模型来源
                            <span className="source source-user">{USER_EDITED_LABEL}</span>
                          ) : (
                            <>
                              <span className={`source source-${item.source}`}>
                                {SOURCE_LABEL[item.source]}
                              </span>
                              {item.no_map_data && (
                                <span className="source source-nomap">无实时地图数据</span>
                              )}
                            </>
                          )}
                          {!item.facts?.length && !item.user_edited && (
                            <span
                              className="source source-unconfirmed"
                              title="开放时间、门票这类信息没有联网核实过,出行前请自行确认"
                            >
                              未查证
                            </span>
                          )}
                        </span>
                        {drag && (
                          <>
                            {/* 拖动时盖在条目上的两个感应区:上半是"放到它前面",下半是"放到它后面" */}
                            <span className="drop-zone drop-zone-top" data-gap-day={dayIndex} data-gap-index={index} />
                            <span
                              className="drop-zone drop-zone-bottom"
                              data-gap-day={dayIndex}
                              data-gap-index={index + 1}
                            />
                          </>
                        )}
                      </li>
                    )
                  })}
                </ul>
                {drag && items.length === 0 && (
                  <div
                    className={`day-drop${over?.day === dayIndex ? ' is-over' : ''}`}
                    data-gap-day={dayIndex}
                    data-gap-index={0}
                  >
                    放到第 {day.day} 天
                  </div>
                )}
                {editable && (
                  <AddItem
                    dayItems={day.items}
                    onAdd={(when, place, description, travel) =>
                      apply(addItem(itinerary, dayIndex, when, place, description, travel))
                    }
                  />
                )}
              </section>
            )
          })}
        </div>
      </div>
      {drag && dragged && (
        <div className="drag-ghost" style={{ left: drag.x + 14, top: drag.y + 14 }}>
          {nameOf(dragged)}
        </div>
      )}
    </aside>
  )
}
