"""A stand-in for Ollama, OpenAI-compatible, OpenAI and Anthropic servers, with scripted answers.

script(request) -> dict(content=, thinking=, calls=[(name, args)], stop=, status=, error=, delay=, raw_cut=, drop=)
"""
import json
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MODELS = {
    "granite4.2:3b": (2_200_000_000, ["completion", "tools", "thinking"]),
    "nemotron-3.5-bolt:e2b": (4_100_000_000, ["completion", "tools", "thinking"]),
    "nemotron-3.5-bolt:e4b": (7_900_000_000, ["completion", "tools", "thinking", "vision"]),
    "granite-embedding:278m": (562_000_000, ["embedding"]),
    "embeddinggemma-2:740m": (1_300_000_000, ["embedding"]),
}
WORDS = ("login", "password", "invoice", "tax", "weather")


def sse(d):
    data = d if isinstance(d, bytes) else json.dumps(d).encode()
    return b"data: " + data + b"\n\n"


def unique(prefix, i):
    return f"{prefix}{i}{time.time_ns()}"


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    fake = None

    def log_message(self, *a):
        pass

    def send(self, body, status=200, head=()):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        for k, v in head:
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    def stream(self, parts, kind="text/event-stream"):
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        try:
            for p in parts:
                self.wfile.write(p)
                self.wfile.flush()
        except ConnectionError:               # Codepad-CLI hung up, as it does after Ctrl+C
            pass

    def do_GET(self):
        if self.path == "/api/tags":
            rows = []
            for n, (size, _) in self.fake.models.items():
                rows.append({"name": n, "size": size, **({"remote_host": "x"} if "cloud" in n else {})})
            self.send({"models": rows})
        elif self.path == "/api/ps":
            self.send({"models": [{"name": n} for n in self.fake.running]})
        elif self.path.startswith("/v1/models/"):
            self.send({"id": self.path.split("/")[-1], "max_input_tokens": 200000, "max_tokens": 32000})
        elif self.path.startswith("/v1/models"):
            if "bad" in (self.headers.get("x-api-key") or "", (self.headers.get("Authorization") or "")[7:]):
                self.send({"error": {"message": "invalid key"}}, 401)
            else:
                self.send({"data": [{"id": "test-model", "max_model_len": 32768}]})
        else:
            self.send({"error": "not found"}, 404)

    def do_POST(self):
        fake = self.fake
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path == "/api/show":
            m = fake.models.get(body["model"])
            if not m:
                return self.send({"error": "model not found"}, 404)
            return self.send({"capabilities": m[1], "model_info": {"x.context_length": 131072}})
        if self.path == "/api/embed":
            fake.requests.append(body)
            inputs = body["input"] if isinstance(body["input"], list) else [body["input"]]
            return self.send({"embeddings": [[float(w in t.lower()) for w in WORDS] + [0.1] for t in inputs]})
        if self.path == "/api/generate":
            fake.running.remove(body["model"])
            return self.send({"done": True})
        body["_path"], body["_headers"] = self.path, {k.lower(): v for k, v in self.headers.items()}
        with fake.lock:
            fake.requests.append(body)
            fake.active += 1
            fake.peak = max(fake.peak, fake.active)
        try:
            r = fake.script(body) or {}
            time.sleep(r.get("delay", 0))
        except Exception as e:                       # a failed assertion in a script shows up in the test
            r = {"status": 400, "error": f"script: {e}"}
            fake.problems.append(e)
        finally:
            with fake.lock:
                fake.active -= 1
        if r.get("drop"):                            # the server dies before it answers
            self.close_connection = True
            return self.connection.shutdown(socket.SHUT_RDWR)
        if r.get("status"):
            return self.send({"error": r.get("error", "x")}, r["status"], r.get("head", ()))
        if self.path not in ("/api/chat", "/v1/chat/completions", "/v1/responses", "/v1/messages"):
            return self.send({"error": "not found"}, 404)
        if self.path == "/api/chat":
            self.stream(self.ollama(r), "application/x-ndjson")
        else:
            self.stream({"/v1/chat/completions": self.chat, "/v1/responses": self.openai,
                         "/v1/messages": self.anthropic}[self.path](r))

    def ollama(self, r):
        out, text = [], r.get("content", "")
        if r.get("thinking"):
            out.append({"message": {"role": "assistant", "content": "", "thinking": r["thinking"]}})
        for i in range(0, len(text), 7):
            out.append({"message": {"role": "assistant", "content": text[i:i + 7]}})
        if r.get("calls"):
            out.append({"message": {"role": "assistant", "content": "", "tool_calls": [
                {"function": {"name": n, "arguments": a}} for n, a in r["calls"]]}})
        if not r.get("raw_cut"):
            out.append({"message": {"role": "assistant", "content": ""}, "done": True, "eval_count": 10,
                        "done_reason": r.get("stop", "stop"), "prompt_eval_count": r.get("in", 100)})
        for o in out:
            yield json.dumps(o).encode() + b"\n"
            time.sleep(r.get("slow", 0))

    def chat(self, r):
        yield sse({"choices": [{"delta": {"reasoning_content": r.get("thinking", "")}}]})
        yield sse({"choices": [{"delta": {"content": r.get("content", "")}}]})
        if r.get("raw_cut"):
            return
        for i, (n, a) in enumerate(r.get("calls", [])):
            raw = json.dumps(a)
            yield sse({"choices": [{"delta": {"tool_calls": [
                {"index": i, "id": unique("c", i), "function": {"name": n, "arguments": raw[:5]}}]}}]})
            yield sse({"choices": [{"delta": {"tool_calls": [{"index": i, "function": {"arguments": raw[5:]}}]}}]})
        yield sse({"choices": [{"delta": {}, "finish_reason": "tool_calls" if r.get("calls") else r.get("stop", "stop")}]})
        yield sse({"choices": [], "usage": {"prompt_tokens": 50, "completion_tokens": 5}})
        yield sse(b"[DONE]")

    def openai(self, r):
        items = [{"type": "reasoning", "id": "rs_1", "encrypted_content": "zzz", "summary": []}]
        if r.get("content"):
            yield sse({"type": "response.output_text.delta", "delta": r["content"]})
            items.append({"type": "message", "role": "assistant", "id": "m1",
                          "content": [{"type": "output_text", "text": r["content"]}]})
        for i, (n, a) in enumerate(r.get("calls", [])):
            items.append({"type": "function_call", "id": f"fc{i}", "call_id": unique("call", i), "name": n,
                          "arguments": json.dumps(a)})
        for i in items:
            yield sse({"type": "response.output_item.done", "item": i})
        yield sse({"type": "response.completed", "response": {"usage": {"input_tokens": 9, "output_tokens": 3}}})

    def anthropic(self, r):
        yield sse({"type": "message_start", "message": {"usage": {"input_tokens": 20, "cache_read_input_tokens": 5}}})
        yield sse({"type": "content_block_start", "index": 0,
                   "content_block": {"type": "thinking", "thinking": "", "signature": ""}})
        yield sse({"type": "content_block_delta", "index": 0, "delta": {"type": "signature_delta", "signature": "SIG"}})
        yield sse({"type": "ping"})
        n = 1
        if r.get("content"):
            yield sse({"type": "content_block_start", "index": n, "content_block": {"type": "text", "text": ""}})
            yield sse({"type": "content_block_delta", "index": n, "delta": {"type": "text_delta", "text": r["content"]}})
            n += 1
        for name, a in r.get("calls", []):
            raw = json.dumps(a)
            yield sse({"type": "content_block_start", "index": n, "content_block": {
                "type": "tool_use", "id": unique("toolu_", n), "name": name, "input": {}}})
            for part in (raw[:4], raw[4:]):
                yield sse({"type": "content_block_delta", "index": n,
                           "delta": {"type": "input_json_delta", "partial_json": part}})
            n += 1
        yield sse({"type": "message_delta", "usage": {"output_tokens": 7},
                   "delta": {"stop_reason": r.get("stop") or ("tool_use" if r.get("calls") else "end_turn")}})
        yield sse({"type": "message_stop"})


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        if not isinstance(sys.exc_info()[1], ConnectionError):       # a client that hung up is expected
            super().handle_error(request, client_address)


class Fake:
    def __init__(self, script, models=None):
        self.script, self.requests, self.models = script, [], dict(models or MODELS)
        self.active, self.peak, self.running = 0, 0, []
        self.lock, self.problems = threading.Lock(), []
        self.server = Server(("127.0.0.1", 0), type("H", (Handler,), {"fake": self}))
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, args=(0.05,), daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def chats(self):
        return [r for r in self.requests if "_path" in r]


def steps(*answers):
    """Answers for one turn: the n-th answer after n model messages since the user last spoke."""
    def script(body):
        n = 0
        for m in reversed(body["messages"]):
            if m["role"] == "user" and not str(m["content"]).startswith("<note>You"):
                break
            n += m["role"] == "assistant"
        a = answers[min(n, len(answers) - 1)]
        return a(body) if callable(a) else a
    return script
