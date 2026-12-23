"""The model path, against fake Ollama and Anthropic servers speaking their real wire formats."""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from app import llm


class Fake:
    def __init__(self, kind):
        self.kind, self.script, self.seen = kind, [], []
        outer = self

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["content-length"])))
                if self.path.endswith("/api/show"):  # LiteLLM asks Ollama what the model can do
                    reply = {"capabilities": ["completion", "tools"], "model_info": {}, "template": "{{ .Tools }}"}
                else:
                    outer.seen.append(body)
                    step = outer.script.pop(0)
                    reply = outer.wire(step(body) if callable(step) else step)
                out = json.dumps(reply).encode()
                self.send_response(200)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)

            do_GET = do_POST

            def log_message(self, *a):
                pass
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.srv.server_port}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def wire(self, step):
        calls = [step] if isinstance(step, tuple) else []
        text = step if isinstance(step, str) else ""
        if self.kind == "ollama":
            return {"model": "fake", "created_at": "2026-01-01T00:00:00Z", "done": True, "done_reason": "stop", "prompt_eval_count": 5, "eval_count": 5,
                    "message": {"role": "assistant", "content": text, **({"tool_calls": [{"function": {"name": n, "arguments": a}} for n, a in calls]} if calls else {})}}
        content = [{"type": "thinking", "thinking": "", "signature": "sig"}] + ([{"type": "text", "text": text}] if text else [])
        content += [{"type": "tool_use", "id": f"toolu_{len(self.seen)}", "name": n, "input": a} for n, a in calls]
        return {"id": "msg", "type": "message", "role": "assistant", "model": "claude-sonnet-5-5", "content": content,
                "stop_reason": "tool_use" if calls else "end_turn", "stop_sequence": None, "usage": {"input_tokens": 10, "output_tokens": 5}}


@pytest.fixture
def local(monkeypatch):
    f = Fake("ollama")
    monkeypatch.setattr(llm, "local_model", lambda: "ollama_chat/fake")
    monkeypatch.setenv("OLLAMA_API_BASE", f.url)
    yield f
    f.srv.shutdown()


@pytest.fixture
def cloud(monkeypatch):
    f = Fake("anthropic")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    monkeypatch.setitem(llm.CFG["cloud"], "api_base", f.url)
    yield f
    f.srv.shutdown()


def found(body):
    """Task id from the latest find/list tool result, wherever this wire format puts it."""
    import re
    return re.findall(r'task_id\\*": \\*"([0-9a-f-]{36})', json.dumps(body))[-1]


def test_cloud_tool_loop(chat, seed, on_board, cloud):
    seed("Budgeting for Q1")
    cloud.script = [("find_tasks", {"query": "budgeting"}), lambda b: ("mark_done", {"task_id": found(b)}), "All done!"]
    r = chat.say("could you please get budgeting wrapped up and off my plate")
    assert on_board("done") == ["Budgeting for Q1"]
    assert r.text == "Moved “Budgeting for Q1” to Done."  # built from the tool result
    assert chat.meta["sent_to_cloud"]
    first, second = cloud.seen[0], cloud.seen[1]
    print(json.dumps({k: v for k, v in first.items() if k not in ("messages", "tools", "system")}), first["tools"][0])
    assert first["model"] == "claude-sonnet-5-5"
    assert not {"temperature", "top_p", "top_k", "tool_choice"} & set(first)
    assert any(b.get("type") == "thinking" for b in second["messages"][-2]["content"])  # replayed unchanged
    assert second["messages"][: len(first["messages"])] == first["messages"]  # append-only


def test_local_claim_without_tool_escalates(chat, seed, on_board, local, cloud):
    seed("Budgeting")
    local.script = ["I have marked budgeting as done!"]
    cloud.script = [("find_tasks", {"query": "budgeting"}), lambda b: ("mark_done", {"task_id": found(b)}), "ok"]
    chat.say("get budgeting off my plate")
    assert on_board("done") == ["Budgeting"] and chat.meta["escalated"]


def test_false_claim_with_no_other_model(chat, seed, on_board, local):
    seed("Budgeting")
    local.script = ["I have marked budgeting as done!"]
    r = chat.say("get budgeting off my plate")
    assert "nothing was changed" in r.text and not on_board("done")


def test_bad_arguments_escalate(chat, seed, local, cloud, on_board):
    local.script = [("add_task", {"title": "x y", "status": "someday"})]
    cloud.script = [("add_task", {"title": "x y"}), "ok"]
    chat.say("note down x y for later")
    assert on_board() == ["x y"]
    assert [s["valid"] for s in llm.stats()]


def test_model_cannot_pick_between_ties(chat, seed, on_board, local):
    seed("Weekly report", "Audit report")
    local.script = [("find_tasks", {"query": "report"}), lambda b: ("mark_done", {"task_id": found(b)})]
    r = chat.say("get the report off my plate")
    assert r.kind == "pending" and len(r.pending["options"]) == 2 and not on_board("done")


def test_model_cannot_narrow_the_query_itself(chat, seed, on_board, local):
    seed("Weekly report", "Audit report")
    local.script = [("find_tasks", {"query": "audit report"}), lambda b: ("mark_done", {"task_id": found(b)})]
    assert chat.say("get the report off my plate").kind == "pending" and not on_board("done")


def test_model_cannot_invent_ids_or_delete(chat, seed, on_board, local):
    t = seed("alpha")[0]
    local.script = [("mark_done", {"task_id": t.id})] * 3
    chat.say("get alpha off my plate")
    assert not on_board("done")
    local.script = [("find_tasks", {"query": "alpha"}), lambda b: ("delete_task", {"task_id": found(b)})]
    assert chat.say("bin alpha for me, everything about it").kind == "pending" and on_board() == ["alpha"]


def test_list_is_read_by_the_server_not_the_model(chat, on_board, local):
    local.script = [("add_tasks", {"titles": ["one thing"], "column": "todo"})]  # the model lost two items
    chat.say("add these to do:\none thing\ntwo thing\nthree thing", use_rules=False)
    assert on_board() == ["one thing", "two thing", "three thing"]


def test_prose_file_previews(chat, on_board, cloud):
    cloud.script = ['{"tasks": ["call the bank", "finish slides"]}']
    prose = "I need to call the bank before the weekend because of the card. Also I should finish slides, they are late already. Oh well."
    r = chat.say("add these", chat.attach("n.txt", prose))
    assert r.kind == "pending" and chat.meta["sent_to_cloud"] and not on_board()
    chat.click()
    assert on_board() == ["call the bank", "finish slides"]
    assert "tools" not in cloud.seen[0]


def test_modes_are_hard_limits(local, cloud):
    assert llm.plan("simple") == ["local", "cloud"] and llm.plan("complex") == ["cloud", "local"]
    llm.save_settings(private_board=True)
    assert llm.plan("complex") == ["local"]
    llm.save_settings(mode="local")
    assert llm.plan("complex") == ["local"]
    llm.save_settings(mode="cloud")
    assert llm.plan("simple") == ["cloud"]


@pytest.mark.parametrize("made_up", ["The SQLite file was not found. Would you like to create a new one?", "Everything is backed up nightly."])
def test_local_answer_without_looking_lists_what_is_supported(chat, seed, on_board, local, made_up):
    seed("alpha")
    local.script = [made_up] * 3
    r = chat.say("i want the sqlite file backed up, download it locally")
    assert made_up not in r.text and "Here is what I can do" in r.text and on_board("backlog") == ["alpha"]
