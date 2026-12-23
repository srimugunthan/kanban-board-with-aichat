import { useEffect, useRef, useState } from 'react'
import { COLUMNS, PALETTE, PRIORITIES } from './constants.js'

export default function TaskDialog({ task, labels, onSave, onDelete, onClose, onNewLabel, onLabelColor }) {
  const ref = useRef(null)
  const [f, setF] = useState({
    title: task.title, description: task.description || '', status: task.status, priority: task.priority,
    due_date: task.due_date || '', label_ids: task.label_ids,
  })
  const [name, setName] = useState('')
  const [asking, setAsking] = useState(false)
  useEffect(() => { ref.current.showModal() }, [])
  const set = (k) => (e) => setF({ ...f, [k]: e.target.value })
  const toggle = (id) => setF({ ...f, label_ids: f.label_ids.includes(id) ? f.label_ids.filter((x) => x !== id) : [...f.label_ids, id] })

  const save = (e) => {
    e.preventDefault()
    const changes = {}
    for (const k of Object.keys(f)) {
      const old = k === 'label_ids' ? task[k] : task[k] || ''
      if (JSON.stringify(f[k]) !== JSON.stringify(old)) changes[k] = f[k]
    }
    onSave(task.id, changes)
  }
  const addLabel = async () => {
    if (!name.trim()) return
    const l = await onNewLabel(name)
    if (l) { setF((p) => ({ ...p, label_ids: [...new Set([...p.label_ids, l.id])] })); setName('') }
  }

  return (
    <dialog ref={ref} className="task-dialog" aria-label={`Edit task #${task.number}`} onClose={onClose} onClick={(e) => e.target === ref.current && ref.current.close()}>
      <form onSubmit={save}>
        <h2>Task #{task.number}</h2>
        <label>Title<input value={f.title} onChange={set('title')} maxLength={200} required /></label>
        <label>Description<textarea value={f.description} onChange={set('description')} rows={5} /></label>
        <div className="row">
          <label>Column<select value={f.status} onChange={set('status')}>{COLUMNS.map(([v, n]) => <option key={v} value={v}>{n}</option>)}</select></label>
          <label>Priority<select value={f.priority} onChange={set('priority')}>{PRIORITIES.map(([v, n]) => <option key={v} value={v}>{n}</option>)}</select></label>
          <label>Due date<input type="date" value={f.due_date} onChange={set('due_date')} /></label>
        </div>
        <fieldset>
          <legend>Labels</legend>
          {labels.map((l) => (
            <span key={l.id} className="label-row">
              <button type="button" className={`pill c-${l.color}`} aria-pressed={f.label_ids.includes(l.id)} onClick={() => toggle(l.id)}>
                {f.label_ids.includes(l.id) ? '✓ ' : ''}{l.name}
              </button>
              {f.label_ids.includes(l.id) && (
                <select aria-label={`Color of ${l.name}`} value={l.color} onChange={(e) => onLabelColor(l.name, e.target.value)}>
                  {PALETTE.map((c) => <option key={c}>{c}</option>)}
                </select>
              )}
            </span>
          ))}
          <span className="label-row">
            <input value={name} onChange={(e) => setName(e.target.value)} placeholder="New label" aria-label="New label" maxLength={40}
              onKeyDown={(e) => { if (e.key === 'Enter') { e.preventDefault(); addLabel() } }} />
            <button type="button" className="btn" onClick={addLabel} disabled={!name.trim()}>Add label</button>
          </span>
        </fieldset>
        <footer>
          {asking
            ? <button type="button" className="btn danger" onClick={() => onDelete(task.id)}>Really delete?</button>
            : <button type="button" className="btn quiet-danger" onClick={() => setAsking(true)}>Delete</button>}
          <span className="grow" />
          <button type="button" className="btn" onClick={() => ref.current.close()}>Cancel</button>
          <button type="submit" className="btn primary">Save</button>
        </footer>
      </form>
    </dialog>
  )
}
