/*
 * Candidate-only Pi worker entry point for the admin Playwright suite.
 *
 * The default ("ok") mode imports the real pinned Pi worker from
 * `runtimes/pi/src/main.ts`, so the browser test exercises the actual
 * `worker.initialize` / `worker.health` handshake and a real Node process.
 *
 * The "fail" mode is a deliberately broken handshake used only to prove the
 * admin layer rejects a failed switch and keeps the previous configuration.
 * It replies with an unsupported protocol version, then exits so the next
 * switch starts a fresh process that can read a new mode.
 *
 * The mode file lives under `web/test-results` and is controlled by the
 * candidate-only `POST /__e2e__/pi-worker` endpoint in start_candidate.py.
 * No production module imports this file.
 */

import { readFileSync } from 'node:fs'
import { createInterface } from 'node:readline'

const control = new URL('../test-results/pi-worker-control.json', import.meta.url)

function controlMode() {
  try {
    const parsed = JSON.parse(readFileSync(control, 'utf8'))
    return parsed && parsed.mode === 'fail' ? 'fail' : 'ok'
  } catch {
    return 'ok'
  }
}

if (controlMode() === 'ok') {
  // The real worker speaks the pinned Pi 1.8.0 JSON-RPC protocol on stdio.
  await import('../../runtimes/pi/src/main.ts')
} else {
  const send = (payload, done) => {
    process.stdout.write(JSON.stringify(payload) + '\n', done)
  }
  const peer = createInterface({ input: process.stdin })
  peer.on('line', line => {
    let message
    try {
      message = JSON.parse(line)
    } catch {
      process.exit(1)
    }
    if (message?.method === 'worker.initialize' && message.id !== undefined) {
      send(
        {
          jsonrpc: '2.0',
          id: message.id,
          result: {
            protocol_version: '0.9',
            pi_agent_core_version: '1.8.0',
            pi_ai_version: '1.8.0',
            versions_match_pin: false,
            capabilities: {
              model_rpc: 'model.complete',
              tool_rpc: 'tool.execute',
              cancel: true,
            },
          },
        },
      )
      return
    }
    if (message?.method === 'worker.health' && message.id !== undefined) {
      // Give the host a complete handshake response, then exit. The broken
      // protocol version above is what makes RuntimeControl reject the switch.
      send(
        {
          jsonrpc: '2.0',
          id: message.id,
          result: {
            status: 'ok',
            initialized: true,
            shutting_down: false,
            max_active_runs: 2,
          },
        },
        () => process.exit(0),
      )
      return
    }
    if (message?.id !== undefined) {
      send({
        jsonrpc: '2.0',
        id: message.id,
        error: { code: -32601, message: 'unsupported in e2e failure mode' },
      })
    }
  })
  peer.on('close', () => process.exit(0))
  process.stdin.resume()
}
