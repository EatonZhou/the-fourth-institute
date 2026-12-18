<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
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
  const seq = ++renderSeq
  const source = decodedCode.value.trim()
  errorMessage.value = ''
  svg.value = ''
  if (!source) return
  try {
    const { default: mermaid } = await import('mermaid')
    if (seq !== renderSeq) return
    mermaid.initialize({
      startOnLoad: false,
      securityLevel: 'loose',
      theme: isDark.value ? 'dark' : 'default',
      fontFamily: 'var(--vp-font-family-base)'
    })
    const result = await mermaid.render(`${renderId}-${seq}`, source)
    if (seq === renderSeq) svg.value = result.svg
  } catch (err) {
    if (seq !== renderSeq) return
    errorMessage.value = err instanceof Error ? err.message : String(err)
  }
}

onMounted(() => {
  renderDiagram()
})

onUnmounted(() => { renderSeq += 1 })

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
    <div v-else-if="decodedCode.trim()" class="tfi-mermaid-loading">
      {{ isEn ? 'Rendering diagram…' : '正在渲染架构图…' }}
    </div>
  </div>
</template>
