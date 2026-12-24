"""``jrbar serve``: the indicator as a machine-readable endpoint.

CodexBar's ``serve`` spawned its whole integration ecosystem -- Stream
Deck, Waybar, KDE widgets -- because a local JSON endpoint is the one
surface every other tool can consume. This is JR-Bar's: a loopback
HTTP server over the app's own persisted state files, read fresh per
request so it never needs the app's process (or even the app running --
it serves the last persisted truth with its timestamps, and honesty
lives in those timestamps).

    GET /status.json   authenticated agent aggregates + redacted provider quota
    GET /dashboard.json cached dashboard bundle from the core
    GET /asks.json     what is waiting and which answers each ask takes
    POST /answer       approve / deny / always / a choice, for a Stream Deck key

Loopback only (a request whose Host header names anything but a loopback
address on this port is refused, so a rebound DNS name cannot reach it), no
query parameters on the status route, nothing written by
serve itself -- an answer is the daemon's own command, journaled there.
The public schema is rebuilt from an allowlist and never forwards persisted
rows. The two answering routes (serve_answers.py) exist only when the host
wires an answer source, are never anonymous, and act only while the
owner's ``serve_answer_enabled`` switch is on -- off by default.
"""

from __future__ import annotations

import hmac
import json
import math
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs

from .product_identity import PRODUCT_DISPLAY_NAME
from .provider_facts import NextActor, SourceFreshness, SourceHealth, WorkLifecycle
from .provider_ids import is_retired_provider
from .provider_usage_platform import (
    ProviderSourceState,
    is_invented_antigravity_lane,
    provider_descriptors,
)
from .provider_usage_store import (
    PROVIDER_USAGE_STORE_SCHEMA_VERSION,
    default_provider_usage_state_path,
)
from .providers import default_state_dir
from .request_deadline import LoopbackHTTPServer, RequestDeadlines

SERVE_DEFAULT_PORT = 8737
SERVE_SCHEMA_VERSION = 2
_MAX_STATE_BYTES = 8 * 1024 * 1024
_MAX_WORKS = 1_000
_MAX_SNAPSHOTS = 32
_MAX_LANES = 64
_WORK_LIFECYCLES = frozenset(item.value for item in WorkLifecycle)
_NEXT_ACTORS = frozenset(item.value for item in NextActor)
_SOURCE_HEALTH = frozenset(item.value for item in SourceHealth)
_SOURCE_FRESHNESS = frozenset(item.value for item in SourceFreshness)
_PROVIDER_STATES = frozenset(item.value for item in ProviderSourceState)
_PROVIDER_IDS = frozenset(item.provider_id for item in provider_descriptors())
_MAX_ACCESS_TOKEN_BYTES = 4_096
# A peer that sends half a request line, or a Content-Length it never
# delivers, gives up its thread after this long; polling integrators finish
# in milliseconds.
SERVE_HANDLER_TIMEOUT_SECONDS = 5.0
# Connections served at once. Loopback TCP is open to every local user
# before the bearer check, and each connection is a thread and a file
# descriptor out of the daemon's 256; past this one is closed unanswered.
MAX_SERVE_CONNECTIONS = 16


_LOOPBACK_HOST_NAMES = frozenset({"127.0.0.1", "localhost", "[::1]"})


def _is_loopback_host_header(value: str | None, port: int) -> bool:
    """Whether a Host header names this loopback server and nothing else.

    A page on a hostile name that re-resolves to 127.0.0.1 (DNS rebinding)
    arrives with its own name in Host, so only the loopback names, on the
    port actually bound, are ours. A request with no Host at all is an
    HTTP/1.0 tool, not a browser, and is let through to the bearer check.
    """
    if value is None:
        return True
    name, separator, tail = value.strip().lower().rpartition(":")
    if not separator or tail.endswith("]"):
        name, tail = value.strip().lower(), ""
    if name not in _LOOPBACK_HOST_NAMES:
        return False
    return tail == "" or (tail.isascii() and tail.isdigit() and int(tail) == port)


def _read_json(path: Path) -> object | None:
    try:
        if path.is_symlink() or not path.is_file():
            return None
        if path.stat().st_size > _MAX_STATE_BYTES:
            return None
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return None


def _timestamp(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        timestamp = float(value)
    except OverflowError:
        return None
    if not math.isfinite(timestamp) or timestamp < 0.0:
        return None
    return timestamp


def _increment(counts: dict[str, int], value: str) -> None:
    counts[value] = counts.get(value, 0) + 1


_MAIN = "main"
_WORKER = "worker"


def _work_role(raw: dict) -> str | None:
    """Whether a persisted work is a main session or a sub-agent.

    A sub-agent has a parent, and ``parent_key`` says so. A work whose key is
    absent (an older file) or null is a main session. A key that is anything
    but a non-empty object is not something to guess about, so the work is
    left out with the other values the allowlist does not recognise.
    """
    parent_key = raw.get("parent_key")
    if parent_key is None:
        return _MAIN
    if isinstance(parent_key, dict) and parent_key:
        return _WORKER
    return None


def _public_agents(latest: object) -> dict[str, object] | None:
    if not isinstance(latest, dict) or latest.get("version") != 2:
        return None
    generation = latest.get("generation")
    works = latest.get("works")
    if (
        type(generation) is not int
        or generation < 0
        or not isinstance(works, list)
    ):
        return None
    lifecycle_counts: dict[str, int] = {}
    next_actor_counts: dict[str, int] = {}
    health_counts: dict[str, int] = {}
    freshness_counts: dict[str, int] = {}
    timing_uncertain_count = 0
    work_count = 0
    worker_lifecycle_counts: dict[str, int] = {}
    worker_count = 0
    for raw in works[:_MAX_WORKS]:
        if not isinstance(raw, dict):
            continue
        key = raw.get("key")
        if isinstance(key, dict) and is_retired_provider(key.get("provider_id")):
            continue
        lifecycle = raw.get("lifecycle")
        next_actor = raw.get("next_actor")
        source_health = raw.get("source_health")
        source_freshness = raw.get("source_freshness")
        timing_uncertain = raw.get("timing_uncertain")
        role = _work_role(raw)
        if not (
            role is not None
            and type(lifecycle) is str
            and lifecycle in _WORK_LIFECYCLES
            and type(next_actor) is str
            and next_actor in _NEXT_ACTORS
            and type(source_health) is str
            and source_health in _SOURCE_HEALTH
            and type(source_freshness) is str
            and source_freshness in _SOURCE_FRESHNESS
            and type(timing_uncertain) is bool
        ):
            continue
        if role == _WORKER:
            # A sub-agent is a number of its own, so a blocked one stays
            # visible without reading as a session that needs the person.
            worker_count += 1
            _increment(worker_lifecycle_counts, lifecycle)
            continue
        work_count += 1
        _increment(lifecycle_counts, lifecycle)
        _increment(next_actor_counts, next_actor)
        _increment(health_counts, source_health)
        _increment(freshness_counts, source_freshness)
        timing_uncertain_count += int(timing_uncertain)
    return {
        "generation": generation,
        "work_count": work_count,
        "lifecycle_counts": lifecycle_counts,
        "next_actor_counts": next_actor_counts,
        "source_health_counts": health_counts,
        "source_freshness_counts": freshness_counts,
        "timing_uncertain_count": timing_uncertain_count,
        "workers": {
            "work_count": worker_count,
            "lifecycle_counts": worker_lifecycle_counts,
        },
    }


#: The clock the quota summary judges a window's reset against. A name of its
#: own so a test can hold it still.
_wall_clock = time.time


def _quota_summary(
    lanes: object,
    *,
    provider_id: str,
    now: float | None = None,
) -> dict[str, object]:
    """The provider's windows, as the endpoint publishes them.

    ``remaining_percent`` is the tightest window and ``next_reset_at`` the
    soonest reset, over windows still running. A window whose reset has
    passed (at or before ``now``, the wall clock when left out) describes a
    window that is over: it is neither the tightest nor the next, but it
    still counts in ``window_count``. A window with no reset time never
    lapses.
    """
    moment = float(_wall_clock() if now is None else now)
    remaining: list[float] = []
    resets: list[float] = []
    window_count = 0
    if isinstance(lanes, list):
        for lane in lanes[:_MAX_LANES]:
            if not isinstance(lane, dict) or lane.get("provider_id") != provider_id:
                continue
            if is_invented_antigravity_lane(
                provider_id, lane.get("lane_id"), lane.get("source_id")
            ):
                # A saved lane no server ever measured is not a window.
                continue
            raw_remaining = lane.get("remaining_percent")
            raw_reset = lane.get("reset_at")
            remaining_value = None
            reset_value = None
            if raw_remaining is not None:
                remaining_value = _timestamp(raw_remaining)
                if remaining_value is None or remaining_value > 100.0:
                    continue
            if raw_reset is not None:
                reset_value = _timestamp(raw_reset)
                if reset_value is None:
                    continue
            window_count += 1
            if reset_value is not None and reset_value <= moment:
                continue
            if remaining_value is not None:
                remaining.append(remaining_value)
            if reset_value is not None:
                resets.append(reset_value)
    return {
        "window_count": window_count,
        "remaining_percent": min(remaining) if remaining else None,
        "next_reset_at": min(resets) if resets else None,
    }


#: The store versions the projection reads: the ones the store's own loader
#: accepts. The few fields published here (provider, time, state, quota
#: windows) mean the same in each, so a newer store never blanks the endpoint.
_USAGE_SCHEMA_VERSIONS = frozenset({1, 2, PROVIDER_USAGE_STORE_SCHEMA_VERSION})


def _public_usage(usage: object) -> dict[str, object] | None:
    if not isinstance(usage, dict):
        return None
    version = usage.get("schema_version")
    if type(version) is not int or version not in _USAGE_SCHEMA_VERSIONS:
        return None
    snapshots = usage.get("snapshots")
    if not isinstance(snapshots, list):
        return None
    providers: list[dict[str, object]] = []
    seen: set[str] = set()
    for raw in snapshots[:_MAX_SNAPSHOTS]:
        if not isinstance(raw, dict):
            continue
        provider_id = raw.get("provider_id")
        observed_at = _timestamp(raw.get("observed_at"))
        state = raw.get("state")
        if not (
            type(provider_id) is str
            and provider_id in _PROVIDER_IDS
            and provider_id not in seen
            and observed_at is not None
            and type(state) is str
            and state in _PROVIDER_STATES
        ):
            continue
        seen.add(provider_id)
        providers.append(
            {
                "provider_id": provider_id,
                "observed_at": observed_at,
                "state": state,
                "quota": _quota_summary(raw.get("lanes"), provider_id=provider_id),
            }
        )
    providers.sort(key=lambda item: str(item["provider_id"]))
    return {
        "refreshed_at": _timestamp(usage.get("refreshed_at")),
        "next_refresh_at": _timestamp(usage.get("next_refresh_at")),
        "providers": providers,
    }


def build_serve_document(home: Path | None = None) -> dict:
    """Build the endpoint's explicit public projection of persisted truth."""
    latest = _read_json(default_state_dir(home) / "latest.json")
    usage = _read_json(default_provider_usage_state_path(home))
    return {
        "schema_version": SERVE_SCHEMA_VERSION,
        "privacy": "redacted",
        "agents": _public_agents(latest),
        "usage": _public_usage(usage),
    }


@dataclass(frozen=True, slots=True, repr=False)
class ServeConfiguration:
    """Explicit, in-memory configuration for the loopback server.

    The access token is retained only in this process and is deliberately
    omitted from the configuration representation.
    """

    home: Path | None = None
    status_access_token: bytes | None = field(default=None, repr=False)
    allow_anonymous_status: bool = False
    #: Where ``/asks.json`` and ``/answer`` go (serve_answers.py:
    #: ``ControllerAnswers`` in the daemon, ``CoreSocketAnswers`` for a
    #: standalone ``jrbar serve --allow-answers``); None serves neither.
    answers: object | None = field(default=None, repr=False)
    dashboard: Callable[[], dict] | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if self.home is not None and not isinstance(self.home, Path):
            raise ValueError("invalid serve home")
        if type(self.allow_anonymous_status) is not bool:
            raise ValueError("invalid anonymous status setting")
        token = self.status_access_token
        if token is not None and (
            type(token) is not bytes
            or not 24 <= len(token) <= _MAX_ACCESS_TOKEN_BYTES
        ):
            raise ValueError("invalid access token")
        if self.answers is not None and not all(
            callable(getattr(self.answers, name, None)) for name in ("enabled", "asks", "answer")
        ):
            raise ValueError("invalid answer source")


class _ServeServer(LoopbackHTTPServer):
    def __init__(
        self,
        address,
        handler,
        configuration: ServeConfiguration,
        *,
        deadlines: RequestDeadlines | None = None,
    ) -> None:
        self.serve_configuration = configuration
        self.deadlines = deadlines or RequestDeadlines()
        self._connection_slots = threading.BoundedSemaphore(MAX_SERVE_CONNECTIONS)
        self._slot_lock = threading.Lock()
        self._slot_holders: set[object] = set()
        super().__init__(address, handler)

    def process_request(self, request, client_address) -> None:
        if not self._connection_slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        with self._slot_lock:
            self._slot_holders.add(request)
        try:
            self.deadlines.arm(request)
            super().process_request(request, client_address)
        except BaseException:
            self.shutdown_request(request)
            raise

    def shutdown_request(self, request) -> None:
        self.deadlines.disarm(request)
        try:
            super().shutdown_request(request)
        finally:
            # Every path out of a request ends here, the refused one too;
            # only a connection that took a slot gives one back.
            with self._slot_lock:
                held = request in self._slot_holders
                self._slot_holders.discard(request)
            if held:
                self._connection_slots.release()

    def handle_error(self, request, client_address) -> None:
        """Request exceptions can carry private body or state content."""


class _ServeHandler(BaseHTTPRequestHandler):
    server_version = PRODUCT_DISPLAY_NAME
    timeout = SERVE_HANDLER_TIMEOUT_SECONDS

    def parse_request(self) -> bool:
        parsed = super().parse_request()
        # The request line and headers are in: what is left is the part the
        # route checks the token for before it reads anything.
        self.server.deadlines.disarm(self.request)
        if parsed and (
            any(len(self.headers.get_all(name, [])) > 1 for name in
                ("Host", "Authorization", "Origin", "Content-Length", "Transfer-Encoding"))
            or "Transfer-Encoding" in self.headers
        ):
            self.send_error(400)
            return False
        if parsed and "Origin" in self.headers:
            self.send_error(403)
            return False
        if parsed and not _is_loopback_host_header(
            self.headers.get("Host"), self.server.server_address[1]
        ):
            self.send_error(403)
            return False
        return parsed

    def do_GET(self) -> None:
        route = self.path.split("?", 1)[0]
        if route == "/dashboard.json":
            self._serve_dashboard()
            return
        if route == "/asks.json":
            self._serve_asks()
            return
        if route not in ("/", "/status.json"):
            self.send_error(404)
            return
        configuration = self._configuration()
        if not configuration.allow_anonymous_status and not self._authenticated(
            configuration.status_access_token
        ):
            self._send_authentication_required()
            return
        payload = json.dumps(
            build_serve_document(configuration.home),
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(payload)

    def _serve_dashboard(self) -> None:
        configuration = self._configuration()
        if not self._authenticated(configuration.status_access_token):
            self._send_authentication_required()
            return
        try:
            if configuration.dashboard is None:
                document = _read_core_dashboard()
            else:
                document = configuration.dashboard()
            if document.get("schema") != 1:
                raise ValueError("dashboard schema unavailable")
        except Exception:
            self._send_json(503, {"ok": False, "error": {
                "code": "unavailable", "message": "The dashboard could not be read from JR-Bar.",
            }})
            return
        self._send_json(200, document)

    def do_POST(self) -> None:
        route = self.path.split("?", 1)[0]
        if route != "/answer":
            self.send_error(404)
            return
        self._serve_answer()

    def _answer_source(self):
        """The wired answer source when this request may use it, after
        sending the refusal itself when it may not. Never anonymous."""
        from .serve_answers import ServeAnswerRefused, require_serve_answer_enabled

        configuration = self._configuration()
        if configuration.answers is None:
            self.send_error(404)
            return None
        if not self._authenticated(configuration.status_access_token):
            self._send_authentication_required()
            return None
        try:
            require_serve_answer_enabled(configuration.answers.enabled())
        except ServeAnswerRefused as refusal:
            self._send_json(refusal.http_status, refusal.document())
            return None
        except Exception:
            refusal = ServeAnswerRefused("unavailable", "the monitor could not be reached")
            self._send_json(refusal.http_status, refusal.document())
            return None
        return configuration.answers

    def _serve_asks(self) -> None:
        from .serve_answers import ServeAnswerRefused

        answers = self._answer_source()
        if answers is None:
            return
        try:
            asks = answers.asks()
        except ServeAnswerRefused as refusal:
            self._send_json(refusal.http_status, refusal.document())
            return
        except Exception:
            refusal = ServeAnswerRefused("internal", "the ask list could not be read")
            self._send_json(500, refusal.document())
            return
        self._send_json(200, {"ok": True, "asks": asks})

    def _serve_answer(self) -> None:
        from .serve_answers import (
            MAX_ANSWER_BODY_BYTES,
            ServeAnswerRefused,
            decode_answer_body,
            parse_answer_target,
            receipt_document,
        )

        answers = self._answer_source()
        if answers is None:
            return
        declared = self.headers.get("Content-Length")
        digits = "0" if declared is None else declared.strip()
        if not (digits.isascii() and digits.isdigit()):
            self._send_json(400, ServeAnswerRefused("invalid_args", "invalid content length").document())
            return
        digits = digits.lstrip("0") or "0"
        maximum = str(MAX_ANSWER_BODY_BYTES)
        if len(digits) > len(maximum) or (len(digits) == len(maximum) and digits > maximum):
            self._send_json(413, ServeAnswerRefused("invalid_args", "the body is too large").document())
            return
        length = int(digits)
        try:
            deadlines = getattr(self.server, "deadlines", None)
            if length and deadlines is not None:
                deadlines.arm(self.request)
            try:
                raw = self.rfile.read(length) if length else b""
            finally:
                if length and deadlines is not None:
                    deadlines.disarm(self.request)
            if len(raw) != length:
                raise ServeAnswerRefused("invalid_args", "the body is incomplete")
            body = decode_answer_body(raw)
            try:
                query = parse_qs(self.path.partition("?")[2], keep_blank_values=True, max_num_fields=8)
            except ValueError:
                raise ServeAnswerRefused("invalid_args", "too many query fields") from None
            if any(len(values) != 1 for values in query.values()):
                raise ServeAnswerRefused("invalid_args", "query fields must appear once")
            target = parse_answer_target({key: values[0] for key, values in query.items()}, body)
            result = answers.answer(target)
        except ServeAnswerRefused as refusal:
            self._send_json(refusal.http_status, refusal.document())
            return
        except Exception:
            # The answer path's own failure: said, never a dropped socket.
            refusal = ServeAnswerRefused("internal", "the answer could not be completed")
            self._send_json(500, refusal.document())
            return
        self._send_json(200, receipt_document(result))

    def _send_json(self, status: int, document: dict) -> None:
        payload = json.dumps(document, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(payload)

    def _configuration(self) -> ServeConfiguration:
        configuration = getattr(self.server, "serve_configuration", None)
        if not isinstance(configuration, ServeConfiguration):
            return ServeConfiguration()
        return configuration

    def _authenticated(self, expected: bytes | None) -> bool:
        if expected is None:
            return False
        supplied = self.headers.get("Authorization")
        if not isinstance(supplied, str) or not supplied.startswith("Bearer "):
            return False
        try:
            candidate = supplied[7:].encode("ascii")
        except UnicodeEncodeError:
            return False
        return hmac.compare_digest(candidate, expected)

    def _send_authentication_required(self) -> None:
        self.send_response(401)
        self.send_header("WWW-Authenticate", "Bearer")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *_args) -> None:
        """Quiet by design; integrators poll this."""


def _read_core_dashboard() -> dict:
    from .cli_control import CoreConnection, default_socket_path
    from .serve_answers import READ_SOCKET_TIMEOUT_SECONDS

    with CoreConnection(default_socket_path(), timeout=READ_SOCKET_TIMEOUT_SECONDS) as core:
        return core.command("dashboard_feed", {})


def serve(
    *,
    port: int = SERVE_DEFAULT_PORT,
    status_access_token: bytes | None = None,
    allow_anonymous_status: bool = False,
    answers: object | None = None,
) -> None:
    """Blocking loopback server; Ctrl-C stops it."""
    server = create_serve_server(
        port=port,
        status_access_token=status_access_token,
        allow_anonymous_status=allow_anonymous_status,
        answers=answers,
    )
    print(f"jrbar serve: http://127.0.0.1:{int(port)}/status.json")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


def create_serve_server(
    *,
    port: int = SERVE_DEFAULT_PORT,
    home: Path | None = None,
    status_access_token: bytes | None = None,
    allow_anonymous_status: bool = False,
    answers: object | None = None,
    dashboard: Callable[[], dict] | None = None,
) -> ThreadingHTTPServer:
    """Create the loopback server with explicit, testable configuration."""
    configuration = ServeConfiguration(
        home=home,
        status_access_token=status_access_token,
        allow_anonymous_status=allow_anonymous_status,
        answers=answers,
        dashboard=dashboard,
    )
    return _ServeServer(("127.0.0.1", int(port)), _ServeHandler, configuration)


__all__ = [
    "SERVE_DEFAULT_PORT",
    "SERVE_SCHEMA_VERSION",
    "ServeConfiguration",
    "build_serve_document",
    "create_serve_server",
    "serve",
]
