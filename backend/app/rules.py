"""Common phrasings, matched without a model.

Each rule maps a message to one tool call. Rules are anchored to the start of the message and
give up (return None) when a sentence looks like it holds more than one request.
"""
import re
from dataclasses import dataclass, field
from datetime import timedelta

from . import parsing
from .dates import parse_due
from .models import BLOCKED
from .parsing import _POLITE, COLUMN_WORDS, FILE_WORDS, PRIO_WORDS, to_priority, to_status


@dataclass
class Call:
    tool: str
    args: dict = field(default_factory=dict)
    loose: bool = False  # weak phrasing: if the task cannot be found, let a model have a go


COL = rf"(?:the |my )?(?P<col>{COLUMN_WORDS})(?: column| list| lane)?"
DONE = r"(?:done|finished|completed?|closed)"
TASK = r"(?:(?:the|this|that|my) )?(?:(?:task|card|item)s?)?"
IT = re.compile(r"^(?:it|that|this|this one|that one|the last one|this task|that task|this card)$", re.I)
# ', label finance' is an attribute of the task being added, so a comma alone does not start a new 'label' command.
SECOND = re.compile(r"(?:(?:,|;|\band\b|\bthen\b)\s+(?:then\s+|also\s+)?(?:add|create|mark|move|delete|remove|finish|complete|set|rename|undo|export|make)"
                    r"|\b(?:and|then)\s+(?:then\s+|also\s+)?(?:label|tag))\s", re.I)
QUOTED = re.compile(r"[\"“][^\"”]*[\"”]")


def _name(s: str) -> str:
    """The task name out of 'task: "budgeting"'."""
    s = s.strip().strip(".!").strip()
    s = re.sub(r"^(?:(?:the|this|that|my) )?(?:task|card|item)\s*(?::|called|named|titled)?\s+(?=\S)", "", s, flags=re.I)
    s = re.sub(r"^:\s*", "", s)
    s = re.sub(r"\s+(?:task|card)$", "", s, flags=re.I) if len(s.split()) > 1 else s
    return s.strip().strip("\"“”").strip()


def parse(message: str, has_file: bool, today, us=False) -> Call | None:
    msg = message.strip()
    if has_file:
        if not msg or parsing.ADD_VERB.match(msg) or re.match(r"^(these|this|here)\b", msg, re.I):
            head = msg.partition(":")[0]
            return Call("add_tasks_from_attachment", {"instruction": parsing.parse_instruction(head, today, us)})
        return None
    if "\n" in msg and (many := _multi_line(msg, today, us)):
        return many
    got = parsing.parse_chat_add(msg, today, us)
    if got:
        ins, p = got
        single = len(p.items) == 1 and "\n" not in msg
        if not (single and SECOND.search(QUOTED.sub("", msg))):
            return Call("add_list", {"ins": ins, "p": p})
        return None
    if "\n" in msg:
        return None
    s = re.sub(rf"^{_POLITE}", "", re.sub(r"\s+", " ", msg), flags=re.I).strip()
    s = re.sub(r"[\s,]+(?:please|pls|thanks|thank you)[.!]*$", "", s, flags=re.I)
    question = s.endswith("?")
    s = s.rstrip(" ?.!") if not s.endswith(("”", '"')) else s
    s = re.sub(r"\b(to|into|as) (?:in|under)[\s-]review$", r"\1 review", s, flags=re.I)
    if SECOND.search(QUOTED.sub("", s)):
        return None
    for rule in (_undo, _archive, _summary, _stale, _next, _blocked, _export, _about_one, _filter_or_list, _delete, _color_label_due, _done_move, _add):
        if call := rule(s, question, today, us):
            return call
    return None


def _multi_line(msg, today, us):
    """'mark these as done:' followed by names."""
    head, _, rest = msg.partition("\n")
    if re.fullmatch(rf"{_POLITE}(?:archive|(?:move|put|send)) (?:these|the following)(?: {CARDS})?(?: (?:in)?to {STORE})?\s*:?", head.strip(), re.I) and "archiv" in head.lower():
        names = [parsing.strip_marker(x)[0] for x in rest.splitlines() if x.strip()]
        return Call("archive_tasks", {"query": "\n".join(names)}) if names else None
    if m := re.match(rf"^{_POLITE}(?:mark|move|put|set)\s+(?:these|the following|all these)(?: tasks| cards| items)?\s+(?:as |to |in )+{COL}\s*:?\s*$", head.strip(), re.I):
        p = parsing.parse_lines(rest.splitlines(), today, us)
        if p.items:
            return Call("mark_many", {"titles": [i["title"] for i in p.items], "status": to_status(m["col"])})
    return None


def _undo(s, *_):
    if re.fullmatch(r"(?:undo|revert|roll back)(?: (?:that|this|it|last|the last|my last|the previous)(?: \w+){0,3})?", s, re.I):
        return Call("undo_last")


NUMBER = {"a": 1, "an": 1, "one": 1, "couple of": 2, "two": 2, "three": 3, "few": 3, "four": 4, "five": 5, "six": 6,
          "seven": 7, "eight": 8, "nine": 9, "ten": 10, "dozen": 12, "a dozen": 12, "fifteen": 15, "twenty": 20}
N = r"(?P<n>\d{1,3}|a|an|one|couple of|two|three|few|four|five|six|seven|eight|nine|ten|dozen|fifteen|twenty)"
PERIOD = re.compile(rf"\b(?:(?P<rel>last|past|previous|this) (?:{N} )?(?P<unit>day|week|month)(?:s|'s|s'|’s|s’)?|(?P<day>today|yesterday))\b", re.I)
NOT_PAST = re.compile(r"\b(?:not|should|can|could|will|need|must|have to|due|pending|left|overdue|next)\b|n['’]t\b", re.I)


STORE = r"(?:the |my |an? )?(?:archives?|archived|archival|archiv(?:e|al) (?:store|storage))"
CARDS = r"(?:tasks?|cards?|items?|ones?)"


def _archive(s, question, *_):
    """'archive the bottom ten in backlog', 'move #42 to archival store', 'restore #42'."""
    if not re.search(r"archiv|\brestore\b", s, re.I):
        return None
    if re.match(r"(?:export|download|get|save|dump|back ?up)\b", s, re.I) and re.search(rf"\b{STORE}\b", s, re.I):
        return Call("export_database") if re.search(r"\b(?:sqlite|database|db)\b", s, re.I) else Call("export_archive")
    if m := re.fullmatch(rf"(?:(?:show|list|see|view|open)(?: me)?|what(?:'s|’s| is) in)(?: all)? (?:the |my )?(?:(?P<a>{COLUMN_WORDS}) )?(?:{STORE}(?: {CARDS})?|{CARDS} in {STORE})", s, re.I):
        return Call("show_archive", {"status": to_status(m["a"])} if m["a"] else {})
    if m := re.fullmatch(rf"(?:find|search(?: for)?|look for|show|is|where is) (?P<q>.+?) in {STORE}|search {STORE} for (?P<r>.+)", s, re.I):
        return Call("show_archive", {"query": _name(m["q"] or m["r"])})
    if question:
        return None
    if m := (re.fullmatch(rf"(?:restore|unarchive|bring back) (?P<q>.+?)(?: (?:from|out of) {STORE})?(?: (?:to|into|in) {COL})?", s, re.I)
             or re.fullmatch(rf"(?:move|bring|put|take|get) (?P<q>.+?) (?:back )?(?:from|out of) {STORE}(?: (?:back )?(?:to|into|in) {COL})?", s, re.I)):
        return Call("restore_tasks", {"query": _name(m["q"]), "status": to_status(m["col"]) if m["col"] else None})
    m = re.fullmatch(r"archive (?P<w>.+)", s, re.I) or re.fullmatch(rf"(?:move|send|put|shift|dump|push|add) (?P<w>.+?) (?:in)?to {STORE}", s, re.I)
    if not m or re.search(r"n['’]t\b|\b(?:except|but|not)\b", s, re.I):
        return None
    w = m["w"].strip()
    col = re.search(rf"\b({COLUMN_WORDS})\b", w, re.I)
    status = to_status(col[1]) if col else None
    place = rf"(?:(?: {CARDS})?(?: (?:in|from|of|on) (?:the |my )?{COLUMN_WORDS}(?: column| list)?)?)"
    if x := re.fullmatch(rf"(?:the )?(?P<end>bottom|lowest|last|top|first|oldest|earliest)(?: most)?(?: {N})?(?: priority)?(?: {COLUMN_WORDS})?{place}", w, re.I):
        if not x["n"] and not re.search(r"\b(?:task|card|item|one)\b", w, re.I):
            return Call("_say", {"text": "How many? For example: “archive the bottom ten in backlog”."})
        n = (x["n"] or "1").lower()
        pick = {"oldest": "oldest", "earliest": "oldest", "top": "top", "first": "top"}.get(x["end"].lower(), "bottom")
        return Call("archive_slice", {"status": status or "backlog", "pick": pick, "count": NUMBER.get(n) or int(n)})
    if x := re.fullmatch(rf"(?:all |every |the |my )*(?:{COLUMN_WORDS} )?{CARDS}?{place} ?(?:that (?:are|have been (?:there|waiting)) )?(?:older than|for more than|more than|over|for) {N} (?P<unit>day|week|month)s?(?: old| ago)?(?: (?:in|from) (?:the |my )?{COLUMN_WORDS})?", w, re.I):
        return Call("archive_older", {"status": status or "backlog", "days": _days(x)})
    if re.fullmatch(rf"(?:all |the |my )*(?:stale|old)(?: {COLUMN_WORDS})?{place}", w, re.I) and re.search(rf"\b{CARDS}\b|\b{COLUMN_WORDS}\b", w, re.I):
        return Call("archive_older", {"status": status or "backlog"})
    if status and re.fullmatch(rf"(?:all|everything|every|the|my|of|in|from|entire|whole| )*{COLUMN_WORDS}(?: {CARDS}| column| list)?|(?:all|everything|every)(?: of)?(?: the| my)?(?: {CARDS})? (?:in|from) (?:the |my )?{COLUMN_WORDS}(?: column| list)?", w, re.I):
        if status in ("backlog", "done"):
            return Call("archive_all", {"status": status})
        return Call("_say", {"text": "Only Backlog and Done cards can be archived. Nothing was changed."})
    if re.match(r"(?:all|every|everything|these|those|them)\b", w, re.I):
        return None
    if x := re.fullmatch(rf"(?P<q>.+?) (?:in|from) (?:the |my )?({COLUMN_WORDS})(?: column| list)?", w, re.I):
        return Call("archive_tasks", {"query": _name(x["q"]), "status": status})
    return Call("archive_tasks", {"query": _name(w)})


def _days(m) -> int:
    n = (m["n"] or "1").lower()
    return (NUMBER.get(n) or int(n)) * {"day": 1, "week": 7, "month": 30}[m["unit"].lower()]


def _summary(s, question, today, us):
    """'summarise last week's progress', 'what did I finish this month?'"""
    if m := re.fullmatch(r"(?:(?:show|give|send)(?: me)? )?(?:a |the |my )?(daily|weekly|monthly) (?:progress )?(?:report|summary|update|recap)", s, re.I):
        return Call("progress_summary", {"days": {"daily": 1, "weekly": 7, "monthly": 30}[m[1].lower()]})
    if not re.match(r"(?:summar|recap|give|show|tell|list|what|which|how|get|last|past|this|progress)", s, re.I) or NOT_PAST.search(s):
        return None
    m = PERIOD.search(s)
    if not m:
        if re.fullmatch(r"(?:(?:summari[sz]e|recap|show|give)(?: me)?|(?:(?:show|give) me )?(?:a |the )?(?:summary|recap) of) (?:the |my |our )?(?:recent )?(?:progress|board|week)(?: summary)?|(?:progress|summary|recap)", s, re.I):
            return Call("progress_summary", {})
        return None
    if not re.search(r"\b(?:summar\w+|recap|(?<!in )progress|accompli\w+|achiev\w+|finish\w*|complet\w+|done|did|happened|how was)\b", s, re.I):
        return None
    if m["day"]:
        day = today - timedelta(days=m["day"].lower() == "yesterday")
        return Call("progress_summary", {"start": day, "end": day})
    if m["rel"].lower() == "this" and not m["n"]:
        back = {"day": 0, "week": today.weekday(), "month": today.day - 1}[m["unit"].lower()]
        return Call("progress_summary", {"start": today - timedelta(days=back)})
    return Call("progress_summary", {"days": _days(m)})


def _stale(s, *_):
    """'find stale tasks in backlog', 'what has been in backlog for more than 30 days?'"""
    if not re.match(r"(?:find|show|list|get|give|what|which|any|are there|is there|stale|oldest)\b", s, re.I) \
            or not re.search(r"\b(?:tasks|cards|items|backlog|what|which|anything)\b", s, re.I) \
            or not re.search(r"\b(?:stale|old|older|oldest|ag(?:e)?ing|neglected|forgotten|long[\s-]?(?:pending|waiting|standing)|(?:pending|waiting|sitting) (?:for )?(?:a |too )?long|sitting"
                             r"|been (?:in|on|there|pending|waiting)|(?:pending|waiting) (?:for|since|more|over))\b", s, re.I):
        return None
    m = re.search(rf"\b{N} (?P<unit>day|week|month)s?\b", s, re.I)
    c = re.search(rf"\b(?:in|from|on) (?:the |my )?({COLUMN_WORDS})\b|\b(in progress)\b", s, re.I)
    args = {"status": to_status(c[1] or c[2]) if c else "backlog"}
    return Call("stale_tasks", args | ({"days": _days(m)} if m else {}))


def _next(s, *_):
    """'what tasks can I pull next from backlog?'"""
    tail = rf"(?:,? (?:up|on|in|next|now|first|today|this week|(?:from|in|out of) (?:the |my )?{COLUMN_WORDS}))"
    if re.fullmatch(rf"(?:what|which)(?: (?:tasks?|cards?|items?|ones?))? (?:can|should|could|do|shall|to) ?(?:(?:i|we) )?(?:(?:pull|pick|grab|take){tail}*|(?:do|start|work|tackle|begin){tail}+)"
                    rf"|what(?:'s|’s| is) (?:up )?next{tail}*|(?:(?:suggest|recommend|show|give)(?: me)? )?(?:the |my |some )?next (?:\w+ )?(?:tasks?|cards?|items?)(?: to (?:pull|pick|do|start|work|take))?{tail}*"
                    rf"|(?:suggest|recommend)(?: me)? (?:what|which|some|a|the)?(?: ?(?:tasks?|cards?|items?))?(?: to (?:pull|pick|do|start|work|take))?{tail}*", s, re.I):
        c = re.search(rf"\b(?:from|in|out of) (?:the |my )?({COLUMN_WORDS})$", s, re.I)
        return Call("suggest_next", {"status": to_status(c[1])} if c else {})


def _blocked(s, question, *_):
    """Blocked is a label, so these are short ways to add, remove and list it."""
    if re.fullmatch(rf"(?:what|which)(?:(?:'s|’s| is| are)| (?:tasks|cards|items) are)(?: currently| still)? (?:blocked|stuck)(?: right now| now)?|(?:list|any)(?: all| the| my)* blocked(?: tasks| cards| items)?", s, re.I):
        return Call("list_tasks", {"status": "open", "label": BLOCKED})
    if question or re.search(r"\b(?:all|every|everything|both|these|those|them|if|when)\b|^(?:add|create|new)\b", s, re.I):
        return None
    if m := re.fullmatch(r"(?:unblock (?P<q>.+)|(?:mark|set|flag) (?P<r>.+) (?:as )?(?:unblocked|not blocked)|(?P<t>.+) is (?:now )?(?:unblocked|no longer blocked))", s, re.I):
        return Call("update_task", {"query": _name(m["q"] or m["r"] or m["t"]), "remove_label": BLOCKED})
    if m := re.fullmatch(r"(?:mark|set|flag) (?P<q>.+?) (?:as )?blocked|(?P<t>.+?) is (?:now )?blocked", s, re.I):
        if not re.match(r"(?:what|who|which|where|why|how)\b", s, re.I):
            return Call("label_task", {"query": _name(m["q"] or m["t"]), "label": BLOCKED}, loose=not m["q"])


def _export(s, question, *_):
    if not re.match(r"^(?:export|download|save|back ?up|give me|get|send me)\b", s, re.I):
        return None
    label = re.search(r"\blabel(?:l?ed)?(?: as)? \"?([\w-]+)|\b([\w-]+) label", s, re.I)
    if re.search(r"\b(sqlite|database|db)\b", s, re.I):
        return Call("export_database", {"include_history": not re.search(r"\b(?:without|no|exclud\w+)\b.*\bhistory\b", s, re.I)
                                        or bool(re.search(r"\bno chat history\b", s, re.I)),
                                        "include_chat": bool(re.search(r"\b(?:with|includ\w+|and)\b[^,]*\bchat\b", s, re.I)
                                                             and not re.search(r"\b(?:without|no|exclud\w+)\b[^,]*\bchat\b", s, re.I))})
    csv_ = bool(re.search(r"\bcsv\b", s, re.I))
    if csv_ or re.search(r"\b(excel|xlsx|spreadsheet|sheet|board|tasks)\b", s, re.I):
        cols = re.findall(rf"\b{COLUMN_WORDS}\b", s, re.I)
        return Call("export_board_csv" if csv_ else "export_board_excel", {"status": to_status(cols[0]) if len(cols) == 1 else None,
                                           "label": (label[1] or label[2]) if label else None})


def _about_one(s, question, *_):
    """'is budgeting done?', 'where is prepare doc?'"""
    if m := (re.fullmatch(rf"is (?P<q>.+?) (?:{DONE}|{COLUMN_WORDS}|blocked|in .+|still .+)(?: yet)?", s, re.I)
             or re.fullmatch(r"(?:where is|where's|what(?:'s| is) the (?:status|state|due date|priority) (?:of|for)|when is|find|tell me about) (?P<q>.+?)(?: due)?", s, re.I)):
        return Call("describe_task", {"query": _name(m["q"])}, loose=True)


def _filter_or_list(s, question, *_):
    if re.fullmatch(r"(?:show|see)(?: me)? (?:all|everything|all (?:the )?(?:tasks|cards)|every task)|(?:clear|reset|remove)(?: the| all)? filters?", s, re.I):
        return Call("filter_board", {"clear": True})
    verb = re.match(r"^(show|filter|highlight|list|what(?:'s|’s| is| are| tasks are| do i have)?|which tasks are|do i have|give me|anything|how many)\b", s, re.I)
    if not verb:
        return None
    body = s[verb.end():].strip()
    body = re.sub(r"^(?:me |by |to |only |just |the |any |my |all |tasks? )*", "", body, flags=re.I)
    core = re.sub(r"\b(?:tasks?|cards?|items?|are|is|there|do i have|right now|currently|on the board|on my plate|column|the|my|only|just|priority|with|that|which|in|on|still)\b", " ", body, flags=re.I)
    core = " ".join(core.split()).lower()
    flt = verb[1].lower() in ("show", "filter", "highlight")
    word = {"overdue": "overdue", "late": "overdue", "due today": "today", "due soon": "soon", "due": "soon", "due within 3 days": "soon"}.get(core)
    if word:
        return Call("filter_board" if flt else "list_tasks", {"due": word})
    if re.fullmatch(PRIO_WORDS, core):
        return Call("filter_board" if flt else "list_tasks", {"priority": to_priority(core)})
    if m := re.fullmatch(r"(?:label(?:l?ed)?|tag(?:ged)?)(?: as)? \"?([\w -]+?)\"?|\"?([\w -]+?)\"? label(?:l?ed)?", core):
        return Call("filter_board" if flt else "list_tasks", {"label": m[1] or m[2]})
    if re.fullmatch(rf"(?:{COLUMN_WORDS}|progress)", core):
        return Call("list_tasks", {"status": to_status(core) or "in_progress"})
    if core in ("pending", "left", "open", "remaining", "not done", "outstanding", "unfinished", "to be done"):
        return Call("list_tasks", {"status": "open"})
    if core in ("", "everything", "board", "all") and re.search(r"task|card|board|everything|all", s, re.I):
        return Call("list_tasks", {})


def _delete(s, question, *_):
    m = re.match(r"^(?:delete|remove|get rid of|trash|clear|empty|wipe)\s+(.+)$", s, re.I)
    if not m or question:
        return None
    rest = m[1]
    verb = s.split()[0].lower()
    if re.fullmatch(r"(?:everything|all|all (?:of )?(?:the |my )?(?:tasks|cards|items)|the (?:whole |entire )?board|every (?:task|card))", rest, re.I):
        return Call("delete_where", {})
    if c := re.fullmatch(rf"(?:all |everything |every )?(?:of )?(?:the |my )?(?:tasks |cards )?(?:in |from )?(?:the |my )?({COLUMN_WORDS})(?: (?:tasks|cards|column|list|items))?", rest, re.I):
        if re.search(r"\b(?:all|everything|every|tasks|cards|column|items)\b", rest, re.I) or verb in ("clear", "empty", "wipe"):
            return Call("delete_where", {"status": to_status(c[1])})
    if lab := re.fullmatch(r"(?:the )?(?:label|tag) \"?(.+?)\"? from (.+)", rest, re.I) or re.fullmatch(r"(?:the )?\"?([\w-]+)\"? (?:label|tag) from (.+)", rest, re.I):
        return Call("update_task", {"query": _name(lab[2]), "remove_label": lab[1]})
    if d := re.fullmatch(r"(?:the )?due date (?:from|of|on) (.+)", rest, re.I):
        return Call("update_task", {"query": _name(d[1]), "due_date": "none"})
    if verb in ("clear", "empty", "wipe"):
        return None
    if re.match(r"(?:these|those|all|every|label|the label)\b", rest, re.I):
        return None
    rest = re.sub(rf" from (?:the )?(?:board|{COLUMN_WORDS})(?: column)?$", "", rest, flags=re.I)
    return Call("delete_task", {"query": _name(rest)})


def _color_label_due(s, question, today, us):
    if question:
        return None
    # label colors
    for pat in (r"(?:make|color|colour|turn|paint|set) (?:the )?(?:label )?\"?(?P<l>[\w -]+?)\"? (?:label|tag)s? (?:color |colour )?(?:to )?(?P<c>[a-z-]+)",
                r"(?:make|color|colour|turn|paint) (?:the )?(?:label|tag) \"?(?P<l>[\w -]+?)\"? (?P<c>[a-z-]+)",
                r"(?:set|change) (?:the )?colou?r (?:of|for) (?:the )?(?:label )?\"?(?P<l>[\w -]+?)\"?(?: label)? to (?P<c>[a-z-]+)",
                r"(?:set|change) (?:the )?\"?(?P<l>[\w -]+?)\"? label(?:'s)? colou?r to (?P<c>[a-z-]+)"):
        if m := re.fullmatch(pat, s, re.I):
            return Call("set_label_color", {"label": m["l"], "color": m["c"].lower()})
    # priority
    for pat in (rf"(?:set|change) (?:the )?priority (?:of|for|on) (?P<q>.+?) (?:to|as) (?P<p>{PRIO_WORDS}|none)(?: priority)?",
                rf"(?:make|mark|set|flag|change) (?P<q>.+?)(?:'s priority)? (?:to |as )?(?P<p>{PRIO_WORDS})(?: priority)?",
                rf"(?:make|mark|set|change) (?P<q>.+?) priority (?:to |as )?(?P<p>{PRIO_WORDS}|none)",
                r"(?:clear|remove) (?:the )?priority (?:of|for|from|on) (?P<q>.+)"):
        if m := re.fullmatch(pat, s, re.I):
            return Call("update_task", {"query": _name(m["q"]), "priority": to_priority(m.groupdict().get("p") or "none")})
    # due date
    for pat in (r"(?:set|change|move) (?:the )?(?:due date|deadline) (?:of|for|on) (?P<q>.+) (?:to|as) (?P<d>.+)",
                r"(?:make|set|mark) (?P<q>.+?) (?:as )?due(?: date)?(?: to| on| by)? (?P<d>.+)",
                r"(?P<q>.+?) is due(?: on| by)? (?P<d>.+)"):
        if (m := re.fullmatch(pat, s, re.I)) and parse_due(m["d"], today, us):
            return Call("update_task", {"query": _name(m["q"]), "due_date": m["d"]}, loose=pat.startswith("(?P<q>"))
    # labels
    if m := (re.fullmatch(r"(?:label|tag) (?P<q>.+) (?:as|with) \"?(?P<l>[\w -]+?)\"?", s, re.I)
             or re.fullmatch(r"(?:add|put|apply) (?:the |a )?(?:label|tag) \"?(?P<l>[\w -]+?)\"? (?:to|on) (?P<q>.+)", s, re.I)
             or re.fullmatch(r"(?:add|put|apply) (?:the |a )?\"?(?P<l>[\w-]+)\"? (?:label|tag) (?:to|on) (?P<q>.+)", s, re.I)):
        return Call("label_task", {"query": _name(m["q"]), "label": m["l"]})
    if m := re.fullmatch(r"rename (?P<q>.+?) (?:to|as) (?P<t>.+)", s, re.I):
        return Call("update_task", {"query": _name(m["q"]), "title": m["t"].strip("\"“”")})


def _done_move(s, question, *_):
    if question:
        return None
    if m := re.fullmatch(rf"(?:move|put|shift|send) (?:all|everything|all (?:the )?(?:tasks|cards))(?: (?:in|from|of))? (?:the )?(?P<src>{COLUMN_WORDS})(?: column| tasks| cards)? (?:to|into|in) {COL}", s, re.I):
        return Call("move_where", {"from_status": to_status(m["src"]), "status": to_status(m["col"])})
    if m := re.fullmatch(rf"(?:move|put|shift|send) (?:(?P<all>all|every)(?: of)?(?: the| my)?|the|my) (?P<what>.+?)(?P<noun> (?:tasks|cards|items|ones|task|card))? (?:to|into|in) {COL}", s, re.I):
        what, noun = m["what"].strip("\"“”").lower(), (m["noun"] or "").strip().lower()
        if m["all"] and noun or noun in ("tasks", "cards", "items", "ones") or m["all"] and what == BLOCKED:
            to = {"status": to_status(m["col"])}
            if what in ("overdue", "late"):
                return Call("move_matching", {**to, "due": "overdue"})
            if re.fullmatch(rf"{PRIO_WORDS}(?: priority)?", what):
                return Call("move_matching", {**to, "priority": to_priority(what)})
            if what == BLOCKED or m["all"] and re.fullmatch(r"[\w-]+", what) and not to_status(what):
                return Call("move_matching", {**to, "label": what})
    if m := (re.fullmatch(rf"(?:mark|set|flag|move) {TASK}\s*(?:as|to) {COL}\s*[:\-–]\s*(?P<q>.+)", s, re.I)
             or re.fullmatch(rf"(?:mark|set) {COL}\s*:\s*(?P<q>.+)", s, re.I)):
        return _move(m["q"], to_status(m["col"]))
    if m := (re.fullmatch(rf"(?:mark|set|flag|move|put|shift|send|drag|change) (?P<q>.+) (?:as|to|into|in|back to) {COL}", s, re.I)
             or re.fullmatch(rf"(?:mark|call) (?P<q>.+) (?P<col>{DONE})", s, re.I)):
        return _move(re.sub(r"\s+back$", "", m["q"]), to_status(m["col"]))
    if m := re.fullmatch(r"(?:finish|complete|close|tick off|check off)(?: off)? (?P<q>.+)", s, re.I):
        return _move(m["q"], "done")
    if m := re.fullmatch(r"(?:i(?:'m| am|'ve| have)? ?(?:just |already )?)?(?:finished|completed|done with|finished with) (?P<q>.+)", s, re.I):
        return _move(m["q"], "done", loose=True)
    if m := re.fullmatch(r"(?:(?:start|begin|i'm|i am|started) working on|working on|start|begin) (?P<q>.+)", s, re.I):
        return _move(m["q"], "in_progress", loose=True)
    if (m := re.fullmatch(rf"(?P<q>.+?) (?:is|has been|was|are) (?:now |all |already )?{DONE}", s, re.I)) and \
            not re.match(r"(?:what|who|when|which|where|why|how|is|are|everything|all|nothing|if|once|i)\b", s, re.I):
        return _move(m["q"], "done", loose=True)


def _move(raw, status, loose=False):
    if re.match(r"(?:all|every|everything|both|these|those|them)\b", raw.strip(), re.I):
        return None
    return Call("move_task", {"query": _name(raw), "status": status}, loose=loose)


def _add(s, question, today, us):
    """'create a task called review PR', 'add prepare doc to backlog'."""
    if question:
        return None
    m = re.match(r"^(?:add|create|make|new|put)\s+(.+)$|^(?:new task|todo|task)\s*:\s*(.+)$", s, re.I)
    if not m:
        return None
    if m[2]:
        rest, explicit = m[2], True
    else:
        rest = m[1]
        if re.match(r"(?:a |the |some )?(?:due date|deadline|description|note|notes|comment|label|column|subtasks?|reminder)\b", rest, re.I):
            return None
        rest, n = re.subn(r"^(?:(?:a|an|this|the|one|another|new) )*(?:task|card|item|to-?do)(?: (?:called|named|titled|to|for|that says|saying))?(?::| |$)\s*", "", rest, flags=re.I)
        explicit = bool(n)
        if s.lower().startswith(("make", "put", "new")) and not explicit:
            return None
    rest = rest.strip()
    body, column = parsing.trailing_column(" " + rest)
    if not body.strip() or re.fullmatch(r"(?:these|this|them|it|that|those|tasks?|the list|the following|items)", body.strip(), re.I) \
            or not parsing.parse_instruction(rest, today, us).residual and not explicit:
        what = "Please attach the file with the + button, then ask again." if FILE_WORDS.search(s) else \
            "Which tasks? Type or paste them after a colon, or attach a file with the + button."
        return Call("_say", {"text": what})
    if FILE_WORDS.search(body) and re.match(r"(?:the |all |every|these|tasks)\b", body.strip(), re.I) and re.search(r"\b(?:from|in) (?:this|the|my|an?)\b", body, re.I):
        return Call("_say", {"text": "Please attach the file with the + button, then ask again."})
    ins = parsing.Instruction(column=column, singular=explicit)
    tail = re.search(r"^(.*\S)\s+(?:as|with|at) (urgent|high|medium|low)(?: priority)?$", body, re.I)
    if tail:
        body, ins.priority = tail[1], to_priority(tail[2])
    return Call("add_list", {"ins": ins, "p": parsing.split_one_line(body.strip(), ins, today, us)})
