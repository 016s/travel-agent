/** 一个条目到当天下一个条目的路程(挂在起点条目上)。四种状态(见 itineraryText.legIssue):
 * - none:没有路程。有下一个条目就显示淡色提示,可编辑时点开能补;没有下一个条目就什么都不显示。
 * - ok:路程对得上现在的前后条目,显示方式和耗时;用户手填的带「手填」标记。
 * - outdated:路程对不上、但没被用户手填过——助手会重新查,只是提醒,不需要用户操作。
 * - serious:路程对不上、且是用户手填的——助手不能擅自改,必须让用户知道并给出路(重新填写 / 清除 /
 *   到对话里让助手重新查),用 role="alert" 提高醒目程度。
 */
import type { ItineraryItem } from './itinerary'
import { legIssue, travelText } from './itineraryText'

const nameOf = (place: string): string => place || '未命名条目'

export default function TravelRow({
  item,
  next,
  editable,
  onEdit,
  onClear,
}: {
  item: ItineraryItem
  /** 这个条目按显示顺序的下一个条目;没有就是当天最后一站 */
  next: ItineraryItem | undefined
  /** 为真时,「还没有路程」可以点开编辑,严重问题有「重新填写」「清除这段路程」按钮 */
  editable: boolean
  /** 打开这个条目的编辑表单(「还没有路程」「重新填写」都走这里) */
  onEdit: () => void
  onClear: () => void
}) {
  const issue = legIssue(item, next)
  const nextName = next ? `「${nameOf(next.place)}」` : null

  if (issue === 'none') {
    if (!next) return null
    const text = `↓ 到${nextName} · 还没有路程`
    return editable ? (
      <button type="button" className="travel-row travel-row-missing" onClick={onEdit}>
        {text}
      </button>
    ) : (
      <p className="travel-row travel-row-missing">{text}</p>
    )
  }

  if (issue === 'ok') {
    return (
      <p className="travel-row travel-row-ok">
        ↓ 到{nextName} · {travelText(item.travel!)}
        {item.travel!.user_edited && <span className="travel-locked">手填</span>}
      </p>
    )
  }

  const was = `「${nameOf(item.travel!.from_place)}→${nameOf(item.travel!.to_place)}」`
  const oldText = travelText(item.travel!)
  const whereNow = nextName ? `现在下一站是${nextName}` : '现在是当天最后一站'

  if (issue === 'outdated') {
    return (
      <p className="travel-row travel-row-outdated">
        这段路原来是{was}
        {oldText ? `:${oldText}` : ''},{whereNow},待更新
      </p>
    )
  }

  // issue === 'serious':用户手填过的路程对不上了,助手不能擅自改,必须让用户决定
  return (
    <div className="travel-row travel-row-serious" role="alert">
      <p>
        你手填的路程{was}
        {oldText ? `:${oldText}` : ''}(手填)对不上了,{whereNow}。
        可以重新填写、清除这段路程,或者到对话里让助手重新查。
      </p>
      {editable && (
        <div className="travel-row-actions">
          <button type="button" className="btn btn-sm" onClick={onEdit}>
            重新填写
          </button>
          <button type="button" className="btn btn-sm btn-danger" onClick={onClear}>
            清除这段路程
          </button>
        </div>
      )}
    </div>
  )
}
