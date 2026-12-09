import assert from 'node:assert/strict'
import { pathToFileURL } from 'node:url'

const { apply } = await import(pathToFileURL(process.argv[2]).href)
const listeners = new Map()
const session = { id: 'main', header: { cwd: '/project with spaces' } }
const child = { id: 'child', header: { origin: 'subagent' } }
const observer = { on(name, fn, options) {
  assert.equal(options.global, true)
  listeners.set(name, fn)
} }
apply(observer, { executable: process.argv[3] })
let seq = 0
function emit(type, fields, owner = session) {
  const event = { type, data: { ...fields, secret: 'PRIVATE' }, seq: seq++ }
  assert.equal(listeners.get('session/event')(owner, event), undefined)
}
emit('turn/start', { turn: 1 }, child)
emit('turn/start', { turn: 1 })
emit('approval/asked', { id: 'a' })
emit('tool/call', { name: 'ask_user_question', callId: 'q', arguments: 'PRIVATE' })
emit('tool/result', { message: { toolCallId: 'other' } })
emit('approval/decided', { id: 'a' })
emit('tool/result', { message: { toolCallId: 'q', content: 'PRIVATE' } })
emit('turn/end', { turn: 1, reason: { kind: 'completed' } })
emit('turn/start', { turn: 2 })
listeners.get('agent/error')({ agent: { session }, turn: 2, error: 'PRIVATE' })
emit('turn/end', { turn: 2, reason: { kind: 'error', error: 'PRIVATE' } })
emit('turn/start', { turn: 3 })
emit('turn/end', { turn: 3, reason: { kind: 'aborted' } })
emit('turn/start', { turn: 4 })
emit('turn/end', { turn: 4, reason: { kind: 'max-tokens' } })
