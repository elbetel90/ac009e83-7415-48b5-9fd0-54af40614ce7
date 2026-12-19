"""The MCP Streamable HTTP client and the world's three-layer result unwrapping."""

import json
import ssl
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


class WorldError(Exception):
    """The client is misconfigured (for example a non-https world URL)."""


class ToolError(Exception):
    """A retryable transport/outage error or a non-retryable protocol error."""

    def __init__(self, status=503, code=None, message=None):
        self.status = int(status or 503)
        self.code = code
        self.message = message or code or "tool error"
        super(ToolError, self).__init__("%s: %s" % (self.status, self.message))


def _error_code(value):
    if isinstance(value, dict):
        error = value.get("error")
        if isinstance(error, dict):
            return error.get("code") or error.get("error") or error.get("message")
        if error is not None:
            return error
        return value.get("code") or value.get("message")
    if value is not None:
        return str(value)
    return None


def _is_outage(code):
    return str(code or "").strip().lower() in ("service_unavailable", "unavailable",
                                               "503", "timeout", "temporarily_unavailable")


def _refusal(code, response=None):
    result = {"refused": True, "error": code}
    if response is not None:
        result["response"] = response
    return result


def unwrap(value):
    """Read any world result, whatever the tool, and return the response inside."""
    if not isinstance(value, dict):
        return value

    # Already unwrapped, including a refusal.
    if value.get("refused") is True:
        return value

    # A bare error form (no envelope).
    if "error" in value and "ok" not in value and "data" not in value:
        code = _error_code(value)
        if _is_outage(code) or value.get("status") == 503:
            raise ToolError(503, code or "service_unavailable", str(code or ""))
        return _refusal(code, value)

    # ok:false envelope.
    if value.get("ok") is False:
        code = _error_code(value)
        status = value.get("status")
        if isinstance(value.get("error"), dict):
            status = value["error"].get("status", status)
        if _is_outage(code) or status == 503:
            raise ToolError(503, code or "service_unavailable", str(code or ""))
        return _refusal(code, value)

    # The three-layer envelope: data may be a call record with response.
    if "data" in value:
        data = value.get("data")
        if isinstance(data, dict) and "response" in data:
            response = data.get("response")
            status = data.get("status")
            if status == "error":
                code = _error_code(response)
                if _is_outage(code):
                    raise ToolError(503, code or "service_unavailable", str(code or ""))
                return _refusal(code, response)
            return unwrap(response)
        # data without a call record is the result.
        return unwrap(data)

    return value


# ---------------------------------------------------------------------------
# MCP transport
# ---------------------------------------------------------------------------
_SESSIONS = {}
_SESSION_LOCK = threading.RLock()


def _parse_body(body, content_type=""):
    text = body.decode("utf-8", "replace") if isinstance(body, bytes) else (body or "")
    text = text.strip()
    if not text:
        return None
    if "text/event-stream" in (content_type or "") or text.startswith("event:") or text.startswith("data:"):
        data_lines = []
        for line in text.splitlines():
            if line.startswith("data:"):
                data_lines.append(line[5:].strip())
            elif line.startswith("event:"):
                continue
        if not data_lines:
            return None
        payload = "\n".join(data_lines).strip()
        try:
            return json.loads(payload)
        except ValueError:
            return payload
    try:
        return json.loads(text)
    except ValueError:
        return text


def _post(url, token, message, session=None, timeout=15):
    body = json.dumps(message).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }
    if token:
        headers["Authorization"] = "Bearer " + str(token)
    if session:
        headers["Mcp-Session-Id"] = str(session)
    request = Request(url, data=body, headers=headers, method="POST")
    try:
        response = urlopen(request, timeout=timeout, context=ssl.create_default_context())
        raw = response.read()
        return response.getcode(), dict(response.headers), raw
    except HTTPError as exc:
        raw = exc.read()
        return exc.code, dict(exc.headers or {}), raw
    except (URLError, OSError, ValueError) as exc:
        raise ToolError(503, "service_unavailable", str(exc))


def _result_from_message(message):
    if not isinstance(message, dict):
        raise ToolError(400, "bad_response", "world did not return a JSON-RPC message")
    if "error" in message and message.get("error") is not None:
        error = message["error"]
        code = error.get("code") if isinstance(error, dict) else error
        text = error.get("message") if isinstance(error, dict) else str(error)
        raise ToolError(400, code, text)
    return message.get("result")


def _result_value(result):
    if result is None:
        return None
    if isinstance(result, dict):
        content = result.get("content")
        if isinstance(content, list):
            for item in content:
                if isinstance(item, dict) and item.get("type") == "text":
                    text = item.get("text", "")
                    try:
                        return unwrap(json.loads(text))
                    except (TypeError, ValueError):
                        return unwrap(text)
        if "structuredContent" in result:
            return unwrap(result["structuredContent"])
        if "tools" in result or "pages" in result:
            return unwrap(result)
    return unwrap(result)


def _initialize(url, token, timeout=15):
    message = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "counter", "version": "1.0"},
        },
    }
    status, headers, raw = _post(url, token, message, timeout=timeout)
    if status >= 500:
        raise ToolError(status, "service_unavailable", "initialize failed")
    if status in (401, 403):
        raise ToolError(status, "unauthorized", "world rejected the app token")
    if status >= 400:
        raise ToolError(status, "initialize_failed", _parse_body(raw, headers.get("Content-Type", "")))
    session = None
    for key, value in (headers or {}).items():
        if str(key).lower() == "mcp-session-id":
            session = value
            break
    parsed = _parse_body(raw, headers.get("Content-Type", ""))
    _result_from_message(parsed) if isinstance(parsed, dict) else None
    return session


def _notify_initialized(url, token, session, timeout=15):
    message = {"jsonrpc": "2.0", "method": "notifications/initialized"}
    status, _headers, _raw = _post(url, token, message, session=session, timeout=timeout)
    if status >= 500:
        raise ToolError(status, "service_unavailable", "initialized notification failed")
    if status in (401, 403):
        raise ToolError(status, "unauthorized", "world rejected the app token")
    # 202/200/204 are all fine; some doors answer 400 to an unknown notification
    # only when the session is already bad, which the next tools/call will show.
    return status


def _ensure_session(url, token, timeout=15):
    key = (url, token)
    with _SESSION_LOCK:
        state = _SESSIONS.get(key)
        if state and state.get("session") is not None:
            return state["session"]
        session = _initialize(url, token, timeout=timeout)
        _notify_initialized(url, token, session, timeout=timeout)
        _SESSIONS[key] = {"session": session}
        return session


def _drop_session(url, token):
    with _SESSION_LOCK:
        _SESSIONS.pop((url, token), None)


def mcp_transport(url, token, name, arguments):
    """Call one MCP tool over Streamable HTTP and return its unwrapped response."""
    arguments = arguments or {}
    for attempt in (0, 1):
        session = _ensure_session(url, token)
        message = {
            "jsonrpc": "2.0",
            "id": int(time.time() * 1000000) % 2147483647,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        }
        status, headers, raw = _post(url, token, message, session=session)
        if status in (400, 404) and attempt == 0:
            # A stale session is worth one fresh initialize.
            _drop_session(url, token)
            continue
        if status >= 500:
            raise ToolError(status, "service_unavailable", "world returned HTTP %s" % status)
        if status in (401, 403):
            raise ToolError(status, "unauthorized", "world rejected the app token")
        if status >= 400:
            raise ToolError(status, "tool_call_failed", _parse_body(raw, headers.get("Content-Type", "")))
        parsed = _parse_body(raw, headers.get("Content-Type", ""))
        result = _result_from_message(parsed)
        return _result_value(result)
    raise ToolError(400, "session_failed", "could not establish an MCP session")


class WorldClient(object):
    def __init__(self, url, token, transport=None):
        if not url or not str(url).lower().startswith("https://"):
            raise WorldError("the world URL must be https")
        self.url = url
        self.token = token
        self._transport = transport or mcp_transport

    def call(self, name, arguments=None):
        return self._transport(self.url, self.token, name, arguments or {})
