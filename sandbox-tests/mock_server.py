"""Mock OpenAI-compatible server capturing request bodies for injection tests."""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

CAPTURE_DIR = Path(__file__).parent / "captures"
CAPTURE_DIR.mkdir(exist_ok=True)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(length).decode("utf-8", "replace")
        n = len(list(CAPTURE_DIR.glob("req-*.json"))) + 1
        (CAPTURE_DIR / f"req-{n:03d}.json").write_text(body, encoding="utf-8")
        # Minimal SSE stream: one text chunk then done.
        payload = (
            'data: {"choices":[{"delta":{"content":"ok"}}]}\n\n'
            "data: [DONE]\n\n"
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


def serve(port=8899):
    server = HTTPServer(("127.0.0.1", port), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server


if __name__ == "__main__":
    s = serve()
    print(f"mock server on 127.0.0.1:8899, captures -> {CAPTURE_DIR}")
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        s.shutdown()
