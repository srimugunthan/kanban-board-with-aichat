import { useCallback, useEffect, useRef, useState } from 'react'
import { flushSync } from 'react-dom'
import { api, download, setToken } from './api.js'
import Board from './Board.jsx'
import Chat from './Chat.jsx'
import TaskDialog from './TaskDialog.jsx'
import { PRIORITIES } from './constants.js'

const CONV = 'kanban-conversation'
const newConv = () => {
  const id = Array.from(crypto.getRandomValues(new Uint8Array(12)), (b) => b.toString(16).padStart(2, '0')).join('')
  localStorage.setItem(CONV, id)
  return id
}
const DUE = [['overdue', 'Overdue'], ['today', 'Due today'], ['soon', 'Due within 3 days']]

function ExportMenu({ onError }) {
  const [history, setHistory] = useState(true)
  const [chat, setChat] = useState(false)
  const run = (path) => (e) => {
    e.currentTarget.closest('details').open = false
    download(path).catch(onError)
  }
  return (
    <details className="menu" onBlur={(e) => !e.currentTarget.contains(e.relatedTarget) && (e.currentTarget.open = false)}>
      <summary className="btn">Export</summary>
      <div className="pop export-pop" tabIndex={-1}>
        <button type="button" className="btn" onClick={run('/export/xlsx')}>Download Excel (.xlsx)</button>
        <button type="button" className="btn" onClick={run('/export/csv')}>Download CSV (.csv)</button>
        <button type="button" className="btn" onClick={run('/export/archive')}>Download archive (.xlsx)</button>
        <hr />
        <label className="check"><input type="checkbox" checked={history} onChange={(e) => setHistory(e.target.checked)} />Include change history</label>
        <label className="check"><input type="checkbox" checked={chat} onChange={(e) => setChat(e.target.checked)} />Include chat history</label>
        <button type="button" className="btn" onClick={run(`/export/sqlite?include_history=${history}&include_chat=${chat}`)}>Download database (.sqlite)</button>
      </div>
    </details>
  )
}

function TokenGate({ onDone }) {
  const [t, setT] = useState('')
  return (
    <form className="gate" onSubmit={(e) => { e.preventDefault(); setToken(t.trim()); onDone() }}>
      <label>This board needs an access token<input type="password" value={t} onChange={(e) => setT(e.target.value)} autoFocus /></label>
      <button className="btn primary">Open board</button>
    </form>
  )
}

export default function App() {
  const [board, setBoard] = useState(null)
  const [settings, setSettings] = useState(null)
  const [filter, setFilter] = useState({})
  const [open, setOpen] = useState(null)
  const [error, setError] = useState('')
  const [gate, setGate] = useState(false)
  const [fresh, setFresh] = useState(new Set())
  const [showChat, setShowChat] = useState(() => window.innerWidth > 900)
  const [conv, setConv] = useState(() => localStorage.getItem(CONV) || newConv())
  const timer = useRef()

  const onError = useCallback((e) => (e.status === 401 ? setGate(true) : setError(e.message)), [])
  const load = useCallback(async () => {
    try {
      setBoard(await api('/board'))
      setSettings(await api('/settings'))
      setError('')
    } catch (e) { onError(e) }
  }, [onError])
  useEffect(() => {
    load()
    const onFocus = () => load()
    window.addEventListener('focus', onFocus)
    return () => window.removeEventListener('focus', onFocus)
  }, [load])

  /** A change made by the bot: animate it and mark the cards for a few seconds. */
  const fromBot = useCallback((next, ids = []) => {
    const apply = () => { setBoard(next); setFresh(new Set(ids)) }
    const calm = matchMedia('(prefers-reduced-motion: reduce)').matches
    if (document.startViewTransition && !calm && !document.hidden && next.tasks.length <= 150) document.startViewTransition(() => flushSync(apply))
    else apply()
    clearTimeout(timer.current)
    timer.current = setTimeout(() => setFresh(new Set()), 5000)
  }, [])

  /** Run an API call, then show the server's board. Returns the call's result, or null after an error. */
  const act = async (call) => {
    let out = null
    try { out = (await call()) ?? true; setError('') } catch (e) { onError(e) }
    try { setBoard(await api('/board')) } catch (e) { onError(e) }
    return out
  }

  const move = (id, status, position) => {
    setBoard((b) => { // show it at once; act() then loads the saved order
      const t = { ...b.tasks.find((x) => x.id === id), status }
      const rest = b.tasks.filter((x) => x.id !== id)
      const col = rest.filter((x) => x.status === status)
      col.splice(position, 0, t)
      return { ...b, tasks: [...rest.filter((x) => x.status !== status), ...col] }
    })
    act(() => api(`/tasks/${id}`, { method: 'PATCH', json: { status, position } }))
  }

  if (gate) return <TokenGate onDone={() => { setGate(false); load() }} />

  const active = Object.values(filter).some(Boolean)
  const set = (k) => (e) => setFilter({ ...filter, [k]: e.target.value || undefined })
  const total = board?.tasks.length ?? 0
  const left = board ? board.tasks.filter((t) => t.status !== 'done').length : 0

  return (
    <div className={`app${showChat ? ' with-chat' : ''}`}>
      <header className="top">
        <h1>Kanban</h1>
        {board && <span className="summary">{left} open, {total - left} done</span>}
        <div className="filters" role="search">
          <input type="search" placeholder="Search cards" aria-label="Search cards" value={filter.text || ''} onChange={set('text')} />
          <select aria-label="Filter by priority" value={filter.priority || ''} onChange={set('priority')}>
            <option value="">Any priority</option>
            {PRIORITIES.slice(1).reverse().map(([v, n]) => <option key={v} value={v}>{n}</option>)}
          </select>
          <select aria-label="Filter by due date" value={filter.due || ''} onChange={set('due')}>
            <option value="">Any due date</option>
            {DUE.map(([v, n]) => <option key={v} value={v}>{n}</option>)}
          </select>
          <select aria-label="Filter by label" value={filter.label || ''} onChange={set('label')}>
            <option value="">Any label</option>
            {board?.labels.map((l) => <option key={l.id}>{l.name}</option>)}
          </select>
          {active && <button type="button" className="btn" onClick={() => setFilter({})}>Clear filter</button>}
        </div>
        <ExportMenu onError={onError} />
        <button type="button" className="btn" aria-pressed={showChat} onClick={() => setShowChat(!showChat)}>Chat</button>
      </header>
      {error && <div className="error" role="alert"><span>{error}</span><button type="button" className="btn" onClick={load}>Try again</button></div>}
      {board ? (
        <Board board={board} filter={filter} freshIds={fresh} onOpen={setOpen} onMove={move}
          onAdd={(status, title) => act(() => api('/tasks', { method: 'POST', json: { title, status } }))}
          onColor={(status, color) => act(() => api(`/columns/${status}`, { method: 'PATCH', json: { color } }))} />
      ) : <main className="board loading">{!error && 'Loading the board…'}</main>}
      {showChat && (
        <Chat key={conv} conv={conv} board={board} settings={settings} onBoard={fromBot} onFilter={setFilter} onClose={() => setShowChat(false)}
          onNew={() => setConv(newConv())}
          onSettings={(s) => api('/settings', { method: 'PATCH', json: s }).then(setSettings).catch(onError)} />
      )}
      {open && (
        <TaskDialog key={open.id} task={open} labels={board.labels} onClose={() => setOpen(null)}
          onSave={async (id, changes) => { if (!Object.keys(changes).length || (await act(() => api(`/tasks/${id}`, { method: 'PATCH', json: changes })))) setOpen(null) }}
          onDelete={async (id) => { await act(() => api(`/tasks/${id}`, { method: 'DELETE' })); setOpen(null) }}
          onNewLabel={(name) => act(() => api('/labels', { method: 'POST', json: { name } }))}
          onLabelColor={(name, color) => act(() => api(`/labels/${encodeURIComponent(name)}`, { method: 'PATCH', json: { color } }))} />
      )}
    </div>
  )
}
