// Cordis observer for DeepSeek Harness. Only post-commit lifecycle facts leave the host.
import { execFile } from 'node:child_process'
import { isAbsolute } from 'node:path'

export function apply(ctx, { executable }) {
  const pending = new WeakMap()
  const deliveries = new Map()
  const global = { global: true }

  function publish(session, state, source, position) {
    if (typeof session.id !== 'string' || !session.id || session.header.origin === 'subagent') return
    const args = ['emit', state, '--provider', 'deepseek', '--session-id=' + session.id]
    if (typeof session.header.cwd === 'string' && isAbsolute(session.header.cwd)) {
      args.push('--project=' + session.header.cwd)
    }
    if (Number.isSafeInteger(position)) args.push('--request-id=' + source + '/' + position)

    // Preserve event order within a session even when processes start at different speeds.
    // A stopped monitor must never hold up DSH or return a decision to Cordis.
    const previous = deliveries.get(session.id) ?? Promise.resolve()
    const next = previous.then(() => new Promise(resolve => {
      execFile(executable, args, { timeout: 2000 }, () => resolve())
    })).catch(() => {})
    deliveries.set(session.id, next)
    next.then(() => {
      if (deliveries.get(session.id) === next) deliveries.delete(session.id)
    })
  }

  function waitFor(session, key, id, opening, event) {
    if (typeof id !== 'string' || !id) return
    let requests = pending.get(session)
    const token = key + '/' + id
    if (opening) {
      if (!requests) pending.set(session, requests = new Set())
      if (requests.has(token)) return
      requests.add(token)
      publish(session, 'user_action_required', event.type, event.seq)
    } else if (requests?.delete(token) && !requests.size) {
      pending.delete(session)
      publish(session, 'run_started', event.type, event.seq)
    }
  }

  ctx.on('session/event', (session, event) => {
    if (session.header.origin === 'subagent') return
    const data = event.data
    switch (event.type) {
      case 'turn/start':
        pending.delete(session)
        publish(session, 'run_started', event.type, event.seq)
        break
      case 'turn/end': {
        pending.delete(session)
        const reason = data.reason?.kind
        if (reason === 'error' || reason === 'max-tokens') {
          publish(session, 'run_failed', 'turn-failure', data.turn)
        } else {
          publish(session, reason === 'completed' ? 'run_completed' : 'session_idle', event.type, event.seq)
        }
        break
      }
      case 'approval/asked':
      case 'approval/decided':
        waitFor(session, 'approval', data.id, event.type === 'approval/asked', event)
        break
      case 'tool/call':
        if (data.name === 'ask_user_question') waitFor(session, 'question', data.callId, true, event)
        break
      case 'tool/result':
        waitFor(session, 'question', data.message?.toolCallId, false, event)
        break
    }
  }, global)
  // Some driver failures precede a durable turn/end. Both paths share a deduplication key.
  ctx.on('agent/error', ({ agent, turn }) => publish(agent.session, 'run_failed', 'turn-failure', turn), global)
  ctx.on('agent/created', ({ agent }) => { publish(agent.session, 'session_idle') }, global)
  ctx.on('agent/disposed', ({ agent }) => {
    pending.delete(agent.session)
    publish(agent.session, 'session_idle')
  }, global)
}
