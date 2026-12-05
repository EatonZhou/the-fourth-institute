import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const rootDir = path.resolve(__dirname, '..')
const docsDir = path.join(rootDir, 'docs')
const publicDir = path.join(docsDir, 'public')
const generatedDir = path.join(docsDir, '.vitepress', 'theme', 'generated')

function normalizeBase(raw) {
  if (!raw || raw === '/') return '/'
  let base = raw.trim()
  if (!base.startsWith('/')) base = '/' + base
  if (!base.endsWith('/')) base = base + '/'
  return base
}

const base = normalizeBase(process.env.VITEPRESS_BASE || '/')
const origin = (process.env.DOCS_ORIGIN || '').replace(/\/+$/, '')

const LOCALE_SPECS = [
  {
    code: 'zh',
    guideDir: path.join(docsDir, 'guide'),
    routePrefix: '/guide',
    rawSubdir: 'raw/guide',
    llmsRelPath: 'llms.txt',
    llmsFullRelPath: 'llms-full.txt',
    otherLocaleLine: (url) => `- English documentation index: [en/llms.txt](${url})`,
    otherLocaleLlms: 'en/llms.txt',
    llmsHeader: [
      '# TFI Portal 团队落地与实战指南 Wiki',
      '',
      '> TFI Portal（The Fourth Institute Portal）是让人类与长期存在的 AI Agent 在同一项目空间持续协作、分工、沉淀知识并自我迭代的工作台。',
      '> 本站所有指南均以标准 Markdown 作为单一事实源，并采用“人机双轨”结构：正文面向人类说明背景与选型，`<details>` 中的 🤖 块包含面向 AI Agent 的可执行命令、配置路径与 HATG ISA 指令。'
    ],
    fullHeader: [
      '# TFI Portal 团队落地与实战指南（完整全文 Markdown）',
      '',
      '> 本文由标准 Markdown 源文件自动汇总生成，供 AI Agent 一次性读取完整部署与实战上下文。',
      '> 站点导航索引请见 `llms.txt`。',
      ''
    ],
    fullLinkLabel: (url) => `- 完整单文件全文：[llms-full.txt](${url})`,
    repoLine: '- 开源仓库：https://github.com/EatonZhou/the-fourth-institute',
    extraSection: '其他文档',
    pages: [
      {
        file: 'index.md',
        section: '导览',
        summary: 'Wiki 首页、人机双轨阅读方法与按阶段推荐阅读路线。'
      },
      {
        file: '01-quick-start.md',
        section: '起步与部署',
        summary: '在单台主机上跑通个人本地 Portal、接入首个订阅或 API 账号（支持跨协议转换）并完成首次 AMA 对话。'
      },
      {
        file: '02-team-deployment.md',
        section: '起步与部署',
        summary: '服务器准备、局域网/虚拟内网/公网 VPS 隧道三种团队连入方案、出站代理与 NO_PROXY 避坑、PAR 权限、多 AI 账号额度池及外部 Agent 入驻。'
      },
      {
        file: '03-optional-extensions.md',
        section: '起步与部署',
        summary: '区分安装包自带与按需选装能力：PPT 预览、汇报视频、LaTeX 编译、本地语音转写、多机 GPU/Colab、大盘挂载、LAN Relay、SMTP 与定时备份。'
      },
      {
        file: '04a-personal-and-communication.md',
        section: '自由构建与迭代（日常协作实践）',
        summary: 'AMA 与私人 Lineage、Which Resident 全站捞人、随身录音归档、Telepus 微信/Telegram 手机助手与“引用即回复”、Chatroom @resident、公告板与 Portal Pulse。'
      },
      {
        file: '04b-automation-and-daily-news.md',
        section: '自由构建与迭代（日常协作实践）',
        summary: 'Daily News 多栏目日报范式、定时与事件驱动自动化（HATG Event/Effect）以及 Watchboard 可视化控制台。'
      },
      {
        file: '04c-self-evolution-and-multi-agent.md',
        section: '自由构建与迭代（日常协作实践）',
        summary: '内置 Portal 开发团队自演化闭环（Dev/Release 双工作树发版与 TAU 验收）、模板与 Function Block 以及统一资源 ID 科研全链路。'
      },
      {
        file: '05-philosophy-and-architecture.md',
        section: '深潜与排障',
        summary: '五大设计哲学（AI Society、Meta of Meta、HATG ISA、稳定语义内核+个性化投影、边使用边开发）、核心对象全景图与微服务/目录架构。'
      },
      {
        file: '06-faq.md',
        section: '深潜与排障',
        summary: '新团队部署与日常使用中最常遇到的 8 个问题及人机双轨排障速查。'
      }
    ]
  },
  {
    code: 'en',
    guideDir: path.join(docsDir, 'en', 'guide'),
    routePrefix: '/en/guide',
    rawSubdir: 'raw/en/guide',
    llmsRelPath: 'en/llms.txt',
    llmsFullRelPath: 'en/llms-full.txt',
    otherLocaleLine: (url) => `- 简体中文文档索引：[llms.txt](${url})`,
    otherLocaleLlms: 'llms.txt',
    llmsHeader: [
      '# TFI Portal Deployment & Playbook Wiki (English)',
      '',
      '> TFI Portal (The Fourth Institute Portal) is a shared workspace where humans and persistent AI agents collaborate continuously in the same project space, accumulate knowledge, and even evolve the software itself.',
      '> All guides use standard Markdown as the single source of truth in a human-and-agent dual-track layout: main text explains concepts and choices for humans, while collapsible 🤖 `<details>` blocks contain executable commands, config paths, and HATG ISA instructions for AI agents.'
    ],
    fullHeader: [
      '# TFI Portal Deployment & Playbook Wiki (Complete English Markdown)',
      '',
      '> Automatically compiled from standard Markdown sources so AI agents can ingest the full deployment and collaboration reference in one fetch.',
      '> For the structured index, see `en/llms.txt`.',
      ''
    ],
    fullLinkLabel: (url) => `- Complete single-file Markdown: [en/llms-full.txt](${url})`,
    repoLine: '- Open-source repository: https://github.com/EatonZhou/the-fourth-institute',
    extraSection: 'Additional Guides',
    pages: [
      {
        file: 'index.md',
        section: 'Overview',
        summary: 'Wiki overview, human-and-agent dual-track reading method, and staged reading roadmap.'
      },
      {
        file: '01-quick-start.md',
        section: 'Setup & Deployment',
        summary: 'Run a local TFI Portal instance on a single machine, register your first subscription or cross-protocol API backend, and complete your first AMA conversation.'
      },
      {
        file: '02-team-deployment.md',
        section: 'Setup & Deployment',
        summary: 'Server preparation, LAN / mesh VPN / public VPS gateway networking, outbound proxy & NO_PROXY setup, PAR permissions, multi-account pools, and inviting external agents.'
      },
      {
        file: '03-optional-extensions.md',
        section: 'Setup & Deployment',
        summary: 'Bundled core stack vs. on-demand extensions: PPT preview, report videos, LaTeX, local Whisper transcription, multi-host GPU/Colab devices, bulk storage, LAN relay, SMTP, and backups.'
      },
      {
        file: '04a-personal-and-communication.md',
        section: 'Build & Iterate Freely (Everyday Collaboration)',
        summary: 'Personal AMA Lineage, Which Resident, voice-memo capture, Telepus (WeChat/Telegram mobile assistant with quote-to-reply), Chatroom @resident, Notice Board, and Portal Pulse.'
      },
      {
        file: '04b-automation-and-daily-news.md',
        section: 'Build & Iterate Freely (Everyday Collaboration)',
        summary: 'Multi-edition Daily News pattern, scheduled and event-driven HATG automation (Resident vs. RunScript Effect), and Watchboard visual dashboards.'
      },
      {
        file: '04c-self-evolution-and-multi-agent.md',
        section: 'Build & Iterate Freely (Everyday Collaboration)',
        summary: 'Built-in Portal Development self-evolution team (Dev/Release dual worktrees & TAU), templates & Function Blocks, and end-to-end research workflows linked by unified resource IDs.'
      },
      {
        file: '05-philosophy-and-architecture.md',
        section: 'Deep Dive & Troubleshooting',
        summary: 'Five design philosophies (AI Society, Meta of Meta, HATG ISA, stable semantic kernel + personalized projections, build-as-you-use), core object graph, and runtime architecture.'
      },
      {
        file: '06-faq.md',
        section: 'Deep Dive & Troubleshooting',
        summary: 'Quick dual-track troubleshooting for the 8 most common setup and operational questions.'
      }
    ]
  }
]

function extractTitle(markdown, fallback) {
  const match = markdown.match(/^#\s+(.+)$/m)
  return match ? match[1].trim() : fallback
}

function extractDetailsBlocks(markdown) {
  const blocks = []
  const regex = /<details>\s*<summary>([\s\S]*?)<\/summary>([\s\S]*?)<\/details>/g
  let match
  let index = 0
  while ((match = regex.exec(markdown)) !== null) {
    const summary = match[1].trim()
    const body = match[2].trim()
    blocks.push({
      index,
      summary,
      isAi: summary.includes('🤖'),
      markdown: body
    })
    index += 1
  }
  return blocks
}

function buildPublicUrl(relPath) {
  const clean = relPath.replace(/^\/+/, '')
  return `${origin}${base}${clean}`
}

function processLocale(spec, aiBlocksManifest) {
  if (!fs.existsSync(spec.guideDir)) return { files: 0, aiBlocks: 0 }

  const rawDir = path.join(publicDir, spec.rawSubdir)
  fs.mkdirSync(rawDir, { recursive: true })

  const knownFiles = new Set(spec.pages.map((p) => p.file))
  const extraFiles = fs
    .readdirSync(spec.guideDir)
    .filter((name) => name.endsWith('.md') && !knownFiles.has(name))
    .sort()

  const allPages = [
    ...spec.pages,
    ...extraFiles.map((file) => ({
      file,
      section: spec.extraSection,
      summary: ''
    }))
  ]

  const sections = new Map()
  const fullParts = [...spec.fullHeader]
  let totalAiBlocks = 0

  for (const page of allPages) {
    const srcPath = path.join(spec.guideDir, page.file)
    if (!fs.existsSync(srcPath)) {
      throw new Error(`Missing guide markdown file: ${srcPath}`)
    }
    const content = fs.readFileSync(srcPath, 'utf-8')
    const title = extractTitle(content, page.file)
    const blocks = extractDetailsBlocks(content)
    const aiBlockCount = blocks.filter((b) => b.isAi).length
    totalAiBlocks += aiBlockCount

    fs.writeFileSync(path.join(rawDir, page.file), content, 'utf-8')

    const slug = page.file.replace(/\.md$/, '')
    const route = page.file === 'index.md' ? `${spec.routePrefix}/` : `${spec.routePrefix}/${slug}`
    const rawPublicPath = `/${spec.rawSubdir}/${page.file}`

    const entry = {
      locale: spec.code,
      file: page.file,
      title,
      rawPath: rawPublicPath,
      llmsPath: `/${spec.llmsRelPath}`,
      aiBlockCount,
      blocks
    }
    aiBlocksManifest[route] = entry
    if (page.file === 'index.md') {
      aiBlocksManifest[`${spec.routePrefix}/index`] = entry
      aiBlocksManifest[spec.routePrefix] = entry
    }

    if (!sections.has(page.section)) sections.set(page.section, [])
    sections.get(page.section).push({
      title,
      rawUrl: buildPublicUrl(`${spec.rawSubdir}/${page.file}`),
      summary: page.summary
    })

    fullParts.push('---', '', `<!-- source: ${spec.code}/${page.file} -->`, '', content.trim(), '')
  }

  const llmsLines = [
    ...spec.llmsHeader,
    '',
    spec.fullLinkLabel(buildPublicUrl(spec.llmsFullRelPath)),
    spec.otherLocaleLine(buildPublicUrl(spec.otherLocaleLlms)),
    spec.repoLine,
    ''
  ]

  for (const [sectionTitle, items] of sections.entries()) {
    llmsLines.push(`## ${sectionTitle}`, '')
    for (const item of items) {
      const desc = item.summary ? `: ${item.summary}` : ''
      llmsLines.push(`- [${item.title}](${item.rawUrl})${desc}`)
    }
    llmsLines.push('')
  }

  const llmsOut = path.join(publicDir, spec.llmsRelPath)
  const llmsFullOut = path.join(publicDir, spec.llmsFullRelPath)
  fs.mkdirSync(path.dirname(llmsOut), { recursive: true })
  fs.writeFileSync(llmsOut, llmsLines.join('\n'), 'utf-8')
  fs.writeFileSync(llmsFullOut, fullParts.join('\n'), 'utf-8')

  return { files: allPages.length, aiBlocks: totalAiBlocks }
}

function main() {
  fs.mkdirSync(generatedDir, { recursive: true })
  const aiBlocksManifest = {}
  const summary = []

  for (const spec of LOCALE_SPECS) {
    const stats = processLocale(spec, aiBlocksManifest)
    summary.push(`${spec.code}: ${stats.files} md / ${stats.aiBlocks} 🤖 blocks`)
  }

  const manifestPath = path.join(generatedDir, 'ai-blocks.json')
  fs.writeFileSync(manifestPath, JSON.stringify(aiBlocksManifest, null, 2) + '\n', 'utf-8')

  console.log(`[generate-ai-assets] Exported (${summary.join(' | ')}), llms.txt & llms-full.txt.`)
}

main()
