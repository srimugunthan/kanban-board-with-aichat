export const COLUMNS = [
  ['backlog', 'Backlog'],
  ['todo', 'To Do'],
  ['in_progress', 'In Progress'],
  ['review', 'Review'],
  ['done', 'Done'],
]
export const DONE_SHOWN = 15 // the Done column shows this many until you ask for all
export const PALETTE = ['blue', 'purple', 'teal', 'pink', 'orange', 'green', 'yellow', 'red']
export const COLUMN_COLORS = ['gray', 'amber', ...PALETTE]
export const PRIORITIES = [
  ['none', 'None'],
  ['low', 'Low'],
  ['medium', 'Medium'],
  ['high', 'High'],
  ['urgent', 'Urgent'],
]
export const PRIORITY_MARK = { urgent: ['red', '!!'], high: ['orange', '!'], medium: ['yellow', '–'], low: ['slate', '↓'] }

const iso = (d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`
const short = (d) =>
  d.toLocaleDateString(undefined, { month: 'short', day: 'numeric', ...(d.getFullYear() !== new Date().getFullYear() && { year: 'numeric' }) })

/** Due-date state in the user's own time zone: {state, color, text} or null. */
export function dueState(task) {
  if (task.status === 'done') {
    if (!task.completed_at) return null
    const utc = /Z|[+-]\d\d:?\d\d$/.test(task.completed_at) ? task.completed_at : `${task.completed_at}Z`
    return { state: 'done', color: 'green', text: `Done on ${short(new Date(utc))}` }
  }
  if (!task.due_date) return null
  const due = new Date(`${task.due_date}T00:00`)
  const days = Math.round((due - new Date(`${iso(new Date())}T00:00`)) / 86_400_000)
  if (days < 0) return { state: 'overdue', color: 'red', text: `Overdue, ${short(due)}` }
  if (days === 0) return { state: 'today', color: 'orange', text: 'Due today' }
  if (days <= 3) return { state: 'soon', color: 'yellow', text: days === 1 ? 'Due tomorrow' : `Due ${short(due)} (in ${days} days)` }
  return { state: 'later', color: 'gray', text: `Due ${short(due)}` }
}

export function matches(task, filter, labels) {
  if (filter.priority && task.priority !== filter.priority) return false
  if (filter.label && !task.label_ids.some((id) => labels[id]?.name === filter.label)) return false
  if (filter.due) {
    const s = task.status === 'done' ? null : dueState(task)?.state
    if (filter.due === 'soon' ? s !== 'soon' && s !== 'today' : s !== filter.due) return false
  }
  if (filter.text && !`#${task.number} ${task.title} ${task.description || ''}`.toLowerCase().includes(filter.text.toLowerCase())) return false
  return true
}
