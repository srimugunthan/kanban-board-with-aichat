export const TZ = Intl.DateTimeFormat().resolvedOptions().timeZone

const TOKEN = 'kanban-token'
export const setToken = (t) => localStorage.setItem(TOKEN, t)

async function request(path, { json, headers, ...opts } = {}) {
  const token = localStorage.getItem(TOKEN)
  let res
  try {
    res = await fetch(path, {
      ...opts,
      body: json !== undefined ? JSON.stringify(json) : opts.body,
      headers: {
        'X-Timezone': TZ,
        ...(json !== undefined && { 'Content-Type': 'application/json' }),
        ...(token && { Authorization: `Bearer ${token}` }),
        ...headers,
      },
    })
  } catch {
    throw new Error('Cannot reach the server. Is start_kanban.sh still running?')
  }
  if (!res.ok) {
    const body = await res.json().catch(() => null)
    const err = new Error(typeof body?.detail === 'string' ? body.detail : `The server answered with an error (${res.status}).`)
    err.status = res.status
    throw err
  }
  return res
}

export async function api(path, opts) {
  const res = await request(path, opts)
  return res.status === 204 ? null : res.json()
}

export async function upload(file) {
  const body = new FormData()
  body.append('file', file)
  return api('/uploads', { method: 'POST', body })
}

export async function download(path) {
  const res = await request(path)
  const name = /filename="?([^";]+)/.exec(res.headers.get('content-disposition') || '')?.[1] || 'export'
  const url = URL.createObjectURL(await res.blob())
  const a = Object.assign(document.createElement('a'), { href: url, download: name })
  a.click()
  setTimeout(() => URL.revokeObjectURL(url), 10_000)
}

/** POST /chat and call on(event, data) for each server-sent event. */
export async function chat(payload, on) {
  const res = await request('/chat', { method: 'POST', json: payload })
  const reader = res.body.pipeThrough(new TextDecoderStream()).getReader()
  let buf = ''
  for (;;) {
    const { value, done } = await reader.read()
    if (done) break
    buf += value
    let i
    while ((i = buf.indexOf('\n\n')) >= 0) {
      const [first, ...rest] = buf.slice(0, i).split('\n')
      buf = buf.slice(i + 2)
      on(first.slice(7), JSON.parse(rest.join('\n').slice(6)))
    }
  }
}
