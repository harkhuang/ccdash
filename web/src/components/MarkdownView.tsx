import React, { useState } from 'react'
import { Check, Copy } from 'lucide-react'

interface Block {
  type: 'text' | 'code'
  lang?: string
  content: string
}

function parseBlocks(text: string): Block[] {
  const blocks: Block[] = []
  const re = /```([a-zA-Z0-9_+-]*)\n([\s\S]*?)```/g
  let last = 0
  let m: RegExpExecArray | null
  while ((m = re.exec(text)) !== null) {
    if (m.index > last) {
      blocks.push({ type: 'text', content: text.slice(last, m.index) })
    }
    blocks.push({ type: 'code', lang: m[1] || 'text', content: m[2] })
    last = m.index + m[0].length
  }
  if (last < text.length) {
    blocks.push({ type: 'text', content: text.slice(last) })
  }
  return blocks
}

const CodeBlock: React.FC<{ lang: string; code: string }> = ({ lang, code }) => {
  const [copied, setCopied] = useState(false)
  const handleCopy = async () => {
    try {
      await navigator.clipboard.writeText(code)
      setCopied(true)
      setTimeout(() => setCopied(false), 1500)
    } catch {
      // ignore
    }
  }
  return (
    <div className="my-2 overflow-hidden rounded-md border border-slate-800 bg-[#070a12]">
      <div className="flex items-center justify-between border-b border-slate-800/80 bg-[#0d1320] px-3 py-1 text-[11px] text-slate-400">
        <span className="font-mono uppercase">{lang}</span>
        <button
          type="button"
          onClick={handleCopy}
          className="inline-flex items-center gap-1 text-slate-400 hover:text-emerald-300"
        >
          {copied ? <Check className="h-3 w-3 text-emerald-400" /> : <Copy className="h-3 w-3" />}
          {copied ? '已复制' : '复制代码'}
        </button>
      </div>
      <pre className="overflow-x-auto p-3 font-mono text-xs leading-relaxed text-slate-200">
        <code>{code}</code>
      </pre>
    </div>
  )
}

function renderInline(line: string): React.ReactNode {
  const parts = line.split(/(`[^`]+`|\*\*[^*]+\*\*)/g)
  return parts.map((p, idx) => {
    if (p.startsWith('`') && p.endsWith('`') && p.length > 2) {
      return (
        <code key={idx} className="rounded bg-slate-800/90 px-1 py-0.5 font-mono text-[12px] text-cyan-200">
          {p.slice(1, -1)}
        </code>
      )
    }
    if (p.startsWith('**') && p.endsWith('**') && p.length > 4) {
      return (
        <strong key={idx} className="font-semibold text-slate-100">
          {p.slice(2, -2)}
        </strong>
      )
    }
    return <React.Fragment key={idx}>{p}</React.Fragment>
  })
}

export const MarkdownView: React.FC<{ text: string }> = ({ text }) => {
  const blocks = parseBlocks(text || '')
  return (
    <div className="space-y-1.5 text-[13.5px] leading-relaxed text-slate-200">
      {blocks.map((blk, i) => {
        if (blk.type === 'code') {
          return <CodeBlock key={i} lang={blk.lang || 'text'} code={blk.content} />
        }
        return (
          <div key={i} className="space-y-1">
            {blk.content.split('\n').map((ln, j) => {
              const trimmed = ln.trim()
              if (!trimmed) return <div key={j} className="h-1.5" />
              if (trimmed.startsWith('### ')) {
                return <h4 key={j} className="pt-1 text-sm font-semibold text-cyan-200">{renderInline(trimmed.slice(4))}</h4>
              }
              if (trimmed.startsWith('## ')) {
                return <h3 key={j} className="pt-1.5 text-[15px] font-semibold text-slate-100">{renderInline(trimmed.slice(3))}</h3>
              }
              if (trimmed.startsWith('# ')) {
                return <h2 key={j} className="pt-2 text-base font-bold text-white">{renderInline(trimmed.slice(2))}</h2>
              }
              if (trimmed.startsWith('- ') || trimmed.startsWith('* ')) {
                return (
                  <div key={j} className="flex gap-2 pl-2">
                    <span className="text-slate-500">•</span>
                    <span className="flex-1">{renderInline(trimmed.slice(2))}</span>
                  </div>
                )
              }
              return <p key={j} className="whitespace-pre-wrap break-words">{renderInline(ln)}</p>
            })}
          </div>
        )
      })}
    </div>
  )
}
