const { sign } = require('node:crypto')

function appToken(env) {
  const now = Math.floor(Date.now() / 1000)
  const encode = value => Buffer.from(JSON.stringify(value)).toString('base64url')
  const claims = encode({ iat: now - 60, exp: now + 480, iss: env['INPUT_CLIENT-ID'] })
  const data = encode({ alg: 'RS256', typ: 'JWT' }) + '.' + claims
  return data + '.' + sign('RSA-SHA256', Buffer.from(data),
    env['INPUT_PRIVATE-KEY'].replaceAll('\\n', '\n')).toString('base64url')
}

async function request(method, path, token, body) {
  const response = await fetch('https://api.github.com' + path, {
    method, redirect: 'error', signal: AbortSignal.timeout(20000),
    headers: { Authorization: 'Bearer ' + token, 'Content-Type': 'application/json' },
    body: JSON.stringify(body)
  })
  if (!response.ok) throw new Error(method + ' ' + path + ' returned ' + response.status)
  if (response.status !== 204) return response.json()
}

async function notify(env, api = request) {
  const pending = [JSON.parse(env.INPUT_TARGET)].flat()
  const failed = []
  for (const { target_repository: repo, target_owner, target_name } of pending) {
    if (!/^[\w-]+\/[\w.-]+$/.test(repo) || ['.', '..'].includes(target_name) ||
        repo !== target_owner + '/' + target_name) throw new Error('Invalid target repository')
  }
  async function worker() {
    while (pending.length) {
      const t = pending.shift()
      const path = '/repos/' + t.target_repository
      try {
        const jwt = appToken(env)
        const { id } = await api('GET', path + '/installation', jwt)
        const { token } = await api('POST', '/app/installations/' + id + '/access_tokens', jwt,
          { repositories: [t.target_name], permissions: { contents: 'write' } })
        try {
          // A timeout can mean GitHub accepted the event. Never replay it automatically.
          await api('POST', path + '/dispatches', token, {
            event_type: 'artifact-published',
            client_payload: {
              source_repository: env.GITHUB_REPOSITORY, source_sha: env['INPUT_SOURCE-SHA'] || '',
              component: env.INPUT_COMPONENT, publisher: t.publisher, dependencies: t.dependencies,
              artifact: { type: t.artifact_type, name: t.artifact_name, version: env.INPUT_VERSION }
            }
          })
          console.log('Notified ' + t.target_repository)
        } finally {
          await api('DELETE', '/installation/token', token)
        }
      } catch (error) {
        failed.push(t.target_repository + ': ' + error.message)
      }
    }
  }
  await Promise.all([worker(), worker()])
  if (failed.length) throw new Error(failed.join('\n'))
}

module.exports = notify
if (require.main === module) notify(process.env).catch(error => {
  console.error(error.message)
  process.exitCode = 1
})
