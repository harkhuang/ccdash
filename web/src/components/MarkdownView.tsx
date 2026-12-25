import React, { useState } from 'react'
import { Check, Copy } from 'lucide-react'

interface Block {
  type: 'text' | 'code'
  lang?: string
  content: string
}

function parseBlocks(text: string): Block[] {
  const blocks: Block[] = []
  const normalized = (text || '').replace(/\r\n/g, '\n')
  const re = /```([a-zA-Z0-9_+-]*)\n([\s\S]*?)```/g
  let last = 0
  let m: RegExpExecArray | null
  while ((m = re.exec(normalized)) !== null) {
    if (m.index > last) {
      blocks.push({ type: 'text', content: normalized.slice(last, m.index) })
    }
    blocks.push({ type: 'code', lang: m[1] || 'text', content: m[2] })
    last = m.index + m[0].length
  }
  if (last < normalized.length) {
    blocks.push({ type: 'text', content: normalized.slice(last) })
  }
  return blocks
}

async function copyPlainText(text: string): Promise<boolean> {
  try {
    await navigator.clipboard.writeText(text)
    return true
  } catch {
    try {
      const ta = document.createElement('textarea')
      ta.value = text
      ta.style.position = 'fixed'
      ta.style.opacity = '0'
      document.body.appendChild(ta)
      ta.select()
      const ok = document.execCommand('copy')
      ta.remove()
      return ok
    } catch {
      return false
    }
  }
}

const CodeBlock: React.FC<{ lang: string; code: string }> = ({ lang, code }) => {
  const [copied, setCopied] = useState(false)
  const handleCopy = async () => {
    const ok = await copyPlainText(code)
    if (ok) {
      setCopied(true)
      setTimeout(() => setCopied(false), 1600)
    }
  }
  return (
    <div className="ccr-codeblock my-3 max-w-full overflow-hidden rounded-md border border-[#283139] bg-[#090d10]">
      <div className="flex items-center justify-between border-b border-[#222b33] bg-[#10151a] px-3 py-1.5 text-[12px] text-[#9baab7]">
        <span className="font-mono uppercase tracking-wide">{lang}</span>
        <button
          type="button"
          onClick={handleCopy}
          className="inline-flex items-center gap-1 rounded px-2 py-0.5 text-[12px] text-[#9baab7] transition hover:bg-[#202c34] hover:text-white"
        >
          {copied ? <Check className="h-3.5 w-3.5 text-[#83dc94]" /> : <Copy className="h-3.5 w-3.5" />}
          {copied ? '已复制' : '复制代码'}
        </button>
      </div>
      <pre className="m-0 max-w-full overflow-x-auto p-3.5 font-mono text-[13.5px] leading-[1.6] text-[#e1e8ed]">
        <code>{code}</code>
      </pre>
    </div>
  )
}

function renderInline(line: string): React.ReactNode {
  // 严格按纯文本分词与 React 节点渲染，绝不使用 dangerouslySetInnerHTML，恶意 HTML 一律原样显示为文本
  const parts = line.split(/(`[^`]+`|\*\*[^*]+\*\*)/g)
  return parts.map((p, idx) => {
    if (p.startsWith('`') && p.endsWith('`') && p.length > 2) {
      return (
        <code
          key={idx}
          className="rounded bg-[#1b242d] px-1.5 py-[1px] font-mono text-[0.9em] text-[#bad8f8]"
        >
          {p.slice(1, -1)}
        </code>
      )
    }
    if (p.startsWith('**') && p.endsWith('**') && p.length > 4) {
      return (
        <strong key={idx} className="font-semibold text-[#f3f7fa]">
          {p.slice(2, -2)}
        </strong>
      )
    }
    return <React.Fragment key={idx}>{p}</React.Fragment>
  })
}

function splitTableRow(line: string): string[] {
  return line
    .trim()
    .replace(/^\|/, '')
    .replace(/\|$/, '')
    .split('|')
    .map((c) => c.trim())
}

function isTableSeparator(line: string): boolean {
  const s = line.trim()
  if (!s.includes('|') || !s.includes('-')) return false
  const cells = splitTableRow(s)
  return cells.length >= 2 && cells.every((c) => /^:?-{2,}:?$/.test(c))
}

function renderTextSegment(content: string): React.ReactNode[] {
  const lines = content.split('\n')
  const nodes: React.ReactNode[] = []
  let i = 0

  while (i < lines.length) {
    const ln = lines[i]
    const trimmed = ln.trim()

    // 1. GFM 表格（2~N 列），支持独立横向滚动
    if (trimmed.includes('|') && i + 1 < lines.length && isTableSeparator(lines[i + 1])) {
      const headers = splitTableRow(ln)
      const bodyRows: string[][] = []
      const tableStart = i
      i += 2
      while (i < lines.length && lines[i].trim().includes('|') && lines[i].trim() !== '') {
        bodyRows.push(splitTableRow(lines[i]))
        i += 1
      }
      nodes.push(
        <div
          key={`tbl-${tableStart}`}
          className="my-3 max-w-full overflow-x-auto rounded-md border border-[#283139] bg-[#0b1014]"
        >
          <table className="w-full min-w-[360px] border-collapse text-left text-[14px]">
            <thead className="bg-[#121920] text-[#c7d4df]">
              <tr>
                {headers.map((h, hi) => (
                  <th
                    key={hi}
                    className="whitespace-nowrap border-b border-[#283139] px-3 py-2 font-semibold"
                  >
                    {renderInline(h)}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody className="divide-y divide-[#1f2830]">
              {bodyRows.map((row, ri) => (
                <tr key={ri} className="hover:bg-[#141c23]/70">
                  {headers.map((_, ci) => (
                    <td key={ci} className="px-3 py-2 align-top text-[#dce5ec]">
                      {renderInline(row[ci] ?? '')}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )
      continue
    }

    // 2. 连续引用块 (> ...)
    if (trimmed.startsWith('> ') || trimmed === '>') {
      const quoteLines: string[] = []
      const quoteStart = i
      while (i < lines.length && (lines[i].trim().startsWith('> ') || lines[i].trim() === '>')) {
        quoteLines.push(lines[i].trim().replace(/^>\s?/, ''))
        i += 1
      }
      nodes.push(
        <blockquote
          key={`bq-${quoteStart}`}
          className="my-2.5 border-l-2 border-[#46637a] bg-[#121921] px-3.5 py-2 text-[15px] leading-[1.68] text-[#c4d3de]"
        >
          {quoteLines.map((ql, qi) => (
            <p key={qi} className={qi > 0 ? 'mt-1' : ''}>
              {renderInline(ql)}
            </p>
          ))}
        </blockquote>
      )
      continue
    }

    // 3. 空行
    if (!trimmed) {
      nodes.push(<div key={`sp-${i}`} className="h-2" />)
      i += 1
      continue
    }

    // 4. 标题
    if (trimmed.startsWith('#### ')) {
      nodes.push(
        <h5 key={`h5-${i}`} className="pt-2 text-[15px] font-semibold text-[#cde3f4]">
          {renderInline(trimmed.slice(5))}
        </h5>
      )
    } else if (trimmed.startsWith('### ')) {
      nodes.push(
        <h4 key={`h4-${i}`} className="pt-2.5 text-[16px] font-semibold text-[#d7e8f5]">
          {renderInline(trimmed.slice(4))}
        </h4>
      )
    } else if (trimmed.startsWith('## ')) {
      nodes.push(
        <h3 key={`h3-${i}`} className="pt-3 text-[18px] font-semibold text-[#eef4f8]">
          {renderInline(trimmed.slice(3))}
        </h3>
      )
    } else if (trimmed.startsWith('# ')) {
      nodes.push(
        <h2 key={`h2-${i}`} className="pt-3 text-[20px] font-semibold text-white">
          {renderInline(trimmed.slice(2))}
        </h2>
      )
    } else if (/^(\s*)[-*]\s+/.test(ln)) {
      const m = ln.match(/^(\s*)[-*]\s+(.*)$/)
      const indent = Math.min(24, (m?.[1]?.length || 0) * 6)
      nodes.push(
        <div key={`ul-${i}`} className="flex gap-2.5" style={{ paddingLeft: `${8 + indent}px` }}>
          <span className="select-none text-[#6a8194]">•</span>
          <span className="min-w-0 flex-1 break-words">{renderInline(m?.[2] || '')}</span>
        </div>
      )
    } else if (/^(\s*)\d+\.\s+/.test(ln)) {
      const m = ln.match(/^(\s*)(\d+\.)\s+(.*)$/)
      const indent = Math.min(24, (m?.[1]?.length || 0) * 6)
      nodes.push(
        <div key={`ol-${i}`} className="flex gap-2" style={{ paddingLeft: `${6 + indent}px` }}>
          <span className="shrink-0 font-mono text-[0.92em] text-[#8495a5]">{m?.[2]}</span>
          <span className="min-w-0 flex-1 break-words">{renderInline(m?.[3] || '')}</span>
        </div>
      )
    } else {
      nodes.push(
        <p key={`p-${i}`} className="whitespace-pre-wrap break-words">
          {renderInline(ln)}
        </p>
      )
    }
    i += 1
  }
  return nodes
}

export const MarkdownView: React.FC<{ text: string; variant?: 'default' | 'reader' }> = ({
  text,
  variant = 'default',
}) => {
  const blocks = parseBlocks(text || '')
  const wrapperClass =
    variant === 'reader'
      ? 'ccr-markdown min-w-0 max-w-full space-y-2 text-[16px] leading-[1.72] text-[#e1e8ed] max-[790px]:text-[15px]'
      : 'min-w-0 max-w-full space-y-1.5 text-[13.5px] leading-relaxed text-slate-200'
  return (
    <div className={wrapperClass}>
      {blocks.map((blk, i) => {
        if (blk.type === 'code') {
          return <CodeBlock key={i} lang={blk.lang || 'text'} code={blk.content} />
        }
        return (
          <div key={i} className="space-y-1.5">
            {renderTextSegment(blk.content)}
          </div>
        )
      })}
    </div>
  )
}
