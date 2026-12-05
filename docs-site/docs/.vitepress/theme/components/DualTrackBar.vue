<script setup lang="ts">
import { computed, ref } from 'vue'
import { useData, useRoute, withBase } from 'vitepress'
import {
  copyTextToClipboard,
  getPageAiMeta,
  useDualTrack
} from '../composables/useDualTrack'

const route = useRoute()
const { site, frontmatter, lang } = useData()
const { expandAllAi, setExpandAllAi } = useDualTrack()

const copyState = ref<'idle' | 'copying' | 'copied' | 'error'>('idle')
let resetTimer: number | undefined

const isEn = computed(() => lang.value.toLowerCase().startsWith('en'))

const ui = computed(() =>
  isEn.value
    ? {
        regionLabel: 'Human & AI dual-track reading toolbar',
        switchLabel: 'Technical block display mode',
        humanMode: '👤 Human Overview',
        expandAll: (n: number) => `🤖 Expand All AI Blocks (${n})`,
        sourceBadge: '📄 Single-Source Standard Markdown',
        copied: '✓ Copied Page Markdown',
        copying: 'Loading…',
        error: 'Copy failed — open Raw .md',
        copyFull: '📋 Copy Page for AI',
        rawLabel: 'Raw .md',
        rawTitle: 'View or download raw Markdown for this page',
        llmsTitle: 'Site-wide Markdown index for AI agents'
      }
    : {
        regionLabel: '人机双轨阅读控制栏',
        switchLabel: '技术块显示模式',
        humanMode: '👤 人类大白话',
        expandAll: (n: number) => `🤖 展开全部 AI 指令 (${n})`,
        sourceBadge: '📄 标准 Markdown 单一源文件',
        copied: '✓ 已复制整页 Markdown',
        copying: '正在读取…',
        error: '复制失败，请点原文',
        copyFull: '📋 复制整页给 AI',
        rawLabel: '.md 原文',
        rawTitle: '查看或下载本页原始 Markdown',
        llmsTitle: '给 AI Agent 使用的全站文档索引'
      }
)

const pageMeta = computed(() => {
  if (frontmatter.value.layout === 'home') return null
  return getPageAiMeta(route.path, site.value.base)
})

const llmsHref = computed(() => {
  const target = pageMeta.value?.llmsPath || (isEn.value ? '/en/llms.txt' : '/llms.txt')
  return withBase(target)
})

async function handleCopyFullPage() {
  const meta = pageMeta.value
  if (!meta) return
  copyState.value = 'copying'
  try {
    const res = await fetch(withBase(meta.rawPath))
    if (!res.ok) throw new Error(`HTTP ${res.status}`)
    const rawMd = await res.text()
    const ok = await copyTextToClipboard(rawMd)
    copyState.value = ok ? 'copied' : 'error'
  } catch {
    copyState.value = 'error'
  }
  if (resetTimer) window.clearTimeout(resetTimer)
  resetTimer = window.setTimeout(() => {
    copyState.value = 'idle'
  }, 2200)
}
</script>

<template>
  <div v-if="pageMeta" class="tfi-dual-track-bar" role="region" :aria-label="ui.regionLabel">
    <div class="tfi-dt-left">
      <template v-if="pageMeta.aiBlockCount > 0">
        <div class="tfi-dt-switch" role="group" :aria-label="ui.switchLabel">
          <button
            type="button"
            class="tfi-dt-seg"
            :class="{ active: !expandAllAi }"
            @click="setExpandAllAi(false)"
          >
            {{ ui.humanMode }}
          </button>
          <button
            type="button"
            class="tfi-dt-seg"
            :class="{ active: expandAllAi }"
            @click="setExpandAllAi(true)"
          >
            {{ ui.expandAll(pageMeta.aiBlockCount) }}
          </button>
        </div>
      </template>
      <span v-else class="tfi-dt-badge">{{ ui.sourceBadge }}</span>
    </div>

    <div class="tfi-dt-actions">
      <button
        type="button"
        class="tfi-dt-btn tfi-dt-btn-primary"
        :disabled="copyState === 'copying'"
        @click="handleCopyFullPage"
      >
        <span v-if="copyState === 'copied'">{{ ui.copied }}</span>
        <span v-else-if="copyState === 'copying'">{{ ui.copying }}</span>
        <span v-else-if="copyState === 'error'">{{ ui.error }}</span>
        <span v-else>{{ ui.copyFull }}</span>
      </button>

      <a
        class="tfi-dt-btn"
        :href="withBase(pageMeta.rawPath)"
        target="_blank"
        rel="noopener"
        :title="ui.rawTitle"
      >
        {{ ui.rawLabel }}
      </a>

      <a
        class="tfi-dt-btn"
        :href="llmsHref"
        target="_blank"
        rel="noopener"
        :title="ui.llmsTitle"
      >
        llms.txt
      </a>
    </div>
  </div>
</template>
