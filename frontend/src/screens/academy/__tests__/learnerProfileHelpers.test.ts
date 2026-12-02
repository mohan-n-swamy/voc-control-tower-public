/**
 * S4 Learner Profile helpers tests.
 */
import { describe, expect, it } from 'vitest'
import {
  progressBadgeForEnrollment,
  csvEscape,
  hasAnyEnrollments,
  getInitials,
  learnerProfileHref,
  normalizedLearnerQuery,
  shouldSearchLearners,
  completedModulesCount,
  moduleOutcomeText,
  validityExpiryForEnrollment,
  validityStateForEnrollment,
  LEARNER_PROFILE_EXPORT_HEADERS,
  learnerProfileExportRows,
  getCities,
  getHubsByCity,
  getDeptsByCityHub,
  getManagersByCityHubDept,
  filterLearnersByCascade,
} from '../learnerProfileHelpers'
import type { CourseEnrollment, LearnerProfileResponse, LearnerSearchResult } from '../../../lib/academy-api'

describe('learnerProfileHelpers', () => {
  describe('progressBadgeForEnrollment', () => {
    it('returns "Complete" for expert_certified', () => {
      const enrollment: CourseEnrollment = {
        training_id: '1',
        training_name: 'Course 1',
        module_count: 3,
        ladder_level: 'expert_certified',
        validity_state: 'Valid',
        validity_expires_at: null,
        assigned_at: '2026-07-19T00:00:00Z',
        due_date: '2026-08-18',
        completed_at: '2026-07-19T01:00:00Z',
        completion_pct: 100,
        avg_score: 95,
        attempts: 2,
        days_overdue: null,
        scores: [],
      }
      expect(progressBadgeForEnrollment(enrollment)).toBe('Complete')
    })

    it('returns "Complete" for completed', () => {
      const enrollment: CourseEnrollment = {
        training_id: '1',
        training_name: 'Course 1',
        module_count: 3,
        ladder_level: 'completed',
        validity_state: 'Valid',
        validity_expires_at: null,
        assigned_at: '2026-07-19T00:00:00Z',
        due_date: '2026-08-18',
        completed_at: '2026-07-19T01:00:00Z',
        completion_pct: 100,
        avg_score: 75,
        attempts: 3,
        days_overdue: null,
        scores: [],
      }
      expect(progressBadgeForEnrollment(enrollment)).toBe('Complete')
    })

    it('returns "In-progress" for In-Progress', () => {
      const enrollment: CourseEnrollment = {
        training_id: '1',
        training_name: 'Course 1',
        module_count: 3,
        ladder_level: 'In-Progress',
        validity_state: 'Valid',
        validity_expires_at: null,
        assigned_at: '2026-07-19T00:00:00Z',
        due_date: '2026-08-18',
        completed_at: null,
        completion_pct: 50,
        avg_score: null,
        attempts: 1,
        days_overdue: null,
        scores: [],
      }
      expect(progressBadgeForEnrollment(enrollment)).toBe('In-progress')
    })

    it('returns "Assigned" for not_started', () => {
      const enrollment: CourseEnrollment = {
        training_id: '1',
        training_name: 'Course 1',
        module_count: 3,
        ladder_level: 'not_started',
        validity_state: 'Valid',
        validity_expires_at: null,
        assigned_at: '2026-07-19T00:00:00Z',
        due_date: '2026-08-18',
        completed_at: null,
        completion_pct: 0,
        avg_score: null,
        attempts: null,
        days_overdue: null,
        scores: [],
      }
      expect(progressBadgeForEnrollment(enrollment)).toBe('Assigned')
    })
  })

  describe('csvEscape', () => {
    it('returns unquoted cell if no special chars', () => {
      expect(csvEscape('Hello World')).toBe('Hello World')
    })

    it('quotes cell containing comma', () => {
      expect(csvEscape('Smith, John')).toBe('"Smith, John"')
    })

    it('quotes cell containing quote and escapes them', () => {
      expect(csvEscape('He said "yes"')).toBe('"He said ""yes"""')
    })

    it('quotes cell containing newline', () => {
      expect(csvEscape('Line1\nLine2')).toBe('"Line1\nLine2"')
    })

    it('returns empty string for empty input', () => {
      expect(csvEscape('')).toBe('')
    })
  })

  describe('hasAnyEnrollments', () => {
    it('returns true if completed has items', () => {
      const completed = [{ training_id: '1' }] as CourseEnrollment[]
      expect(hasAnyEnrollments(completed, [], [])).toBe(true)
    })

    it('returns true if in_progress has items', () => {
      const inProgress = [{ training_id: '1' }] as CourseEnrollment[]
      expect(hasAnyEnrollments([], inProgress, [])).toBe(true)
    })

    it('returns true if not_started has items', () => {
      const notStarted = [{ training_id: '1' }] as CourseEnrollment[]
      expect(hasAnyEnrollments([], [], notStarted)).toBe(true)
    })

    it('returns false if all empty', () => {
      expect(hasAnyEnrollments([], [], [])).toBe(false)
    })
  })

  describe('getInitials', () => {
    it('returns two initials from first and last name', () => {
      expect(getInitials('John Smith')).toBe('JS')
    })

    it('returns two initials from multiple-word name', () => {
      expect(getInitials('Mary Jane Watson')).toBe('MW')
    })

    it('returns first two chars of single-word name', () => {
      expect(getInitials('Alice')).toBe('AL')
    })

    it('returns uppercase initials', () => {
      expect(getInitials('john smith')).toBe('JS')
    })

    it('returns "?" for empty name', () => {
      expect(getInitials('')).toBe('?')
    })

    it('trims whitespace', () => {
      expect(getInitials('  John   Smith  ')).toBe('JS')
    })
  })

  describe('learner search helpers', () => {
    it('normalizes spacing and enforces the two-character request floor', () => {
      expect(normalizedLearnerQuery('  Anu   Rao ')).toBe('Anu Rao')
      expect(shouldSearchLearners(' A ')).toBe(false)
      expect(shouldSearchLearners(' AR ')).toBe(true)
    })

    it('routes encoded employee codes to the learner profile hash', () => {
      expect(learnerProfileHref('ORG/42')).toBe('#TrainingAcademy/learner/ORG%2F42')
    })
  })

  describe('module completion and validity truth', () => {
    const assigned: CourseEnrollment = {
      training_id: 'truth',
      training_name: 'Truth',
      module_count: 2,
      ladder_level: 'In-Progress',
      validity_state: 'Valid',
      validity_expires_at: '2027-01-01',
      assigned_at: '2026-07-19T00:00:00Z',
      due_date: '2026-08-18',
      completed_at: null,
      completion_pct: 50,
      avg_score: null,
      attempts: null,
      days_overdue: null,
      scores: [
        {
          module_name: 'Video',
          module_type: 'video',
          score: null,
          max_score: null,
          attempts: null,
          completed_at: '2026-07-19T01:00:00Z',
          completed: true,
        },
        {
          module_name: 'Quiz',
          module_type: 'assessment',
          score: 85,
          max_score: 100,
          attempts: 1,
          completed_at: null,
          completed: false,
        },
      ],
    }

    it('counts explicit module completion instead of score presence', () => {
      expect(completedModulesCount(assigned)).toBe(1)
    })

    it('shows content completion without a score and assessment scores with status', () => {
      expect(moduleOutcomeText(assigned.scores[0])).toBe('Completed')
      expect(moduleOutcomeText(assigned.scores[1])).toBe('Pending, score 85/100, 1 attempt')
    })

    it('never paints validity for an incomplete course', () => {
      expect(validityStateForEnrollment(assigned)).toBe('Not attained')
      expect(validityExpiryForEnrollment(assigned)).toBeNull()
    })
  })

  describe('learnerProfileExportRows', () => {
    it('exports identity, courses, modules, and exact sync time together', () => {
      const course: CourseEnrollment = {
        training_id: 'course-1',
        training_name: 'Course One',
        module_count: 1,
        ladder_level: 'completed',
        validity_state: 'Valid',
        validity_expires_at: '2027-07-19',
        assigned_at: '2026-07-01T00:00:00Z',
        due_date: '2026-07-31',
        completed_at: '2026-07-10T00:00:00Z',
        completion_pct: 100,
        avg_score: 88,
        attempts: 2,
        days_overdue: null,
        scores: [{
          module_name: 'Quiz',
          module_type: 'assessment',
          score: 88,
          max_score: 100,
          attempts: 2,
          completed_at: '2026-07-10T00:00:00Z',
          completed: true,
        }],
      }
      const priorWave: CourseEnrollment = {
        ...course,
        ladder_level: 'not_started',
        validity_state: 'Not attained',
        validity_expires_at: null,
        assigned_at: '2025-07-01T00:00:00Z',
        due_date: '2025-07-31',
        completed_at: null,
        completion_pct: 0,
        avg_score: null,
        attempts: null,
        days_overdue: null,
        scores: [],
      }
      const profile: LearnerProfileResponse = {
        employee_code: 'ORG-1',
        name: 'Asha Rao',
        designation: 'Agent',
        dept: 'Logistics',
        doj: '2026-01-01',
        phone: '9999999999',
        email: 'asha@example.com',
        location: 'Bengaluru',
        reporting_manager: 'Manager',
        hub_name: 'Metro Central',
        city_code: 'BLR',
        photo_url: null,
        completion_pct: 100,
        enrollments_completed: [course],
        enrollments_in_progress: [],
        enrollments_not_started: [],
        enrollment_history: [course, priorWave],
        last_synced_at: '2026-07-19T10:00:00Z',
      }

      const rows = learnerProfileExportRows(profile)
      const recordAt = LEARNER_PROFILE_EXPORT_HEADERS.indexOf('Record')
      const asOfAt = LEARNER_PROFILE_EXPORT_HEADERS.indexOf('As of')
      const statusAt = LEARNER_PROFILE_EXPORT_HEADERS.indexOf('Enrollment status')
      const assignedAt = LEARNER_PROFILE_EXPORT_HEADERS.indexOf('Assigned at')

      expect(rows.map((row) => row[recordAt])).toEqual(['profile', 'course', 'module', 'course'])
      expect(rows.every((row) => row[asOfAt] === profile.last_synced_at)).toBe(true)
      expect(rows[2]).toContain('Quiz')
      expect(rows[2]).toContain(88)
      expect(rows[1][statusAt]).toBe('Completed')
      expect(rows[3][statusAt]).toBe('Not started')
      expect(rows[3][assignedAt]).toBe(priorWave.assigned_at)
    })
  })

  describe('cascading filters', () => {
    const mockResults: LearnerSearchResult[] = [
      {
        employee_code: 'ORG-1',
        name: 'Asha Rao',
        dept: 'Logistics',
        designation: 'Senior Agent',
        completion_pct: 85,
        courses_assigned: 5,
        hub_name: 'Metro Central',
        city: 'Bengaluru',
        reporting_manager: 'Ravi Kumar',
        specialist_status: 'active',
        collection_type: 'At-Home',
      },
      {
        employee_code: 'ORG-2',
        name: 'Priya Singh',
        dept: 'Logistics',
        designation: 'Agent',
        completion_pct: 70,
        courses_assigned: 3,
        hub_name: 'Metro Central',
        city: 'Bengaluru',
        reporting_manager: 'Ravi Kumar',
        specialist_status: 'active',
        collection_type: 'In-Clinic',
      },
      {
        employee_code: 'ORG-3',
        name: 'Vikram Patel',
        dept: 'Operations',
        designation: 'Officer',
        completion_pct: 90,
        courses_assigned: 4,
        hub_name: 'Central North',
        city: 'Noida',
        reporting_manager: 'Amit Singh',
        specialist_status: 'active',
        collection_type: 'At-Home',
      },
    ]

    it('getCities extracts unique cities', () => {
      const cities = getCities(mockResults)
      expect(cities).toEqual(['Bengaluru', 'Noida'])
    })

    it('getHubsByCity filters hubs by city', () => {
      const hubs = getHubsByCity(mockResults, 'Bengaluru')
      expect(hubs).toEqual(['Metro Central'])

      const noida_hubs = getHubsByCity(mockResults, 'Noida')
      expect(noida_hubs).toEqual(['Central North'])
    })

    it('getDeptsByCityHub filters depts by city and hub', () => {
      const depts = getDeptsByCityHub(mockResults, 'Bengaluru', 'Metro Central')
      expect(depts).toEqual(['Logistics'])

      const noida_depts = getDeptsByCityHub(mockResults, 'Noida', 'Central North')
      expect(noida_depts).toEqual(['Operations'])
    })

    it('getManagersByCityHubDept filters managers by city, hub, and dept', () => {
      const managers = getManagersByCityHubDept(mockResults, 'Bengaluru', 'Metro Central', 'Logistics')
      expect(managers).toEqual(['Ravi Kumar'])

      const noida_managers = getManagersByCityHubDept(mockResults, 'Noida', 'Central North', 'Operations')
      expect(noida_managers).toEqual(['Amit Singh'])
    })

    it('filterLearnersByCascade filters by all cascade levels', () => {
      const bengaluru = filterLearnersByCascade(mockResults, { city: 'Bengaluru' })
      expect(bengaluru.length).toBe(2)
      expect(bengaluru.every((r) => r.city === 'Bengaluru')).toBe(true)

      const metroCentral = filterLearnersByCascade(mockResults, { city: 'Bengaluru', hub: 'Metro Central' })
      expect(metroCentral.length).toBe(2)

      const logistics = filterLearnersByCascade(mockResults, {
        city: 'Bengaluru',
        hub: 'Metro Central',
        dept: 'Logistics',
      })
      expect(logistics.length).toBe(2)

      const ravi = filterLearnersByCascade(mockResults, {
        city: 'Bengaluru',
        hub: 'Metro Central',
        dept: 'Logistics',
        manager: 'Ravi Kumar',
      })
      expect(ravi.length).toBe(2)
      expect(ravi.every((r) => r.reporting_manager === 'Ravi Kumar')).toBe(true)
    })

    it('filterLearnersByCascade returns empty when no matches', () => {
      const result = filterLearnersByCascade(mockResults, { city: 'Mumbai' })
      expect(result.length).toBe(0)
    })

    it('filterLearnersByCascade works with partial filters', () => {
      const result = filterLearnersByCascade(mockResults, { city: 'Bengaluru', dept: 'Operations' })
      expect(result.length).toBe(0) // No Operations dept in Bengaluru

      const result2 = filterLearnersByCascade(mockResults, { dept: 'Operations' })
      expect(result2.length).toBe(1)
      expect(result2[0].employee_code).toBe('ORG-3')
    })
  })
})
