import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { expect, test, vi } from 'vitest'

import ItineraryPanel from './ItineraryPanel'
import type { Itinerary } from './itinerary'

const itinerary: Itinerary = {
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

test('没有行程时显示空状态', () => {
  render(<ItineraryPanel itinerary={null} />)
  expect(screen.getByText(/还没有行程/)).toBeInTheDocument()
})

test('显示目的地与概要', () => {
  render(<ItineraryPanel itinerary={itinerary} />)
  expect(screen.getByRole('heading', { name: /成都/ })).toBeInTheDocument()
  expect(screen.getByText(/2 人/)).toBeInTheDocument()
  expect(screen.getByText(/中等/)).toBeInTheDocument()
})

test('按天分组,天内按上午/下午/晚上排序', () => {
  render(<ItineraryPanel itinerary={itinerary} />)
  const day1 = screen.getByRole('region', { name: '第 1 天' })
  const places = within(day1)
    .getAllByRole('listitem')
    .map((li) => li.getAttribute('data-place'))
  expect(places).toEqual(['宽窄巷子', '武侯祠'])
  expect(within(day1).getByText('上午')).toBeInTheDocument()
  expect(within(day1).getByText('下午')).toBeInTheDocument()
  expect(screen.getByRole('region', { name: '第 2 天' })).toBeInTheDocument()
})

test('每个条目显示数据来源;路程挂在起点条目上,写明到哪里、用什么方式、多久', () => {
  render(<ItineraryPanel itinerary={itinerary} />)
  const kuan = screen.getByText('宽窄巷子').closest('li')!
  expect(within(kuan).getByText('模型知识')).toBeInTheDocument()
  expect(within(kuan).getByText(/「武侯祠」/)).toBeInTheDocument()
  expect(within(kuan).getByText(/地铁/)).toBeInTheDocument()
  expect(within(kuan).getByText(/25 分钟/)).toBeInTheDocument()
  const wuhou = screen.getByText('武侯祠').closest('li')!
  expect(within(wuhou).getByText('地图数据')).toBeInTheDocument()
})

test('显示假设列表,提示用户确认或更正', () => {
  render(<ItineraryPanel itinerary={{ ...itinerary, assumptions: ['默认玩 3 天', '默认 2 人出行'] }} />)
  const box = screen.getByRole('region', { name: '待确认的假设' })
  expect(within(box).getByText('默认玩 3 天')).toBeInTheDocument()
  expect(within(box).getByText('默认 2 人出行')).toBeInTheDocument()
})

test('没有假设时不显示假设区域', () => {
  render(<ItineraryPanel itinerary={itinerary} />)
  expect(screen.queryByRole('region', { name: '待确认的假设' })).not.toBeInTheDocument()
})

test('每天显示天气预报并标注来源为天气服务', () => {
  const withWeather: Itinerary = {
    ...itinerary,
    days: [
      {
        ...itinerary.days[0],
        weather: { summary: '小雨', temp_min: 17, temp_max: 22, precipitation_probability: 80 },
      },
      itinerary.days[1],
    ],
  }
  render(<ItineraryPanel itinerary={withWeather} />)

  const day1 = screen.getByRole('region', { name: '第 1 天' })
  const weather = within(day1).getByLabelText('天气预报')
  expect(weather).toHaveTextContent('小雨')
  expect(weather).toHaveTextContent('17~22℃')
  expect(weather).toHaveTextContent('降水概率 80%')
  expect(weather).toHaveTextContent('天气服务')
  expect(weather).not.toHaveTextContent('暂无天气数据')
})

test('没有天气的天显示暂无天气数据,而不是留空', () => {
  render(<ItineraryPanel itinerary={itinerary} />)

  const day2 = screen.getByRole('region', { name: '第 2 天' })
  const weather = within(day2).getByLabelText('天气预报')
  expect(weather).toHaveTextContent('暂无天气数据')
  expect(weather).not.toHaveTextContent('天气服务')
})

test('没有实时地图数据的条目显示标注,有地图数据的条目不显示', () => {
  const overseas: Itinerary = {
    ...itinerary,
    destination: '东京',
    days: [
      {
        day: 1,
        items: [
          { period: 'morning', place: '浅草寺', description: '', source: 'model', no_map_data: true },
          { period: 'afternoon', place: '武侯祠', description: '', source: 'map', no_map_data: false },
        ],
      },
    ],
  }
  render(<ItineraryPanel itinerary={overseas} />)

  const items = within(screen.getByRole('region', { name: '第 1 天' })).getAllByRole('listitem')
  expect(items[0]).toHaveTextContent('无实时地图数据')
  expect(items[1]).not.toHaveTextContent('无实时地图数据')
})

/** 把"今天"固定下来渲染:预报窗口的判断依赖今天的日期。 */
function renderOn(today: string, dates: (string | undefined)[], withWeather = false) {
  vi.useFakeTimers({ toFake: ['Date'] })
  vi.setSystemTime(new Date(`${today}T10:00:00`))
  try {
    const plan: Itinerary = {
      destination: '成都',
      assumptions: [],
      days: dates.map((date, i) => ({
        day: i + 1,
        date,
        weather: withWeather ? { summary: '晴', temp_min: 8, temp_max: 18 } : undefined,
        items: [],
      })),
    }
    render(<ItineraryPanel itinerary={plan} />)
  } finally {
    vi.useRealTimers()
  }
}

function weatherOfDay(n: number) {
  return within(screen.getByRole('region', { name: `第 ${n} 天` })).getByLabelText('天气预报')
}

test('日期超出预报范围的天提示出行前 15 天内可查看,而不是笼统的暂无数据', () => {
  renderOn('2026-11-19', ['2026-12-04'])

  expect(weatherOfDay(1)).toHaveTextContent('出行前 15 天内可查看预报')
  expect(weatherOfDay(1)).not.toHaveTextContent('暂无天气数据')
})

test('预报范围内但没有天气的天,仍显示暂无天气数据', () => {
  // 今天 + 14 天是范围内的最后一天
  renderOn('2026-11-19', ['2026-12-03', '2026-11-19'])

  expect(weatherOfDay(1)).toHaveTextContent('暂无天气数据')
  expect(weatherOfDay(2)).toHaveTextContent('暂无天气数据')
})

test('已经过去的日期和没有日期的天,显示暂无天气数据', () => {
  renderOn('2026-11-19', ['2026-11-01', undefined])

  expect(weatherOfDay(1)).toHaveTextContent('暂无天气数据')
  expect(weatherOfDay(2)).toHaveTextContent('暂无天气数据')
})

test('有天气的天不显示任何缺失提示,即使日期很远', () => {
  renderOn('2026-11-19', ['2027-03-01'], true)

  expect(weatherOfDay(1)).toHaveTextContent('晴')
  expect(weatherOfDay(1)).not.toHaveTextContent('出行前')
  expect(weatherOfDay(1)).not.toHaveTextContent('暂无天气数据')
})

// ---------- 现实信息的来源(#24) ----------

const withFacts: Itinerary = {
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
            {
              kind: 'ticket_price',
              text: '免费,需预约',
              url: 'https://www.ctrip.com/x',
              site_name: '携程',
              checked_on: '2026-12-07',
            },
            { kind: 'closure', text: '未确认', unconfirmed: true },
          ],
        },
      ],
    },
  ],
}

test('条目旁显示现实信息的内容,每条带来源标记或「未确认」', () => {
  render(<ItineraryPanel itinerary={withFacts} />)
  const li = screen.getByText('成都博物馆').closest('li')!
  expect(within(li).getByText(/周二至周日 9:00-17:00/)).toBeInTheDocument()
  expect(within(li).getByText(/免费,需预约/)).toBeInTheDocument()
  expect(within(li).getAllByRole('button', { name: /来源/ })).toHaveLength(2) // 有来源的两条
  expect(within(li).getByText('未确认')).toBeInTheDocument()
})

test('点开「来源」看到网站、链接、页面日期和查询日期;官方来源标「官方」', async () => {
  render(<ItineraryPanel itinerary={withFacts} />)
  const li = screen.getByText('成都博物馆').closest('li')!
  const [official, other] = within(li).getAllByRole('button', { name: /来源/ })

  expect(screen.queryByText('https://wlt.sc.gov.cn/notice')).toBeNull() // 默认收起
  await userEvent.click(official)
  const link = screen.getByRole('link', { name: /wlt\.sc\.gov\.cn/ })
  expect(link).toHaveAttribute('href', 'https://wlt.sc.gov.cn/notice')
  expect(link).toHaveAttribute('target', '_blank')
  expect(link).toHaveAttribute('rel', expect.stringContaining('noopener'))
  expect(screen.getByText(/四川省文旅厅/)).toBeInTheDocument()
  expect(screen.getByText(/页面日期 2026-03-31/)).toBeInTheDocument()
  expect(screen.getByText(/查询于 2026-12-07/)).toBeInTheDocument()
  expect(within(li).getByText('官方')).toBeInTheDocument()

  await userEvent.click(other)
  expect(within(li).getAllByText('官方')).toHaveLength(1) // 携程不是官方
  expect(screen.getByText(/页面日期未知/)).toBeInTheDocument()
})

test('没有现实信息的条目不显示「来源」或「未确认」', () => {
  render(<ItineraryPanel itinerary={itinerary} />)
  expect(screen.queryByRole('button', { name: /来源/ })).toBeNull()
  expect(screen.queryByText('未确认')).toBeNull()
})

test('来源链接只认 http(s),其他协议不渲染成链接', async () => {
  const evil: Itinerary = {
    ...withFacts,
    days: [
      {
        day: 1,
        items: [
          {
            period: 'morning',
            place: 'x',
            description: '',
            source: 'model',
            facts: [{ kind: 'closure', text: '关闭', url: 'javascript:alert(1)', checked_on: '2026-12-07' }],
          },
        ],
      },
    ],
  }
  render(<ItineraryPanel itinerary={evil} />)
  await userEvent.click(screen.getByRole('button', { name: /来源/ }))
  expect(screen.queryByRole('link')).toBeNull()
})

test('来源里找不到数字的现实信息,标「数字待核对」;其他的不标', () => {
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
              { kind: 'ticket_price', text: '门票 80 元', url: 'https://a.com/x', site_name: '甲', checked_on: '2026-12-07', needs_check: true },
              { kind: 'closure', text: '周一闭馆', url: 'https://a.com/x', site_name: '甲', checked_on: '2026-12-07' },
            ],
          },
        ],
      },
    ],
  }
  render(<ItineraryPanel itinerary={it} />)
  expect(screen.getAllByText('数字待核对')).toHaveLength(1)
  expect(screen.getByText('数字待核对')).toHaveAttribute('title', expect.stringContaining('点开来源'))
})

test('没有联网查证过的条目标「未查证」;查证过的、用户自己写的不标', () => {
  const it: Itinerary = {
    destination: '成都',
    assumptions: [],
    days: [
      {
        day: 1,
        items: [
          { period: 'morning', place: '没查过的', description: '', source: 'model' },
          {
            period: 'afternoon',
            place: '查过的',
            description: '',
            source: 'model',
            facts: [{ kind: 'closure', text: '未确认', unconfirmed: true }], // 查了没查到,也是查证过的结果
          },
          { period: 'evening', place: '用户写的', description: '', source: 'model', user_edited: true },
        ],
      },
    ],
  }
  render(<ItineraryPanel itinerary={it} />)
  const unchecked = screen.getAllByText('未查证')
  expect(unchecked).toHaveLength(1)
  expect(unchecked[0].closest('li')).toHaveAttribute('data-place', '没查过的')
  expect(unchecked[0]).toHaveAttribute('title', expect.stringContaining('出行前请自行确认'))
})

test('导出是一个按钮,里面有导出 PDF 和导出 Markdown 两个选项,没有复制 Markdown', () => {
  render(<ItineraryPanel itinerary={itinerary} />)
  expect(screen.getByRole('button', { name: '导出' })).toBeInTheDocument()
  const menu = screen.getByRole('menu')
  expect(within(menu).getAllByRole('menuitem').map((b) => b.textContent)).toEqual(['导出 PDF', '导出 Markdown'])
  expect(screen.queryByText(/复制/)).not.toBeInTheDocument()
})

test('导出 PDF:把面板上的行程发给后端,下载返回的文件', async () => {
  const fetchMock = vi.fn().mockResolvedValue(new Response(new Blob(['%PDF-1.4']), { status: 200 }))
  vi.stubGlobal('fetch', fetchMock)
  URL.createObjectURL = vi.fn(() => 'blob:x')
  URL.revokeObjectURL = vi.fn()
  const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
  render(<ItineraryPanel itinerary={itinerary} />)

  await userEvent.click(screen.getByRole('menuitem', { name: '导出 PDF' }))

  await vi.waitFor(() => expect(click).toHaveBeenCalledTimes(1))
  const [url, init] = fetchMock.mock.calls[0]
  expect(url).toMatch(/\/api\/export\/pdf$/)
  expect(JSON.parse(init.body).destination).toBe('成都')
  vi.unstubAllGlobals()
  click.mockRestore()
})

test('导出 PDF 失败时提示用户', async () => {
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response('x', { status: 500 })))
  const alert = vi.spyOn(window, 'alert').mockImplementation(() => {})
  render(<ItineraryPanel itinerary={itinerary} />)

  await userEvent.click(screen.getByRole('menuitem', { name: '导出 PDF' }))

  await vi.waitFor(() => expect(alert).toHaveBeenCalledWith('导出 PDF 失败(HTTP 500)'))
  vi.unstubAllGlobals()
  alert.mockRestore()
})

// ---------- 了解更多的链接 ----------

const linked: Itinerary = {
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
          source: 'map',
          links: [
            { title: '宽窄巷子旅游攻略', url: 'http://dpurl.cn/abc', site: '大众点评' },
            { title: '悠游宽窄', url: 'https://www.kzxz.com.cn/' },
          ],
        },
        { period: 'afternoon', place: '武侯祠', description: '', source: 'map' },
      ],
    },
  ],
}

test('条目下面显示「了解更多」和每个链接:新标签页打开,带 noopener noreferrer,不显示图片', () => {
  const { container } = render(<ItineraryPanel itinerary={linked} />)
  const kuan = screen.getByText('宽窄巷子').closest('li')!
  expect(within(kuan).getByText(/了解更多/)).toBeInTheDocument()
  const a = within(kuan).getByRole('link', { name: '大众点评 · 宽窄巷子旅游攻略' })
  expect(a).toHaveAttribute('href', 'http://dpurl.cn/abc')
  expect(a).toHaveAttribute('target', '_blank')
  expect(a.getAttribute('rel')).toMatch(/noopener/)
  expect(a.getAttribute('rel')).toMatch(/noreferrer/)
  expect(within(kuan).getByRole('link', { name: '悠游宽窄' })).toHaveAttribute('href', 'https://www.kzxz.com.cn/')
  expect(container.querySelector('img')).toBeNull()
})

test('只读和可编辑两种模式都显示了解更多链接', () => {
  const { unmount } = render(<ItineraryPanel itinerary={linked} />)
  expect(screen.getAllByRole('link', { name: /宽窄巷子旅游攻略/ })).toHaveLength(1)
  unmount()
  render(<ItineraryPanel itinerary={linked} onChange={vi.fn()} />)
  expect(screen.getAllByRole('link', { name: /宽窄巷子旅游攻略/ })).toHaveLength(1)
})

test('没有链接的条目没有「了解更多」', () => {
  render(<ItineraryPanel itinerary={linked} />)
  const wuhou = screen.getByText('武侯祠').closest('li')!
  expect(within(wuhou).queryByText(/了解更多/)).toBeNull()
  expect(within(wuhou).queryByRole('link')).toBeNull()
})

test('javascript: 之类的地址绝不会渲染成可点的链接(即使绕过了解析直接传进来)', () => {
  const bad: Itinerary = {
    ...linked,
    days: [
      {
        day: 1,
        items: [
          {
            period: 'morning',
            place: '宽窄巷子',
            description: '',
            source: 'map',
            links: [
              { title: '坏的', url: 'javascript:alert(1)' },
              { title: '好的', url: 'https://example.com/ok' },
            ],
          },
        ],
      },
    ],
  }
  const { container } = render(<ItineraryPanel itinerary={bad} />)
  expect(screen.queryByRole('link', { name: /坏的/ })).toBeNull()
  expect(container.innerHTML).not.toContain('javascript:')
  expect(screen.getByRole('link', { name: '好的' })).toBeInTheDocument()
})

test('所有链接都是坏地址时不显示「了解更多」', () => {
  const bad: Itinerary = {
    ...linked,
    days: [{ day: 1, items: [{ ...linked.days[0].items[0], links: [{ title: 'x', url: 'ftp://x' }] }] }],
  }
  render(<ItineraryPanel itinerary={bad} />)
  expect(screen.queryByText(/了解更多/)).toBeNull()
})
