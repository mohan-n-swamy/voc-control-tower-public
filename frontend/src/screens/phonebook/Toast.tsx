// Toast host. design/pack/README.md §Interactions: bottom centre, dark pill,
// 11px 600, fades up over 200ms, out after 1.8s.
//
// One host per screen, mounted by PhoneBookApp. A context rather than a global
// so a test can render a subtree without a singleton leaking between cases.
import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from 'react'
import type { ReactNode } from 'react'

export interface ToastContextValue {
  push(message: string): void
}

const ToastContext = createContext<ToastContextValue>({ push: () => {} })

// The hook is the context's public surface and must live with the provider
// that defines it, so fast refresh's one-export-per-file rule cannot apply.
// eslint-disable-next-line react-refresh/only-export-components
export function useToast(): ToastContextValue {
  return useContext(ToastContext)
}

export const TOAST_MS = 1800

export function ToastHost({ children }: { children: ReactNode }): JSX.Element {
  const [message, setMessage] = useState<string | null>(null)
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null)

  const push = useCallback((next: string) => {
    // A second copy while one is showing replaces it and RESTARTS the timer,
    // rather than stacking. The pack shows one toast, not a queue.
    if (timer.current) clearTimeout(timer.current)
    setMessage(next)
    timer.current = setTimeout(() => {
      setMessage(null)
      timer.current = null
    }, TOAST_MS)
  }, [])

  // Navigating away mid-toast must not leave a timer that sets state on an
  // unmounted host.
  useEffect(
    () => () => {
      if (timer.current) clearTimeout(timer.current)
      timer.current = null
    },
    [],
  )

  const value = useMemo(() => ({ push }), [push])

  return (
    <ToastContext.Provider value={value}>
      {children}
      {message !== null && (
        <div className="pb-toast" role="status" aria-live="polite">{message}</div>
      )}
    </ToastContext.Provider>
  )
}
