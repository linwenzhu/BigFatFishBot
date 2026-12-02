"""Loopback OpenAI stub for fixture-only native client smoke tests."""

import argparse
import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

STUB = "D11 本地 Replyer 传输标记。"


def serve(port: int, output: Path) -> None:
    with output.open("x", encoding="utf-8") as log:

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                pass

            def do_POST(self):
                size = int(self.headers.get("Content-Length", "0"))
                if self.path != "/v1/chat/completions" or not 0 < size < 250_000:
                    self.send_error(400)
                    return
                body = json.loads(self.rfile.read(size))
                if body.get("model") != "deepseek-flash":
                    self.send_error(400, "Use the D11 fixture model")
                    return
                tools = {
                    tool["function"]["name"]
                    for tool in body.get("tools", [])
                    if tool.get("type") == "function"
                }
                reply = {"role": "assistant", "content": STUB}
                finish = "stop"
                if "reply" in tools:
                    reply["content"] = None
                    reply["tool_calls"] = [
                        {
                            "id": "d11-stub-reply",
                            "type": "function",
                            "function": {
                                "name": "reply",
                                "arguments": json.dumps({"chat_anlyze": "D11 synthetic fixture"}),
                            },
                        },
                    ]
                    finish = "tool_calls"
                elif body.get("response_format"):
                    reply["content"] = json.dumps({"reply": STUB}, ensure_ascii=False)
                log.write(json.dumps({"request": body, "reply": reply}, ensure_ascii=False) + "\n")
                log.flush()
                result = {
                    "id": "chatcmpl-d11-stub",
                    "object": "chat.completion",
                    "created": 0,
                    "model": "deepseek-flash",
                    "choices": [{"index": 0, "message": reply, "finish_reason": finish}],
                }
                content_type = "application/json"
                if body.get("stream"):
                    delta = reply.copy()
                    for index, call in enumerate(delta.get("tool_calls", [])):
                        call["index"] = index
                    chunk = result | {
                        "object": "chat.completion.chunk",
                        "choices": [{"index": 0, "delta": delta, "finish_reason": None}],
                    }
                    end = chunk | {
                        "choices": [{"index": 0, "delta": {}, "finish_reason": finish}],
                    }
                    wire = (
                        "".join(
                            f"data: {json.dumps(part, ensure_ascii=False)}\n\n"
                            for part in (chunk, end)
                        )
                        + "data: [DONE]\n\n"
                    )
                    content_type = "text/event-stream"
                else:
                    wire = json.dumps(result, ensure_ascii=False)
                encoded = wire.encode()
                self.send_response(200)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(encoded)))
                self.end_headers()
                self.wfile.write(encoded)

        with HTTPServer(("127.0.0.1", port), Handler) as server:
            server.serve_forever()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=18744)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    serve(args.port, args.output)
