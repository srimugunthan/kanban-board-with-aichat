import { useMemo, useState } from 'react'
import {
  DndContext, DragOverlay, KeyboardSensor, MouseSensor, TouchSensor, closestCorners, pointerWithin, useDroppable, useSensor, useSensors,
} from '@dnd-kit/core'
import { SortableContext, sortableKeyboardCoordinates, useSortable, verticalListSortingStrategy } from '@dnd-kit/sortable'
import { CSS } from '@dnd-kit/utilities'
import { COLUMNS, COLUMN_COLORS, DONE_SHOWN, PRIORITY_MARK, dueState, matches } from './constants.js'

const NAMES = Object.fromEntries(COLUMNS)

function CardBody({ task, labels, fresh }) {
  const due = dueState(task)
  const mark = PRIORITY_MARK[task.priority]
  const pills = task.label_ids.map((id) => labels[id]).filter(Boolean)
  return (
    <>
      {mark && <span className="stripe" style={{ background: `var(--${mark[0]}-mark)` }} />}
      <div className="card-top">
        <span className="card-title">{task.title}</span>
        <span className="num">#{task.number}</span>
        {mark && (
          <span className="prio" style={{ color: `var(--${mark[0]}-fg)` }} role="img" aria-label={`${task.priority} priority`} title={`${task.priority} priority`}>
            {mark[1]}
          </span>
        )}
      </div>
      {(due || pills.length > 0 || fresh || task.description) && (
        <div className="card-meta">
          {due && <span className={`chip c-${due.color}`}>{due.text}</span>}
          {pills.map((l) => <span key={l.id} className={`pill c-${l.color}`}>{l.name}</span>)}
          {task.description && <span className="has-notes" title="Has a description">Notes</span>}
          {fresh && <span className="bot-badge">bot</span>}
        </div>
      )}
    </>
  )
}

function Card({ task, labels, fresh, animate, onOpen }) {
  const { attributes, listeners, setNodeRef, transform, transition, isDragging } = useSortable({ id: task.id })
  return (
    <li
      ref={setNodeRef}
      className={`card${isDragging ? ' dragging' : ''}${fresh ? ' fresh' : ''}`}
      style={{ transform: CSS.Translate.toString(transform), transition, viewTransitionName: animate ? `card-${task.id}` : undefined }}
      {...attributes}
      {...listeners}
      onClick={() => onOpen(task)}
      onKeyDown={(e) => {
        if (e.key === 'Enter' && e.target === e.currentTarget) onOpen(task)
        else listeners?.onKeyDown?.(e)
      }}
    >
      <CardBody task={task} labels={labels} fresh={fresh} />
    </li>
  )
}

function Column({ status, color, ids, tasks, total, labels, freshIds, animate, onOpen, onAdd, onColor, onShowAll, showingAll }) {
  const { setNodeRef, isOver } = useDroppable({ id: status })
  const [adding, setAdding] = useState(false)
  const [title, setTitle] = useState('')
  const submit = async (e) => {
    e.preventDefault()
    if (title.trim() && (await onAdd(status, title))) setTitle('')
  }
  return (
    <section className={`column t-${color}${isOver ? ' over' : ''}`} aria-label={NAMES[status]}>
      <header className={`c-${color}`}>
        <h2>{NAMES[status]}</h2>
        <span className="count">{ids.length === total ? total : `${ids.length} of ${total}`}</span>
        <details className="menu swatches" onBlur={(e) => !e.currentTarget.contains(e.relatedTarget) && (e.currentTarget.open = false)}>
          <summary aria-label={`Change the color of ${NAMES[status]}`}><i style={{ background: `var(--${color}-mark)` }} /></summary>
          <div className="pop">
            {COLUMN_COLORS.map((c) => (
              <button key={c} type="button" title={c} aria-label={c} aria-pressed={c === color} style={{ background: `var(--${c}-mark)` }}
                onClick={(e) => { onColor(status, c); e.currentTarget.closest('details').open = false }} />
            ))}
          </div>
        </details>
      </header>
      <SortableContext items={ids} strategy={verticalListSortingStrategy}>
        <ul ref={setNodeRef} className="cards">
          {ids.map((id) => (
            <Card key={id} task={tasks[id]} labels={labels} fresh={freshIds.has(id)} animate={animate} onOpen={onOpen} />
          ))}
          {!ids.length && <li className="empty">{total ? 'No cards match the filter' : 'No cards yet'}</li>}
        </ul>
      </SortableContext>
      {onShowAll && <button type="button" className="add-card" onClick={onShowAll}>{showingAll ? `Show the latest ${DONE_SHOWN}` : `Show all ${total}`}</button>}
      {adding ? (
        <form className="quick-add" onSubmit={submit}>
          <input autoFocus value={title} maxLength={200} onChange={(e) => setTitle(e.target.value)} aria-label={`New task in ${NAMES[status]}`}
            placeholder="Task title" onKeyDown={(e) => e.key === 'Escape' && setAdding(false)} onBlur={() => !title.trim() && setAdding(false)} />
          <button type="submit" className="btn primary" disabled={!title.trim()}>Add</button>
        </form>
      ) : (
        <button type="button" className="add-card" onClick={() => setAdding(true)}>Add a card</button>
      )}
    </section>
  )
}

export default function Board({ board, filter, freshIds, onOpen, onAdd, onMove, onColor }) {
  const labels = useMemo(() => Object.fromEntries(board.labels.map((l) => [l.id, l])), [board.labels])
  const tasks = useMemo(() => Object.fromEntries(board.tasks.map((t) => [t.id, t])), [board.tasks])
  const all = useMemo(() => Object.fromEntries(COLUMNS.map(([s]) => [s, board.tasks.filter((t) => t.status === s).map((t) => t.id)])), [board.tasks])
  const [drag, setDrag] = useState(null) // {id, cols}: column contents while a card is in the air
  const [allDone, setAllDone] = useState(false)
  const filtering = Object.values(filter).some(Boolean)
  // Done shows its most recently finished cards. A filter or search looks through all of them.
  const longDone = !filtering && all.done.length > DONE_SHOWN
  const latest = useMemo(() => new Set([...all.done].sort((a, b) => ((tasks[b].completed_at || '') > (tasks[a].completed_at || '') ? 1 : -1)).slice(0, DONE_SHOWN)), [all, tasks])
  const visible = (ids, status) => ids.filter((id) => tasks[id] && (id === drag?.id || (matches(tasks[id], filter, labels)
    && (status !== 'done' || !longDone || allDone || latest.has(id) || tasks[id].status !== 'done'))))
  const cols = drag?.cols || all
  const find = (id) => (cols[id] ? id : Object.keys(cols).find((s) => cols[s].includes(id)))
  const sensors = useSensors(
    useSensor(MouseSensor, { activationConstraint: { distance: 6 } }),
    useSensor(TouchSensor, { activationConstraint: { delay: 200, tolerance: 6 } }),
    useSensor(KeyboardSensor, { coordinateGetter: sortableKeyboardCoordinates, keyboardCodes: { start: ['Space'], cancel: ['Escape'], end: ['Space', 'Enter'] } }),
  )

  const place = (ids, id, over, below) => {
    const rest = ids.filter((x) => x !== id)
    const at = rest.indexOf(over)
    rest.splice(at < 0 ? rest.length : at + (below ? 1 : 0), 0, id)
    return rest
  }
  const onDragOver = ({ active, over }) => {
    if (!over) return
    const from = find(active.id), to = find(over.id)
    if (!from || !to || from === to) return
    const r = active.rect.current.translated
    const below = r && over.id !== to && r.top > over.rect.top + over.rect.height / 2
    setDrag({ id: active.id, cols: { ...cols, [from]: cols[from].filter((x) => x !== active.id), [to]: place(cols[to], active.id, over.id, below) } })
  }
  const onDragEnd = ({ active, over }) => {
    const id = active.id
    let next = cols
    const to = find(id)
    if (over && over.id !== id && cols[to].includes(over.id)) {
      const below = cols[to].indexOf(over.id) > cols[to].indexOf(id)
      next = { ...cols, [to]: place(cols[to], id, over.id, below) }
    }
    setDrag(null)
    const position = next[to].indexOf(id)
    if (over && (tasks[id].status !== to || all[to].indexOf(id) !== position)) onMove(id, to, position)
  }
  const animate = !drag && board.tasks.length <= 150

  return (
    <DndContext
      sensors={sensors}
      collisionDetection={(a) => { const hit = pointerWithin(a); return hit.length ? closestCorners({ ...a, droppableContainers: a.droppableContainers.filter((c) => hit.some((h) => h.id === c.id)) }) : closestCorners(a) }}
      onDragStart={({ active }) => setDrag({ id: active.id, cols: all })}
      onDragOver={onDragOver}
      onDragEnd={onDragEnd}
      onDragCancel={() => setDrag(null)}
    >
      <main className="board">
        {COLUMNS.map(([s]) => (
          <Column key={s} status={s} color={board.columns[s]} ids={visible(cols[s], s)} total={cols[s].length} tasks={tasks} labels={labels}
            freshIds={freshIds} animate={animate} onOpen={onOpen} onAdd={onAdd} onColor={onColor}
            onShowAll={s === 'done' && longDone ? () => setAllDone(!allDone) : null} showingAll={allDone} />
        ))}
      </main>
      <DragOverlay>{drag && tasks[drag.id] && <div className="card overlay"><CardBody task={tasks[drag.id]} labels={labels} /></div>}</DragOverlay>
    </DndContext>
  )
}
