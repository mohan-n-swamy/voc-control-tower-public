export function parseAcademy(sub: string): { screen: string; param: string | null } {
  const clean = sub.replace(/^\//, '') // drop leading slash → 'trainings' | 'learner/OH1234' | ''
  if (!clean) return { screen: 'dashboard', param: null }
  const [seg, ...rest] = clean.split('/')
  try {
    const param = rest.length > 0 ? decodeURIComponent(rest.join('/')) : null
    return { screen: seg, param }
  } catch {
    return { screen: 'dashboard', param: null }
  }
}
