# TFI Portal 实战指南文档站（VitePress）

本目录是 `EatonZhou/the-fourth-institute` 的在线文档站源码，以 `docs/guide/*.md` 下的**标准 Markdown** 作为单一事实源，由 `.github/workflows/deploy-docs.yml` 自动构建并发布到 GitHub Pages（`https://eatonzhou.github.io/the-fourth-institute/`）。

## 目录结构

```text
docs-site/
├── docs/
│   ├── index.md                     # 中文文档站首页（/）
│   ├── guide/                       # 中文单一事实源：9 篇标准 Markdown 指南
│   ├── en/
│   │   ├── index.md                 # 英文文档站首页（/en/）
│   │   └── guide/                   # 英文单一事实源：9 篇标准 Markdown 指南
│   └── .vitepress/
│       ├── config.mts               # 中英双语导航、侧边栏、本地全文搜索、Mermaid 渲染与 base 配置
│       └── theme/                   # 双语人机双轨控制栏、🤖 折叠块一键复制给 AI、Mermaid 深浅色组件
└── scripts/
    └── generate-ai-assets.mjs       # 构建前自动生成中英文 llms.txt、llms-full.txt 与每页 /raw/**/*.md
```

## 内置特性

- **人机双轨控制栏**：文档顶部支持一键切换「👤 人类大白话（折叠技术块）」与「🤖 展开全部 AI 指令」，偏好跨页面保存在浏览器本地。
- **每个 `🤖` 块独立一键复制**：保持底层标准 `<details><summary>` Markdown 语法不变，主题层自动为每个 `🤖` 块挂载「📋 复制给 AI」按钮，复制对应的纯净原始 Markdown（含代码块与来源标题）。
- **AI 原生入口**：构建时自动输出 `/llms.txt`、`/llms-full.txt` 以及每页的 `/raw/guide/<slug>.md`，便于外部 Agent 直接拉取。
- **中文全文搜索与架构图**：内置 MiniSearch 本地搜索，自定义 `<MermaidDiagram>` 组件自动跟随深/浅色主题渲染 `mermaid` 流程图。

## 本地开发与构建

```bash
cd docs-site
npm ci

# 本地实时预览（自动先生成 llms.txt 与 raw markdown）
npm run docs:dev

# 生产构建（输出到 docs/.vitepress/dist）
npm run docs:build

# 预览构建产物
npm run docs:preview
```

## 自定义域名配置（可选）

GitHub Actions 默认以项目页路径 `https://eatonzhou.github.io/the-fourth-institute/` 构建（`VITEPRESS_BASE=/the-fourth-institute/`）。若后续为 GitHub Pages 绑定自定义域名（例如 `https://docs.example.com`），只需在仓库 **Settings → Secrets and variables → Actions → Variables** 中新增：

- `DOCS_BASE` = `/`
- `DOCS_ORIGIN` = `https://docs.example.com`
