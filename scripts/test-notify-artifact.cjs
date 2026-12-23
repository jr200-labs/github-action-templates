const test = require('node:test')
const assert = require('node:assert/strict')
const { generateKeyPairSync } = require('node:crypto')
const notify = require('../actions/notify-artifact/index.cjs')

const targets = ['first', 'second', 'third'].map(name => ({
  target_name: name, target_owner: name, target_repository: name + '/' + name,
  publisher: 'npm', dependencies: ['package'], artifact_name: 'package', artifact_type: 'npm'
}))

test('one failed destination does not suppress others or leak tokens', async () => {
  const key = generateKeyPairSync('rsa', { modulusLength: 2048 }).privateKey
  const env = { 'INPUT_PRIVATE-KEY': key.export({ type: 'pkcs8', format: 'pem' }).toString(),
    'INPUT_CLIENT-ID': 'test', INPUT_VERSION: 'v1', INPUT_TARGET: JSON.stringify(targets) }
  const dispatched = [], revoked = [], grants = []
  let active = 0, peak = 0
  await assert.rejects(notify(env, async (method, path, token, body) => {
    if (method === 'GET') return { id: 1 }
    if (method === 'DELETE') return revoked.push(token)
    if (path.endsWith('/access_tokens')) {
      grants.push(body)
      return { token: body.repositories[0] }
    }
    dispatched.push([path, token, body.client_payload.artifact.version])
    peak = Math.max(peak, ++active)
    await new Promise(resolve => setImmediate(resolve))
    active--
    if (token === 'second') throw new Error('dispatch rejected')
  }), /second\/second: dispatch rejected/)
  assert.equal(peak, 2)
  assert.deepEqual(grants, targets.map(t => ({repositories:[t.target_name], permissions:{contents:'write'}})))
  assert.deepEqual(dispatched, targets.map(t => ['/repos/' + t.target_repository + '/dispatches', t.target_name, 'v1']))
  assert.deepEqual(revoked.sort(), ['first', 'second', 'third'])
})

test('reject mismatched destination before requesting credentials', async () => {
  await assert.rejects(notify({ INPUT_TARGET: JSON.stringify({...targets[0], target_name:'other'}) }),
    /Invalid target/)
})
