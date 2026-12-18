import json
import os
import re
import socket
import subprocess
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread

import httpx


TOKEN = "release-smoke-test-token-for-loopback-only"
FACT = "The handbook's approval code is MAPLE-942."
DEMO_FACT = "The Atlas pilot launches on Tuesday at 16:30 UTC."
WARRANTY = "The CTL-401 controller has a 24-month warranty."
WRONG_WARRANTY = "The CTL-410 controller has a 12-month warranty."
MISSING_CODE_QUESTION = "What is the warranty term for CTL-999?"
KNOWN_CODE_QUESTION = "What is the warranty term for ctl\u2011401?"
CONFIG_NAME = "pilot-rag.local.json"
TERMS = ("launch", "review", "support", "ctl-401", "ctl-410", "e-104", "e-140", "kit-a17", "kit-a71")
EVAL_FACTS = {
    "What weekday and UTC time does the Atlas pilot launch?": DEMO_FACT,
    "How many minutes before the Atlas pilot launch does the review start?": "The launch review starts 30 minutes beforehand.",
    "What email address handles Atlas pilot support requests?": "support@example.com",
    "What is the warranty term for CTL-401?": WARRANTY,
    KNOWN_CODE_QUESTION: WARRANTY,
    "What should I do before restarting the gateway for E-104?": "reseat the upstream cable",
    "Which replacement filter SKU does KIT-A71 use?": "FLT-230",
    "What is the annual price of the Atlas pilot in euros?": "",
    "When does the Atlas pilot launch?": DEMO_FACT,
}


class ModelHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path == "/v1/embeddings" and request["model"] == "smoke-embed":
            result = {"data": [
                {"embedding": [1, *(int(term in value.lower()) for term in TERMS)]} for value in request["input"]
            ]}
        elif self.path == "/v1/chat/completions" and request["model"] == "smoke-no-citations":
            result = {"choices": [{"message": {"content": "NO_ANSWER"}}]}
        elif self.path == "/v1/chat/completions" and request["model"] == "smoke-chat":
            messages = request["messages"]
            if len(messages) == 1:
                assert messages[0]["role"] == "user" and "READY" in messages[0]["content"]
                content = "READY"
            else:
                context = json.loads(messages[1]["content"])
                fact = EVAL_FACTS.get(context["question"], FACT)
                content = "NO_ANSWER"
                if context["question"] in {MISSING_CODE_QUESTION, "Is CTL-401 covered?"}:
                    # Mimic a model that substitutes a similar part number despite the question.
                    content = f"{WRONG_WARRANTY} [1]"
                elif fact:
                    source = next(item["number"] for item in context["excerpts"] if fact in item["text"])
                    content = f"{fact} [{source}]"
            result = {"choices": [{"message": {"content": content}}]}
        else:
            self.send_error(404)
            return
        body = json.dumps(result).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@contextmanager
def compatible_api():
    with ThreadingHTTPServer(("127.0.0.1", 0), ModelHandler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/v1"
        finally:
            server.shutdown()
            thread.join()


def csrf(response):
    return re.search(r'name="csrf" value="([^"]+)"', response.raise_for_status().text)[1]


def wait_for_health(process, client):
    deadline = time.monotonic() + 40
    while process.poll() is None and time.monotonic() < deadline:
        try:
            if client.get("/health").json() == {"status": "ok"}:
                return
        except (httpx.RequestError, ValueError):
            pass
        time.sleep(0.2)
    raise RuntimeError("The packaged server did not start.")


def check_pilot(process, origin, config_path):
    with httpx.Client(base_url=origin, trust_env=False, follow_redirects=True) as admin:
        wait_for_health(process, admin)
        values = json.loads(config_path.read_text(encoding="utf-8"))
        assert values["CHAT_MODEL"] == "smoke-chat" and values["EMBEDDING_MODEL"] == "smoke-embed"
        assert len(values["ADMIN_PASSWORD"]) >= 16
        sign_in = admin.get("/")
        assert "Sign in" in sign_in.text
        assert admin.get("/static/style.css").is_success
        assert admin.post("/admin/check-connection", data={"csrf": csrf(sign_in)}).status_code == 403
        page = admin.post("/login", data={"password": values["ADMIN_PASSWORD"], "csrf": csrf(sign_in)})
        token = csrf(page)
        assert admin.post("/admin/check-connection", data={"csrf": "wrong"}).status_code == 403
        checks = admin.post("/admin/check-connection", data={"csrf": token}).raise_for_status().json()
        assert checks["chat"]["ok"] and checks["embeddings"]["ok"], checks
        for _ in range(2):
            admin.post("/admin/demo", data={"csrf": token}).raise_for_status()
        admin.post("/admin/upload", data={"csrf": token}, files=[
            ("files", ("Handbook.md", f"# Approvals\n\n{FACT}\n", "text/markdown")),
            ("files", ("Catalog.md", f"# CTL-401\n{WARRANTY}\n\n# CTL-410\n{WRONG_WARRANTY}\n\n"
                                   "# CTL-9990\nCTL-9990 is a spare part.\n", "text/markdown")),
        ]).raise_for_status()
        for _ in range(150):
            state = admin.get("/admin/status").raise_for_status().json()
            if not state["pending"]:
                break
            time.sleep(0.1)
        assert state["documents"].count('data-status="ready"') == 4, state
        assert "Try the sample question" in state["demo"]
        preview = admin.get("/chat?preview=true&demo=true").raise_for_status()
        assert ">When does the Atlas pilot launch?</textarea>" in preview.text
        assert 'id="download-chat"' in preview.text and "Download Markdown" in preview.text
        invite = admin.post("/admin/invites", data={
            "csrf": token, "lifetime": 24, "question_limit": 10,
        }).raise_for_status().json()

    question = "What is the handbook's approval code?"
    with httpx.Client(base_url=origin, trust_env=False, follow_redirects=True) as guest:
        chat = guest.get(invite["url"]).raise_for_status()
        assert chat.url.path == "/chat" and 'id="download-chat"' in chat.text
        assert 'downloadTranscript' in guest.get("/static/chat.js").raise_for_status().text
        answer = guest.post("/chat/question", json={"question": question}).raise_for_status().json()
        assert answer["answer"] == FACT and answer["remaining"] == 9, answer
        source, = answer["citations"]
        assert source["name"] == "Handbook.md" and source["section"] == "Approvals", source
        assert "MAPLE-942" in guest.get(f'/source/{source["id"]}').raise_for_status().text

        demo_question = "When does the Atlas pilot launch?"
        answer = guest.post("/chat/question", json={"question": demo_question}).raise_for_status().json()
        assert answer["answer"] == DEMO_FACT and answer["remaining"] == 8, answer
        demo, = answer["citations"]
        assert demo["page"] == 2 and demo["kind"] == "pdf", demo
        pdf = guest.get(f'/source/{demo["id"]}/page.pdf').raise_for_status()
        assert pdf.headers["content-type"] == "application/pdf" and pdf.content.startswith(b"%PDF-")

        answer = guest.post("/chat/question", json={"question": KNOWN_CODE_QUESTION}).raise_for_status().json()
        assert answer["answer"] == WARRANTY and answer["remaining"] == 7, answer
        warranty, = answer["citations"]
        assert warranty["section"] == "CTL-401", warranty

        for remaining, code_question in zip((6, 5), ("Is CTL-401 covered?", MISSING_CODE_QUESTION)):
            answer = guest.post("/chat/question", json={"question": code_question}).raise_for_status().json()
            assert answer == {"answer": None, "citations": [], "remaining": remaining}, answer

        headers = {"Accept": "application/json, text/event-stream", "MCP-Protocol-Version": "2025-11-25"}
        search = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
            "name": "search", "arguments": {"query": question},
        }}
        assert guest.post("/mcp", headers=headers, json=search).status_code == 401
        headers["Authorization"] = f"Bearer {TOKEN}"
        result = guest.post("/mcp", headers=headers, json=search).raise_for_status().json()["result"]
        hit = next(hit for hit in result["structuredContent"]["results"] if hit["id"] == source["id"])
        fetch = {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {
            "name": "fetch", "arguments": {"id": hit["id"]},
        }}
        result = guest.post("/mcp", headers=headers, json=fetch).raise_for_status().json()["result"]
        assert FACT in result["structuredContent"]["text"], result
        search["params"]["arguments"]["query"] = KNOWN_CODE_QUESTION
        result = guest.post("/mcp", headers=headers, json=search).raise_for_status().json()["result"]
        hit, = result["structuredContent"]["results"]
        assert hit["id"] == warranty["id"], hit
        search["params"]["arguments"]["query"] = "Compare CTL-401 with CTL-410"
        result = guest.post("/mcp", headers=headers, json=search).raise_for_status().json()["result"]
        titles = {item["title"].partition(" — ")[2] for item in result["structuredContent"]["results"]}
        assert titles == {"CTL-401", "CTL-410"}, titles
        search["params"]["arguments"]["query"] = MISSING_CODE_QUESTION
        result = guest.post("/mcp", headers=headers, json=search).raise_for_status().json()["result"]
        assert result["structuredContent"]["results"] == [], result


def verify(executable):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    origin = f"http://127.0.0.1:{port}"
    with compatible_api() as upstream, TemporaryDirectory(prefix="pilot-rag-smoke-") as directory:
        data_dir = Path(directory)
        env = {key: value for key, value in os.environ.items() if not key.startswith(
            ("ADMIN_PASSWORD", "OPENAI_", "CHAT_", "EMBEDDING_", "PILOT_MCP_", "RAILWAY_")
        ) and key != "DATA_DIR"}
        env.update(HOST="127.0.0.1", PORT=str(port), PUBLIC_BASE_URL=origin, PILOT_MCP_TOKEN=TOKEN, NO_PROXY="127.0.0.1",
                   PILOT_DROP_PRIVILEGES="0")
        log_path = data_dir / "server.log"
        config_path = executable.parent / CONFIG_NAME
        try:
            with log_path.open("wb") as log:
                process = subprocess.Popen([str(executable), "setup"], cwd=data_dir, env=env,
                                           stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.PIPE)
                try:
                    process.stdin.write(f"{upstream}\nsmoke-chat\n\n\nsmoke-embed\n".encode())
                    process.stdin.close()
                    check_pilot(process, origin, config_path)
                finally:
                    if process.poll() is None:
                        process.terminate()
                    process.wait(timeout=10)
            saved = config_path.read_bytes()
            result = subprocess.run([str(executable), "evaluate", "--json"], cwd=data_dir, env=env,
                                    capture_output=True, text=True, timeout=60)
            assert result.returncode == 0, (result.stderr, result.stdout)
            evaluation = json.loads(result.stdout)
            metrics = evaluation["metrics"]
            assert metrics["answers_with_correct_citations"] == 6 and metrics["correct_refusals"] == 2, metrics
            assert metrics["identifier_exact_hit_at_1"] == 3, metrics
            code_cases = [case for case in evaluation["cases"] if case["identifier"] and case["expected_source"]]
            assert len(code_cases) == 3 and all(case["retrieval_rank"] == 1 for case in code_cases), code_cases
            negative = subprocess.run([str(executable), "evaluate", "--json"], cwd=data_dir,
                                      env=dict(env, CHAT_MODEL="smoke-no-citations"),
                                      capture_output=True, text=True, timeout=60)
            assert negative.returncode == 1, (negative.stderr, negative.stdout)
            assert json.loads(negative.stdout)["metrics"]["answers_with_correct_citations"] == 0
            assert config_path.read_bytes() == saved
        except Exception:
            print(log_path.read_text(errors="replace"), flush=True)
            raise
