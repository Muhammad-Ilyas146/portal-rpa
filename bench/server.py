"""Run the mock portal in a background thread (for tests and the benchmark)."""

import json
import socket
import threading
import time
import urllib.request

import uvicorn

from mock_portal.app import app

USERNAME, PASSWORD = "acme-billing", "correct-horse-battery"


class PortalServer:
    def __init__(self, port: int | None = None):
        if port is None:
            with socket.socket() as s:
                s.bind(("127.0.0.1", 0))
                port = s.getsockname()[1]
        self.url = f"http://127.0.0.1:{port}"
        self.server = uvicorn.Server(uvicorn.Config(app, port=port, log_level="warning"))
        self.thread = threading.Thread(target=self.server.run, daemon=True)

    def __enter__(self) -> "PortalServer":
        self.thread.start()
        for _ in range(100):
            if self.server.started:
                return self
            time.sleep(0.05)
        raise RuntimeError("portal did not start")

    def __exit__(self, *exc) -> None:
        self.server.should_exit = True
        self.thread.join(timeout=5)

    def reset(self, **faults) -> None:
        req = urllib.request.Request(
            f"{self.url}/__test__/reset",
            method="POST",
            data=json.dumps(faults).encode(),
            headers={"content-type": "application/json"},
        )
        urllib.request.urlopen(req).read()

    def submissions(self) -> list[dict]:
        with urllib.request.urlopen(f"{self.url}/__test__/submissions") as r:
            return json.loads(r.read())["submissions"]

    def stats(self) -> dict:
        with urllib.request.urlopen(f"{self.url}/__test__/submissions") as r:
            return json.loads(r.read())["stats"]
