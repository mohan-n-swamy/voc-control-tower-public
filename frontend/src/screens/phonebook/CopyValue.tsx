// CopyValue: the one copyable-value primitive. design/pack/README.md
// §1 contact rows + §3 plates + §Interactions.
//
// Absorbs: the clipboard API and its fallback, the 1.6s COPY -> COPIED flip,
// and raising the toast. Callers write one element and think about none of it.
//
// NOTE for callers (C15, C16, C17): this renders a <button>. Never nest it
// inside another <button> or an <a>. Nested interactive elements are invalid
// HTML and break keyboard navigation; make the copy control a sibling of the
// link instead.
import { useCallback, useEffect, useRef, useState } from 'react'
import type { ReactNode } from 'react'

import { copyText } from './phonebookHelpers'
import { useToast } from './Toast'

export const FLIP_MS = 1600

/** The click behaviour, lifted out of the component so it is testable without
 *  a DOM renderer (this repo's vitest runs in the node environment). The
 *  component below is the only production caller. */
export interface CopyEffects {
  /** Clipboard write. Resolves true on success. */
  copy(value: string): Promise<boolean>
  /** Raise a toast. */
  push(message: string): void
  /** Flip the tag between COPY and COPIED. */
  setCopied(next: boolean): void
  /** Schedule the revert. */
  schedule(fn: () => void, ms: number): void
}

// Fast refresh wants one export per file. The click behaviour ships beside the
// component it belongs to; splitting one primitive across two files to satisfy
// the rule costs more than the reload it saves.
// eslint-disable-next-line react-refresh/only-export-components
export async function performCopy(value: string, fx: CopyEffects): Promise<boolean> {
  const ok = await fx.copy(value)
  if (!ok) {
    // Never fail silently: the pack's headline interaction must always
    // give feedback, including on an http origin where both paths fail.
    fx.push('Could not copy')
    return false
  }
  fx.setCopied(true)
  fx.push('Copied')
  fx.schedule(() => fx.setCopied(false), FLIP_MS)
  return true
}

export function CopyValue({
  value,
  children,
  label,
  className,
}: {
  value: string
  children?: ReactNode
  label?: string
  className?: string
}): JSX.Element {
  const [copied, setCopied] = useState(false)
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null)
  const { push } = useToast()

  useEffect(
    () => () => {
      if (timer.current) clearTimeout(timer.current)
      timer.current = null
    },
    [],
  )

  const onClick = useCallback(() => {
    void performCopy(value, {
      copy: copyText,
      push,
      setCopied,
      schedule: (fn, ms) => {
        if (timer.current) clearTimeout(timer.current)
        timer.current = setTimeout(fn, ms)
      },
    })
  }, [value, push])

  return (
    <button
      type="button"
      className={['copy', copied ? 'copied' : '', className].filter(Boolean).join(' ')}
      onClick={onClick}
      aria-label={label ?? `Copy ${value}`}
    >
      {children ?? value}
      <span className="tag" aria-hidden="true">{copied ? 'COPIED' : 'COPY'}</span>
    </button>
  )
}
