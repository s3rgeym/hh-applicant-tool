"""Локальный OCR капчи через отдельный HTTP-сервис.

Зачем: vision-модель для пары картинок в день — это несколько гигабайт
видеопамяти и секунды на ответ. Маленький специализированный распознаватель
читает капчу hh за десятые доли секунды на процессоре и не занимает GPU.

Сервис отдельный (см. раздел «Капча» в README). Клиенту нужен один запрос:

    POST /solve   {"image": "<base64 png>"} -> {"text": "...", "confidence": 0.99}

Зависимостей нет: только стандартная библиотека.
"""

from __future__ import annotations

import base64
import json
import logging
import urllib.error
import urllib.request
from dataclasses import dataclass

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT = 10.0
DEFAULT_MIN_CONFIDENCE = 0.97


@dataclass
class LocalAnswer:
    text: str
    confidence: float
    elapsed_ms: int = 0


class LocalCaptchaClient:
    """Клиент сервиса распознавания капчи."""

    def __init__(self, url: str, *, timeout: float = DEFAULT_TIMEOUT,
                 min_confidence: float = DEFAULT_MIN_CONFIDENCE):
        self.url = url.rstrip('/')
        self.timeout = timeout
        self.min_confidence = min_confidence

    def _post(self, path: str, payload: dict) -> dict:
        req = urllib.request.Request(
            f'{self.url}{path}', data=json.dumps(payload).encode(),
            headers={'Content-Type': 'application/json'})
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            return json.loads(resp.read().decode('utf-8'))

    def solve(self, image: bytes) -> LocalAnswer | None:
        """Распознаёт капчу. None — сервис недоступен или ответ пустой."""
        try:
            data = self._post('/solve', {'image': base64.b64encode(image).decode()})
        except (urllib.error.URLError, OSError, ValueError) as exc:
            logger.warning('Локальный OCR капчи недоступен: %s', exc)
            return None
        text = (data.get('text_fixed') or data.get('text') or '').strip()
        if not text:
            return None
        return LocalAnswer(
            text=text,
            confidence=float(data.get('confidence') or 0.0),
            elapsed_ms=int(data.get('ms') or 0),
        )
