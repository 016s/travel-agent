import { expect, test } from 'vitest'

import { toMarkdown } from './exportMarkdown'
import type { Itinerary } from './itinerary'

const normal: Itinerary = {
  destination: '成都',
  start_date: '2026-05-01',
  travelers: 2,
  budget_level: '中等',
  assumptions: [],
  days: [
    {
      day: 1,
      date: '2026-05-01',
      items: [
        // 故意把下午排在上午前面:导出要和面板一样按时段排好
        { period: 'afternoon', place: '武侯祠', description: '三国文化', source: 'map', transport: '地铁', travel_minutes: 25 },
        { period: 'morning', place: '宽窄巷子', description: '逛老街', source: 'model' },
      ],
    },
    { day: 2, items: [{ period: 'evening', place: '锦里', description: '夜市', source: 'model' }] },
  ],
}

test('正常行程:按天、按时段组织,每个条目带来源标注', () => {
  expect(toMarkdown(normal)).toBe(
    [
      '# 成都行程',
      '',
      '2026-05-01 · 2 人 · 中等',
      '',
      '## 第 1 天 · 2026-05-01',
      '',
      '### 上午',
      '',
      '- **宽窄巷子**:逛老街(模型知识)',
      '',
      '### 下午',
      '',
      '- **武侯祠**:三国文化(地图数据)',
      '  - 交通:地铁 · 25 分钟',
      '',
      '## 第 2 天',
      '',
      '### 晚上',
      '',
      '- **锦里**:夜市(模型知识)',
      '',
    ].join('\n'),
  )
})

test('带「待更新」的条目照常导出,并标「未核对」;用户改过的条目标出自用户', () => {
  const edited: Itinerary = {
    destination: '成都',
    assumptions: [],
    days: [
      {
        day: 1,
        items: [
          { period: 'morning', place: '宽窄巷子', description: '逛老街', source: 'model', user_edited: true },
          {
            period: 'afternoon',
            place: '武侯祠',
            description: '三国文化',
            source: 'map',
            transport: '地铁',
            travel_minutes: 25,
            stale: true,
          },
        ],
      },
    ],
  }
  expect(toMarkdown(edited)).toBe(
    [
      '# 成都行程',
      '',
      '## 第 1 天',
      '',
      '### 上午',
      '',
      '- **宽窄巷子**:逛老街(用户改过)',
      '',
      '### 下午',
      '',
      '- **武侯祠**:三国文化(地图数据,未核对)',
      '  - 交通:地铁 · 25 分钟',
      '',
    ].join('\n'),
  )
})

test('自定义时段保留用户起的名字和位置;当天天气带来源;假设单独列出', () => {
  const it: Itinerary = {
    destination: '成都',
    assumptions: ['默认玩 2 天'],
    days: [
      {
        day: 1,
        date: '2026-05-01',
        weather: { summary: '小雨', temp_min: 17, temp_max: 22, precipitation_probability: 80 },
        items: [
          { period: 'evening', place: '锦里', description: '', source: 'model' },
          { period: 'evening', period_label: '夜宵', place: '蜀大侠火锅', description: '', source: 'model', user_edited: true },
        ],
      },
    ],
  }
  expect(toMarkdown(it)).toBe(
    [
      '# 成都行程',
      '',
      '待确认的假设:',
      '',
      '- 默认玩 2 天',
      '',
      '## 第 1 天 · 2026-05-01',
      '',
      '天气:小雨 17~22℃ 降水概率 80%(天气服务)',
      '',
      '### 晚上',
      '',
      '- **锦里**(模型知识)',
      '',
      '### 夜宵',
      '',
      '- **蜀大侠火锅**(用户改过)',
      '',
    ].join('\n'),
  )
})
