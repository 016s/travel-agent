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
        { period: 'afternoon', place: '武侯祠', description: '三国文化', source: 'map' },
        {
          period: 'morning',
          place: '宽窄巷子',
          description: '逛老街',
          source: 'model',
          travel: { from_place: '宽窄巷子', to_place: '武侯祠', mode: '地铁', minutes: 25 },
        },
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
      '  - 到「武侯祠」:地铁 · 25 分钟',
      '',
      '### 下午',
      '',
      '- **武侯祠**:三国文化(地图数据)',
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

test('路程:手填的标「(手填)」;对不上现在下一站的写「未核对」;当天最后一站没有路程就不写', () => {
  const it: Itinerary = {
    destination: '成都',
    assumptions: [],
    days: [
      {
        day: 1,
        items: [
          {
            period: 'morning',
            place: '宽窄巷子',
            description: '逛老街',
            source: 'model',
            user_edited: true,
            travel: { from_place: '宽窄巷子', to_place: '武侯祠', mode: '步行', minutes: 20, user_edited: true },
          },
          {
            period: 'afternoon',
            place: '武侯祠',
            description: '三国文化',
            source: 'map',
            travel: { from_place: '武侯祠', to_place: '锦里', mode: '地铁', minutes: 25 }, // 下一站其实是春熙路:对不上
          },
          { period: 'evening', place: '春熙路', description: '', source: 'model' },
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
      '- **宽窄巷子**:逛老街(用户改过)',
      '  - 到「武侯祠」:步行 · 20 分钟(手填)',
      '',
      '### 下午',
      '',
      '- **武侯祠**:三国文化(地图数据)',
      '  - 路程:未核对(与现在的下一站不一致)',
      '',
      '### 晚上',
      '',
      '- **春熙路**(模型知识)',
      '',
    ].join('\n'),
  )
})

test('当天最后一站上留着的路程(后面的条目被删了)也算对不上', () => {
  const it: Itinerary = {
    destination: '成都',
    assumptions: [],
    days: [
      {
        day: 1,
        items: [
          { period: 'morning', place: 'A', description: '', source: 'model', travel: { from_place: 'A', to_place: 'B', mode: '步行' } },
        ],
      },
    ],
  }
  expect(itineraryToMarkdown(it)).toContain('- **A**(模型知识)\n  - 路程:未核对(与现在的下一站不一致)')
})

test('旧数据里的自定义时段名只作标注,排序和分组按 period;当天天气带来源;假设单独列出', () => {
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
      '- **蜀大侠火锅**(用户改过,时段:夜宵)',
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

// ---------- 了解更多的链接 ----------

const oneItem = (links: Itinerary['days'][0]['items'][0]['links'], over = {}): Itinerary => ({
  destination: '成都',
  assumptions: [],
  days: [{ day: 1, items: [{ period: 'morning', place: '宽窄巷子', description: '', source: 'model', links, ...over }] }],
})

test('每个条目的了解更多链接导出成一行,「站点 · 标题」做成链接', () => {
  const md = itineraryToMarkdown(
    oneItem([
      { title: '蜀大侠火锅', url: 'http://dpurl.cn/ilrFzKCz', site: '大众点评' },
      { title: '官网', url: 'https://www.kzxz.com.cn/' },
    ]),
  )
  expect(md).toContain('  - 了解更多:[大众点评 · 蜀大侠火锅](http://dpurl.cn/ilrFzKCz) · [官网](https://www.kzxz.com.cn/)')
})

test('没有了解更多链接的条目不写这一行', () => {
  expect(itineraryToMarkdown(oneItem(undefined))).not.toContain('了解更多')
  expect(itineraryToMarkdown(oneItem([]))).not.toContain('了解更多')
})

test('链接的标题转义 Markdown 符号,地址里的括号和空格编码,免得截断链接', () => {
  const md = itineraryToMarkdown(
    oneItem([{ title: '火锅*[店]_1', url: 'https://example.com/a(b) c', site: '点评|站' }]),
  )
  expect(md).toContain('[点评\\|站 · 火锅\\*\\[店\\]\\_1](https://example.com/a%28b%29%20c)')
})

test('不是 http(s) 的链接导出里不写成链接,也不出现这个地址', () => {
  const md = itineraryToMarkdown(oneItem([{ title: '坏链接', url: 'javascript:alert(1)' }]))
  expect(md).not.toContain('javascript:')
  expect(md).not.toContain('](')
})

test('了解更多这一行排在路程之后、现实信息之前,缩进和它们一致', () => {
  const md = itineraryToMarkdown(
    oneItem([{ title: 'a', url: 'https://a.example.com' }], {
      facts: [{ kind: 'closure', text: '关闭', unconfirmed: true }],
    }),
  )
  const lines = md.split('\n')
  const at = lines.findIndex((l) => l.startsWith('  - 了解更多'))
  expect(at).toBeGreaterThan(0)
  expect(lines[at + 1]).toBe('  - 闭馆:未确认')
})
