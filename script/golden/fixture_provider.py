"""Serve one deterministic OpenAI reply over TLS alongside the real gateway."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import runpy
import ssl
import threading


class Provider(BaseHTTPRequestHandler):
    def do_POST(self):
        if (self.path != "/openai/v1/chat/completions"
                or self.headers.get("Authorization") != "Bearer golden-fixture"):
            self.send_error(403)
            return
        length = self.headers.get("Content-Length")
        if length is None:
            self.send_error(411)
            return
        request = json.loads(self.rfile.read(int(length)))
        data = json.dumps({
            "id": "echo42-fixture",
            "object": "chat.completion",
            "model": request["model"],
            "choices": [{"index": 0, "message": {"role": "assistant", "content": self.server.answer},
                         "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120},
        }).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


if __name__ == "__main__":
    with ThreadingHTTPServer(("127.0.0.1", 8443), Provider) as server:
        server.answer = Path("/app/fixture-answer").read_text().strip()
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain("/app/verify-cert.pem", "/app/verify-key.pem")
        server.socket = tls.wrap_socket(server.socket, server_side=True)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            runpy.run_path("/app/gateway.py", run_name="__main__")
        finally:
            server.shutdown()
            thread.join()
