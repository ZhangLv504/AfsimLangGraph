// S3-3-2 工程包下载辅助：文件名清洗、Content-Disposition 解析与 blob 落盘。
// 纯函数部分不依赖浏览器 API，便于 Node 测试。

export function packageFileName(runId: string): string {
  const cleaned = (runId || '')
    .trim()
    .replace(/[\\/:*?"<>|\u0000-\u001f]+/g, '_')
    .replace(/^\.+|\.+$/g, '')
  const base = cleaned || 'scenario'
  return base.toLowerCase().endsWith('.zip') ? base : `${base}.zip`
}

export function parseDownloadFilename(header: string | null): string {
  if (!header) return ''
  const utf8 = /filename\*\s*=\s*utf-8''([^;]+)/i.exec(header)
  if (utf8?.[1]) {
    try {
      return decodeURIComponent(utf8[1].trim().replace(/^"|"$/g, ''))
    } catch {
      /* 非法百分号转义时回退普通 filename */
    }
  }
  const plain = /filename\s*=\s*(?:"([^"]*)"|([^;]+))/i.exec(header)
  return (plain?.[1] ?? plain?.[2] ?? '').trim()
}

export function saveBlob(blob: Blob, filename: string): void {
  if (typeof document === 'undefined' || typeof URL === 'undefined') return
  const url = URL.createObjectURL(blob)
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = filename
  anchor.rel = 'noopener'
  anchor.style.display = 'none'
  document.body.appendChild(anchor)
  anchor.click()
  anchor.remove()
  window.setTimeout(() => URL.revokeObjectURL(url), 1000)
}
