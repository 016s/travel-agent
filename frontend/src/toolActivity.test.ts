import { describe, expect, it } from 'vitest'

import { toolActivityText, withToolStatus } from './toolActivity'

describe('同时进行的查询进度', () => {
  it('一个查询:开始时显示,结束时清掉', () => {
    const started = withToolStatus([], 'running', '正在查询成都天气')
    expect(toolActivityText(started)).toBe('正在查询成都天气')
    expect(toolActivityText(withToolStatus(started, 'done', '正在查询成都天气'))).toBeNull()
  })

  it('几个同时进行:第一个结束时提示不会消失', () => {
    let running: string[] = []
    for (const label of ['查天气', '查景点', '联网搜索']) running = withToolStatus(running, 'running', label)
    expect(toolActivityText(running)).toBe('联网搜索(等 3 项查询同时进行)')

    running = withToolStatus(running, 'done', '查天气')
    expect(toolActivityText(running)).toBe('联网搜索(等 2 项查询同时进行)')
    running = withToolStatus(running, 'done', '联网搜索')
    expect(toolActivityText(running)).toBe('查景点')
    running = withToolStatus(running, 'error', '查景点')
    expect(toolActivityText(running)).toBeNull()
  })

  it('同名的查询各算各的:一个结束,另一个还在', () => {
    let running = withToolStatus([], 'running', '正在查询成都的路线')
    running = withToolStatus(running, 'running', '正在查询成都的路线')
    running = withToolStatus(running, 'done', '正在查询成都的路线')
    expect(toolActivityText(running)).toBe('正在查询成都的路线')
  })

  it('没有开始记录的结束事件不影响正在进行的', () => {
    const running = withToolStatus(['查景点'], 'done', '从没出现过')
    expect(running).toEqual(['查景点'])
  })

  it('不修改传进来的数组', () => {
    const before = ['a']
    withToolStatus(before, 'running', 'b')
    withToolStatus(before, 'done', 'a')
    expect(before).toEqual(['a'])
  })
})
