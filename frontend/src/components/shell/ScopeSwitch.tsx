import { useV2Shell, writeScopeHash, type ScopeValue } from '../../lib/v2shell'

export function ScopeSwitch(): React.JSX.Element | null {
  const { shell, scope } = useV2Shell()
  const current = scope ?? 'national'
  const options = [
    { value: 'national' as const, label: 'Scope: National', disabled_reason: null },
    ...(shell?.scope.options.filter(option => option.value !== 'national') ?? []),
  ]

  return (
    <div className="v2-scope" role="group" aria-label="Scope">
      {options.map(option => (
        <button
          key={option.value}
          type="button"
          className={option.value === current ? 'v2-scope-on' : undefined}
          disabled={option.disabled_reason !== null}
          title={option.disabled_reason ?? undefined}
          aria-pressed={option.value === current}
          onClick={() => writeScopeHash(option.value as ScopeValue)}
        >
          {option.label}
        </button>
      ))}
    </div>
  )
}
