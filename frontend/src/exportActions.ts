/** 导出的浏览器动作:复制到剪贴板、下载成文件。Markdown 本身由 exportMarkdown 生成。 */
import { itineraryToMarkdown } from './exportMarkdown'
import type { Itinerary } from './itinerary'

/** 复制失败(非 https、权限被拒等)时抛错,由调用方提示用户 */
export async function copyItineraryMarkdown(it: Itinerary): Promise<void> {
  await navigator.clipboard.writeText(itineraryToMarkdown(it))
}

export function downloadItineraryMarkdown(it: Itinerary): void {
  const url = URL.createObjectURL(new Blob([itineraryToMarkdown(it)], { type: 'text/markdown;charset=utf-8' }))
  const a = document.createElement('a')
  a.href = url
  // 目的地是自由文本,去掉文件名里不能用的字符
  a.download = `${it.destination.replace(/[\\/:*?"<>|]/g, '_')}行程.md`
  a.click()
  // 个别浏览器在 click 之后才开始读取,稍后再释放
  setTimeout(() => URL.revokeObjectURL(url), 1000)
}
