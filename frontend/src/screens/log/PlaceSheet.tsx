import { useState } from 'react'
import { usePlaces, type LogPlace } from '../../api/log'

export function PlaceSheet({ onPick }: { onPick: (place: LogPlace) => void }) {
  const [q, setQ] = useState('')
  const { data, error, loading } = usePlaces(q)
  return (
    <section className="log-step">
      <div className="log-label">Step 1 of 4 · Place</div>
      <input className="log-input" value={q} onChange={e => setQ(e.target.value)} placeholder="Search a hub, ServiceHub or city" />
      <div className="log-overline">Places near you</div>
      {error && <div className="log-error">{error}</div>}
      {loading && <div className="log-empty">—</div>}
      {data?.places.map(place => (
        <button className="log-row-button" key={place.place_id} type="button" onClick={() => onPick(place)}>
          <span><strong>{place.place_name}</strong><small>{place.city_code} · — FieldSpecialist scheduled today</small></span>
          <span className="log-chip">{place.channel === 'occ' ? 'ServiceHub' : 'At-Home'}</span>
        </button>
      ))}
    </section>
  )
}
