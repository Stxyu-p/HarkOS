import assert from 'node:assert/strict'
import test from 'node:test'
import { loadEngine } from './fakes.mjs'

const { harkTaskQueue } = loadEngine()

test('task queue returns all twelve items newest first across activity rows', () => {
  const activity = Array.from({ length: 12 }, (_, i) => ({
    id: `a${i + 1}`, label: `Activity ${i + 1}`, status: i < 8 ? 'running' : i < 10 ? 'done' : 'error', ts: (i + 1) * 1000
  }))
  const expected = Array.from({ length: 12 }, (_, i) => `Activity ${12 - i}`)

  const rows = harkTaskQueue({ activity })
  assert.equal(rows.length, 12)
  assert.deepEqual(rows.map(row => row.title), expected)
  assert.equal(rows.filter(row => row.status === 'working').length, 8)
  assert.equal(rows.filter(row => row.status === 'done').length, 2)
  assert.equal(rows.filter(row => row.status === 'failed').length, 2)
})

test('task queue keeps all working rows but only the two newest done and failed rows', () => {
  const rows = harkTaskQueue({
    activity: Array.from({ length: 9 }, (_, i) => ({
      id: `a${i}`, label: `Activity ${i}`, status: i < 3 ? 'running' : i < 6 ? 'done' : 'error', ts: i
    }))
  })

  assert.deepEqual(rows.map(row => row.title), ['Activity 8', 'Activity 7', 'Activity 5', 'Activity 4', 'Activity 2', 'Activity 1', 'Activity 0'])
  assert.equal(rows.filter(row => row.status === 'working').length, 3)
  assert.equal(rows.filter(row => row.status === 'done').length, 2)
  assert.equal(rows.filter(row => row.status === 'failed').length, 2)
})
