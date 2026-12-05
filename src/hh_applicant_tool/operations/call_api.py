from __future__ import annotations

import argparse
import json
import sys
from typing import TYPE_CHECKING, Any

import requests

from ..api import ApiError
from ..tool import BaseNamespace, BaseOperation
from ..utils import json as jsonutils
from ..utils.logging import logger

if TYPE_CHECKING:
    from ..tool import HHApplicantTool

METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE"}
# У этих методов нет тела: параметры уходят в query string
QUERY_METHODS = {"GET", "DELETE"}


class Namespace(BaseNamespace):
    arg: list[str]
    json: bool


def split_method(arg: list[str]) -> tuple[str, str, list[str]]:
    """['POST', '/x', 'a=1'] -> ('POST', '/x', ['a=1']). Метод по умолчанию GET."""
    if arg[0].upper() in METHODS:
        method, *rest = arg
        method = method.upper()
    else:
        method, rest = "GET", arg
    if not rest:
        raise ValueError("Не указан endpoint")
    endpoint, *params = rest
    return method, endpoint, params


def parse_value(raw: str) -> Any:
    """Число, true/null, объект и т.п. разбираются как JSON, остальное строка."""
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return raw


def parse_pairs(params: list[str], *, typed: bool) -> dict[str, Any]:
    body: dict[str, Any] = {}
    for param in params:
        key, _, value = param.partition("=")
        if typed:
            body[key] = parse_value(value)
        else:
            # API принимает повторяющиеся ключи (фильтры),
            # а не значения через запятую
            body.setdefault(key, []).append(value)
    return body


def build_request_kwargs(
    method: str, params: list[str], force_json: bool
) -> dict[str, Any]:
    """Раскладывает параметры CLI по params / data / json для ApiClient.request."""
    if not params:
        return {}

    is_json_object = params[0].lstrip().startswith("{")
    if is_json_object:
        if len(params) > 1:
            raise ValueError(
                "JSON должен быть единственным аргументом после endpoint!"
            )
        body = json.loads(params[0])
    else:
        body = parse_pairs(params, typed=force_json)

    if method in QUERY_METHODS:
        return {"params": body}
    if is_json_object or force_json:
        return {"json": body}
    return {"data": body}


class Operation(BaseOperation):
    """Вызвать произвольный метод API <https://github.com/hhru/api>."""

    __aliases__ = ("api",)

    def setup_parser(self, parser: argparse.ArgumentParser) -> None:
        parser.add_argument(
            "arg",
            nargs="+",
            help=(
                "Метод, путь до эндпоинта API и параметры."
                " Метод можно опустить, тогда будет использоваться GET."
                " Параметры можно передать в виде ключ='значение', при чем значения не нужно кодировать,"
                " либо в виде объекта JSON аргументом сразу после пути."
            ),
        )
        parser.add_argument(
            "--json",
            "-j",
            action="store_true",
            help="Принудительно отправить запрос телом в JSON и content-type application/json",
        )

    def run(self, tool: HHApplicantTool, args: Namespace) -> int | None:
        try:
            method, endpoint, params = split_method(args.arg)
            kwargs = build_request_kwargs(method, params, args.json)
        except ValueError as ex:  # JSONDecodeError тоже ValueError
            logger.error("%s", ex)
            return 2

        logger.debug("%s %s %r", method, endpoint, kwargs)

        try:
            result = tool.api_client.request(method, endpoint, **kwargs)
        except ApiError as ex:
            logger.debug(ex)
            jsonutils.dump(getattr(ex, "data", {"error": str(ex)}), sys.stderr)
            return 1
        except requests.RequestException as ex:
            logger.error("%s", ex)
            return 1

        print(jsonutils.dumps(result))
        return 0
