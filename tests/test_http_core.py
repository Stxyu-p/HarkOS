"""Unit tests for the stdlib HTTP core types (hark.http): Request/Response/HttpError.

No server, no third-party packages: everything here runs on the bare stdlib.
"""

from __future__ import annotations

import ast
import asyncio
import inspect
import json
import sys
from pathlib import Path

import pytest

from hark.http import HttpError, Request, Response, json_response

ROOT = Path(__file__).resolve().parent.parent


def make_request(**kwargs) -> Request:
    kwargs.setdefault("method", "get")
    kwargs.setdefault("path", "/api/ping?since=5&since=9&label=a%20b&empty=")
    kwargs.setdefault(
        "headers",
        {"X-Hark-UI-Token": "tok123", "Cookie": 'hark_ui_session="s1"; theme=dark'},
    )
    kwargs.setdefault("client_host", "127.0.0.1")
    return Request(**kwargs)


# ---------------------------------------------------------------- Request: method/path/query


def test_method_is_uppercased():
    assert make_request().method == "GET"


def test_path_strips_query_string_and_query_is_first_value_wins():
    req = make_request()
    assert req.path == "/api/ping"
    # parse_qs(..., keep_blank_values=True): repeated key -> first value;
    # blank values kept (FastAPI/Starlette parity); %XX decoded.
    assert req.query == {"since": "5", "label": "a b", "empty": ""}


def test_explicit_query_string_wins_over_path_query():
    req = make_request(query_string="since=9")
    assert req.path == "/api/ping"
    assert req.query == {"since": "9"}
    assert req.query_string == "since=9"


def test_query_dict_input_is_used_as_is():
    req = Request(path="/x", query={"a": "1"})
    assert req.query == {"a": "1"}


def test_bare_request_has_safe_defaults():
    req = Request()
    assert req.method == "GET"
    assert req.path == "/"
    assert req.query == {}
    assert req.cookies == {}
    assert req.body == b""
    assert req.client.host == ""
    assert req.url.scheme == "http"


# ---------------------------------------------------------------- Request: headers/cookies


def test_headers_get_is_case_insensitive():
    req = make_request()
    assert req.headers.get("x-hark-ui-token") == "tok123"
    assert req.headers.get("X-HARK-UI-TOKEN") == "tok123"
    assert req.headers.get("missing") is None
    assert req.headers.get("missing", "fallback") == "fallback"


def test_headers_accept_pair_iterable_and_message_like():
    req = Request(headers=[("X-One", "1"), ("x-one", "2")])
    assert req.headers.get("X-ONE") == "1"  # first occurrence wins

    class FakeMessage:  # email.message.Message-shaped: .items() of pairs
        def items(self):
            return [("Authorization", "Bearer k")]

    req2 = Request(headers=FakeMessage())
    assert req2.headers.get("authorization") == "Bearer k"


def test_cookies_parsed_from_cookie_header():
    req = make_request()
    assert req.cookies.get("hark_ui_session") == "s1"
    assert req.cookies.get("theme") == "dark"
    assert req.cookies.get("absent") is None


def test_cookies_dict_input_wins_over_header():
    req = Request(headers={"Cookie": "a=from-header"}, cookies={"a": "from-dict"})
    assert req.cookies == {"a": "from-dict"}


def test_bad_cookie_header_yields_empty_dict_never_raises():
    # Control characters make SimpleCookie raise CookieError; junk must not.
    for bad in ('x="a\nb"', ";;;", '"\x00"', ""):
        req = Request(headers={"Cookie": bad})
        assert req.cookies == {}


# ---------------------------------------------------------------- Request: client/url


def test_client_host_from_constructor():
    assert make_request().client.host == "127.0.0.1"


def test_client_object_passthrough():
    class Addr:
        host = "10.0.0.7"
        port = 4242

    req = Request(client=Addr())
    assert req.client.host == "10.0.0.7"


def test_url_scheme_parsed_from_absolute_url():
    req = Request(url="https://127.0.0.1:8765/api/x?y=1")
    assert req.url.scheme == "https"


def test_url_scheme_defaults_to_http_and_explicit_scheme_wins():
    assert Request(path="/x").url.scheme == "http"
    assert Request(path="/x", url="https://h/x", scheme="http").url.scheme == "http"
    assert Request(path="/x", scheme="https").url.scheme == "https"


def test_url_object_passthrough():
    class FakeURL:
        scheme = "https"

    req = Request(url=FakeURL())
    assert req.url.scheme == "https"


# ---------------------------------------------------------------- Request: body


def test_body_stored_as_bytes_and_str_encoded_utf8():
    assert Request(body=b'{"a": 1}').body == b'{"a": 1}'
    assert Request(body='{"a": 1}').body == b'{"a": 1}'


def test_body_json_parses_object():
    assert Request(body=b'{"a": 1}').body_json() == {"a": 1}


def test_body_json_returns_other_json_shapes_as_is():
    # Shape checks (object vs list vs scalar) are the Router's job (Task 2);
    # the core just parses.
    assert Request(body=b"[1, 2]").body_json() == [1, 2]
    assert Request(body=b'"hi"').body_json() == "hi"
    assert Request(body=b"42").body_json() == 42


def test_body_json_empty_body_is_none_sentinel():
    assert Request(body=b"").body_json() is None
    assert Request(body=b"  \n\t").body_json() is None


def test_body_json_invalid_json_raises_value_error():
    with pytest.raises(ValueError):
        Request(body=b"{not json").body_json()


def test_body_json_undecodable_bytes_raises_value_error():
    with pytest.raises(ValueError):
        Request(body=b"\xff\xfe{}").body_json()


def test_body_json_accepts_bom_prefixed_body():
    assert Request(body=b'\xef\xbb\xbf{"a": 1}').body_json() == {"a": 1}


# ---------------------------------------------------------------- Request: is_disconnected


def test_is_disconnected_is_async_and_false_for_now():
    req = make_request()
    assert inspect.iscoroutinefunction(req.is_disconnected)
    assert asyncio.run(req.is_disconnected()) is False


# ---------------------------------------------------------------- HttpError


def test_http_error_positional_args():
    err = HttpError(403, "A verified HARK UI session is required.")
    assert err.status_code == 403
    assert err.detail == "A verified HARK UI session is required."
    assert "403" in str(err)
    assert "verified" in str(err)


def test_http_error_keyword_args_and_default_detail():
    err = HttpError(status_code=404, detail="gone")
    assert (err.status_code, err.detail) == (404, "gone")
    assert HttpError(500).detail == ""


def test_http_error_is_exception_and_carries_headers():
    err = HttpError(429, "slow down", headers={"Retry-After": "1"})
    with pytest.raises(HttpError):
        raise err
    assert err.headers.get("retry-after") == "1"


# ---------------------------------------------------------------- Response


def test_response_defaults():
    resp = Response()
    assert resp.status_code == 200
    assert resp.status == 200
    assert resp.body == b""


def test_response_str_body_is_utf8_encoded_with_media_type():
    resp = Response(body="héllo", media_type="text/plain; charset=utf-8")
    assert resp.body == "héllo".encode("utf-8")
    assert resp.headers.get("Content-Type") == "text/plain; charset=utf-8"


def test_response_bytes_body_passthrough():
    resp = Response(status=204, body=b"\x00\x01")
    assert resp.status_code == 204
    assert resp.body == b"\x00\x01"


def test_response_dict_body_becomes_json():
    resp = Response(body={"a": 1})
    assert json.loads(resp.body) == {"a": 1}
    assert resp.headers.get("content-type") == "application/json"


def test_response_explicit_media_type_wins_over_dict_default():
    resp = Response(body={"a": 1}, media_type="application/problem+json")
    assert resp.headers.get("Content-Type") == "application/problem+json"
    assert json.loads(resp.body) == {"a": 1}


def test_response_explicit_header_wins_over_media_type():
    resp = Response(
        body="x", media_type="application/json", headers={"Content-Type": "text/plain"}
    )
    assert resp.headers.get("content-type") == "text/plain"


def test_response_headers_case_insensitive_get():
    resp = Response(body=b"", headers={"X-Request-Id": "r1"})
    assert resp.headers.get("x-request-id") == "r1"
    assert resp.headers.get("absent", "d") == "d"


def test_json_response_helper():
    resp = json_response({"a": 1})
    assert resp.status_code == 200
    assert resp.headers.get("Content-Type") == "application/json"
    assert json.loads(resp.body) == {"a": 1}


def test_json_response_status_override():
    resp = json_response({"detail": "nope"}, status=403)
    assert resp.status_code == 403
    assert json.loads(resp.body) == {"detail": "nope"}


# ---------------------------------------------------------------- package surface / zero-dep


def test_package_exports_core_names():
    import hark.http as http_pkg

    for name in ("Request", "Response", "HttpError", "json_response"):
        assert name in http_pkg.__all__
        assert getattr(http_pkg, name) is not None


def test_http_package_imports_stdlib_only():
    banned = {"fastapi", "starlette", "uvicorn", "pydantic", "httpx"}
    stdlib = sys.stdlib_module_names
    for path in sorted((ROOT / "hark" / "http").glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported = [alias.name.split(".")[0] for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                if node.level:  # relative import inside the package: fine
                    continue
                imported = [(node.module or "").split(".")[0]]
            else:
                continue
            for mod in imported:
                assert mod not in banned, f"{path.name} imports banned {mod!r}"
                assert mod in stdlib, f"{path.name} imports non-stdlib {mod!r}"
