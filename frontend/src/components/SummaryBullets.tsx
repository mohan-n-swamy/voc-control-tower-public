// polish-exempt: stateless list of supplied content; callers own loading, error and empty states
import type { ReactNode } from 'react'
import './summary-bullets.css'

export function SummaryBullets({ items, className = '' }: {
  items: readonly ReactNode[]
  className?: string
}) {
  return (
    <ul className={`summary-bullets ${className}`} aria-label="Summary">
      {items.map((item, index) => <li key={index}>{item}</li>)}
    </ul>
  )
}
