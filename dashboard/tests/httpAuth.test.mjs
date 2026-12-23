import assert from 'node:assert/strict'
import { test } from 'node:test'
import defaults from './fixtures/sponsorCatalog.mjs'

test('logged-in dashboard requests keep credentials on their own origin', async (t) => {
  const originalWindow = Object.getOwnPropertyDescriptor(globalThis, 'window')
  const originalStorage = Object.getOwnPropertyDescriptor(
    globalThis,
    'localStorage'
  )
  const nativeFetch = globalThis.fetch
  t.after(() => {
    globalThis.fetch = nativeFetch
    if (originalWindow)
      Object.defineProperty(globalThis, 'window', originalWindow)
    else delete globalThis.window
    if (originalStorage)
      Object.defineProperty(globalThis, 'localStorage', originalStorage)
    else delete globalThis.localStorage
  })
  const storage = new Map([
    ['token', 'test-dashboard-token'],
    ['astrbot-locale', 'zh-CN']
  ])
  const events = new EventTarget()
  const requests = []
  const fetchStub = async (input, init) => {
    const headers = new Headers(
      init?.headers || (input instanceof Request ? input.headers : undefined)
    )
    requests.push({ input, init, headers })
    return Response.json(defaults)
  }
  Object.defineProperty(globalThis, 'window', {
    configurable: true,
    writable: true,
    value: {
      addEventListener: events.addEventListener.bind(events),
      removeEventListener: events.removeEventListener.bind(events),
      dispatchEvent: events.dispatchEvent.bind(events),
      location: new URL('http://localhost:3000/#/providers'),
      fetch: fetchStub
    }
  })
  Object.defineProperty(globalThis, 'localStorage', {
    configurable: true,
    writable: true,
    value: {
      getItem: (key) => storage.get(key) ?? null,
      setItem: (key, value) => storage.set(key, value),
      removeItem: (key) => storage.delete(key)
    }
  })
  const { setupHttpClient, httpClient, apiV1Client, authSession } = await import(
    '../src/api/http.ts'
  )
  setupHttpClient()
  globalThis.fetch = window.fetch

  await t.test('only a newer dashboard JWT for the same TMS login renews in-flight requests', async () => {
    const { applyDashboardRenewal, getAuthSession } = await import('../src/api/http.ts')
    const jwt = (sid, exp) => '.' + btoa(JSON.stringify({ auth_source: 'tms', sid, exp })) + '.'
    storage.set('token', jwt('first', 100))
    const session = getAuthSession()
    await httpClient.get('/api/v1/auth/me', {
      adapter: async config => {
        assert.equal(config.headers.Authorization, 'Bearer ' + jwt('first', 100))
        return { config, headers: { 'x-haulbot-jwt': jwt('first', 200) }, status: 200 }
      }
    })
    assert.equal(getAuthSession(), session)
    assert.equal(storage.get('token'), jwt('first', 200))
    assert.equal(authSession.value.expiresAt, new Date(200000).toISOString())
    applyDashboardRenewal(jwt('first', 150))
    assert.equal(storage.get('token'), jwt('first', 200))
    storage.set('token', jwt('second', 300))
    applyDashboardRenewal(jwt('first', 400))
    assert.equal(storage.get('token'), jwt('second', 300))
    storage.set('token', 'test-dashboard-token')
    authSession.value = {}
  })

  await t.test(
    'sponsor loading uses the real auth wrapper without leaking a token and writes its cache',
    async () => {
      const { loadSponsorCatalog, sponsorCatalog } = await import(
        '../src/utils/sponsorCatalog.ts'
      )
      await loadSponsorCatalog()
      assert.equal(requests.length, 1)
      assert.equal(
        requests[0].input,
        'https://sponsors.astrbot.app/providers.json'
      )
      assert.equal(requests[0].headers.has('Authorization'), false)
      assert.equal(requests[0].headers.has('Accept-Language'), false)
      assert.equal(requests[0].headers.get('Accept'), 'application/json')
      assert.equal(requests[0].init.credentials, 'omit')
      assert.equal(sponsorCatalog.value.sponsors.length, 3)
      const cache = JSON.parse(storage.get('astrbot:sponsor-catalog:v2'))
      assert.equal(cache.catalog.sponsors.length, 3)
      assert.ok(cache.fetchedAt > 0)
      await loadSponsorCatalog()
      assert.equal(requests.length, 1)
    }
  )
  await t.test('public same-origin fetches can omit dashboard credentials', async () => {
    const before = requests.length
    await fetch('/market/changelog.md', { credentials: 'omit' })
    assert.equal(requests.length, before + 1)
    assert.equal(requests[before].headers.has('Authorization'), false)
    assert.equal(requests[before].init.credentials, 'omit')
  })
  await t.test(
    'fetch URL, Request, protocol-relative and different-port destinations do not receive automatic auth',
    async () => {
      for (const input of [
        'https://example.com/api',
        '//example.com/api',
        'http://localhost:3001/api',
        new URL('https://example.com/api'),
        new Request('https://example.com/api')
      ]) {
        await window.fetch(input)
        assert.equal(requests.at(-1).headers.has('Authorization'), false)
        assert.equal(requests.at(-1).headers.has('Accept-Language'), false)
      }
      await window.fetch('https://example.com/api', {
        headers: { Authorization: 'Bearer explicit-third-party-token' }
      })
      assert.equal(
        requests.at(-1).headers.get('Authorization'),
        'Bearer explicit-third-party-token'
      )
    }
  )
  await t.test(
    'same-origin fetch and streaming requests retain auth, locale, and explicit headers',
    async () => {
      for (const input of [
        '/api/v1/config',
        new URL('http://localhost:3000/api/v1/config'),
        new Request('http://localhost:3000/api/v1/chat/send')
      ]) {
        await window.fetch(input)
        assert.equal(
          requests.at(-1).headers.get('Authorization'),
          'Bearer test-dashboard-token'
        )
        assert.equal(requests.at(-1).headers.get('Accept-Language'), 'zh-CN')
      }
      await window.fetch('/api/v1/chat/send', {
        headers: {
          Authorization: 'Bearer explicit-local-token',
          'Accept-Language': 'en-US'
        }
      })
      assert.equal(
        requests.at(-1).headers.get('Authorization'),
        'Bearer explicit-local-token'
      )
      assert.equal(requests.at(-1).headers.get('Accept-Language'), 'en-US')
    }
  )
  await t.test(
    'Axios resolves relative URLs and base URLs before attaching credentials',
    async () => {
      const adapter = async (config) => ({
        status: 200,
        statusText: 'OK',
        headers: {},
        data: config.headers,
        config
      })
      for (const config of [
        { url: 'https://example.com/catalog' },
        { url: '//example.com/catalog' },
        { url: '/catalog', baseURL: 'https://example.com' },
        { url: 'http://localhost:3001/api' }
      ]) {
        const response = await httpClient.request({ ...config, adapter })
        assert.equal(response.data.has('Authorization'), false)
        assert.equal(response.data.has('Accept-Language'), false)
      }
      for (const client of [httpClient, apiV1Client]) {
        const response = await client.get('/config', { adapter })
        assert.equal(
          response.data.get('Authorization'),
          'Bearer test-dashboard-token'
        )
        assert.equal(response.data.get('Accept-Language'), 'zh-CN')
      }
      const response = await httpClient.get('https://example.com/api', {
        adapter,
        headers: { Authorization: 'Bearer explicit-third-party-token' }
      })
      assert.equal(
        response.data.get('Authorization'),
        'Bearer explicit-third-party-token'
      )
    }
  )
  await t.test('only a login started during logout survives removal of the old token', async () => {
    const previous = authSession.value
    for (const [client, path] of [[apiV1Client, '/auth/login'], [httpClient, '/api/auth/login']]) {
      for (const challenge of [false, true]) {
        for (const scenario of ['logout', 'switch', 'before', 'business']) {
          authSession.value = scenario === 'before' ? {} : null
          storage.set('token', 'old')
          const request = client.post(scenario === 'business' ? '/memory/file' : path, {}, {
            adapter: async config => {
              assert.equal(config.headers.get('Authorization'), 'Bearer old')
              authSession.value = null
              if (scenario === 'switch') storage.set('token', 'new')
              else storage.delete('token')
              if (challenge) {
                const error = new Error('Challenge')
                error.config = config
                error.response = { status: 401, data: { data: { totp_required: true } }, config }
                throw error
              }
              return { status: 200, data: 'ok', config }
            }
          })
          if (scenario !== 'logout') await assert.rejects(request, { code: 'ERR_CANCELED' })
          else if (challenge) await assert.rejects(request, error => error.response?.data.data.totp_required === true)
          else assert.equal((await request).data, 'ok')
          assert.equal(storage.get('token'), scenario === 'switch' ? 'new' : undefined)
        }
      }
    }
    authSession.value = previous
    storage.set('token', 'test-dashboard-token')
  })
  await t.test('an old request cannot acquire the next session credential', async () => {
    let dispatched = false
    const request = apiV1Client.post('/memory/file', {}, {
      authSession: 'test-dashboard-token',
      adapter: async () => { dispatched = true }
    })
    storage.set('token', 'session-b')
    await assert.rejects(request, { code: 'ERR_CANCELED' })
    assert.equal(dispatched, false)
    storage.set('token', 'test-dashboard-token')
  })
  await t.test('late success and 401 from an old session leave the new login intact', async () => {
    for (const unauthorized of [false, true]) {
      storage.set('token', 'test-dashboard-token')
      let release
      let started
      const ready = new Promise((resolve) => { started = resolve })
      const request = apiV1Client.get('/memory/files', {
        adapter: (config) => new Promise((resolve, reject) => {
          release = () => {
            if (unauthorized) {
              const error = new Error('Unauthorized')
              error.config = config
              error.response = { status: 401, data: {}, config }
              reject(error)
            } else resolve({ status: 200, data: 'old content', config })
          }
          started()
        })
      })
      await ready
      storage.set('token', 'session-b')
      storage.set('user', 'owner-b')
      release()
      await assert.rejects(request, { code: 'ERR_CANCELED' })
      assert.equal(storage.get('token'), 'session-b')
      assert.equal(storage.get('user'), 'owner-b')
      assert.equal(window.location.hash, '#/providers')
    }
    storage.set('token', 'test-dashboard-token')
  })
  await t.test(
    'a late 401 from the previous account cannot invalidate the new session',
    async () => {
      let rejectOld;
      const pending = apiV1Client.get('/mcp/servers', {
        adapter: (config) => new Promise((_resolve, reject) => {
          rejectOld = () => {
            const error = new Error('Old session');
            error.config = config;
            error.response = { status: 401, data: {}, config };
            reject(error);
          };
        })
      });
      await new Promise(resolve => setImmediate(resolve));
      assert.ok(rejectOld);
      authSession.value = {};
      const current = authSession.value;
      rejectOld();
      await assert.rejects(pending);
      assert.equal(authSession.value, current);
      assert.equal(storage.get('token'), 'test-dashboard-token');
    }
  )
  await t.test(
    'a 401 from /api/v1/auth/me clears the session and opens the login page',
    async () => {
      storage.set('user', 'astrbot')
      const adapter = async (config) => {
        const error = new Error('Unauthorized')
        error.isAxiosError = true
        error.config = config
        error.response = { status: 401, data: { status: 'error' }, config }
        throw error
      }
      await assert.rejects(apiV1Client.get('/auth/me', { adapter }))
      assert.equal(storage.has('token'), false)
      assert.equal(storage.has('user'), false)
      assert.equal(authSession.value, null)
      assert.equal(window.location.hash, '#/auth/login')
    }
  )
})
