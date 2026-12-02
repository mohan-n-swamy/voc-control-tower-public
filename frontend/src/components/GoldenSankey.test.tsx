import { describe, expect, it, vi } from 'vitest'
import { renderToStaticMarkup } from 'react-dom/server'
import type { ReactElement } from 'react'
import { GoldenSankey } from './GoldenSankey'

const metrics = {denominator:20257,golden_count:16819,stage_drain_g1:776,stage_drain_g2:17,stage_drain_g3:719,stage_drain_g8:29,stage_drain_g5:227,stage_drain_g4:1657,stage_drain_g6:2,stage_drain_g7:11}
function groups(node: unknown): ReactElement[] {
  if (!node || typeof node !== 'object') return []
  if (Array.isArray(node)) return node.flatMap(groups)
  const element=node as ReactElement<{children?:unknown}>
  return [element,...groups(element.props?.children)]
}
describe('Golden flow', () => {
  it('keeps unknown attribution honest and every branch keyboard/click accessible', () => {
    const onSignal=vi.fn()
    const tree=GoldenSankey({p:{period_start:'2026-09-07',metrics:{...metrics,stage_drain_lab_delay:800,stage_drain_delivery_delay:700,stage_drain_timing_unknown:157,late_arrival_lab_count:3000,saved_by_lab_count:2000}},periodType:'week',onSignal})
    const markup=renderToStaticMarkup(tree)
    expect(markup).toContain('83.0%')
    expect(markup).toContain('157 have missing or invalid timing evidence')
    const buttons=groups(tree).filter(e=>(e.props as {role?:string}).role==='button')
    expect(buttons).toHaveLength(12)
    for(const button of buttons) {
      const props=button.props as {onClick:()=>void;onKeyDown:(e:unknown)=>void;tabIndex:number}
      expect(props.tabIndex).toBe(0)
      props.onClick();props.onKeyDown({key:'Enter',preventDefault:()=>{}})
    }
    expect(onSignal.mock.calls.filter(([signal])=>signal==='saved_by_lab')).toHaveLength(2)
    expect(onSignal.mock.calls.filter(([signal])=>signal==='timing_unknown')).toHaveLength(2)
  })
  it('does not fabricate a delay split on historical rollups', () => {
    const markup=renderToStaticMarkup(<GoldenSankey p={{period_start:'2026-09-07',metrics}} periodType="week" onSignal={()=>{}} />)
    expect(markup).toContain('G7 Delay in lab: – orders')
    expect(markup).toContain('Their two widths are schematic')
    expect(markup).toContain('G9 Late arrivals saved by lab: – orders')
    expect(markup).not.toContain('NaN')
  })
})
