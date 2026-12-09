/** 导出的浏览器动作:下载成文件。Markdown 由 exportMarkdown 在前端生成,PDF 由后端生成。 */
import { apiFetch } from './api'
import { itineraryToMarkdown } from './exportMarkdown'
import type { Itinerary } from './itinerary'

/** 目的地是自由文本,去掉文件名里不能用的字符 */
const fileName = (it: Itinerary, ext: string): string => `${it.destination.replace(/[\\/:*?"<>|]/g, '_')}行程.${ext}`

function saveBlob(blob: Blob, name: string): void {
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = name
  a.click()
  // 个别浏览器在 click 之后才开始读取,稍后再释放
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}

export function downloadItineraryMarkdown(it: Itinerary): void {
  saveBlob(new Blob([itineraryToMarkdown(it)], { type: 'text/markdown;charset=utf-8' }), fileName(it, 'md'))
}

/** 把面板上的行程交给后端排成 PDF 再下载。失败时抛出带原因的错误,由调用方提示用户。 */
export async function downloadItineraryPdf(it: Itinerary): Promise<void> {
  let res: Response
  try {
    res = await apiFetch('/api/export/pdf', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(it),
    })
  } catch {
    throw new Error('无法连接后端,请稍后重试')
  }
  if (res.status === 429) throw new Error('导出太频繁,请稍后再试')
  if (!res.ok) throw new Error(`导出 PDF 失败(HTTP ${res.status})`)
  saveBlob(await res.blob(), fileName(it, 'pdf'))
}
