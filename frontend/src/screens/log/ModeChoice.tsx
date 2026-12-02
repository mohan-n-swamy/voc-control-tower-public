export function ModeChoice({ onPick }: { onPick: (mode: 'field' | 'training_centre') => void }) {
  return (
    <section className="log-step">
      <h1>Log a training session</h1>
      <p>Where is this happening? The answer sets the order of the next two steps and nothing else.</p>
      <button className="log-choice" type="button" onClick={() => onPick('field')}>
        <strong>At a hub / ServiceHub</strong>
        <span>Place first: pick the place, then the people there, then the course.</span>
      </button>
      <button className="log-choice" type="button" onClick={() => onPick('training_centre')}>
        <strong>At the training centre</strong>
        <span>Course first: the course is known, add people from the whole fleet by search.</span>
      </button>
      <div className="log-caption">Arriving from Log intervention on an FieldSpecialist row skips this screen: mode is hub, the person is pre-ticked.</div>
    </section>
  )
}
