<script setup lang="ts">
import { computed, onMounted, ref, watch } from 'vue'
import { useData } from 'vitepress'

const props = defineProps<{
  code: string
}>()

const { isDark, lang } = useData()
const isEn = computed(() => lang.value.toLowerCase().startsWith('en'))
const svg = ref('')
const errorMessage = ref('')
const renderId = `tfi-mermaid-${Math.random().toString(36).slice(2, 10)}`
let renderSeq = 0

const decodedCode = computed(() => {
  try {
    return decodeURIComponent(props.code)
  } catch {
    return props.code
  }
})

async function renderDiagram() {
  if (typeof window === 'undefined') return
  const source = decodedCode.value.trim()
  if (!source) return
  try {
    errorMessage.value = ''
    const { default: mermaid } = await import('mermaid')
    mermaid.initialize({
      startOnLoad: false,
      securityLevel: 'loose',
      theme: isDark.value ? 'dark' : 'default',
      fontFamily: 'var(--vp-font-family-base)'
    })
    renderSeq += 1
    const result = await mermaid.render(`${renderId}-${renderSeq}`, source)
    svg.value = result.svg
  } catch (err) {
    errorMessage.value = err instanceof Error ? err.message : String(err)
  }
}

onMounted(() => {
  renderDiagram()
})

watch([isDark, decodedCode], () => {
  renderDiagram()
})
</script>

<template>
  <div class="tfi-mermaid-card">
    <div v-if="svg && !errorMessage" class="tfi-mermaid-svg" v-html="svg" />
    <div v-else-if="errorMessage" class="tfi-mermaid-fallback">
      <div class="tfi-mermaid-error">
        {{ isEn ? 'Mermaid render failed; showing source:' : 'Mermaid 渲染失败，已回退显示源码：' }}
        {{ errorMessage }}
      </div>
      <pre><code>{{ decodedCode }}</code></pre>
    </div>
    <div v-else class="tfi-mermaid-loading">
      {{ isEn ? 'Rendering diagram…' : '正在渲染架构图…' }}
    </div>
  </div>
</template>
