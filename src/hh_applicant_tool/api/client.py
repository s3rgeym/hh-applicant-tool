from __future__ import annotations

import dataclasses
import time
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass, field
from functools import cached_property
from threading import Lock
from typing import Any, Callable, Literal
from urllib.parse import parse_qsl, urlencode, urljoin

import requests

from ..utils.helpers import get_proxies_dict
from ..utils.logging import logger
from . import errors
from .datatypes import AccessToken

__all__ = ("ApiClient", "OAuthClient")

HH_API_URL = "https://api.hh.ru"
HH_OAUTH_URL = "https://hh.ru/oauth/"
DEFAULT_DELAY = 0.345
# После того как я отправил ожидание перед отправкой текста капчи на сервер,
# если она не была введена вручную, эта настройка ни на что не влияет,
# она разве что симулирует задержку перед редиректом через JS, когда капча
# была успешно решена
DEFAULT_CAPTCHA_COOLDOWN = 0.0
MAX_RETRIES = 3
# Это, считай, костыль ради хуии, потому как тот может бесконечно херню вместо распознанного текста слать
MAX_CAPTCHA_ATTEMPTS = 5

AllowedMethods = Literal[
    "GET",
    "POST",
    "PUT",
    "DELETE",
    "get",
    "post",
    "put",
    "delete",
]


# Thread-safe
@dataclass
class BaseClient:
    base_url: str
    _: dataclasses.KW_ONLY
    delay: float | None = None
    max_retries: int | None = None
    session: requests.Session | None = None
    user_agent: str | None = None
    proxy_url: str | None = None

    _previous_request_time: float = field(default=0.0, init=False)
    _lock: Lock = field(default_factory=Lock, init=False, compare=False, repr=False)

    def __post_init__(self) -> None:
        self.delay = self.delay or DEFAULT_DELAY
        self.max_retries = self.max_retries or MAX_RETRIES
        self.user_agent = self.user_agent
        class_name = self.__class__.__name__
        logger.debug(f"{class_name} User-Agent: {self.user_agent}")

        if not self.session:
            logger.debug(f"create new session for {class_name}")
            self.session = requests.session()

    def _default_headers(self) -> dict[str, str]:
        return {
            "Accept": "application/json",
            "X-Force-App-Access": "true",  # Из исходников офиц приложения
            "X-HH-App-Active": "true",
        } | ({"User-Agent": self.user_agent} if self.user_agent else {})

    def _wait_for_delay(self, delay: float | None = None) -> None:
        """Выдерживает паузу между запросами.

        На серваке какая-то анти-DDOS система, поэтому между запросами
        должно пройти не меньше `delay` секунд (по умолчанию self.delay).
        Вызывать нужно под self.lock, т.к. читается _previous_request_time.
        """
        wait = (
            (self.delay if delay is None else delay)
            - time.monotonic()
            + self._previous_request_time
        )
        if wait > 0:
            logger.debug("wait %.2fs before request", wait)
            time.sleep(wait)

    def request(
        self,
        method: AllowedMethods,
        endpoint: str,
        params: Mapping[str, object] | None = None,
        data: Mapping[str, object] | None = None,
        # Некоторые эндпоинты API принимают только json!
        json: Mapping[str, object] | None = None,
        delay: float | None = None,
    ) -> dict[str, Any]:
        method = method.upper()
        endpoint, _, query = endpoint.partition("?")

        # Объединяем параметры
        if query:
            merged = defaultdict(list)
            for k, v in (*parse_qsl(query), *(params or {}).items()):
                merged[k].extend(v if isinstance(v, (tuple, list)) else [v])
            params = dict(merged)

        url = self.resolve_url(endpoint)
        last_exc: Exception | None = None

        for attempt in range(1, self.max_retries + 1):
            with self._lock:
                self._wait_for_delay(delay)

                logger.debug(
                    f"({attempt}/{self.max_retries}) {method} {url}"
                    + (f"; {params=}" if params else "")
                    + (f"; {data=}" if data else "")
                    + (f"; {json=}" if json else "")
                )

                try:
                    # Заголовки собираются на каждой попытке, чтобы
                    # подхватывать обновлённый access token.
                    response = self.session.request(
                        method,
                        url,
                        params=params,
                        data=data,
                        json=json,
                        headers=self._default_headers(),
                        proxies=get_proxies_dict(self.proxy_url),
                        allow_redirects=False,
                    )
                except (requests.ConnectionError, requests.Timeout) as ex:
                    logger.warning(
                        "(%d/%d) connection error: %s %s: %s",
                        attempt,
                        self.max_retries,
                        method,
                        url,
                        ex,
                    )
                    last_exc = ex
                    continue
                finally:
                    self._previous_request_time = time.monotonic()

                logger.debug("%s %s %d", method, url, response.status_code)

                # У этих лошков сервер не отдает Content-Length, а кривое API
                # отдает пустые ответы, например, при отклике на вакансии,
                # и мы не можем узнать содержит ли ответ тело
                # 'Server': 'ddos-guard'
                # ...
                # 'Transfer-Encoding': 'chunked'
                try:
                    rv = response.json() if response.text else {}
                except ValueError as ex:  # включая JSONDecodeError
                    raise errors.BadResponse(
                        f"Can't decode JSON: {method} {url} ({response.status_code})"
                    ) from ex

            errors.ApiError.raise_for_status(response, rv)
            return rv

        # Все попытки закончились ошибками соединения
        assert last_exc is not None
        raise last_exc

    def get(
        self,
        endpoint: str,
        params: Mapping[str, object] | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        return self.request("GET", endpoint, params, **kwargs)

    def post(
        self,
        endpoint: str,
        data: Mapping[str, object] | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        return self.request("POST", endpoint, data=data, **kwargs)

    def put(
        self,
        endpoint: str,
        data: Mapping[str, object] | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        return self.request("PUT", endpoint, data=data, **kwargs)

    def delete(
        self,
        endpoint: str,
        params: Mapping[str, object] | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        return self.request("DELETE", endpoint, params, **kwargs)

    def resolve_url(self, url: str) -> str:
        return urljoin(self.base_url, url.lstrip("/"))


@dataclass
class OAuthClient(BaseClient):
    client_id: str
    client_secret: str
    _: dataclasses.KW_ONLY
    base_url: str = HH_OAUTH_URL
    state: str = ""
    scope: str = ""
    redirect_uri: str = ""

    def authorize_url(
        self,
        **kwargs: Any,
    ) -> str:
        params = dict(
            client_id=self.client_id,
            redirect_uri=self.redirect_uri,
            response_type="code",
            scope=self.scope,
            state=self.state,
            **kwargs,
        )
        query = urlencode(
            {k: v for k, v in params.items() if v is not None and v != ""}
        )
        return self.resolve_url(f"/authorize?{query}")

    def request_access_token(
        self, endpoint: str, params: Mapping[str, object] | None = None, **kw: Any
    ) -> AccessToken:
        tok = self.post(endpoint, params, **kw)
        return {
            "access_token": tok.get("access_token"),
            "refresh_token": tok.get("refresh_token"),
            "access_expires_at": int(time.time()) + tok.pop("expires_in", 0),
        }

    def authenticate(self, code: str) -> AccessToken:
        params = {
            "client_id": self.client_id,
            "client_secret": self.client_secret,
            "code": code,
            "grant_type": "authorization_code",
        }
        return self.request_access_token("/token", params)

    def refresh_access_token(self, refresh_token: str) -> AccessToken:
        # refresh_token можно использовать только один раз и только по
        # истечению срока действия access_token.
        return self.request_access_token(
            "/token",
            grant_type="refresh_token",
            refresh_token=refresh_token,
        )


@dataclass
class ApiClient(BaseClient):
    # Например, для просмотра информации о компании токен не нужен
    access_token: str | None = None
    refresh_token: str | None = None
    access_expires_at: int = 0
    _: dataclasses.KW_ONLY
    client_id: str | None = None
    client_secret: str | None = None
    base_url: str = HH_API_URL
    captcha_handler: Callable[[str], bool] | None = None
    captcha_cooldown: float | None = None
    max_captcha_attempts: int | None = None
    on_token_change: Callable[[str], None] | None = None

    _captcha_lock: Lock = field(
        default_factory=Lock, init=False, compare=False, repr=False
    )
    _refresh_lock: Lock = field(
        default_factory=Lock, init=False, compare=False, repr=False
    )

    def __post_init__(self) -> None:
        self.captcha_cooldown = self.captcha_cooldown or DEFAULT_CAPTCHA_COOLDOWN
        self.max_captcha_attempts = self.max_captcha_attempts or MAX_CAPTCHA_ATTEMPTS
        return super().__post_init__()

    @property
    def is_access_expired(self) -> bool:
        return time.time() >= (self.access_expires_at or 0)

    @cached_property
    def oauth_client(self) -> OAuthClient:
        return OAuthClient(
            client_id=self.client_id,
            client_secret=self.client_secret,
            user_agent=self.user_agent,
            proxy_url=self.proxy_url,
            session=self.session,
        )

    def _default_headers(
        self,
    ) -> dict[str, str]:
        headers = super()._default_headers()
        if not self.access_token:
            return headers
        # Чит на бессмертие
        # headers.update({"X-Force-App-Access": "true"})
        # Это очень интересно, что access token'ы начинаются с USER, т.е. API может содержать какую-то уязвимость, связанную с этим
        assert self.access_token.startswith("USER")
        return headers | {"Authorization": f"Bearer {self.access_token}"}

    def request(
        self,
        method: AllowedMethods,
        endpoint: str,
        params: Mapping[str, object] | None = None,
        data: Mapping[str, object] | None = None,
        json: Mapping[str, object] | None = None,
        delay: float | None = None,
        *,
        captcha_cooldown: float | None = None,
        max_captcha_attempts: int | None = None,
    ) -> dict[str, Any]:
        captcha_cooldown = captcha_cooldown or self.captcha_cooldown
        max_captcha_attempts = max_captcha_attempts or self.max_captcha_attempts
        refreshed = False

        while True:
            used_token = self.access_token  # с каким токеном уходит запрос
            try:
                return super().request(
                    method,
                    endpoint,
                    params,
                    data,
                    json,
                    delay,
                )

            # Глобальный перехват ошибок капчи
            except errors.CaptchaRequired as ex:
                if not self.captcha_handler:
                    raise
                accepted = False
                # Одновременно капчу несколько потоков решать не должны
                with self._captcha_lock:
                    for attempt in range(1, max_captcha_attempts + 1):
                        logger.debug(
                            f"({attempt}/{max_captcha_attempts}) handle captcha: {ex.captcha_url}"
                        )
                        if self.captcha_handler(ex.captcha_url):
                            logger.info("captcha accepted!")
                            accepted = True
                            break
                    if accepted and captcha_cooldown > 0:
                        logger.debug(f"captcha cooldown: {captcha_cooldown}")
                        time.sleep(captcha_cooldown)
                if not accepted:
                    raise
                continue

            except errors.Forbidden:
                with self._refresh_lock:
                    # Пока ждали лок, токен уже обновил другой поток:
                    # просто повторяем запрос с новым токеном
                    if self.access_token != used_token:
                        refreshed = True
                        continue
                    if (
                        refreshed
                        or not self.refresh_token
                        or not self.is_access_expired
                    ):
                        raise
                    # Может кинуть 400 или 403, если refresh_token недействителен
                    try:
                        self.refresh_access_token()
                    except (errors.BadRequest, errors.Forbidden):
                        self.reset_tokens()
                        raise
                    refreshed = True

    def reset_tokens(self) -> None:
        self.access_token = None
        self.refresh_token = None
        self.access_expires_at = 0
        if self.on_token_change:
            self.on_token_change(self.get_access_token())

    def handle_access_token(self, token: AccessToken) -> None:
        for k, v in token.items():
            if k in ["access_token", "refresh_token", "access_expires_at"]:
                setattr(self, k, v)
        if self.on_token_change:
            self.on_token_change(self.get_access_token())

    def refresh_access_token(self) -> None:
        if not self.refresh_token:
            raise ValueError("Refresh token required.")
        token = self.oauth_client.refresh_access_token(self.refresh_token)
        self.handle_access_token(token)

    def get_access_token(self) -> AccessToken:
        return {
            "access_token": self.access_token,
            "refresh_token": self.refresh_token,
            "access_expires_at": self.access_expires_at,
        }
