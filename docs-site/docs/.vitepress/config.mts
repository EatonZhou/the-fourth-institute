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
  base,
  cleanUrls: true,
  // Prevent VitePress from compiling docs/public/raw/**/*.md into duplicate HTML/search entries.
  srcExclude: ['public/**'],
  head: [
    ['meta', { name: 'theme-color', content: '#0f766e' }],
    ['meta', { property: 'og:type', content: 'website' }],
    ['meta', { property: 'og:title', content: 'TFI Portal Deployment & Playbook Wiki' }],
    [
      'meta',
      {
        property: 'og:description',
        content:
          'Dual-track documentation for TFI Portal — from a 5-minute local setup to a 24/7 shared human-AI team workspace.'
      }
    ]
  ],

  // Keep strict dead-link checking for all Markdown docs; allow generated static llms.txt files in docs/public/.
  ignoreDeadLinks: [/^\/(en\/)?llms(-full)?\.txt$/],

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

  locales: {
    root: {
      label: '简体中文',
      lang: 'zh-CN',
      title: 'TFI Portal 实战指南',
      description:
        'TFI Portal 团队落地、部署与日常协作实践 Wiki —— 正文给人类看大白话，🤖 折叠块直接喂给 AI Agent 干活。',
      themeConfig: {
        siteTitle: 'TFI Portal 实战指南',

        nav: [
          { text: '首页', link: '/' },
          { text: 'Quick Start', link: '/guide/01-quick-start' },
          { text: '团队部署', link: '/guide/02-team-deployment' },
          {
            text: '日常协作实践',
            items: [
              { text: '4A. 个人助手与打破网页边界', link: '/guide/04a-personal-and-communication' },
              { text: '4B. 每日情报与后台自动化', link: '/guide/04b-automation-and-daily-news' },
              { text: '4C. 自我迭代、投影与多 Agent 协作', link: '/guide/04c-self-evolution-and-multi-agent' }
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
            text: '自由构建与迭代',
            items: [
              { text: '💬 4A. 个人助手与打破网页边界', link: '/guide/04a-personal-and-communication' },
              { text: '📰 4B. 每日情报与后台自动化', link: '/guide/04b-automation-and-daily-news' },
              { text: '🏗️ 4C. 自我迭代、投影与多 Agent 协作', link: '/guide/04c-self-evolution-and-multi-agent' }
            ]
          },
          {
            text: '深潜与排障',
            items: [
              { text: '🧠 5. 设计哲学与系统架构', link: '/guide/05-philosophy-and-architecture' },
              { text: '❓ 6. 常见问题 FAQ', link: '/guide/06-faq' }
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
        langMenuLabel: '切换语言',

        footer: {
          message: '标准 Markdown 单一源文件 · 支持人机双轨阅读与 llms.txt 直读',
          copyright: 'TFI Portal Open Source Documentation'
        }
      }
    },

    en: {
      label: 'English',
      lang: 'en-US',
      link: '/en/',
      title: 'TFI Portal Guide',
      description:
        'TFI Portal deployment and collaboration Wiki — clear overviews for humans, collapsible 🤖 blocks ready to hand straight to your AI agent.',
      themeConfig: {
        siteTitle: 'TFI Portal Guide',

        nav: [
          { text: 'Home', link: '/en/' },
          { text: 'Quick Start', link: '/en/guide/01-quick-start' },
          { text: 'Team Setup', link: '/en/guide/02-team-deployment' },
          {
            text: 'Collaboration',
            items: [
              { text: '4A. Personal Assistant & Beyond the Browser', link: '/en/guide/04a-personal-and-communication' },
              { text: '4B. Daily Briefings & Background Automation', link: '/en/guide/04b-automation-and-daily-news' },
              { text: '4C. Self-Evolution, Projections & Multi-Agent Work', link: '/en/guide/04c-self-evolution-and-multi-agent' }
            ]
          },
          { text: 'Architecture & FAQ', link: '/en/guide/05-philosophy-and-architecture' }
        ],

        sidebar: [
          {
            text: 'Overview',
            items: [{ text: '🏠 Overview & Reading Guide', link: '/en/guide/' }]
          },
          {
            text: 'Setup & Deployment',
            items: [
              { text: '🚀 1. Quick Start (Local Setup)', link: '/en/guide/01-quick-start' },
              { text: '🌐 2. Team Deployment (Servers & Network)', link: '/en/guide/02-team-deployment' },
              { text: '🧩 3. Optional Extensions', link: '/en/guide/03-optional-extensions' }
            ]
          },
          {
            text: 'Build & Iterate Freely',
            items: [
              { text: '💬 4A. Personal Assistant & Beyond the Browser', link: '/en/guide/04a-personal-and-communication' },
              { text: '📰 4B. Daily Briefings & Background Automation', link: '/en/guide/04b-automation-and-daily-news' },
              { text: '🏗️ 4C. Self-Evolution, Projections & Multi-Agent Work', link: '/en/guide/04c-self-evolution-and-multi-agent' }
            ]
          },
          {
            text: 'Deep Dive & Troubleshooting',
            items: [
              { text: '🧠 5. Philosophy & System Architecture', link: '/en/guide/05-philosophy-and-architecture' },
              { text: '❓ 6. Frequently Asked Questions', link: '/en/guide/06-faq' }
            ]
          }
        ],

        outline: {
          level: [2, 3],
          label: 'On this page'
        },

        editLink: {
          pattern: 'https://github.com/EatonZhou/the-fourth-institute/edit/main/docs-site/docs/:path',
          text: 'Edit this page on GitHub'
        },

        docFooter: {
          prev: 'Previous page',
          next: 'Next page'
        },

        returnToTopLabel: 'Back to top',
        sidebarMenuLabel: 'Menu',
        darkModeSwitchLabel: 'Appearance',
        lightModeSwitchTitle: 'Switch to light theme',
        darkModeSwitchTitle: 'Switch to dark theme',
        langMenuLabel: 'Change language',

        footer: {
          message: 'Single-source standard Markdown · Human & AI dual-track reading with llms.txt',
          copyright: 'TFI Portal Open Source Documentation'
        }
      }
    }
  },

  themeConfig: {
    search: {
      provider: 'local',
      options: {
        locales: {
          root: {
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
        }
      }
    },

    socialLinks: [
      { icon: 'github', link: 'https://github.com/EatonZhou/the-fourth-institute' }
    ]
  }
})
