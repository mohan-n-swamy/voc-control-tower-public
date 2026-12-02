import { describe, expect, it } from 'vitest'

import {
  PEOPLE_BASE,
  educationItemUrl,
  educationUrl,
  managerUrl,
  meUrl,
  orgUrl,
  personUrl,
  photoFileUrl,
  photoUploadUrl,
  profileUrl,
  reportsUrl,
  revealEmergencyUrl,
  searchUrl,
  workHistoryItemUrl,
  workHistoryUrl,
} from '../phonebook'

describe('phonebook URL builders', () => {
  it('base is the nginx-gated /v1/people prefix', () => {
    expect(PEOPLE_BASE).toBe('/v1/people')
  })

  it('read endpoints', () => {
    expect(meUrl()).toBe('/v1/people/me')
    expect(personUrl(42)).toBe('/v1/people/42')
    expect(orgUrl(42)).toBe('/v1/people/42/org')
    expect(reportsUrl(42)).toBe('/v1/people/42/reports')
    expect(managerUrl(42)).toBe('/v1/people/42/manager')
  })

  it('search query is URL-encoded', () => {
    expect(searchUrl('pri ya')).toBe('/v1/people/search?q=pri%20ya')
    expect(searchUrl('a&b=c')).toBe('/v1/people/search?q=a%26b%3Dc')
  })

  it('write endpoints', () => {
    expect(profileUrl(7)).toBe('/v1/people/7/profile')
    expect(workHistoryUrl(7)).toBe('/v1/people/7/work-history')
    expect(workHistoryItemUrl(7, 3)).toBe('/v1/people/7/work-history/3')
    expect(educationUrl(7)).toBe('/v1/people/7/education')
    expect(educationItemUrl(7, 3)).toBe('/v1/people/7/education/3')
    expect(revealEmergencyUrl(7)).toBe('/v1/people/7/emergency/reveal')
    expect(photoUploadUrl(7)).toBe('/v1/people/7/photo')
  })

  it('photo file URL encodes the storage key', () => {
    expect(photoFileUrl('ab/cd.jpg')).toBe('/v1/people/photo/file/ab%2Fcd.jpg')
  })
})
