<script setup lang="ts">
import { computed, nextTick, onMounted, watch } from 'vue'
import { useData, useRoute } from 'vitepress'
import {
  copyTextToClipboard,
  getPageAiMeta,
  useDualTrack
} from '../composables/useDualTrack'

const route = useRoute()
const { site, frontmatter, lang } = useData()
const { expandAllAi } = useDualTrack()

const isEn = computed(() => lang.value.toLowerCase().startsWith('en'))

function enhanceDetailsBlocks() {
  if (typeof window === 'undefined' || frontmatter.value.layout === 'home') return
  const docEl = document.querySelector('.vp-doc')
  if (!docEl) return

  const meta = getPageAiMeta(route.path, site.value.base)
  const detailsEls = Array.from(docEl.querySelectorAll('details'))
  const en = isEn.value

  const copyLabel = en ? '📋 Copy for AI' : '📋 复制给 AI'
  const copiedLabel = en ? '✓ Copied for AI' : '✓ 已复制给 AI'
  const failedLabel = en ? 'Copy failed' : '复制失败'
  const copyTitle = en
    ? 'Copy clean Markdown of this block for your AI agent'
    : '复制本段纯净 Markdown 给 AI Agent'

  detailsEls.forEach((detailsEl, idx) => {
    const summaryEl = detailsEl.querySelector('summary')
    if (!summaryEl) return

    const summaryText = (summaryEl.textContent || '').trim()
    const blockMeta =
      meta?.blocks[idx] ||
      meta?.blocks.find((b) => summaryText.includes(b.summary.slice(0, 12)))
    const isAi = blockMeta ? blockMeta.isAi : summaryText.includes('🤖')
    if (!isAi) return

    detailsEl.classList.add('tfi-ai-details')

    // Sync open/collapsed state with global dual-track toggle.
    detailsEl.open = expandAllAi.value

    if (summaryEl.querySelector('.tfi-ai-copy-btn')) return

    // Wrap existing summary text in a span so flex layout keeps copy button right-aligned.
    const labelSpan = document.createElement('span')
    labelSpan.className = 'tfi-ai-summary-text'
    while (summaryEl.firstChild) {
      labelSpan.appendChild(summaryEl.firstChild)
    }

    const copyBtn = document.createElement('button')
    copyBtn.type = 'button'
    copyBtn.className = 'tfi-ai-copy-btn'
    copyBtn.textContent = copyLabel
    copyBtn.title = copyTitle

    let timer: number | undefined
    copyBtn.addEventListener('click', async (event) => {
      event.preventDefault()
      event.stopPropagation()

      const title = meta?.title || document.title
      const rawBody = blockMeta?.markdown?.trim() || ''
      const sectionHeading = blockMeta?.summary || summaryText
      const payload = rawBody
        ? en
          ? `> Source: TFI Portal Guide "${title}"\n> Section: ${sectionHeading}\n\n${rawBody}\n`
          : `> 来源：TFI Portal 文档《${title}》\n> 章节：${sectionHeading}\n\n${rawBody}\n`
        : detailsEl.innerText

      const ok = await copyTextToClipboard(payload)
      copyBtn.textContent = ok ? copiedLabel : failedLabel
      copyBtn.classList.toggle('copied', ok)
      if (timer) window.clearTimeout(timer)
      timer = window.setTimeout(() => {
        copyBtn.textContent = copyLabel
        copyBtn.classList.remove('copied')
      }, 2000)
    })

    summaryEl.appendChild(labelSpan)
    summaryEl.appendChild(copyBtn)
  })
}

function syncOpenStateOnly() {
  if (typeof window === 'undefined') return
  const docEl = document.querySelector('.vp-doc')
  if (!docEl) return
  docEl.querySelectorAll<HTMLDetailsElement>('details.tfi-ai-details').forEach((el) => {
    el.open = expandAllAi.value
  })
}

onMounted(() => {
  nextTick(() => enhanceDetailsBlocks())
})

watch(
  () => route.path,
  () => {
    nextTick(() => {
      enhanceDetailsBlocks()
      window.setTimeout(() => enhanceDetailsBlocks(), 60)
    })
  }
)

watch(expandAllAi, () => {
  syncOpenStateOnly()
})
</script>

<template>
  <span class="tfi-ai-enhancer-anchor" aria-hidden="true" />
</template>
