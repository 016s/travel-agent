import { useEffect, useState } from 'react'

type Theme = 'dark' | 'light'

// index.html 里有一段同名的内联脚本,在页面绘制前就设好主题,避免刷新时闪一下;改键名时两处一起改
export const THEME_KEY = 'travel-agent:theme'

/** 读取上次选的主题;没存过或 localStorage 不可用时用黑夜。 */
function loadTheme(): Theme {
  try {
    return localStorage.getItem(THEME_KEY) === 'light' ? 'light' : 'dark'
  } catch {
    return 'dark'
  }
}

function saveTheme(theme: Theme): void {
  try {
    localStorage.setItem(THEME_KEY, theme)
  } catch {
    // 存不了就只在本次页面内生效
  }
}

export default function ThemeToggle() {
  const [theme, setTheme] = useState<Theme>(loadTheme)

  useEffect(() => {
    document.documentElement.dataset.theme = theme
  }, [theme])

  function toggle() {
    const next: Theme = theme === 'dark' ? 'light' : 'dark'
    // 短暂打开颜色过渡,切换时整页平滑渐变;过渡结束就移除,不影响平时的交互动画
    const root = document.documentElement
    root.classList.add('theme-anim')
    window.setTimeout(() => root.classList.remove('theme-anim'), 400)
    saveTheme(next)
    setTheme(next)
  }

  return (
    <button
      type="button"
      className="theme-toggle"
      data-theme-current={theme}
      aria-label={theme === 'dark' ? '切换到白天模式' : '切换到黑夜模式'}
      onClick={toggle}
    >
      {/* 两个图标叠放,按当前主题交叉淡入淡出并旋转;显示的是"点了会变成的那个" */}
      <svg className="icon-sun" width="16" height="16" viewBox="0 0 16 16" fill="none" aria-hidden="true">
        <circle cx="8" cy="8" r="2.8" stroke="currentColor" strokeWidth="1.2" />
        <path
          d="M8 1.6v1.5M8 12.9v1.5M1.6 8h1.5M12.9 8h1.5M3.5 3.5l1 1M11.5 11.5l1 1M12.5 3.5l-1 1M4.5 11.5l-1 1"
          stroke="currentColor"
          strokeWidth="1.2"
          strokeLinecap="round"
        />
      </svg>
      <svg className="icon-moon" width="16" height="16" viewBox="0 0 16 16" fill="none" aria-hidden="true">
        <path
          d="M13.2 9.4A5.6 5.6 0 0 1 6.6 2.8a5.6 5.6 0 1 0 6.6 6.6Z"
          stroke="currentColor"
          strokeWidth="1.2"
          strokeLinejoin="round"
        />
      </svg>
    </button>
  )
}
