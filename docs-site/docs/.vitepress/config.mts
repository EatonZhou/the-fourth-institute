import { defineConfig } from 'vitepress'

function normalizeBase(raw?: string): string {
  if (!raw || raw === '/') return '/'
  let base = raw.trim()
  if (!base.startsWith('/')) base = '/' + base
  if (!base.endsWith('/')) base = base + '/'
  return base
}

const base = normalizeBase(process.env.VITEPRESS_BASE)

export default defineConfig({
  lang: 'zh-CN',
  title: 'TFI Portal 实战指南',
  description:
    'TFI Portal 团队落地、部署与日常玩法 Wiki —— 正文给人类看大白话，🤖 折叠块直接喂给 AI Agent 干活。',
  base,
  cleanUrls: true,
  // Prevent VitePress from compiling docs/public/raw/**/*.md into duplicate HTML/search entries.
  srcExclude: ['public/**'],
  head: [
    ['meta', { name: 'theme-color', content: '#0f766e' }],
    ['meta', { property: 'og:type', content: 'website' }],
    ['meta', { property: 'og:title', content: 'TFI Portal 团队落地与实战指南' }],
    [
      'meta',
      {
        property: 'og:description',
        content: '从个人本地 5 分钟跑通，到全团队 24 小时 AI 协作基地的人机双轨文档站。'
      }
    ]
  ],

  // Keep strict dead-link checking for all Markdown docs; allow generated static llms.txt files in docs/public/.
  ignoreDeadLinks: [/^\/llms(-full)?\.txt$/],

  markdown: {
    config(md) {
      const defaultFence = md.renderer.rules.fence
      md.renderer.rules.fence = (tokens, idx, options, env, self) => {
        const token = tokens[idx]
        if (token.info.trim().toLowerCase() === 'mermaid') {
          const encoded = encodeURIComponent(token.content)
          return `<MermaidDiagram code="${encoded}" />\n`
        }
        if (defaultFence) {
          return defaultFence(tokens, idx, options, env, self)
        }
        return self.renderToken(tokens, idx, options)
      }
    }
  },

  themeConfig: {
    siteTitle: 'TFI Portal 实战指南',

    nav: [
      { text: '首页', link: '/' },
      { text: 'Quick Start', link: '/guide/01-quick-start' },
      { text: '团队部署', link: '/guide/02-team-deployment' },
      {
        text: '日常玩法',
        items: [
          { text: '4A. 个人幕僚与打破网页边界', link: '/guide/04a-personal-and-communication' },
          { text: '4B. 每日情报与后台自动化', link: '/guide/04b-automation-and-daily-news' },
          { text: '4C. 自我开发、投影与多 Agent 协作', link: '/guide/04c-self-evolution-and-multi-agent' }
        ]
      },
      { text: '架构与 FAQ', link: '/guide/05-philosophy-and-architecture' }
    ],

    sidebar: [
      {
        text: '导览',
        items: [{ text: '🏠 首页与阅读指南', link: '/guide/' }]
      },
      {
        text: '起步与部署',
        items: [
          { text: '🚀 1. Quick Start（个人本地版）', link: '/guide/01-quick-start' },
          { text: '🌐 2. 升级到团队版（服务器与网络）', link: '/guide/02-team-deployment' },
          { text: '🧩 3. 按需解锁扩展能力', link: '/guide/03-optional-extensions' }
        ]
      },
      {
        text: '像我们一样玩转 Portal',
        items: [
          { text: '💬 4A. 个人幕僚与打破网页边界', link: '/guide/04a-personal-and-communication' },
          { text: '📰 4B. 每日情报与后台自动化', link: '/guide/04b-automation-and-daily-news' },
          { text: '🏗️ 4C. 自我开发、投影与多 Agent 协作', link: '/guide/04c-self-evolution-and-multi-agent' }
        ]
      },
      {
        text: '深潜与排障',
        items: [
          { text: '🧠 5. 设计哲学与系统架构', link: '/guide/05-philosophy-and-architecture' },
          { text: '🪜 6. 能力演进阶梯与避坑 FAQ', link: '/guide/06-maturity-roadmap-and-faq' }
        ]
      }
    ],

    outline: {
      level: [2, 3],
      label: '本页目录'
    },

    editLink: {
      pattern: 'https://github.com/EatonZhou/the-fourth-institute/edit/main/docs-site/docs/:path',
      text: '在 GitHub 上编辑此页'
    },

    docFooter: {
      prev: '上一篇',
      next: '下一篇'
    },

    returnToTopLabel: '回到顶部',
    sidebarMenuLabel: '文档目录',
    darkModeSwitchLabel: '外观主题',
    lightModeSwitchTitle: '切换到浅色模式',
    darkModeSwitchTitle: '切换到深色模式',

    search: {
      provider: 'local',
      options: {
        translations: {
          button: {
            buttonText: '搜索文档',
            buttonAriaLabel: '搜索文档'
          },
          modal: {
            displayDetails: '显示详细匹配',
            resetButtonTitle: '清空搜索条件',
            backButtonTitle: '关闭搜索',
            noResultsText: '没有找到相关内容',
            footer: {
              selectText: '选择',
              selectKeyAriaLabel: '回车选择',
              navigateText: '切换',
              navigateUpKeyAriaLabel: '向上',
              navigateDownKeyAriaLabel: '向下',
              closeText: '关闭',
              closeKeyAriaLabel: 'Esc 关闭'
            }
          }
        }
      }
    },

    socialLinks: [
      { icon: 'github', link: 'https://github.com/EatonZhou/the-fourth-institute' }
    ],

    footer: {
      message: '标准 Markdown 单一源文件 · 支持人机双轨阅读与 llms.txt 直读',
      copyright: 'TFI Portal Open Source Documentation'
    }
  }
})
