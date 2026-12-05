import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const rootDir = path.resolve(__dirname, '..')
const docsDir = path.join(rootDir, 'docs')
const guideDir = path.join(docsDir, 'guide')
const publicDir = path.join(docsDir, 'public')
const rawGuideDir = path.join(publicDir, 'raw', 'guide')
const generatedDir = path.join(docsDir, '.vitepress', 'theme', 'generated')

// Normalize base path for links inside llms.txt (defaults to '/' for local dev,
// set VITEPRESS_BASE='/the-fourth-institute/' for GitHub Pages project site).
function normalizeBase(raw) {
  if (!raw || raw === '/') return '/'
  let base = raw.trim()
  if (!base.startsWith('/')) base = '/' + base
  if (!base.endsWith('/')) base = base + '/'
  return base
}

const base = normalizeBase(process.env.VITEPRESS_BASE || '/')
const origin = (process.env.DOCS_ORIGIN || '').replace(/\/+$/, '')

const CANONICAL_PAGES = [
  {
    file: 'index.md',
    route: '/guide/',
    section: '导览',
    summary: 'Wiki 首页、人机双轨阅读方法与按阶段推荐阅读路线。'
  },
  {
    file: '01-quick-start.md',
    route: '/guide/01-quick-start',
    section: '起步与部署',
    summary: '在单台 Linux 机器上跑通个人本地 Portal、接入首个订阅或 API 账号（支持跨协议转换）并完成首次 AMA 对话。'
  },
  {
    file: '02-team-deployment.md',
    route: '/guide/02-team-deployment',
    section: '起步与部署',
    summary: '服务器准备、局域网/虚拟内网/公网 VPS 隧道三种团队连入方案、出站代理与 NO_PROXY 避坑、渐进 PAR 权限、多 AI 账号额度池及外部 Agent 入驻。'
  },
  {
    file: '03-optional-extensions.md',
    route: '/guide/03-optional-extensions',
    section: '起步与部署',
    summary: '区分安装包自带与按需选装能力：PPT 预览、汇报视频、LaTeX 编译、语义搜索与语音转写、多机 GPU/Colab、大盘挂载、LAN Relay、SMTP 与定时备份。'
  },
  {
    file: '04a-personal-and-communication.md',
    route: '/guide/04a-personal-and-communication',
    section: '自由构建与迭代（日常协作实践）',
    summary: 'AMA 与私人 Family、Which Resident 全站捞人、随身录音归档、Telepus 微信/Telegram 手机助手与“引用即回复”、Chatroom @resident、公告板与 Portal Pulse。'
  },
  {
    file: '04b-automation-and-daily-news.md',
    route: '/guide/04b-automation-and-daily-news',
    section: '自由构建与迭代（日常协作实践）',
    summary: 'Daily News 多栏目日报范式、定时与事件驱动自动化（Resident 与 RunScript 黄金分工）以及 Watchboard 可视化控制台。'
  },
  {
    file: '04c-self-evolution-and-multi-agent.md',
    route: '/guide/04c-self-evolution-and-multi-agent',
    section: '自由构建与迭代（日常协作实践）',
    summary: '内置 Portal 开发团队自演化闭环（WALL / TAU / 双工作树发版）、投影工坊与反向整理、科研探索投影、创建团队协议、Fork/Family/黑板与全链路科研资产。'
  },
  {
    file: '05-philosophy-and-architecture.md',
    route: '/guide/05-philosophy-and-architecture',
    section: '深潜与排障',
    summary: '五大设计哲学（AI Society、Meta of Meta、HATG ISA、稳定语义内核+个性化投影、边使用边开发）、核心对象全景图与微服务/目录架构。'
  },
  {
    file: '06-maturity-roadmap-and-faq.md',
    route: '/guide/06-maturity-roadmap-and-faq',
    section: '深潜与排障',
    summary: '不焦虑的三阶段团队能力演进阶梯，以及 8 个新团队高频踩坑问题的双轨排障速查。'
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

function main() {
  fs.mkdirSync(rawGuideDir, { recursive: true })
  fs.mkdirSync(generatedDir, { recursive: true })

  // Discover any extra .md files added under docs/guide/ not yet listed in CANONICAL_PAGES
  const knownFiles = new Set(CANONICAL_PAGES.map((p) => p.file))
  const extraFiles = fs
    .readdirSync(guideDir)
    .filter((name) => name.endsWith('.md') && !knownFiles.has(name))
    .sort()

  const allPages = [
    ...CANONICAL_PAGES,
    ...extraFiles.map((file) => ({
      file,
      route: `/guide/${file.replace(/\.md$/, '')}`,
      section: '其他文档',
      summary: ''
    }))
  ]

  const aiBlocksManifest = {}
  const sections = new Map()
  const fullParts = [
    '# TFI Portal 团队落地与实战指南（完整全文 Markdown）',
    '',
    '> 本文由标准 Markdown 源文件自动汇总生成，供 AI Agent 一次性读取完整部署与实战上下文。',
    '> 站点导航索引请见 `llms.txt`。',
    ''
  ]

  let totalAiBlocks = 0

  for (const page of allPages) {
    const srcPath = path.join(guideDir, page.file)
    if (!fs.existsSync(srcPath)) {
      throw new Error(`Missing guide markdown file: ${srcPath}`)
    }
    const content = fs.readFileSync(srcPath, 'utf-8')
    const title = extractTitle(content, page.file)
    const blocks = extractDetailsBlocks(content)
    const aiBlockCount = blocks.filter((b) => b.isAi).length
    totalAiBlocks += aiBlockCount

    // 1. Copy verbatim raw Markdown to docs/public/raw/guide/<file>
    const rawDest = path.join(rawGuideDir, page.file)
    fs.writeFileSync(rawDest, content, 'utf-8')

    const rawPublicPath = `/raw/guide/${page.file}`

    // 2. Register in ai-blocks manifest
    const entry = {
      file: page.file,
      title,
      rawPath: rawPublicPath,
      aiBlockCount,
      blocks
    }
    aiBlocksManifest[page.route] = entry
    if (page.file === 'index.md') {
      aiBlocksManifest['/guide/index'] = entry
      aiBlocksManifest['/guide'] = entry
    }

    // 3. Collect for llms.txt
    if (!sections.has(page.section)) sections.set(page.section, [])
    sections.get(page.section).push({
      title,
      rawUrl: buildPublicUrl(`raw/guide/${page.file}`),
      summary: page.summary
    })

    // 4. Append to llms-full.txt
    fullParts.push('---', '', `<!-- source: guide/${page.file} -->`, '', content.trim(), '')
  }

  // Write generated JSON for client theme
  const manifestPath = path.join(generatedDir, 'ai-blocks.json')
  fs.writeFileSync(manifestPath, JSON.stringify(aiBlocksManifest, null, 2) + '\n', 'utf-8')

  // Write llms.txt
  const llmsLines = [
    '# TFI Portal 团队落地与实战指南 Wiki',
    '',
    '> TFI Portal（The Fourth Institute Portal）是让人类与长期存在的 AI Agent 在同一项目空间持续协作、分工、沉淀知识并自我迭代的工作台。',
    '> 本站所有指南均以标准 Markdown 作为单一事实源，并采用“人机双轨”结构：正文面向人类说明背景与选型，`<details>` 中的 🤖 块包含面向 AI Agent 的可执行命令、配置路径与 HATG ISA 指令。',
    '',
    `- 完整单文件全文：[llms-full.txt](${buildPublicUrl('llms-full.txt')})`,
    '- 开源仓库：https://github.com/EatonZhou/the-fourth-institute',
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

  fs.writeFileSync(path.join(publicDir, 'llms.txt'), llmsLines.join('\n'), 'utf-8')
  fs.writeFileSync(path.join(publicDir, 'llms-full.txt'), fullParts.join('\n'), 'utf-8')

  console.log(
    `[generate-ai-assets] Exported ${allPages.length} raw markdown files, ${totalAiBlocks} 🤖 AI blocks, llms.txt and llms-full.txt.`
  )
}

main()
