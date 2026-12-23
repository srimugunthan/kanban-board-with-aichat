import { useEffect, useRef, useState } from 'react'
import { api, chat, upload } from './api.js'

const EXAMPLES = ['add this task: prepare doc, urgent, due Friday', 'add these to backlog:\n- book flights\n- review budget', "summarise last week's progress", 'what can I pull next from backlog?', 'find stale tasks in backlog']

function Pending({ pending, busy, onAnswer }) {
  const [opts, setOpts] = useState({})
  if (pending.kind === 'choose') {
    return (
      <div className="options">
        {pending.options.map((o) => (
          <button key={o.id} type="button" className="btn option" disabled={busy} onClick={() => onAnswer(true, o.id)}>
            <b>{o.label}</b>{o.detail && <small>{o.detail}</small>}
          </button>
        ))}
        <button type="button" className="btn" disabled={busy} onClick={() => onAnswer(false)}>None of these</button>
      </div>
    )
  }
  return (
    <div className="confirm">
      {pending.preview && (
        <ul className="preview">
          {pending.preview.items.map((t, i) => <li key={i}>{t}</li>)}
          {pending.preview.more > 0 && <li className="more">and {pending.preview.more} more</li>}
        </ul>
      )}
      {pending.toggles.map((t) => (
        <label key={t.key} className="check">
          <input type="checkbox" checked={!!opts[t.key]} onChange={(e) => setOpts({ ...opts, [t.key]: e.target.checked })} />{t.label}
        </label>
      ))}
      <div className="buttons">
        <button type="button" className={`btn ${pending.danger ? 'danger' : 'primary'}`} disabled={busy} onClick={() => onAnswer(true, null, opts)}>
          {opts.add_duplicates ? 'Add all' : pending.confirm_label}
        </button>
        <button type="button" className="btn" disabled={busy} onClick={() => onAnswer(false)}>{pending.cancel_label}</button>
      </div>
    </div>
  )
}

function ModelMenu({ settings, onChange }) {
  if (!settings) return null
  const { mode, local, cloud, private_board: priv } = settings
  const any = local.available || cloud.available
  return (
    <details className="menu" onBlur={(e) => !e.currentTarget.contains(e.relatedTarget) && (e.currentTarget.open = false)}>
      <summary className="btn">Model: {{ auto: 'Auto', local: 'Local', cloud: 'Cloud' }[mode]}</summary>
      <div className="pop model-pop" tabIndex={-1}>
        <fieldset>
          <legend>Which model answers</legend>
          {[['auto', 'Auto', 'Local for simple requests, cloud when needed'], ['local', 'Local only', 'Nothing leaves this computer'], ['cloud', 'Cloud only', 'Always the cloud model']].map(([v, n, d]) => (
            <label key={v} className="check"><input type="radio" name="mode" checked={mode === v} onChange={() => onChange({ mode: v })} /><span>{n}<small>{d}</small></span></label>
          ))}
        </fieldset>
        <label className="check"><input type="checkbox" checked={priv} onChange={(e) => onChange({ private_board: e.target.checked })} />
          <span>Private board<small>In Auto, never send anything to the cloud</small></span></label>
        <p>Local: {local.available ? local.model : 'not running'}<br />Cloud: {cloud.available ? cloud.model : 'no API key set'}</p>
        {!any && <p>Common commands work without a model. The README explains how to connect one.</p>}
      </div>
    </details>
  )
}

export default function Chat({ conv, board, settings, onSettings, onBoard, onFilter, onNew, onClose }) {
  const [msgs, setMsgs] = useState([])
  const [ready, setReady] = useState(false)
  const [text, setText] = useState('')
  const [file, setFile] = useState(null)
  const [busy, setBusy] = useState(false)
  const [status, setStatus] = useState('')
  const [partial, setPartial] = useState('')
  const log = useRef(null), input = useRef(null), picker = useRef(null)

  useEffect(() => { api(`/chat/history?conversation_id=${conv}`).then(setMsgs).catch(() => {}).finally(() => setReady(true)) }, [conv])
  useEffect(() => { log.current.scrollTop = log.current.scrollHeight }, [msgs, partial, status])
  useEffect(() => {
    const el = input.current
    el.style.height = 'auto'
    el.style.height = `${Math.min(el.scrollHeight + 2, 180)}px`
  }, [text])

  const push = (m) => setMsgs((p) => [...p.map((x) => (m.role === 'bot' && m.pending ? { ...x, pending: null } : x)), m])
  const fail = (e) => push({ id: `e${Date.now()}`, role: 'bot', kind: 'error', text: e.message })

  // Over the limit: the server decides whether to ask, so it can remember a 'Not now'.
  const size = (s) => board?.tasks.filter((t) => t.status === s).length ?? 0
  const backlog = size('backlog'), done = size('done')
  const over = !!board && (backlog > board.archive_above || done > board.archive_above)
  useEffect(() => {
    if (!over || !ready || busy) return
    api('/chat/nudge', { method: 'POST', json: { conversation_id: conv } }).then((r) => r.message && push(r.message)).catch(() => {})
  }, [over, ready, busy, backlog, done, conv])

  const send = async (e) => {
    e?.preventDefault()
    const message = text.trim()
    if (busy || (!message && !file)) return
    setBusy(true)
    setStatus(file ? 'Uploading…' : 'Working…')
    let answered = false
    try {
      const up = file ? await upload(file) : null
      push({ id: `u${Date.now()}`, role: 'user', text: message, file: up?.filename })
      setText('')
      setFile(null)
      await chat({ message, file_id: up?.file_id, conversation_id: conv }, (ev, d) => {
        if (ev === 'status') setStatus(d.text)
        if (ev === 'token') setPartial((p) => p + d.text)
        if (ev === 'board') onBoard(d.board, d.ids)
        if (ev === 'message') {
          answered = true
          push(d)
          setPartial('')
          if (d.filter) onFilter(d.filter)
        }
      })
      if (!answered) throw new Error('The connection closed before an answer arrived. Please check the board before trying again.')
    } catch (err) {
      fail(err)
    }
    setPartial('')
    setStatus('')
    setBusy(false)
    input.current?.focus()
  }

  const answer = (m) => async (approve, choice = null, options = {}) => {
    setBusy(true)
    try {
      const r = await api('/chat/confirm', { method: 'POST', json: { pending_action_id: m.pending.id, approve, choice, options } })
      setMsgs((p) => [...p.map((x) => (x.id === m.id ? { ...x, pending: null } : x)), r.message])
      onBoard(r.board, r.ids)
    } catch (err) {
      fail(err)
    }
    setBusy(false)
  }

  const drop = (e) => {
    const f = e.dataTransfer?.files?.[0]
    if (f) { e.preventDefault(); setFile(f) }
  }

  return (
    <aside className="chat" aria-label="Chat" onDragOver={(e) => e.preventDefault()} onDrop={drop}>
      <header>
        <h2>Chat</h2>
        <span className="grow" />
        <ModelMenu settings={settings} onChange={onSettings} />
        <button type="button" className="btn" onClick={() => { setMsgs([]); onNew() }} disabled={!msgs.length || busy}>Clear</button>
        <button type="button" className="btn close-chat" onClick={onClose}>Close</button>
      </header>
      <div className="log" ref={log} role="log" aria-live="polite" tabIndex={0} aria-label="Conversation">
        {!msgs.length && !busy && (
          <div className="hello">
            <p>Tell me what to change on the board, or attach an Excel, CSV or text file full of tasks.</p>
            {EXAMPLES.map((x) => <button key={x} type="button" className="example" onClick={() => { setText(x); input.current.focus() }}>{x}</button>)}
          </div>
        )}
        {msgs.map((m) => (
          <div key={m.id} className={`msg ${m.role}${m.kind === 'error' ? ' problem' : ''}`}>
            {m.file && <span className="file">{m.file}</span>}
            {m.text && <p>{m.text}</p>}
            {m.pending && <Pending pending={m.pending} busy={busy} onAnswer={answer(m)} />}
            {m.download && <a className="btn primary" href={m.download.url} download={m.download.filename}>Download {m.download.filename}</a>}
            {m.sent_to_cloud && <span className="cloud">Sent to cloud</span>}
          </div>
        ))}
        {partial ? <div className="msg bot"><p>{partial}</p></div> : busy && status && <div className="msg bot status"><p>{status}</p></div>}
      </div>
      <form className="composer" onSubmit={send}>
        {file && <div className="attached"><span>{file.name}</span><button type="button" className="btn" onClick={() => setFile(null)}>Remove</button></div>}
        <textarea ref={input} value={text} rows={1} onChange={(e) => setText(e.target.value)} aria-label="Message"
          placeholder={file ? 'For example: add these to backlog' : 'Add, move, finish or ask'}
          onKeyDown={(e) => { if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) send(e) }} />
        <input ref={picker} type="file" hidden accept=".xlsx,.csv,.tsv,.txt,.md" onChange={(e) => { setFile(e.target.files[0] || null); e.target.value = ''; input.current.focus() }} />
        <div className="composer-row">
          <button type="button" className="btn" onClick={() => picker.current.click()} aria-label="Attach a file" title="Attach .xlsx, .csv, .txt or .md">+ File</button>
          <small>Shift+Enter for a new line</small>
          <button type="submit" className="btn primary" disabled={busy || (!text.trim() && !file)}>Send</button>
        </div>
      </form>
    </aside>
  )
}
