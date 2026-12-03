<script setup lang="ts">
import { computed, ref } from 'vue'
import { useData, useRoute, withBase } from 'vitepress'
import {
  copyTextToClipboard,
  getPageAiMeta,
  useDualTrack
} from '../composables/useDualTrack'

const route = useRoute()
const { site, frontmatter } = useData()
const { expandAllAi, setExpandAllAi } = useDualTrack()

const copyState = ref<'idle' | 'copying' | 'copied' | 'error'>('idle')
let resetTimer: number | undefined

const pageMeta = computed(() => {
  if (frontmatter.value.layout === 'home') return null
  return getPageAiMeta(route.path, site.value.base)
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
  <div v-if="pageMeta" class="tfi-dual-track-bar" role="region" aria-label="人机双轨阅读控制栏">
    <div class="tfi-dt-left">
      <template v-if="pageMeta.aiBlockCount > 0">
        <div class="tfi-dt-switch" role="group" aria-label="技术块显示模式">
          <button
            type="button"
            class="tfi-dt-seg"
            :class="{ active: !expandAllAi }"
            @click="setExpandAllAi(false)"
          >
            👤 人类大白话
          </button>
          <button
            type="button"
            class="tfi-dt-seg"
            :class="{ active: expandAllAi }"
            @click="setExpandAllAi(true)"
          >
            🤖 展开全部 AI 指令 ({{ pageMeta.aiBlockCount }})
          </button>
        </div>
      </template>
      <span v-else class="tfi-dt-badge">📄 标准 Markdown 单一源文件</span>
    </div>

    <div class="tfi-dt-actions">
      <button
        type="button"
        class="tfi-dt-btn tfi-dt-btn-primary"
        :disabled="copyState === 'copying'"
        @click="handleCopyFullPage"
      >
        <span v-if="copyState === 'copied'">✓ 已复制整页 Markdown</span>
        <span v-else-if="copyState === 'copying'">正在读取…</span>
        <span v-else-if="copyState === 'error'">复制失败，请点原文</span>
        <span v-else>📋 复制整页给 AI</span>
      </button>

      <a
        class="tfi-dt-btn"
        :href="withBase(pageMeta.rawPath)"
        target="_blank"
        rel="noopener"
        title="查看或下载本页原始 Markdown"
      >
        .md 原文
      </a>

      <a
        class="tfi-dt-btn"
        :href="withBase('/llms.txt')"
        target="_blank"
        rel="noopener"
        title="给 AI Agent 使用的全站文档索引"
      >
        llms.txt
      </a>
    </div>
  </div>
</template>
