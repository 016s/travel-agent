/** 同一轮里模型会同时发起好几个查询(天气、地图、联网搜索……),后端并发执行,每个都会单独报「开始」和「结束」。
 * 这里把它们合起来显示:还有没结束的,就一直显示提示;全部结束才清掉。 */

/** 按一条进度事件更新「正在进行的查询」(按开始的先后排列)。结束或出错时去掉一条同名的;没记录过的结束事件不影响别的。 */
export function withToolStatus(running: string[], status: string, label: string): string[] {
  if (status === 'running') return [...running, label]
  const at = running.indexOf(label)
  return at === -1 ? running : [...running.slice(0, at), ...running.slice(at + 1)]
}

/** 提示文字:一个就写它自己,几个同时进行就写最新开始的那个再加「等 N 项」;没有就是 null(不显示)。 */
export function toolActivityText(running: string[]): string | null {
  if (running.length === 0) return null
  const latest = running[running.length - 1]
  return running.length === 1 ? latest : `${latest}(等 ${running.length} 项查询同时进行)`
}
