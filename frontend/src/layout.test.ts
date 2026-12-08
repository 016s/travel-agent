// @vitest-environment node
import { readFileSync } from 'node:fs'
import { join } from 'node:path'

import { expect, test } from 'vitest'

// vitest 默认会把 CSS 文件替换成空字符串(?raw 也一样),所以直接按路径读源文件;npm test 总是在 frontend/ 下运行
const css = readFileSync(join(process.cwd(), 'src', 'index.css'), 'utf-8')

/** 一条 CSS 规则:选择器和花括号里的内容(不含 @media 嵌套的细节,够用来检查声明) */
function rules(source: string): { selector: string; body: string }[] {
  return [...source.matchAll(/([^{}]+)\{([^{}]*)\}/g)].map((m) => ({ selector: m[1].trim(), body: m[2] }))
}

// 笔记本触摸板上用双指滑动时,内层滚动到头后,滚动会"传给"外面的整个页面,页面跟着上下颠簸、露出底下的黑色。
// 修法是两条:能滚动的区域自己留住滚动(overscroll-behavior: contain),整页在宽屏下不可滚动。
test('每个有滚动条的区域都留住自己的滚动,不让滚动传给整个页面', () => {
  const scrollers = rules(css).filter((r) => /overflow(-y)?:\s*(auto|scroll)/.test(r.body))
  expect(scrollers.length).toBeGreaterThanOrEqual(3) // 对话、行程草稿、历史列表
  for (const r of scrollers) {
    expect(r.body, `${r.selector} 能滚动,但没有 overscroll-behavior: contain`).toMatch(/overscroll-behavior:\s*contain/)
  }
})

test('整页不做橡皮筋回弹,宽屏下整页不能滚动(只有三栏里面各自滚动)', () => {
  const root = rules(css).find((r) => r.selector.replace(/\s+/g, ' ') === 'html, body')
  expect(root?.body).toMatch(/overscroll-behavior:\s*none/)
  const wide = css.match(/@media \(min-width: 1081px\)\s*\{([\s\S]*?)\n\}/)
  expect(wide, '缺少宽屏的 @media (min-width: 1081px) 规则').not.toBeNull()
  expect(wide![1]).toMatch(/html,\s*body\s*\{[^}]*overflow:\s*hidden/)
})
