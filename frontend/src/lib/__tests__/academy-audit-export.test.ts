import { beforeEach, describe, expect, it, vi } from 'vitest'

const { apiFetchMock, downloadCsvFileMock } = vi.hoisted(() => ({
  apiFetchMock: vi.fn(),
  downloadCsvFileMock: vi.fn(),
}))

vi.mock('../../api/client', () => ({
  apiFetch: apiFetchMock,
  apiPost: vi.fn(),
  registerApiGetMemo: vi.fn(),
}))

vi.mock('../export-utils', () => ({
  downloadCsvFile: downloadCsvFileMock,
}))

import { downloadAuditCsv } from '../academy-api'

describe('downloadAuditCsv', () => {
  beforeEach(() => {
    apiFetchMock.mockReset()
    downloadCsvFileMock.mockReset()
  })

  it('builds CSV locally when the API has no hosted CSV URL', async () => {
    apiFetchMock.mockResolvedValueOnce({
      scope: 'mandatory',
      generated_at: '2026-07-19T06:00:00Z',
      last_synced_at: '2026-07-19T05:00:00Z',
      csv_download_url: null,
      assignment_attribution: {
        assignment_waves: 12,
        department_exact: 3,
        department_pct_exact: 25,
        designation_exact: 2,
        designation_pct_exact: 16.7,
        location_exact: 0,
        location_pct_exact: 0,
        manager_exact: 0,
        manager_pct_exact: 0,
      },
      rows: [
        {
          employee_code: 'EMP-1',
          name: 'Ada Rao',
          designation: 'Phlebotomist',
          dept: 'Logistics',
          course: 'Painless Single Prick',
          ladder_level: 'Completed',
          assigned_at: '2026-06-01',
          completed_at: '2026-06-08',
          validity_expires_at: null,
          assessments_passed: true,
          avg_score: 64,
        },
      ],
    }).mockResolvedValueOnce({
      levels: [{ level: 'Completed', sort_order: 2, color: 'var(--l-comp)', description: 'All modules done' }],
      thresholds: {},
      validity_expiring_window_days: 30,
    })

    await downloadAuditCsv('mandatory')

    expect(apiFetchMock).toHaveBeenNthCalledWith(
      1,
      '/v1/TrainingAcademy/audit-export?scope=mandatory',
      undefined,
    )
    expect(apiFetchMock).toHaveBeenNthCalledWith(2, '/v1/TrainingAcademy/legend', undefined)
    expect(downloadCsvFileMock).toHaveBeenCalledOnce()
    expect(downloadCsvFileMock).toHaveBeenCalledWith(
      'TrainingAcademy-audit-mandatory',
      expect.arrayContaining(['Export note', 'Assessments passed', 'Avg score']),
      [
        expect.arrayContaining([
          'Assignment-time attribution coverage among returned assignment waves: department 3/12 exact; designation 2/12 exact; location 0/12 exact; manager 0/12 exact. Current registry fallback fills inexact fields; location and manager are current-only.',
        ]),
        expect.arrayContaining([
          '',
          'EMP-1',
          'Painless Single Prick',
          'Completed',
          'Yes',
          64,
        ]),
      ],
      '2026-07-19T05:00:00Z',
      [{ level: 'Completed', sort_order: 2, color: 'var(--l-comp)', description: 'All modules done' }],
    )

    const csvRows = downloadCsvFileMock.mock.calls[0]?.[2] as (string | number)[][]
    expect(csvRows.flat().filter(
      (cell) => typeof cell === 'string' && cell.startsWith('Assignment-time attribution coverage'),
    )).toHaveLength(1)
  })
})
