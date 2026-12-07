import { expect, test } from 'vitest'

import { itineraryToMarkdown } from './exportMarkdown'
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
  expect(itineraryToMarkdown(normal)).toBe(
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
  expect(itineraryToMarkdown(edited)).toBe(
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
  expect(itineraryToMarkdown(it)).toBe(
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

test('自由文本里的 Markdown 符号和换行不会破坏版式', () => {
  const it: Itinerary = {
    destination: '成都',
    assumptions: [],
    days: [
      {
        day: 1,
        items: [
          { period: 'morning', place: 'A*B_C [x]', description: '第一行\n第二行\n\n- 假列表', source: 'model', user_edited: true },
        ],
      },
    ],
  }
  expect(itineraryToMarkdown(it)).toBe(
    [
      '# 成都行程',
      '',
      '## 第 1 天',
      '',
      '### 上午',
      '',
      '- **A\\*B\\_C \\[x\\]**:第一行 第二行 - 假列表(用户改过)',
      '',
    ].join('\n'),
  )
})

test('用户自定义的时段即使和内置时段同名,也单独成一段', () => {
  const it: Itinerary = {
    destination: '成都',
    assumptions: [],
    days: [
      {
        day: 1,
        items: [
          { period: 'morning', place: '宽窄巷子', description: '', source: 'model' },
          { period: 'morning', period_label: '上午', place: '早茶', description: '', source: 'model', user_edited: true },
        ],
      },
    ],
  }
  expect(itineraryToMarkdown(it)).toBe(
    [
      '# 成都行程',
      '',
      '## 第 1 天',
      '',
      '### 上午',
      '',
      '- **宽窄巷子**(模型知识)',
      '',
      '### 上午',
      '',
      '- **早茶**(用户改过)',
      '',
    ].join('\n'),
  )
})

test('既是「用户改过」又是「待更新」的条目,两个标记都带上', () => {
  const it: Itinerary = {
    destination: '成都',
    assumptions: [],
    days: [
      {
        day: 1,
        items: [
          { period: 'morning', place: '武侯祠', description: '', source: 'map', transport: '地铁', user_edited: true, stale: true },
        ],
      },
    ],
  }
  expect(itineraryToMarkdown(it)).toContain('- **武侯祠**(用户改过,未核对)\n  - 交通:地铁')
})

test('现实信息带着来源、页面日期和查询日期导出;未确认的只写「未确认」', () => {
  const it: Itinerary = {
    destination: '成都',
    assumptions: [],
    days: [
      {
        day: 1,
        items: [
          {
            period: 'morning',
            place: '成都博物馆',
            description: '',
            source: 'model',
            facts: [
              {
                kind: 'opening_hours',
                text: '周二至周日 9:00-17:00',
                url: 'https://wlt.sc.gov.cn/notice',
                site_name: '四川省文旅厅',
                page_date: '2026-03-31',
                checked_on: '2026-12-07',
                official: true,
              },
              { kind: 'ticket_price', text: '免费', url: 'https://www.ctrip.com/x', site_name: '携程', checked_on: '2026-12-07' },
              { kind: 'closure', text: '未确认', unconfirmed: true },
            ],
          },
        ],
      },
    ],
  }
  expect(itineraryToMarkdown(it)).toBe(
    [
      '# 成都行程',
      '',
      '## 第 1 天',
      '',
      '### 上午',
      '',
      '- **成都博物馆**(模型知识)',
      '  - 开放时间:周二至周日 9:00-17:00(官方 · [四川省文旅厅](https://wlt.sc.gov.cn/notice) · 页面日期 2026-03-31 · 查询于 2026-12-07)',
      '  - 门票:免费([携程](https://www.ctrip.com/x) · 页面日期未知 · 查询于 2026-12-07)',
      '  - 闭馆:未确认',
      '',
    ].join('\n'),
  )
})

test('来源链接不是 http(s) 时导出里不写成链接', () => {
  const it: Itinerary = {
    destination: '成都',
    assumptions: [],
    days: [
      {
        day: 1,
        items: [
          {
            period: 'morning',
            place: 'x',
            description: '',
            source: 'model',
            facts: [{ kind: 'closure', text: '关闭', url: 'javascript:alert(1)', site_name: '坏站', checked_on: '2026-12-07' }],
          },
        ],
      },
    ],
  }
  const md = itineraryToMarkdown(it)
  expect(md).not.toContain('javascript:')
  expect(md).toContain('闭馆:关闭')
})

test('来源链接里的括号和空格不会截断 Markdown 链接', () => {
  const it: Itinerary = {
    destination: '成都',
    assumptions: [],
    days: [
      {
        day: 1,
        items: [
          {
            period: 'morning',
            place: 'x',
            description: '',
            source: 'model',
            facts: [{ kind: 'closure', text: '关闭', url: 'https://example.com/a(b) c', site_name: '站', checked_on: '2026-12-07' }],
          },
        ],
      },
    ],
  }
  expect(itineraryToMarkdown(it)).toContain('[站](https://example.com/a%28b%29%20c)')
})

test('来源里找不到数字的现实信息,导出里标「数字待核对」', () => {
  const it: Itinerary = {
    destination: '成都',
    assumptions: [],
    days: [
      {
        day: 1,
        items: [
          {
            period: 'morning',
            place: 'x',
            description: '',
            source: 'model',
            facts: [{ kind: 'ticket_price', text: '80 元', url: 'https://a.com/x', site_name: '甲', checked_on: '2026-12-07', needs_check: true }],
          },
        ],
      },
    ],
  }
  expect(itineraryToMarkdown(it)).toContain('门票:80 元([甲](https://a.com/x) · 页面日期未知 · 查询于 2026-12-07 · 数字待核对)')
})
