import { ref } from 'vue'
import aiBlocksRaw from '../generated/ai-blocks.json'

export interface AiBlockItem {
  index: number
  summary: string
  isAi: boolean
  markdown: string
}

export interface PageAiMeta {
  locale?: string
  file: string
  title: string
  rawPath: string
  llmsPath?: string
  aiBlockCount: number
  blocks: AiBlockItem[]
}

const STORAGE_KEY = 'tfi-portal-wiki:expand-ai-blocks'

const aiBlocksMap = aiBlocksRaw as Record<string, PageAiMeta>

const expandAllAi = ref(false)
let initialized = false

export function useDualTrack() {
  if (!initialized && typeof window !== 'undefined') {
    initialized = true
    try {
      expandAllAi.value = window.localStorage.getItem(STORAGE_KEY) === '1'
    } catch {
      expandAllAi.value = false
    }
  }

  function setExpandAllAi(value: boolean) {
    expandAllAi.value = value
    if (typeof window !== 'undefined') {
      try {
        window.localStorage.setItem(STORAGE_KEY, value ? '1' : '0')
      } catch {
        // Ignore storage errors in restricted browser environments.
      }
    }
  }

  function toggleExpandAllAi() {
    setExpandAllAi(!expandAllAi.value)
  }

  return {
    expandAllAi,
    setExpandAllAi,
    toggleExpandAllAi
  }
}

export function normalizeGuideRoute(routePath: string, base: string): string {
  let clean = routePath || '/'
  if (base && base !== '/' && clean.startsWith(base)) {
    clean = '/' + clean.slice(base.length)
  }
  clean = clean.replace(/\.html$/, '')
  if (clean.length > 1 && clean.endsWith('/') && clean !== '/guide/' && clean !== '/en/guide/') {
    clean = clean.slice(0, -1)
  }
  return clean
}

export function getPageAiMeta(routePath: string, base: string): PageAiMeta | null {
  const key = normalizeGuideRoute(routePath, base)
  return aiBlocksMap[key] || aiBlocksMap[key.replace(/\/$/, '')] || null
}

export async function copyTextToClipboard(text: string): Promise<boolean> {
  if (typeof window === 'undefined') return false
  if (navigator.clipboard && window.isSecureContext) {
    try {
      await navigator.clipboard.writeText(text)
      return true
    } catch {
      // Fall through to execCommand fallback.
    }
  }

  try {
    const textarea = document.createElement('textarea')
    textarea.value = text
    textarea.setAttribute('readonly', '')
    textarea.style.position = 'fixed'
    textarea.style.top = '-9999px'
    textarea.style.left = '-9999px'
    document.body.appendChild(textarea)
    textarea.select()
    const ok = document.execCommand('copy')
    document.body.removeChild(textarea)
    return ok
  } catch {
    return false
  }
}
