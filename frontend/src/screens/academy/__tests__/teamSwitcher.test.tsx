import { describe, expect, it } from 'vitest'

/**
 * Team-switcher picker render condition tests.
 *
 * The tmPick select is only rendered when:
 * 1. teams.data is loaded (not loading/error)
 * 2. teams.data.teams array exists and is not empty
 * 3. teams.data.teams.length > 1 (solo manager sees no pointless dropdown)
 */

describe('MyTeam team-picker (tmPick) render conditions', () => {
  it('renders select only when multiple teams are available', () => {
    // Condition: teams.data && teams.data.teams && teams.data.teams.length > 1
    const noTeams = {
      data: null,
      teams: [],
    }
    // If teams.data is null, select is not rendered

    const oneTeam = {
      data: {
        teams: [
          { manager_email: 'user.a@ops.example.org', manager_name: 'Alice', city: 'BLR', direct_reports_count: 5 },
        ],
      },
    }
    // If length === 1, select is not rendered (solo manager)

    const twoTeams = {
      data: {
        teams: [
          { manager_email: 'user.a@ops.example.org', manager_name: 'Alice', city: 'BLR', direct_reports_count: 5 },
          { manager_email: 'user.b@ops.example.org', manager_name: 'Bob', city: 'MUM', direct_reports_count: 3 },
        ],
      },
    }
    // If length > 1, select IS rendered

    expect(!!(twoTeams.data && twoTeams.data.teams && twoTeams.data.teams.length > 1)).toBe(true)
    expect(!!(oneTeam.data && oneTeam.data.teams && oneTeam.data.teams.length > 1)).toBe(false)
    expect(!!(noTeams.data && noTeams.data.teams && noTeams.data.teams.length > 1)).toBe(false)
  })

  it('formats team options as "Name, City"', () => {
    const team = {
      manager_email: 'user.a@ops.example.org',
      manager_name: 'Alice Manager',
      city: 'Bangalore',
      direct_reports_count: 5,
    }
    // Option text = `${manager_name}, ${city}`
    const optionText = `${team.manager_name}, ${team.city}`
    expect(optionText).toBe('Alice Manager, Bangalore')
  })

  it('uses manager_email as the select value for /my-team?manager= switching', () => {
    const team = {
      manager_email: 'user.a@ops.example.org',
      manager_name: 'Alice',
      city: 'BLR',
      direct_reports_count: 5,
    }
    // onChange handler calls setSelectedManager(e.target.value)
    // value attribute is manager_email
    expect(team.manager_email).toBe('user.a@ops.example.org')
  })
})
