"""Run the real custom-endpoint wecom-cli against a loopback-only teaching fixture."""

import json
import os
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import subprocess
import tempfile
import threading


class Gateway(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        payload = json.loads(body["payload"]) if "payload" in body else body
        authorized = self.headers.get("Authorization") == "Bearer lab-only"
        self.server.calls.append(self.path)
        print(f"  POST {self.path} | payload={payload} | 测试令牌={authorized}")
        if self.path == "/service/discovery" and not payload:
            result = {"items": [{"name": "doc", "description": "Training documents"}]}
        elif self.path == "/service/discovery" and payload == {"service": "doc"}:
            result = {
                "description": "Training documents",
                "base_url": self.server.origin,
                "schemas": {
                    "ReadReq": {"type": "object", "properties": {"docid": {"type": "string"}}},
                    "ReadRes": {"type": "object"},
                },
                "methods": {},
                "resources": {"contents": {"resources": {}, "methods": {"get": {
                    "path": "/lab/read", "http_method": "POST", "description": "Read a fixture",
                    "request": {"$ref": "ReadReq"}, "response": {"$ref": "ReadRes"},
                }}}},
            }
        elif self.path == "/lab/read" and authorized and payload == {"docid": "demo"}:
            result = {"name": "项目周报", "content": "本周完成接口验收。", "version": 3}
        elif self.path == "/lab/read":
            result = None
        else:
            self.send_error(404)
            return
        envelope = {"errcode": 890001, "errmsg": "lab: access denied"} if result is None else {
            "errcode": 0, "errmsg": "ok",
            "results_json": json.dumps({"result": json.dumps(result)}),
        }
        encoded = json.dumps(envelope).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)


def main():
    binary = Path(__file__).resolve().parents[1] / "wecom-cli/target/debug/wecom-cli"
    with tempfile.TemporaryDirectory() as home, HTTPServer(("127.0.0.1", 0), Gateway) as server:
        server.origin = f"http://127.0.0.1:{server.server_port}"
        server.calls = []
        threading.Thread(target=server.serve_forever, daemon=True).start()
        env = {
            "PATH": os.defpath, "HOME": home, "WECOM_CLI_CONFIG_DIR": home,
            "WECOM_CLI_BASE_URL": server.origin, "NO_PROXY": "127.0.0.1",
            "HTTP_PROXY": "http://127.0.0.1:1", "HTTPS_PROXY": "http://127.0.0.1:1",
        }
        scenarios = [
            ("冷缓存", "demo", True, ["/service/discovery"] * 2 + ["/lab/read"], True),
            ("热缓存", "demo", True, ["/lab/read"], True),
            ("有令牌但模拟后台拒绝", "restricted", True, ["/lab/read"], False),
            ("无令牌", "demo", False, [], False),
        ]
        try:
            for title, docid, token, expected, success in scenarios:
                print(title, flush=True)
                server.calls.clear()
                args = [binary, "doc", "contents", "get", "--json", json.dumps({"docid": docid})]
                proc = subprocess.run(args, cwd=home, text=True, capture_output=True, timeout=15,
                                      env=env | ({"WECOM_CLI_ACCESS_TOKEN": "lab-only"} if token else {}))
                print(f"  exit={proc.returncode}", proc.stdout.strip(), proc.stderr.strip())
                if server.calls != expected or (proc.returncode == 0) != success:
                    raise RuntimeError("Unexpected trace. Build wecom-cli with --features custom-endpoint.")
                if success and json.loads(proc.stdout)["version"] != 3:
                    raise RuntimeError("Unexpected result version")
        finally:
            server.shutdown()


if __name__ == "__main__":
    main()
