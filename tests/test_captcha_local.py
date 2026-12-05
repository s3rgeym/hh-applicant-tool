"""Клиент локального OCR капчи: заглушка сервиса на localhost, без сети."""
from __future__ import annotations

import base64
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from hh_applicant_tool.captcha_local import LocalCaptchaClient

CALLS: list[tuple[str, dict]] = []
TEXT = 'крюки приучите'
CONFIDENCE = 0.99


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _send(self, payload: dict) -> None:
        body = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self._send({'ok': True})

    def do_POST(self):
        size = int(self.headers.get('Content-Length') or 0)
        body = json.loads(self.rfile.read(size) or b'{}')
        CALLS.append((self.path, body))
        self._send({'text': TEXT, 'confidence': CONFIDENCE,
                    'sha1': 'abc123', 'ms': 80})


@pytest.fixture()
def client():
    CALLS.clear()
    server = ThreadingHTTPServer(('127.0.0.1', 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f'http://127.0.0.1:{server.server_address[1]}'
    yield LocalCaptchaClient(url, min_confidence=0.97)
    server.shutdown()


def test_solve_sends_base64_and_parses_answer(client):
    answer = client.solve(b'\x89PNG')
    assert answer is not None
    assert answer.text == TEXT
    assert answer.confidence == pytest.approx(CONFIDENCE)
    path, payload = CALLS[0]
    assert path == '/solve'
    assert base64.b64decode(payload['image']) == b'\x89PNG'


def test_unreachable_service_returns_none():
    client = LocalCaptchaClient('http://127.0.0.1:1', timeout=0.5)
    assert client.solve(b'\x89PNG') is None
