import { useEffect, useState } from 'react'
import type { FormEvent, KeyboardEvent, PointerEvent as ReactPointerEvent } from 'react'

import { downloadItineraryMarkdown, downloadItineraryPdf } from './exportActions'
import { FORECAST_WINDOW_DAYS, PERIODS, PERIOD_LABEL, SOURCE_LABEL } from './itinerary'
import type { Fact, Itinerary, ItineraryItem, Period } from './itinerary'
import { addItem, displayOrder, moveItem, removeItem, updateItem } from './itineraryEdit'
import type { DropTarget, ItemPatch, ItemRef, When } from './itineraryEdit'
import {
  FACT_KIND_LABEL,
  USER_EDITED_LABEL,
  factProvenance,
  isWebUrl,
  periodName,
  travelText,
  weatherParts,
} from './itineraryText'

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

const nameOf = (item: ItineraryItem) => item.place || '未命名条目'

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

/** 表单里的时段选择:上午/下午/晚上,或者自定义一个名字(自定义的条目不参与自动排序) */
type WhenValue = { kind: Period | 'custom'; label: string }

const whenValid = (w: WhenValue) => w.kind !== 'custom' || w.label.trim() !== ''

function WhenField({ value, onChange }: { value: WhenValue; onChange: (w: WhenValue) => void }) {
  return (
    <div className="when-field">
      <select
        aria-label="时段"
        value={value.kind}
        onChange={(e) => onChange({ ...value, kind: e.target.value as WhenValue['kind'] })}
      >
        {PERIODS.map((p) => (
          <option key={p} value={p}>
            {PERIOD_LABEL[p]}
          </option>
        ))}
        <option value="custom">自定义…</option>
      </select>
      {value.kind === 'custom' && (
        <input
          aria-label="自定义时段"
          placeholder="如:夜宵、10:30"
          maxLength={8}
          autoFocus // 选了「自定义…」才会出现,光标直接落进去等用户输入
          value={value.label}
          onChange={(e) => onChange({ ...value, label: e.target.value })}
        />
      )}
    </div>
  )
}

/** 编辑一个条目的时段、地点和描述。地点不能为空(要去掉条目请用删除),描述随意。 */
function ItemEditor({
  item,
  onSave,
  onCancel,
}: {
  item: ItineraryItem
  onSave: (patch: ItemPatch) => void
  onCancel: () => void
}) {
  const [place, setPlace] = useState(item.place)
  const [description, setDescription] = useState(item.description)
  const [when, setWhen] = useState<WhenValue>(
    item.period_label
      ? { kind: 'custom', label: item.period_label }
      : { kind: item.period, label: '' },
  )
  const valid = place.trim() !== '' && whenValid(when)

  function submit(e: FormEvent) {
    e.preventDefault()
    if (!valid) return
    onSave({
      place: place.trim(),
      description: description.trim(),
      ...(when.kind === 'custom' ? { label: when.label.trim() } : { period: when.kind }),
    })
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

/** 在某一天新增一个条目:选时段(可自定义)、写标题,可以同时写正文(和编辑时的两个空一致)。 */
function AddItem({ onAdd }: { onAdd: (when: When, place: string, description: string) => void }) {
  const [open, setOpen] = useState(false)
  const [when, setWhen] = useState<WhenValue>({ kind: 'morning', label: '' })
  const [place, setPlace] = useState('')
  const [description, setDescription] = useState('')
  // 标题和正文都可以先空着,之后再补;只要求时段选好了(选"自定义…"时要写上时段名)
  const valid = whenValid(when)

  function close() {
    setOpen(false)
    setPlace('')
    setDescription('')
  }

  function submit(e: FormEvent) {
    e.preventDefault()
    if (!valid) return
    onAdd(
      when.kind === 'custom' ? { label: when.label.trim() } : { period: when.kind },
      place.trim(),
      description.trim(),
    )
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

/** 指针下面是哪个缝隙(拖动时每个条目的上半和下半、空的一天,各有一个带 data-gap-* 的区域) */
function gapAt(x: number, y: number): DropTarget | null {
  const zone = document.elementFromPoint?.(x, y)?.closest<HTMLElement>('[data-gap-day]')
  if (!zone) return null
  return { day: Number(zone.dataset.gapDay), gap: Number(zone.dataset.gapIndex) }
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
                title="把当前行程下载为 PDF 文件"
                onClick={() => exportPdf(itinerary)}
              >
                导出 PDF
              </button>
              <button
                type="button"
                role="menuitem"
                title="把当前行程下载为 Markdown 文件"
                onClick={() => downloadItineraryMarkdown(itinerary)}
              >
                下载 Markdown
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
            return (
              <section
                key={day.day}
                aria-label={`第 ${day.day} 天`}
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
                <ul>
                  {items.map((item, index) => {
                    const ref = { day: dayIndex, index }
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
                              onSave={(patch) => apply(updateItem(itinerary, ref, patch))}
                              onCancel={() => setEditing(null)}
                            />
                          ) : (
                            <>
                              {item.place ? (
                                <strong>{item.place}</strong>
                              ) : (
                                // 标题可以先空着:显示一个淡色的说明,免得整行只剩按钮、看不出这是个条目
                                <strong className="untitled">未填写标题</strong>
                              )}
                              {item.description && <p>{item.description}</p>}
                              {travelText(item) && <p className="travel">{travelText(item)}</p>}
                              {item.facts?.map((fact, i) => (
                                <FactLine key={`${fact.kind}-${i}`} fact={fact} />
                              ))}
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
                          {item.stale && (
                            <span
                              className="source source-stale"
                              title="你改动后,这里的路程等信息可能已不准,等助手重新核对"
                            >
                              待更新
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
                    onAdd={(when, place, description) =>
                      apply(addItem(itinerary, dayIndex, when, place, description))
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
