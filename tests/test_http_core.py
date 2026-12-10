"""Unit tests for the stdlib HTTP core types (hark.http): Request/Response/HttpError.

No server, no third-party packages: everything here runs on the bare stdlib.
"""

from __future__ import annotations

import ast
import asyncio
import inspect
import json
import logging
import sys
from pathlib import Path
from typing import Optional

import pytest

from hark.http import HttpError, Request, Response, Router, json_response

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

    for name in ("Request", "Response", "HttpError", "Router", "json_response"):
        assert name in http_pkg.__all__
        assert getattr(http_pkg, name) is not None


def test_http_package_imports_stdlib_only():
    banned = {"fastapi", "starlette", "uvicorn", "pydantic", "httpx", "h11"}
    stdlib = sys.stdlib_module_names

    def imported_roots(tree):
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                yield from (alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                if node.level:  # relative import inside the package: fine
                    continue
                yield (node.module or "").split(".")[0]

    # (a) hark_api + hark_core + hark/http/** = ZERO fastapi-family imports
    # in ANY form (module-level or function-scope lazy). hark/http stays pure.
    zero_dep_paths = [ROOT / "hark_api.py", ROOT / "hark_core.py"]
    zero_dep_paths += sorted((ROOT / "hark" / "http").glob("*.py"))
    for path in zero_dep_paths:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for mod in imported_roots(tree):
            assert mod not in banned, f"{path.name} imports banned {mod!r}"

    # hark/http stays stdlib-only (existing rule: banned + non-stdlib rejected).
    for path in sorted((ROOT / "hark" / "http").glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for mod in imported_roots(tree):
            assert mod not in banned, f"{path.name} imports banned {mod!r}"
            assert mod in stdlib, f"{path.name} imports non-stdlib {mod!r}"

    # (b) hark_serve: NO module-level fastapi/starlette/uvicorn import
    # (AST: imports at module scope only; function-scope/lazy OK — the
    # HARK_HTTP_BACKEND=fastapi fallback imports inside create_app).
    serve_tree = ast.parse(
        (ROOT / "hark_serve.py").read_text(encoding="utf-8"),
        filename=str(ROOT / "hark_serve.py"),
    )
    serve_banned = {"fastapi", "starlette", "uvicorn"}
    for node in serve_tree.body:
        if isinstance(node, ast.Import):
            mods = [a.name.split(".")[0] for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            mods = [(node.module or "").split(".")[0]] if not node.level else []
        else:
            continue
        for mod in mods:
            assert mod not in serve_banned, f"hark_serve.py module-level imports banned {mod!r}"

    # (c) hark_fastapi_compat must not be module-level-imported by
    # hark_serve / hark_api / hark.http (function-scope import inside
    # create_app is the sanctioned fallback site in hark_serve).
    compat_targets = [ROOT / "hark_serve.py", ROOT / "hark_api.py"]
    compat_targets += sorted((ROOT / "hark" / "http").glob("*.py"))
    for path in compat_targets:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in tree.body:
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or ""] if not node.level else []
            else:
                continue
            for name in names:
                assert name != "hark_fastapi_compat", (
                    f"{path.name} imports hark_fastapi_compat at module level"
                )

# ---------------------------------------------------------------- Router: match / dispatch

# The brief's four handler shapes, plus the static multi-segment shape.


def build_demo_router() -> Router:
    router = Router()

    @router.get("/persona/{name}")
    async def get_persona(name: str):
        return {"name": name}

    @router.get("/progress")
    async def get_progress(since: int = 0, limit: Optional[int] = None, ratio: float = 1.5):
        return {"since": since, "limit": limit, "ratio": ratio}

    @router.get("/models")
    async def get_models(all: bool = False):
        return {"all": all}

    @router.get("/look")
    async def get_look(mode: Optional[str] = None):
        return {"mode": mode}

    @router.get("/typed")
    async def get_typed(q: str, enabled: bool):
        return {"q": q, "enabled": enabled}

    @router.post("/session-required")
    async def post_session_required(body: dict):
        return {"echo": body, "is_dict": isinstance(body, dict)}

    @router.post("/session-optional")
    async def post_session_optional(body: Optional[dict] = None):
        return {"echo": body, "is_none": body is None}

    @router.post("/echo-any")
    async def post_echo_any(body):
        return {"echo": body}

    @router.get("/guarded")
    async def get_guarded():
        raise HttpError(403, "A verified HARK UI session is required.")

    @router.get("/boom")
    async def get_boom():
        raise RuntimeError("secret-internal-detail")

    @router.get("/raw")
    async def get_raw():
        return Response(body="plain", status=201, media_type="text/plain")

    @router.get("/js/{file_path:path}")
    async def get_js(file_path: str):
        return {"file_path": file_path}

    @router.delete("/persona/{name}")
    async def delete_persona(name: str):
        return {"deleted": name}

    @router.put("/persona/{name}")
    async def put_persona(name: str, body: dict | None = None):
        return {"name": name, "body": body}

    @router.patch("/persona/{name}")
    async def patch_persona(name: str):
        return {"patched": name}

    @router.get("/whoami")
    async def get_whoami(request: Request):
        return {"method": request.method, "path": request.path, "tok": request.headers.get("x-tok")}

    return router


def req(method: str, path: str, **kwargs) -> Request:
    return Request(method=method, path=path, **kwargs)


def body_of(resp: Response):
    return json.loads(resp.body.decode("utf-8"))


# -- match() -----------------------------------------------------------------


def test_router_match_returns_handler_and_decoded_path_param():
    router = build_demo_router()
    matched = router.match("GET", "/persona/a%20b")
    assert matched is not None
    handler, params = matched
    assert handler.__name__ == "get_persona"
    assert params == {"name": "a b"}


def test_router_match_single_segment_never_crosses_slash():
    router = build_demo_router()
    assert router.match("GET", "/persona/a/b") is None


def test_router_match_greedy_path_param_captures_rest_decoded():
    router = build_demo_router()
    handler, params = router.match("GET", "/js/vendor/a%20b/app.js")
    assert handler.__name__ == "get_js"
    assert params == {"file_path": "vendor/a b/app.js"}


def test_router_match_unknown_path_is_none():
    router = build_demo_router()
    assert router.match("GET", "/nope") is None


def test_router_match_method_is_case_insensitive():
    router = build_demo_router()
    assert router.match("get", "/persona/x")[0].__name__ == "get_persona"


def test_router_decorator_returns_handler_unchanged():
    router = Router()

    @router.get("/x")
    async def handler():
        return {}

    assert handler.__name__ == "handler"
    assert inspect.iscoroutinefunction(handler)


# -- prefix / mount -----------------------------------------------------------


def test_router_prefix_constructor_scopes_routes():
    router = Router(prefix="/api/plugins/hark")

    @router.get("/status")
    async def get_status():
        return {"ok": True}

    assert router.match("GET", "/api/plugins/hark/status") is not None
    assert router.match("GET", "/status") is None


def _api_child_router() -> Router:
    child = Router()

    @child.get("/commands")
    async def get_commands(since: int = 0):
        return {"since": since}

    @child.post("/commands")
    async def post_command(body: dict):
        return {"pushed": body}

    return child


def test_router_mount_copies_routes_under_prefix():
    root = Router()
    child = _api_child_router()
    # mount returns the parent (chainable) and copies routes at call time.
    assert root.mount("/api/plugins/hark", child) is root

    matched = root.match("POST", "/api/plugins/hark/commands")
    assert matched[0].__name__ == "post_command"

    resp = root.dispatch(req("GET", "/api/plugins/hark/commands?since=3"))
    assert resp.status_code == 200
    assert body_of(resp) == {"since": 3}

    resp = root.dispatch(req("POST", "/api/plugins/hark/commands", body=b'{"action": "x"}'))
    assert resp.status_code == 200
    assert body_of(resp) == {"pushed": {"action": "x"}}

    # The child itself is unprefixed and unaffected by the mount.
    resp = child.dispatch(req("GET", "/commands?since=1"))
    assert body_of(resp) == {"since": 1}


def test_router_mount_at_root_and_self_prefix_chain():
    root = Router()
    child = _api_child_router()
    root.mount("", child)
    assert root.match("GET", "/commands") is not None

    app = Router(prefix="/api")
    api = Router(prefix="/plugins/hark")
    api.mount("", child)
    app.mount("/v1", api)
    assert app.match("GET", "/api/v1/plugins/hark/commands") is not None
    assert app.dispatch(req("GET", "/api/v1/plugins/hark/commands")).status_code == 200


def test_router_prefix_with_trailing_slash_is_normalised():
    router = Router(prefix="/api/")
    assert router.prefix == "/api"

    @router.get("/x")
    async def get_x():
        return {}

    assert router.match("GET", "/api/x") is not None


def test_router_mount_rejects_non_router():
    with pytest.raises(TypeError):
        Router().mount("/x", object())


# -- dispatch: path / query coercion ------------------------------------------


def test_dispatch_path_param_decoded():
    resp = build_demo_router().dispatch(req("GET", "/persona/a%20b"))
    assert resp.status_code == 200
    assert body_of(resp) == {"name": "a b"}


def test_dispatch_missing_required_query_is_400_not_500():
    resp = build_demo_router().dispatch(req("GET", "/typed"))
    assert resp.status_code == 400
    assert "detail" in body_of(resp)


def test_dispatch_str_query_passthrough_and_bool_required_coercion():
    resp = build_demo_router().dispatch(req("GET", "/typed?q=hi+there&enabled=TRUE"))
    assert resp.status_code == 200
    assert body_of(resp) == {"q": "hi there", "enabled": True}


def test_dispatch_int_query_default_and_negative():
    router = build_demo_router()
    assert body_of(router.dispatch(req("GET", "/progress"))) == {"since": 0, "limit": None, "ratio": 1.5}
    assert body_of(router.dispatch(req("GET", "/progress?since=-5&limit=10&ratio=2.5"))) == {
        "since": -5,
        "limit": 10,
        "ratio": 2.5,
    }


def test_dispatch_bad_int_query_is_400_not_500():
    router = build_demo_router()
    for path in ("/progress?since=abc", "/progress?limit=1.5", "/progress?ratio=abc", "/progress?limit="):
        resp = router.dispatch(req("GET", path))
        assert resp.status_code == 400, path
        assert "detail" in body_of(resp), path


def test_dispatch_bool_query_accepts_only_true_false_1_0():
    router = build_demo_router()
    for raw, expected in (("true", True), ("True", True), ("1", True), ("false", False), ("FALSE", False), ("0", False)):
        resp = router.dispatch(req("GET", f"/models?all={raw}"))
        assert resp.status_code == 200, raw
        assert body_of(resp) == {"all": expected}, raw
    for raw in ("yes", "no", "on", "2", ""):
        resp = router.dispatch(req("GET", f"/models?all={raw}"))
        assert resp.status_code == 400, raw
        assert "detail" in body_of(resp), raw


def test_dispatch_optional_query_unwraps_inner_type():
    router = build_demo_router()
    assert body_of(router.dispatch(req("GET", "/look"))) == {"mode": None}
    assert body_of(router.dispatch(req("GET", "/look?mode=fast"))) == {"mode": "fast"}
    assert body_of(router.dispatch(req("GET", "/progress?limit=7")))["limit"] == 7


def test_dispatch_unknown_extra_query_params_ignored():
    resp = build_demo_router().dispatch(req("GET", "/models?all=true&surprise=1"))
    assert resp.status_code == 200
    assert body_of(resp) == {"all": True}


def test_dispatch_injects_request_object():
    resp = build_demo_router().dispatch(req("GET", "/whoami", headers={"X-Tok": "abc"}))
    assert resp.status_code == 200
    assert body_of(resp) == {"method": "GET", "path": "/whoami", "tok": "abc"}


def test_dispatch_runs_sync_handler_without_event_loop():
    router = Router()

    @router.get("/sync")
    def get_sync():
        return {"sync": True}

    resp = router.dispatch(req("GET", "/sync"))
    assert resp.status_code == 200
    assert body_of(resp) == {"sync": True}


def test_dispatch_all_methods_register():
    router = build_demo_router()
    assert body_of(router.dispatch(req("DELETE", "/persona/x"))) == {"deleted": "x"}
    assert body_of(router.dispatch(req("PUT", "/persona/x", body=b'{"label": "L"}'))) == {
        "name": "x",
        "body": {"label": "L"},
    }
    assert body_of(router.dispatch(req("PATCH", "/persona/x"))) == {"patched": "x"}


# -- dispatch: body coercion (Review Focus #2) --------------------------------
# Rules pinned here (see task-2-report.md):
# * required `body: dict` + empty/missing body -> handler gets {} (FastAPI
#   "empty means {}" parity the existing handlers rely on via `body or {}`),
#   never None/list/scalar.
# * Optional body (`Optional[dict] = None` / `dict | None = None`) + empty
#   body -> None.
# * Malformed/undecodable JSON -> 400 for every body shape, even optional.
# * JSON array/scalar into a dict-annotated body (required or optional) -> 400.
# * JSON object into dict -> the dict; into Optional[dict] -> the dict.
# * Unannotated / non-dict `body` -> parsed JSON as-is, empty -> None.


def test_dispatch_empty_body_into_required_dict_gets_empty_dict():
    resp = build_demo_router().dispatch(req("POST", "/session-required"))
    assert resp.status_code == 200
    assert body_of(resp) == {"echo": {}, "is_dict": True}


def test_dispatch_whitespace_body_into_required_dict_gets_empty_dict():
    resp = build_demo_router().dispatch(req("POST", "/session-required", body=b"  \n"))
    assert resp.status_code == 200
    assert body_of(resp)["echo"] == {}


def test_dispatch_empty_body_into_optional_dict_gets_none():
    resp = build_demo_router().dispatch(req("POST", "/session-optional"))
    assert resp.status_code == 200
    assert body_of(resp) == {"echo": None, "is_none": True}


def test_dispatch_json_object_into_dict_annotations():
    router = build_demo_router()
    resp = router.dispatch(req("POST", "/session-required", body=b'{"a": 1}'))
    assert body_of(resp) == {"echo": {"a": 1}, "is_dict": True}
    resp = router.dispatch(req("POST", "/session-optional", body=b'{"a": 1}'))
    assert body_of(resp) == {"echo": {"a": 1}, "is_none": False}


def test_dispatch_malformed_json_is_400_for_required_and_optional():
    router = build_demo_router()
    for path in ("/session-required", "/session-optional", "/echo-any"):
        resp = router.dispatch(req("POST", path, body=b"{not json"))
        assert resp.status_code == 400, path
        assert "detail" in body_of(resp), path


def test_dispatch_non_object_json_into_dict_body_is_400():
    router = build_demo_router()
    for path in ("/session-required", "/session-optional"):
        for raw in (b"[1, 2]", b'"hi"', b"42", b"true", b"null"):
            resp = router.dispatch(req("POST", path, body=raw))
            assert resp.status_code == 400, (path, raw)
            assert "detail" in body_of(resp), (path, raw)


def test_dispatch_unannotated_body_receives_parsed_json_as_is():
    router = build_demo_router()
    assert body_of(router.dispatch(req("POST", "/echo-any", body=b"[1, 2]"))) == {"echo": [1, 2]}
    assert body_of(router.dispatch(req("POST", "/echo-any", body=b'{"a": 1}'))) == {"echo": {"a": 1}}
    assert body_of(router.dispatch(req("POST", "/echo-any"))) == {"echo": None}


def test_dispatch_pipe_optional_body_none_on_empty_and_object_passes():
    router = build_demo_router()
    resp = router.dispatch(req("PUT", "/persona/x"))
    assert body_of(resp) == {"name": "x", "body": None}
    resp = router.dispatch(req("PUT", "/persona/x", body=b"[1]"))
    assert resp.status_code == 400


# -- dispatch: results / errors ------------------------------------------------


def test_dispatch_dict_result_is_json_200():
    resp = build_demo_router().dispatch(req("GET", "/persona/x"))
    assert resp.status_code == 200
    assert resp.headers.get("content-type") == "application/json"
    assert body_of(resp) == {"name": "x"}


def test_dispatch_response_result_passes_through():
    resp = build_demo_router().dispatch(req("GET", "/raw"))
    assert resp.status_code == 201
    assert resp.body == b"plain"
    assert resp.headers.get("content-type") == "text/plain"


def test_dispatch_http_error_renders_detail_with_its_status():
    resp = build_demo_router().dispatch(req("GET", "/guarded"))
    assert resp.status_code == 403
    assert body_of(resp) == {"detail": "A verified HARK UI session is required."}


def test_dispatch_http_error_headers_are_preserved():
    router = Router()

    @router.get("/limited")
    async def get_limited():
        raise HttpError(429, "slow down", headers={"Retry-After": "1"})

    resp = router.dispatch(req("GET", "/limited"))
    assert resp.status_code == 429
    assert body_of(resp) == {"detail": "slow down"}
    assert resp.headers.get("retry-after") == "1"


def test_dispatch_unexpected_exception_is_500_logged_without_leak(caplog):
    with caplog.at_level(logging.ERROR):
        resp = build_demo_router().dispatch(req("GET", "/boom"))
    assert resp.status_code == 500
    payload = body_of(resp)
    assert "secret-internal-detail" not in resp.body.decode("utf-8")
    assert "Traceback" not in resp.body.decode("utf-8")
    assert payload.get("detail")
    assert any(record.levelno >= logging.ERROR for record in caplog.records)


def test_dispatch_unknown_path_is_404():
    resp = build_demo_router().dispatch(req("GET", "/definitely-not-here"))
    assert resp.status_code == 404
    assert "detail" in body_of(resp)


def test_dispatch_known_path_wrong_method_is_405():
    resp = build_demo_router().dispatch(req("POST", "/persona/x"))
    assert resp.status_code == 405
    assert "detail" in body_of(resp)


def test_dispatch_greedy_path_param():
    resp = build_demo_router().dispatch(req("GET", "/js/vendor/a%20b/app.js"))
    assert resp.status_code == 200
    assert body_of(resp) == {"file_path": "vendor/a b/app.js"}
