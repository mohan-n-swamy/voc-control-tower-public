import { useState } from 'react'

export function useSpecialistTheme(): ['light' | 'dark', () => void] {
  const [theme, setTheme] = useState<'light' | 'dark'>(() => {
    try { return localStorage.getItem('voc-ct.specialist.theme') === 'dark' ? 'dark' : 'light' }
    catch { return 'light' }
  })
  const toggleTheme = () => {
    const next = theme === 'dark' ? 'light' : 'dark'
    setTheme(next)
    try { localStorage.setItem('voc-ct.specialist.theme', next) } catch { /* Storage is optional. */ }
  }
  return [theme, toggleTheme]
}
