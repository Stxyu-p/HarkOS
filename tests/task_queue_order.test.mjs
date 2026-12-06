import assert from 'node:assert/strict'
import test from 'node:test'
import { loadEngine } from './fakes.mjs'

const { harkTaskQueue } = loadEngine()

test('task queue returns all twelve items newest first across jobs and activities', () => {
  const jobs = Array.from({ length: 6 }, (_, i) => ({
    id: `j${i + 1}`, request: `Job ${i + 1}`, status: i < 4 ? 'working' : i === 4 ? 'done' : 'failed', startedAt: (i + 1) * 1000
  }))
  const activity = Array.from({ length: 6 }, (_, i) => ({
    id: `a${i + 1}`, label: `Activity ${i + 1}`, status: i < 4 ? 'running' : i === 4 ? 'done' : 'error', ts: (i + 7) * 1000
  }))
  const expected = [
    'Activity 6', 'Activity 5', 'Activity 4', 'Activity 3', 'Activity 2', 'Activity 1',
    'Job 6', 'Job 5', 'Job 4', 'Job 3', 'Job 2', 'Job 1'
  ]

  const rows = harkTaskQueue({ jobs, activity })
  assert.equal(rows.length, 12)
  assert.deepEqual(rows.map(row => row.title), expected)
  assert.equal(rows.filter(row => row.status === 'working').length, 8)
  assert.equal(rows.filter(row => row.status === 'done').length, 2)
  assert.equal(rows.filter(row => row.status === 'failed').length, 2)
})

test('task queue keeps all working rows but only the two newest done and failed rows', () => {
  const rows = harkTaskQueue({
    jobs: Array.from({ length: 9 }, (_, i) => ({
      id: `j${i}`, request: `Job ${i}`, status: i < 3 ? 'working' : i < 6 ? 'done' : 'failed', startedAt: i
    }))
  })

  assert.deepEqual(rows.map(row => row.title), ['Job 8', 'Job 7', 'Job 5', 'Job 4', 'Job 2', 'Job 1', 'Job 0'])
  assert.equal(rows.filter(row => row.status === 'working').length, 3)
  assert.equal(rows.filter(row => row.status === 'done').length, 2)
  assert.equal(rows.filter(row => row.status === 'failed').length, 2)
})
