from __future__ import annotations

import json
import re
import shlex
import stat
import sys
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .capacity_types import SourceKey
from .models import HookEvent, parse_utc_datetime
from .origin import origin_label_from_payload
from .private_io import read_private_text
from .product_identity import PRODUCT_DISPLAY_NAME
from .provider_contracts import (
    AdapterIdentifier,
    CapabilityAuthority,
    CapabilityIdentifier,
    ContractValidationError,
    NegotiatedCapability,
    NegotiatedProviderContract,
    ProductCapability,
    ProductCapabilityBinding,
    ProductCapabilityDeclaration,
    ProviderIdentifier,
    SchemaVersion,
    SourceInstanceIdentifier,
    negotiate_provider_contract,
    provider_contract_document,
)
from .provider_facts import ObservationAuthority
from .state_paths import candidate_state_dirs, default_state_dir  # noqa: F401

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10 compatibility.
    tomllib = None

CODEX_EVENTS = (
    "SessionStart",
    "UserPromptSubmit",
    "PreToolUse",
    "PostToolUse",
    "PermissionRequest",
    "PreCompact",
    "PostCompact",
    "SubagentStart",
    "SubagentStop",
    "Stop",
    # Codex 0.153+ runs these at turn abort and at teardown. SessionEnd is
    # the only direct signal that a CLI session closed; without it a
    # Ctrl-C'd Codex sat "Working" until the silence window expired.
    "Interrupt",
    "SessionEnd",
)

CLAUDE_EVENTS = (
    "SessionStart",
    "UserPromptSubmit",
    "PreToolUse",
    "PostToolUse",
    "PostToolUseFailure",
    "PermissionRequest",
    "PermissionDenied",
    "Notification",
    "PreCompact",
    "PostCompact",
    # A worker's row appears when it starts, not only when it reports back:
    # the session's worker count is exact while they run.
    "SubagentStart",
    "SubagentStop",
    "TaskCreated",
    "TaskCompleted",
    "PostModelSwitch",
    "TeammateIdle",
    "Stop",
    # Runs INSTEAD of Stop when the turn ends on an API error, with the
    # error type (rate_limit, overloaded, authentication_failed, ...) and
    # the error text. Without it a rate-limited turn read as a finished one.
    "StopFailure",
    "SessionEnd",
    # An MCP server asking the owner for input (a form or a link) mid tool
    # call, and the owner's answer: the ask's start and end, with the
    # server's own name and question. The shim prints nothing, so Claude
    # shows its own dialog exactly as before.
    "Elicitation",
    "ElicitationResult",
)

GROK_EVENTS = (
    "SessionStart",
    "UserPromptSubmit",
    "PreToolUse",
    "PostToolUse",
    "PostToolUseFailure",
    "PermissionDenied",
    "Notification",
    "PreCompact",
    "PostCompact",
    "SubagentStart",
    "SubagentStop",
    "Stop",
    "StopFailure",
    # Runs INSTEAD of Stop when a turn ends without completing: Ctrl+C or a
    # client stop, a declined permission prompt, the turn limit, or Grok
    # giving up making progress (grok 1.0.41 hook guide). Observation only.
    # Without it a cancelled turn left the row Working until the next
    # prompt. A Grok build that does not know the name skips it.
    "StopCancelled",
    "SessionEnd",
)

DEVIN_EVENTS = (
    "SessionStart",
    "UserPromptSubmit",
    "PreToolUse",
    "PostToolUse",
    "PermissionRequest",
    "PostCompaction",
    "Stop",
    "SessionEnd",
)

# Cursor's own native hook event names (camelCase, per ~/.cursor/hooks.json's
# documented schema) -- registered verbatim, canonicalized on ingest by
# canonical_event_name's alias table. The cursor-agent CLI currently only
# emits the shell-execution pair; the IDE emits the full set.
CURSOR_EVENTS = (
    "sessionStart",
    "beforeSubmitPrompt",
    "preToolUse",
    "postToolUse",
    "postToolUseFailure",
    "beforeShellExecution",
    "afterShellExecution",
    "beforeMCPExecution",
    "afterMCPExecution",
    "subagentStart",
    "subagentStop",
    "preCompact",
    "stop",
    "sessionEnd",
)

# Hermes Agent's native plugin-hook event names (snake_case, declared under
# the hooks: block of ~/.hermes/config.yaml). Turn outcome, session teardown,
# and provider-attempt errors remain distinct at the adapter boundary.
HERMES_EVENTS = (
    "on_session_start",
    "pre_llm_call",
    "pre_tool_call",
    "post_tool_call",
    "subagent_start",
    "subagent_stop",
    "on_session_end",
    "on_session_finalize",
    "api_request_error",
)

# OpenClaw hooks are in-gateway JS handlers, not shell commands -- the
# installed handler (see install.openclaw_handler_source) translates the
# gateway's own events to these canonical names before forwarding, so
# the Python side only ever sees canonical events.
OPENCLAW_EVENTS = (
    "SessionStart",
    "UserPromptSubmit",
    "Stop",
    "SessionEnd",
)

# The OpenCode global plugin bridge emits only canonical JR-Bar event names.
# Native OpenCode events remain inside the installed bridge.
OPENCODE_EVENTS = (
    "SessionStart",
    "UserPromptSubmit",
    "PreToolUse",
    "PostToolUse",
    "PostToolUseFailure",
    "PermissionRequest",
    "Notification",
    "PreCompact",
    "PostCompact",
    "Stop",
    "StopFailure",
    "Interrupt",
    "SessionEnd",
)

# Antigravity's OWN hooks.json event keys -- the three we register, verbatim
# from the lifecycle-hooks specification shipped inside its language_server
# binary (the same binary that parses hooks.json). The hook docs also describe
# SessionStart, PreToolUse and PostInvocation.
#
#   PreToolUse   -- the hook sees every proposed tool call before policy runs.
#                   It carries no fact that a permission prompt is due.
#   PostInvocation -- yields the identical lifecycle fact as PreInvocation (the
#                   work is still ACTIVE) while adding a second hook to a loop
#                   Antigravity documents as synchronous and blocking. Paying
#                   the user's agent latency twice for one fact is not a trade
#                   the ledger needs.
ANTIGRAVITY_EVENTS = (
    "PreInvocation",
    "PostToolUse",
    "Stop",
)

# Only PreToolUse/PostToolUse take Antigravity's grouped {matcher, hooks} shape;
# the rest are flat handler lists. Registering the wrong shape is silently
# accepted config that never fires.
ANTIGRAVITY_GROUPED_EVENTS = frozenset({"PreToolUse", "PostToolUse"})

# Antigravity's hook payload carries NO event name -- its stdin object holds
# conversationId, workspacePaths, transcriptPath, artifactDirectoryPath,
# modelName and the per-event args, and nothing that says which hook fired. The
# installed hook command therefore wraps each payload in a canonical envelope
# before forwarding, exactly as the OpenClaw handler and the OpenCode plugin
# translate their gateways' native events. These are the only names that
# envelope ever emits; Stop and PostToolUse are refined into their failure
# variants at the adapter boundary, from terminationReason and error.
ANTIGRAVITY_CANONICAL_EVENTS = {
    "PreInvocation": "UserPromptSubmit",
    "PostToolUse": "PostToolUse",
    "Stop": "Stop",
}

# Kiro CLI scopes hooks to agent configuration files; JR-Bar owns one
# dedicated agent file (~/.kiro/agents/sidepulse.json) and never edits an
# unmanaged one. Kiro's native event names are camelCase (agentSpawn,
# userPromptSubmit, preToolUse, postToolUse, stop) and normalize through
# canonical_event_name; only agentSpawn needs an explicit alias.
KIRO_EVENTS = (
    "SessionStart",
    "UserPromptSubmit",
    "PreToolUse",
    "PostToolUse",
    "Stop",
)
KIRO_NATIVE_EVENT_NAMES = {
    "SessionStart": "agentSpawn",
    "UserPromptSubmit": "userPromptSubmit",
    "PreToolUse": "preToolUse",
    "PostToolUse": "postToolUse",
    "Stop": "stop",
}
KIRO_MANAGED_DESCRIPTION = (
    f"Kiro agent with {PRODUCT_DISPLAY_NAME} lifecycle monitoring enabled."
)

# Pi (@mariozechner/pi-coding-agent) runs TypeScript extensions in-process
# (Node); JR-Bar owns one file, ~/.pi/agent/extensions/jrbar.ts, that spawns
# the hook shim with a Claude-shaped payload for each lifecycle event. The
# native event names are listed by the extension itself; the Python side only
# ever sees canonical names.
#
# There is no PermissionRequest here, and there is nothing to register for
# one: pi 0.73.1's ``ExtensionEvent`` union (checked in the installed
# package's ``core/extensions/types.d.ts``) has no ``ui_prompt_start`` or
# ``ui_prompt_end`` -- those names were wrong. Pi's tool gate is
# ``tool_call``, and it asks the *extension*, not the person: a handler
# returns ``{block, reason}`` and pi obeys. Nothing in pi ever waits for a
# human to approve a tool, so JR-Bar has no ask to show for it.
PI_EVENTS = (
    "SessionStart",
    "UserPromptSubmit",
    "PreToolUse",
    "PostToolUse",
    "Stop",
    "SessionEnd",
)
PI_NATIVE_EVENT_NAMES = {
    "session_start": "SessionStart",
    # before_agent_start fires once per submitted prompt; turn_start fires
    # once per model turn, so a tool loop re-announced the prompt after
    # every tool result (two UserPromptSubmit records for one prompt).
    "before_agent_start": "UserPromptSubmit",
    "tool_execution_start": "PreToolUse",
    "tool_execution_end": "PostToolUse",
    "agent_end": "Stop",
    "session_shutdown": "SessionEnd",
}
PI_EXTENSION_MARKER = "jrbar-pi-extension-v1"
_PI_EXTENSION_MAX_SOURCE_BYTES = 32 * 1024

ANTIGRAVITY_HOOK_NAME = "jrbar-status"
LEGACY_ANTIGRAVITY_HOOK_NAME = "sidepulse-status"
ANTIGRAVITY_ENVELOPE_KEY = "antigravity"

# The plugin file is versioned so an older install keeps working until the
# next hook refresh or a reinstall replaces it. Ownership is an exact
# comparison against the text of the generation the file's marker names,
# never marker plus arguments: an edited or forged file is still refused.
# Earlier generators stay frozen for the ownership check.
OPENCODE_PLUGIN_MARKER = "jrbar-opencode-plugin-v4"
_OPENCODE_PLUGIN_V3_MARKER = "jrbar-opencode-plugin-v3"
_OPENCODE_PLUGIN_V2_MARKER = "jrbar-opencode-plugin-v2"
_OPENCODE_PLUGIN_V1_MARKER = "jrbar-opencode-plugin-v1"
LEGACY_OPENCODE_PLUGIN_MARKER = "sidepulse-opencode-plugin-v1"
_OPENCODE_PLUGIN_MAX_SOURCE_BYTES = 32 * 1024
OPENCLAW_HANDLER_MARKER = "jrbar-openclaw-handler-v3"
_OPENCLAW_HANDLER_V2_MARKER = "jrbar-openclaw-handler-v2"
LEGACY_OPENCLAW_HANDLER_MARKER = "sidepulse-openclaw-handler-v2"

# Module entry points that mark a hook command as ours. The first two are
# what the installer writes today; the rest were written before the rename
# and stay recognised so installs replace them instead of duplicating.
HOOK_SHIM_NAME = "jrbar-hook"
HOOK_CLIENT_MODULES = (
    "jrbar.hook_client",
    "jrbar.hook_entry",
    "sidepulse.hook_client",
    "sidepulse.hook_entry",
    "sidepulse_cli.hook_entry",
    "agent_monitor.hook_entry",
)
_OPENCLAW_HANDLER_MAX_SOURCE_BYTES = 32 * 1024


def _hook_command_stages(parts: list[str]) -> list[list[str]]:
    stages: list[list[str]] = [[]]
    for part in parts:
        if part in {"|", ";", "&&", "||"}:
            if stages[-1]:
                stages.append([])
            continue
        stages[-1].append(part.rstrip(";"))
    return [stage for stage in stages if stage]


def _jrbar_hook_stage(parts: list[str]) -> list[str] | None:
    package_names = {"jrbar", "sidepulse", "sidepulse_cli", "agent_monitor"}
    for stage in _hook_command_stages(parts):
        if not stage:
            continue
        executable = Path(stage[0])
        interpreter = executable.name.startswith("python") or executable.name in {
            "jrbar-core", "sidepulse", "agent-monitor"
        }
        if executable.is_absolute() and executable.name == HOOK_SHIM_NAME:
            return stage
        if interpreter and len(stage) >= 3 and stage[1] == "-m" and stage[2] in HOOK_CLIENT_MODULES:
            return stage
        if executable.name == "agent-monitor" and len(stage) >= 2 and stage[1] in {"hook-log", "hook-client"}:
            return stage
        if executable.is_absolute() and len(stage) >= 3 and stage[1] == "agent-monitor" and stage[2] in {"hook-log", "hook-client"}:
            return stage
        if interpreter and len(stage) >= 2:
            script = Path(stage[1])
            if script.name == "hook_entry.py" and script.parent.name in package_names:
                return stage
    return None


def _is_jrbar_hook_invocation(parts) -> bool:
    """Ours, in every legacy and current shape we register.

    Legacy installs name hook_entry.py directly; today's invoke the
    module so the entry resolves wherever the package lives; frozen
    builds call the bundled agent-monitor subcommand. A recognizer that
    knew only the first shape would report "hooks not installed" for a
    perfectly working install and re-register duplicates over it.
    """
    return _jrbar_hook_stage(list(parts)) is not None


def _shim_hook_arguments(arguments: list, provider: str) -> bool:
    """``[<jrbar-hook>, --provider, <provider>, --log, <path>]``: the compiled
    shim's argv, the shape every installer writes when the shim exists."""
    return (
        len(arguments) == 5
        and Path(arguments[0]).is_absolute()
        and Path(arguments[0]).name == HOOK_SHIM_NAME
        and arguments[1:4] == ["--provider", provider, "--log"]
    )


def _valid_opencode_hook_arguments(
    arguments: object,
) -> tuple[str, ...] | None:
    if not isinstance(arguments, list) or len(arguments) not in (5, 6, 7):
        return None
    if not all(
        isinstance(argument, str)
        and argument
        and argument.isascii()
        and not any(ord(char) < 32 for char in argument)
        for argument in arguments
    ):
        return None
    package_hook_entries = {
        str(Path(__file__).with_name(name).resolve())
        for name in ("hook_entry.py", "hook_client.py")
    }
    executable_trusted = False
    if Path(arguments[0]).is_absolute():
        try:
            executable_trusted = Path(arguments[0]).resolve() == Path(sys.executable).resolve()
        except OSError:
            executable_trusted = False
    python_shape = (
        len(arguments) == 6
        and Path(arguments[0]).is_absolute()
        and executable_trusted
        and arguments[1] in package_hook_entries
        and arguments[2:5] == ["--provider", "opencode", "--log"]
    )
    # Today's registrations invoke the module, so the entry resolves
    # wherever the package actually lives. Both forms are ours.
    module_shape = (
        len(arguments) == 7
        and Path(arguments[0]).is_absolute()
        and executable_trusted
        and arguments[1] == "-m"
        and arguments[2] in HOOK_CLIENT_MODULES
        and arguments[3:6] == ["--provider", "opencode", "--log"]
    )
    frozen_shape = (
        len(arguments) == 7
        and Path(arguments[0]).is_absolute()
        and executable_trusted
        and arguments[1] == "agent-monitor"
        and arguments[2] in ("hook-log", "hook-client")
        and arguments[3:6] == ["--provider", "opencode", "--log"]
    )
    if not (python_shape or module_shape or frozen_shape or _shim_hook_arguments(arguments, "opencode")):
        return None
    if len(arguments[-1]) > 4096 or "\x00" in arguments[-1]:
        return None
    return tuple(arguments)


def _opencode_plugin_v2_source_for_arguments(hook_arguments: list[str] | tuple[str, ...]) -> str:
    """The generation-2 bridge, frozen for the ownership check."""
    arguments = _valid_opencode_hook_arguments(list(hook_arguments))
    if arguments is None:
        raise ValueError("invalid OpenCode hook arguments")
    encoded_arguments = json.dumps(arguments, separators=(",", ":"))
    return f'''// {_OPENCODE_PLUGIN_V2_MARKER}
const JRBAR_HOOK_ARGS = Object.freeze({encoded_arguments});
const JRBAR_MAX_ID_LENGTH = 128;
const JRBAR_MAX_PAYLOAD_BYTES = 1024;
const JRBAR_MAX_SESSION_LINKS = 512;
const JRBAR_MAX_LINK_DEPTH = 8;

function opaqueIdentifier(value) {{
  return typeof value === "string"
    && value.length > 0
    && value.length <= JRBAR_MAX_ID_LENGTH
    && /^[A-Za-z0-9._:-]+$/.test(value)
    && !/^(?:sk|token|secret|api[_-]?key)[._:-]/i.test(value)
    ? value : undefined;
}}

function boundedSequence(value) {{
  return Number.isSafeInteger(value) && value >= 0 && value <= 1000000000
    ? value
    : undefined;
}}

function boundedTimestamp(value) {{
  return typeof value === "string"
    && value.length <= 64
    && /^\\d{{4}}-\\d{{2}}-\\d{{2}}T\\d{{2}}:\\d{{2}}:\\d{{2}}(?:\\.\\d{{1,9}})?Z$/.test(value)
    ? value
    : undefined;
}}

function eventName(event) {{
  return event && typeof event.type === "string" ? event.type : undefined;
}}

function canonicalEvent(event) {{
  const name = eventName(event);
  if (name === "session.status") {{
    return event.properties?.status?.type === "active" || event.properties?.status?.type === "busy" ? "UserPromptSubmit" : undefined;
  }}
  return {{
    "session.created": "SessionStart",
    "session.idle": "Stop",
    "session.error": "StopFailure",
    "permission.asked": "PermissionRequest",
    "permission.replied": "PostToolUse",
    "question.asked": "Notification",
    "question.replied": "PostToolUse",
    "question.rejected": "PostToolUse",
    "tool.execute.before": "PreToolUse",
    "tool.execute.after": "PostToolUse",
    "session.compacting": "PreCompact",
    "session.compact.before": "PreCompact",
    "session.compacted": "PostCompact",
    "session.compact.after": "PostCompact",
  }}[name];
}}

// A Task subagent runs in a child session whose events carry the child's own
// session id. The plugin remembers child -> parent from session.created and
// session.updated, and stamps a child's events the way Claude stamps a worker:
// agent_id the child, session_id the ROOT session, so the daemon groups the
// child under its session and its asks follow the sub-agent rules. Only the
// two ids are read from info, and each goes through opaqueIdentifier.
const sessionParents = new Map();

function rememberSessionLink(child, parent) {{
  // Re-inserting moves the link to the newest end, so a child that keeps
  // sending events is never the one evicted; an eviction would send that
  // child's next events back to the daemon as a top-level session.
  sessionParents.delete(child);
  sessionParents.set(child, parent);
  while (sessionParents.size > JRBAR_MAX_SESSION_LINKS) {{
    sessionParents.delete(sessionParents.keys().next().value);
  }}
}}

function recordSessionLink(event) {{
  const name = eventName(event);
  if (name !== "session.created" && name !== "session.updated" && name !== "session.deleted") return;
  const properties = event.properties;
  if (!properties || typeof properties !== "object" || Array.isArray(properties)) return;
  const info = properties.info;
  if (!info || typeof info !== "object" || Array.isArray(info)) return;
  const child = opaqueIdentifier(info.id ?? properties.sessionID ?? properties.sessionId);
  if (!child) return;
  if (name === "session.deleted") {{
    sessionParents.delete(child);
    return;
  }}
  const parent = opaqueIdentifier(info.parentID ?? info.parentId);
  if (!parent || parent === child) return;
  rememberSessionLink(child, parent);
}}

// The root session above a child, or undefined for a session with no known
// parent, a cycle, or a chain deeper than the cap: those keep today's
// behaviour and travel as a top-level session.
function rootSessionFor(sessionId) {{
  const seen = new Set([sessionId]);
  let current = sessionId;
  for (let depth = 0; depth <= JRBAR_MAX_LINK_DEPTH; depth += 1) {{
    const parent = sessionParents.get(current);
    if (parent === undefined) return current === sessionId ? undefined : current;
    if (seen.has(parent)) return undefined;
    seen.add(parent);
    rememberSessionLink(current, parent);
    current = parent;
  }}
  return undefined;
}}

// An ask names its request as properties.id; the replied and rejected events
// that close it name the same request as properties.requestID.
function isAsk(event) {{
  const name = eventName(event);
  return name === "permission.asked" || name === "question.asked";
}}

function payloadFor(event) {{
  if (!event || typeof event !== "object") return undefined;
  // Before the canonicalEvent gate: session.updated is never forwarded, and
  // the map must be current before this event's own payload is built.
  recordSessionLink(event);
  const hookEventName = canonicalEvent(event);
  if (!hookEventName) return undefined;
  const payload = {{ hook_event_name: hookEventName }};
  const properties = event.properties;
  if (!properties || typeof properties !== "object" || Array.isArray(properties)) return undefined;
  const ask = isAsk(event);
  const sessionId = opaqueIdentifier(properties.sessionID ?? properties.sessionId);
  const workId = opaqueIdentifier(properties.workID ?? properties.workId);
  const rawRequestId = ask ? properties.id : (properties.requestID ?? properties.requestId);
  const requestId = opaqueIdentifier(rawRequestId);
  if ((properties.sessionID ?? properties.sessionId) !== undefined && !sessionId) return undefined;
  if ((properties.workID ?? properties.workId) !== undefined && !workId) return undefined;
  // A malformed id on an ask is forwarded without it: a dropped ask is worse
  // than one the daemon reports honestly as keyless. A reply that names no
  // valid request resolves nothing, so it is dropped.
  if (!ask && rawRequestId !== undefined && !requestId) return undefined;
  const sequence = boundedSequence(properties.sequence);
  const timestamp = boundedTimestamp(properties.timestamp);
  const rootId = sessionId ? rootSessionFor(sessionId) : undefined;
  if (rootId) {{
    payload.session_id = rootId;
    payload.agent_id = sessionId;
  }} else if (sessionId) {{
    payload.session_id = sessionId;
  }}
  if (workId) payload.work_id = workId;
  if (requestId) payload.request_id = requestId;
  if (sequence !== undefined) payload.sequence = sequence;
  if (timestamp) payload.timestamp = timestamp;
  if (hookEventName === "Notification") payload.notification_type = "input_required";
  const encoded = JSON.stringify(payload);
  return encoded.length <= JRBAR_MAX_PAYLOAD_BYTES ? encoded : undefined;
}}

let ingressTail = Promise.resolve();

async function forwardOne(encodedPayload) {{
  try {{
    const child = Bun.spawn(JRBAR_HOOK_ARGS, {{ stdin: "pipe", stdout: "ignore", stderr: "ignore" }});
    child.stdin.write(encodedPayload);
    child.stdin.end();
    await child.exited;
  }} catch {{}}
}}

function forward(encodedPayload) {{
  const admitted = ingressTail.then(
    () => forwardOne(encodedPayload),
    () => forwardOne(encodedPayload),
  );
  ingressTail = admitted;
  return admitted;
}}

const JRBarPlugin = {{
  event: async ({{ event }}) => {{
    const payload = payloadFor(event);
    if (payload) await forward(payload);
  }},
}};

export default JRBarPlugin;
'''


def _opencode_plugin_v3_source_for_arguments(hook_arguments: list[str] | tuple[str, ...]) -> str:
    """Build one local plugin with the V1 server and V2 setup entry points."""
    source = _opencode_plugin_v2_source_for_arguments(hook_arguments)
    bridge = source.removesuffix("export default JRBarPlugin;\n")
    bridge = bridge.replace(_OPENCODE_PLUGIN_V2_MARKER, _OPENCODE_PLUGIN_V3_MARKER, 1)
    return bridge + r'''
const V2_EVENTS = [
  "session.created", "session.deleted",
  "session.execution.started", "session.execution.succeeded",
  "session.execution.failed", "session.execution.interrupted",
  "permission.asked", "permission.replied",
  "form.created", "form.replied", "form.cancelled",
];
const V2_EVENT_NAMES = {
  "session.execution.started": "session.status",
  "session.execution.succeeded": "session.idle",
  "session.execution.failed": "session.error",
  "session.execution.interrupted": "session.idle",
  "session.deleted": "session.idle",
  "form.created": "question.asked",
  "form.replied": "question.replied",
  "form.cancelled": "question.rejected",
};

function v2Event(event) {
  const data = event.data;
  if (!data || typeof data !== "object") return undefined;
  const sessionID = data.form?.sessionID ?? data.sessionID;
  if (!opaqueIdentifier(sessionID) || sessionID === "global") return undefined;
  const type = V2_EVENT_NAMES[event.type] ?? event.type;
  const properties = { sessionID };
  if (type === "session.created") {
    properties.info = { id: sessionID, parentID: data.parentID };
  }
  if (type === "session.status") properties.status = { type: "busy" };
  if (type === "question.asked" || type === "permission.asked") properties.id = data.form?.id ?? data.id;
  if (type === "question.replied" || type === "question.rejected") properties.requestID = data.id;
  if (type === "permission.replied") properties.requestID = data.requestID;
  return { type, properties };
}

let deciding = 0;
const DECIDE_UNAVAILABLE = 75; // EX_TEMPFAIL from jrbar-hook
const PERMISSION_REPLAY_MS = 50000;

async function offerPermission(ctx, data, observation, payload, signal) {
  deciding += 1;
  try {
    const proc = Bun.spawn([...JRBAR_HOOK_ARGS, "--decide"], {
      stdin: "pipe", stdout: "pipe", stderr: "ignore",
    });
    proc.stdin.write(JSON.stringify(payload));
    proc.stdin.end();
    const output = await new Response(proc.stdout).text();
    const exitCode = await proc.exited;
    if (signal.aborted) return;
    if (exitCode === DECIDE_UNAVAILABLE) {
      await forward(observation);
      return;
    }
    if (exitCode !== 0 || !output) return;
    const verdict = JSON.parse(output)?.hookSpecificOutput;
    const decision = verdict?.decision?.behavior;
    if (verdict?.hookEventName !== "PermissionRequest" || !["allow", "deny", "always"].includes(decision)) return;
    const reply = { allow: "once", deny: "reject", always: "always" }[decision];
    if (reply === "always" && !payload.opencode_can_remember) return;
    await ctx.permission.reply({ sessionID: data.sessionID, requestID: data.id, decision: reply });
  } catch {
    // The native prompt can settle before the hook's reply reaches the server.
  } finally {
    deciding -= 1;
  }
}

function permissionPreview(data) {
  if (!opaqueIdentifier(data.action) || !Array.isArray(data.resources)
      || data.resources.length !== 1 || typeof data.resources[0] !== "string"
      || !data.resources[0].trim() || data.resources[0].length > 2000) return undefined;
  return data.resources[0];
}

async function observeV2(ctx, event, signal) {
  const translated = v2Event(event);
  if (!translated) return;
  const asked = event.type === "permission.asked";
  const seenAt = Date.now();
  if (asked || event.type === "permission.replied") {
    translated.properties.timestamp = new Date(seenAt).toISOString();
  }
  const observationFor = (encoded) => asked
    ? JSON.stringify({ ...JSON.parse(encoded), opencode_observe_until: (seenAt + PERMISSION_REPLAY_MS) / 1000 })
    : encoded;
  if (asked && deciding < 16 && JRBAR_HOOK_ARGS[0].endsWith("/jrbar-hook")) {
    const data = event.data;
    const resource = permissionPreview(data);
    if (resource && opaqueIdentifier(data.id)) {
      // A restarted plugin may have missed session.created for this worker.
      const session = await ctx.session.get({ sessionID: data.sessionID }).catch(() => undefined);
      if (session) {
        const parent = opaqueIdentifier(session.parentID);
        if (parent) rememberSessionLink(data.sessionID, parent);
        const encoded = payloadFor(translated);
        if (encoded) {
          const payload = {
            ...JSON.parse(encoded),
            tool_name: data.action,
            tool_input: data.action === "bash" ? { command: resource } : { path: resource },
            opencode_can_remember: Array.isArray(data.save) && data.save.length > 0,
          };
          if (!signal.aborted) void offerPermission(ctx, data, observationFor(encoded), payload, signal);
          return;
        }
      }
    }
  }
  const encoded = payloadFor(translated);
  if (!encoded) return;
  if (event.type === "session.deleted") {
    sessionParents.delete(translated.properties.sessionID);
    await forward(JSON.stringify({ ...JSON.parse(encoded), hook_event_name: "SessionEnd" }));
  } else if (event.type === "session.execution.interrupted") {
    await forward(JSON.stringify({ ...JSON.parse(encoded), hook_event_name: "Interrupt" }));
  } else {
    await forward(observationFor(encoded));
  }
}

export default {
  id: "jrbar",
  async server() {
    return {
      event: ({ event }) => {
        if (event.type === "session.created" && event.properties?.info?.id) {
          event = { ...event, properties: { ...event.properties, sessionID: event.properties.info.id } };
        }
        return JRBarPlugin.event({ event });
      },
    };
  },
  setup(ctx) {
    const controller = new AbortController();
    const { signal } = controller;
    void (async () => {
      for await (const event of ctx.event.subscribe({ types: V2_EVENTS, signal })) {
        if (signal.aborted) break;
        await observeV2(ctx, event, signal);
      }
    })().catch(() => {});
    return () => controller.abort();
  },
};
'''


def opencode_plugin_source_for_arguments(hook_arguments: list[str] | tuple[str, ...]) -> str:
    source = _opencode_plugin_v3_source_for_arguments(hook_arguments)
    source = source.replace(_OPENCODE_PLUGIN_V3_MARKER, OPENCODE_PLUGIN_MARKER, 1)
    source = source.replace(
        '  const ask = isAsk(event);',
        """  if (hookEventName === "StopFailure") {
    const error = properties.error;
    const name = typeof error?.name === "string" && error.name.length <= 64
      ? opaqueIdentifier(error.name) : undefined;
    const status = error?.data?.statusCode ?? error?.statusCode;
    if (name === "MessageAbortedError") payload.hook_event_name = "Interrupt";
    else if (status === 429) payload.error = "rate_limit";
    else if (name) payload.error = name;
    else if ([error, error?.name, error?.message, error?.data?.message]
      .some(value => typeof value === "string" && value.trim())) {
      payload.error = "UnclassifiedError";
    }
  }
  const ask = isAsk(event);""",
        1,
    )
    return source.replace(
        '  if (type === "session.status") properties.status = { type: "busy" };',
        '  if (type === "session.status") properties.status = { type: "busy" };\n'
        '  if (type === "session.error") properties.error = data.error;',
        1,
    )


def _opencode_plugin_v1_source_for_arguments(hook_arguments: list[str] | tuple[str, ...]) -> str:
    """The generation-1 OpenCode plugin exactly as it shipped, frozen.

    Do not edit. A file carrying the v1 marker is ours only when it equals
    this text for its own arguments, so this is the definition of what v1
    was, and the pre-rename generator below derives from it. The current
    template lives in ``opencode_plugin_source_for_arguments``.
    """
    arguments = _valid_opencode_hook_arguments(list(hook_arguments))
    if arguments is None:
        raise ValueError("invalid OpenCode hook arguments")
    encoded_arguments = json.dumps(arguments, separators=(",", ":"))
    return f'''// {_OPENCODE_PLUGIN_V1_MARKER}
const JRBAR_HOOK_ARGS = Object.freeze({encoded_arguments});
const JRBAR_MAX_ID_LENGTH = 128;
const JRBAR_MAX_PAYLOAD_BYTES = 1024;

function opaqueIdentifier(value) {{
  return typeof value === "string"
    && value.length > 0
    && value.length <= JRBAR_MAX_ID_LENGTH
    && /^[A-Za-z0-9._:-]+$/.test(value)
    && !/^(?:sk|token|secret|api[_-]?key)[._:-]/i.test(value)
    ? value : undefined;
}}

function boundedSequence(value) {{
  return Number.isSafeInteger(value) && value >= 0 && value <= 1000000000
    ? value
    : undefined;
}}

function boundedTimestamp(value) {{
  return typeof value === "string"
    && value.length <= 64
    && /^\\d{{4}}-\\d{{2}}-\\d{{2}}T\\d{{2}}:\\d{{2}}:\\d{{2}}(?:\\.\\d{{1,9}})?Z$/.test(value)
    ? value
    : undefined;
}}

function eventName(event) {{
  return event && typeof event.type === "string" ? event.type : undefined;
}}

function canonicalEvent(event) {{
  const name = eventName(event);
  if (name === "session.status") {{
    return event.properties?.status?.type === "active" || event.properties?.status?.type === "busy" ? "UserPromptSubmit" : undefined;
  }}
  return {{
    "session.created": "SessionStart",
    "session.idle": "Stop",
    "session.error": "StopFailure",
    "permission.asked": "PermissionRequest",
    "permission.replied": "PostToolUse",
    "question.asked": "Notification",
    "question.replied": "PostToolUse",
    "question.rejected": "PostToolUse",
    "tool.execute.before": "PreToolUse",
    "tool.execute.after": "PostToolUse",
    "session.compacting": "PreCompact",
    "session.compact.before": "PreCompact",
    "session.compacted": "PostCompact",
    "session.compact.after": "PostCompact",
  }}[name];
}}

function payloadFor(event) {{
  if (!event || typeof event !== "object") return undefined;
  const hookEventName = canonicalEvent(event);
  if (!hookEventName) return undefined;
  const payload = {{ hook_event_name: hookEventName }};
  const properties = event.properties;
  if (!properties || typeof properties !== "object" || Array.isArray(properties)) return undefined;
  const sessionId = opaqueIdentifier(properties.sessionID ?? properties.sessionId);
  const workId = opaqueIdentifier(properties.workID ?? properties.workId);
  const requestId = opaqueIdentifier(properties.requestID ?? properties.requestId);
  if ((properties.sessionID ?? properties.sessionId) !== undefined && !sessionId) return undefined;
  if ((properties.workID ?? properties.workId) !== undefined && !workId) return undefined;
  if ((properties.requestID ?? properties.requestId) !== undefined && !requestId) return undefined;
  const sequence = boundedSequence(properties.sequence);
  const timestamp = boundedTimestamp(properties.timestamp);
  if (sessionId) payload.session_id = sessionId;
  if (workId) payload.work_id = workId;
  if (requestId) payload.request_id = requestId;
  if (sequence !== undefined) payload.sequence = sequence;
  if (timestamp) payload.timestamp = timestamp;
  if (hookEventName === "Notification") payload.notification_kind = "input_required";
  const encoded = JSON.stringify(payload);
  return encoded.length <= JRBAR_MAX_PAYLOAD_BYTES ? encoded : undefined;
}}

let ingressTail = Promise.resolve();

async function forwardOne(encodedPayload) {{
  try {{
    const child = Bun.spawn(JRBAR_HOOK_ARGS, {{ stdin: "pipe", stdout: "ignore", stderr: "ignore" }});
    child.stdin.write(encodedPayload);
    child.stdin.end();
    await child.exited;
  }} catch {{}}
}}

function forward(encodedPayload) {{
  const admitted = ingressTail.then(
    () => forwardOne(encodedPayload),
    () => forwardOne(encodedPayload),
  );
  ingressTail = admitted;
  return admitted;
}}

const JRBarPlugin = {{
  event: async ({{ event }}) => {{
    const payload = payloadFor(event);
    if (payload) await forward(payload);
  }},
}};

export default JRBarPlugin;
'''


def _opencode_plugin_v2_initial_source_for_arguments(
    hook_arguments: list[str] | tuple[str, ...],
) -> str:
    """The initial generation-2 bridge (4bd65eba8), frozen for ownership checks."""
    return _opencode_plugin_v1_source_for_arguments(hook_arguments).replace(
        f"// {_OPENCODE_PLUGIN_V1_MARKER}\n",
        f"// {_OPENCODE_PLUGIN_V2_MARKER}\n",
        1,
    )


def _opencode_plugin_v2_ask_source_for_arguments(
    hook_arguments: list[str] | tuple[str, ...],
) -> str:
    """The ask-keyed generation-2 bridge (0899ac196), frozen for ownership checks."""
    source = _opencode_plugin_v2_initial_source_for_arguments(hook_arguments)
    source = source.replace(
        "function payloadFor(event) {",
        "// An ask names its request as properties.id; the replied and rejected events\n"
        "// that close it name the same request as properties.requestID.\n"
        "function isAsk(event) {\n"
        "  const name = eventName(event);\n"
        '  return name === "permission.asked" || name === "question.asked";\n'
        "}\n\n"
        "function payloadFor(event) {",
        1,
    )
    source = source.replace(
        "  const sessionId = opaqueIdentifier(properties.sessionID ?? properties.sessionId);\n"
        "  const workId = opaqueIdentifier(properties.workID ?? properties.workId);\n"
        "  const requestId = opaqueIdentifier(properties.requestID ?? properties.requestId);\n"
        "  if ((properties.sessionID ?? properties.sessionId) !== undefined && !sessionId) return undefined;\n"
        "  if ((properties.workID ?? properties.workId) !== undefined && !workId) return undefined;\n"
        "  if ((properties.requestID ?? properties.requestId) !== undefined && !requestId) return undefined;",
        "  const ask = isAsk(event);\n"
        "  const sessionId = opaqueIdentifier(properties.sessionID ?? properties.sessionId);\n"
        "  const workId = opaqueIdentifier(properties.workID ?? properties.workId);\n"
        "  const rawRequestId = ask ? properties.id : (properties.requestID ?? properties.requestId);\n"
        "  const requestId = opaqueIdentifier(rawRequestId);\n"
        "  if ((properties.sessionID ?? properties.sessionId) !== undefined && !sessionId) return undefined;\n"
        "  if ((properties.workID ?? properties.workId) !== undefined && !workId) return undefined;\n"
        "  // A malformed id on an ask is forwarded without it: a dropped ask is worse\n"
        "  // than one the daemon reports honestly as keyless. A reply that names no\n"
        "  // valid request resolves nothing, so it is dropped.\n"
        "  if (!ask && rawRequestId !== undefined && !requestId) return undefined;",
        1,
    )
    return source.replace(
        '  if (hookEventName === "Notification") payload.notification_kind = "input_required";',
        '  if (hookEventName === "Notification") payload.notification_type = "input_required";',
        1,
    )


def _opencode_plugin_v3_initial_source_for_arguments(
    hook_arguments: list[str] | tuple[str, ...],
) -> str:
    """The initial generation-3 bridge (151c8e8b9), frozen for ownership checks."""
    source = _opencode_plugin_v3_source_for_arguments(hook_arguments)
    source = source.replace(
        "let deciding = 0;\n"
        "const DECIDE_UNAVAILABLE = 75; // EX_TEMPFAIL from jrbar-hook\n"
        "const PERMISSION_REPLAY_MS = 50000;\n\n"
        "async function offerPermission(ctx, data, observation, payload, signal) {",
        "let deciding = 0;\n\n"
        "async function offerPermission(ctx, data, payload, signal) {",
        1,
    )
    source = source.replace(
        "    const exitCode = await proc.exited;\n"
        "    if (signal.aborted) return;\n"
        "    if (exitCode === DECIDE_UNAVAILABLE) {\n"
        "      await forward(observation);\n"
        "      return;\n"
        "    }\n"
        "    if (exitCode !== 0 || !output) return;",
        "    if (await proc.exited !== 0 || !output || signal.aborted) return;",
        1,
    )
    source = source.replace(
        '  const asked = event.type === "permission.asked";\n'
        "  const seenAt = Date.now();\n"
        '  if (asked || event.type === "permission.replied") {\n'
        "    translated.properties.timestamp = new Date(seenAt).toISOString();\n"
        "  }\n"
        "  const observationFor = (encoded) => asked\n"
        "    ? JSON.stringify({ ...JSON.parse(encoded), opencode_observe_until: (seenAt + PERMISSION_REPLAY_MS) / 1000 })\n"
        "    : encoded;\n"
        '  if (asked && deciding < 16 && JRBAR_HOOK_ARGS[0].endsWith("/jrbar-hook")) {',
        '  if (event.type === "permission.asked" && deciding < 16 && JRBAR_HOOK_ARGS[0].endsWith("/jrbar-hook")) {',
        1,
    )
    source = source.replace(
        "          if (!signal.aborted) void offerPermission(ctx, data, observationFor(encoded), payload, signal);",
        "          if (!signal.aborted) void offerPermission(ctx, data, payload, signal);",
        1,
    )
    return source.replace(
        "  } else {\n"
        "    await forward(observationFor(encoded));\n"
        "  }",
        "  } else {\n"
        "    await forward(encoded);\n"
        "  }",
        1,
    )


def _opencode_plugin_v4_initial_source_for_arguments(
    hook_arguments: list[str] | tuple[str, ...],
) -> str:
    """The initial generation-4 bridge (c5b91682a), frozen for ownership checks."""
    return opencode_plugin_source_for_arguments(hook_arguments).replace(
        "    else if (name) payload.error = name;\n"
        "    else if ([error, error?.name, error?.message, error?.data?.message]\n"
        '      .some(value => typeof value === "string" && value.trim())) {\n'
        '      payload.error = "UnclassifiedError";\n'
        "    }",
        "    else if (name) payload.error = name;",
        1,
    )


def _opencode_plugin_generations() -> tuple[tuple[str, tuple[Callable[[tuple[str, ...]], str], ...]], ...]:
    """Each generation's opening (marker and arguments line) and its exact builders."""
    return (
        (
            f"// {OPENCODE_PLUGIN_MARKER}\nconst JRBAR_HOOK_ARGS = Object.freeze(",
            (
                opencode_plugin_source_for_arguments,
                _opencode_plugin_v4_initial_source_for_arguments,
            ),
        ),
        (
            f"// {_OPENCODE_PLUGIN_V3_MARKER}\nconst JRBAR_HOOK_ARGS = Object.freeze(",
            (
                _opencode_plugin_v3_source_for_arguments,
                _opencode_plugin_v3_initial_source_for_arguments,
            ),
        ),
        (
            f"// {_OPENCODE_PLUGIN_V2_MARKER}\nconst JRBAR_HOOK_ARGS = Object.freeze(",
            (
                _opencode_plugin_v2_source_for_arguments,
                _opencode_plugin_v2_ask_source_for_arguments,
                _opencode_plugin_v2_initial_source_for_arguments,
            ),
        ),
        (
            f"// {_OPENCODE_PLUGIN_V1_MARKER}\nconst JRBAR_HOOK_ARGS = Object.freeze(",
            (_opencode_plugin_v1_source_for_arguments,),
        ),
        (
            f"// {LEGACY_OPENCODE_PLUGIN_MARKER}\nconst SIDEPULSE_HOOK_ARGS = Object.freeze(",
            (legacy_opencode_plugin_source_for_arguments,),
        ),
    )


def managed_opencode_plugin_log_path(text: str) -> Path | None:
    """The log path of an exact JR-Bar plugin of any generation, else None.

    The marker line picks the generation, and the text must then equal one of
    that generation's frozen shipped outputs for the arguments it names.
    """
    for marker, builders in _opencode_plugin_generations():
        if not text.startswith(marker):
            continue
        end = text.find(");\n", len(marker))
        if end < 0:
            return None
        try:
            arguments = json.loads(text[len(marker):end])
        except json.JSONDecodeError:
            return None
        valid_arguments = _valid_opencode_hook_arguments(arguments)
        if valid_arguments is None or not any(text == build(valid_arguments) for build in builders):
            return None
        return Path(valid_arguments[-1])
    return None


def _valid_openclaw_hook_arguments(arguments: object) -> tuple[str, ...] | None:
    if not isinstance(arguments, list) or len(arguments) not in (5, 7):
        return None
    if not all(
        isinstance(argument, str)
        and argument
        and argument.isascii()
        and not any(ord(character) < 32 for character in argument)
        for argument in arguments
    ):
        return None
    if len(arguments) == 5:
        if not _shim_hook_arguments(arguments, "openclaw"):
            return None
    else:
        module_shape = arguments[1] == "-m" and arguments[2] in HOOK_CLIENT_MODULES
        frozen_shape = arguments[1:3] == ["agent-monitor", "hook-client"]
        if not (module_shape or frozen_shape):
            return None
        if arguments[3:6] != ["--provider", "openclaw", "--log"]:
            return None
    log_path = Path(arguments[-1]).expanduser()
    if (
        not log_path.is_absolute()
        or len(arguments[0]) > 4096
        or len(arguments[-1]) > 4096
        or "\x00" in arguments[0]
        or "\x00" in arguments[-1]
    ):
        return None
    return tuple(arguments)


def openclaw_handler_source_for_arguments(
    hook_arguments: list[str] | tuple[str, ...],
) -> str:
    """Build the exact bounded, ordered OpenClaw event bridge."""
    arguments = _valid_openclaw_hook_arguments(list(hook_arguments))
    if arguments is None:
        raise ValueError("invalid OpenClaw hook arguments")
    encoded_arguments = json.dumps(arguments, separators=(",", ":"))
    return f'''// Managed by JR-Bar -- {OPENCLAW_HANDLER_MARKER}
const JRBAR_HOOK_ARGS = Object.freeze({encoded_arguments});
import {{ spawn }} from "node:child_process";

const JRBAR_MAX_ID_LENGTH = 128;
const JRBAR_MAX_PAYLOAD_BYTES = 1024;

const EVENT_MAP = {{
  "command:new": "SessionStart",
  "message:received": "UserPromptSubmit",
  "message:sent": "Stop",
  "command:stop": "SessionEnd",
}};

let ingressTail = Promise.resolve();

function opaqueIdentifier(value) {{
  return typeof value === "string"
    && value.length > 0
    && value.length <= JRBAR_MAX_ID_LENGTH
    && /^[A-Za-z0-9._:-]+$/.test(value)
    && !/^(?:sk|token|secret|api[_-]?key)[._:-]/i.test(value)
    ? value : undefined;
}}

async function forward(payload) {{
  try {{
    await new Promise((resolve) => {{
      const child = spawn(
        JRBAR_HOOK_ARGS[0],
        JRBAR_HOOK_ARGS.slice(1),
        {{ stdio: ["pipe", "ignore", "ignore"] }},
      );
      child.once("close", resolve);
      child.once("error", resolve);
      child.stdin.on("error", () => {{}});
      child.stdin.end(payload);
    }});
  }} catch {{}}
}}

const handler = async (event) => {{
  const mapped = EVENT_MAP[`${{event.type}}:${{event.action}}`];
  if (!mapped) return;
  const sessionId = opaqueIdentifier(event.sessionKey);
  if (event.sessionKey !== undefined && !sessionId) return;
  const entry = event.context?.sessionEntry;
  const spawnedBy = opaqueIdentifier(entry?.spawnedBy ?? event.context?.spawnedBy);
  const spawnedBySessionId = opaqueIdentifier(entry?.spawnedBySessionId ?? event.context?.spawnedBySessionId);
  const payload = JSON.stringify({{
    hook_event_name: mapped,
    session_id: sessionId ?? null,
    ...(spawnedBy ? {{ spawnedBy }} : {{}}),
    ...(spawnedBySessionId ? {{ spawnedBySessionId }} : {{}}),
    logged_at: new Date().toISOString(),
  }});
  if (payload.length > JRBAR_MAX_PAYLOAD_BYTES) return;
  const admitted = ingressTail.then(
    () => forward(payload),
    () => forward(payload),
  );
  ingressTail = admitted;
  await admitted;
}};

export default handler;
'''


def _openclaw_handler_v2_source_for_arguments(
    hook_arguments: list[str] | tuple[str, ...],
) -> str:
    """Build the exact bounded, ordered OpenClaw event bridge."""
    arguments = _valid_openclaw_hook_arguments(list(hook_arguments))
    if arguments is None:
        raise ValueError("invalid OpenClaw hook arguments")
    encoded_arguments = json.dumps(arguments, separators=(",", ":"))
    return f'''// Managed by JR-Bar -- {_OPENCLAW_HANDLER_V2_MARKER}
const JRBAR_HOOK_ARGS = Object.freeze({encoded_arguments});
import {{ spawn }} from "node:child_process";

const JRBAR_MAX_ID_LENGTH = 128;
const JRBAR_MAX_PAYLOAD_BYTES = 1024;

const EVENT_MAP = {{
  "command:new": "SessionStart",
  "message:received": "UserPromptSubmit",
  "message:sent": "Stop",
  "command:stop": "SessionEnd",
}};

let ingressTail = Promise.resolve();

function opaqueIdentifier(value) {{
  return typeof value === "string"
    && value.length > 0
    && value.length <= JRBAR_MAX_ID_LENGTH
    && /^[A-Za-z0-9._:-]+$/.test(value)
    && !/^(?:sk|token|secret|api[_-]?key)[._:-]/i.test(value)
    ? value : undefined;
}}

async function forward(payload) {{
  try {{
    await new Promise((resolve) => {{
      const child = spawn(
        JRBAR_HOOK_ARGS[0],
        JRBAR_HOOK_ARGS.slice(1),
        {{ stdio: ["pipe", "ignore", "ignore"] }},
      );
      child.once("close", resolve);
      child.once("error", resolve);
      child.stdin.on("error", () => {{}});
      child.stdin.end(payload);
    }});
  }} catch {{}}
}}

const handler = async (event) => {{
  const mapped = EVENT_MAP[`${{event.type}}:${{event.action}}`];
  if (!mapped) return;
  const sessionId = opaqueIdentifier(event.sessionKey);
  if (event.sessionKey !== undefined && !sessionId) return;
  const payload = JSON.stringify({{
    hook_event_name: mapped,
    session_id: sessionId ?? null,
    logged_at: new Date().toISOString(),
  }});
  if (payload.length > JRBAR_MAX_PAYLOAD_BYTES) return;
  const admitted = ingressTail.then(
    () => forward(payload),
    () => forward(payload),
  );
  ingressTail = admitted;
  await admitted;
}};

export default handler;
'''


def managed_openclaw_handler_log_path(text: str) -> Path | None:
    marker = (
        f"// Managed by JR-Bar -- {OPENCLAW_HANDLER_MARKER}\n"
        "const JRBAR_HOOK_ARGS = Object.freeze("
    )
    legacy_marker = (
        f"// Managed by SidePulse -- {LEGACY_OPENCLAW_HANDLER_MARKER}\n"
        "const SIDEPULSE_HOOK_ARGS = Object.freeze("
    )
    v2_marker = marker.replace(OPENCLAW_HANDLER_MARKER, _OPENCLAW_HANDLER_V2_MARKER)
    v2 = text.startswith(v2_marker)
    legacy = text.startswith(legacy_marker)
    if v2:
        marker = v2_marker
    elif legacy:
        marker = legacy_marker
    elif not text.startswith(marker):
        return None
    end = text.find(");\n", len(marker))
    if end < 0:
        return None
    try:
        arguments = json.loads(text[len(marker):end])
    except json.JSONDecodeError:
        return None
    valid_arguments = _valid_openclaw_hook_arguments(arguments)
    if valid_arguments is None:
        return None
    expected = (
        legacy_openclaw_handler_source_for_arguments(valid_arguments)
        if legacy
        else _openclaw_handler_v2_source_for_arguments(valid_arguments) if v2
        else openclaw_handler_source_for_arguments(valid_arguments)
    )
    if text != expected:
        return None
    return Path(valid_arguments[-1])


@dataclass(frozen=True)
class ProviderConfig:
    provider: str
    config_path: Path
    exists: bool
    hooks_enabled: bool
    hook_events: tuple[str, ...]
    log_paths: tuple[Path, ...]
    managed: bool = False
    active_hook_events: tuple[str, ...] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "provider": self.provider,
            "config_path": str(self.config_path),
            "exists": self.exists,
            "hooks_enabled": self.hooks_enabled,
            "hook_events": list(self.hook_events),
            "log_paths": [str(path) for path in self.log_paths],
            "managed": self.managed,
        }


@dataclass(frozen=True)
class ProviderSpec:
    provider: str
    label: str
    events: tuple[str, ...]
    config_kind: str
    config_path: Callable[[Path | None], Path]
    detector: Callable[[Path | None], ProviderConfig]


@dataclass(frozen=True, slots=True)
class ProviderSourceRegistration:
    provider_id: ProviderIdentifier
    adapter_id: AdapterIdentifier
    source_instance_id: SourceInstanceIdentifier
    observation_authority: ObservationAuthority
    capability_versions: tuple[
        tuple[CapabilityIdentifier, tuple[SchemaVersion, ...]], ...
    ]

    def __post_init__(self) -> None:
        if not (
            type(self.provider_id) is ProviderIdentifier
            and type(self.adapter_id) is AdapterIdentifier
            and type(self.source_instance_id) is SourceInstanceIdentifier
            and type(self.observation_authority) is ObservationAuthority
            and type(self.capability_versions) is tuple
            and self.capability_versions
        ):
            raise ContractValidationError("invalid provider source registration")
        for row in self.capability_versions:
            if not (
                type(row) is tuple
                and len(row) == 2
                and type(row[0]) is CapabilityIdentifier
                and type(row[1]) is tuple
                and row[1]
                and all(type(version) is SchemaVersion for version in row[1])
            ):
                raise ContractValidationError("invalid provider source registration")
        capability_ids = tuple(row[0] for row in self.capability_versions)
        if len(capability_ids) != len(set(capability_ids)):
            raise ContractValidationError("duplicate registered capability")


@dataclass(frozen=True, slots=True)
class NegotiatedProviderSource:
    source_key: SourceKey
    registration: ProviderSourceRegistration
    contract: NegotiatedProviderContract
    declared_capability_id: CapabilityIdentifier
    declared_capability_version: SchemaVersion
    negotiated_capability: NegotiatedCapability | None

    def __post_init__(self) -> None:
        if not (
            type(self.source_key) is SourceKey
            and type(self.registration) is ProviderSourceRegistration
            and type(self.contract) is NegotiatedProviderContract
            and type(self.declared_capability_id) is CapabilityIdentifier
            and type(self.declared_capability_version) is SchemaVersion
            and (
                self.negotiated_capability is None
                or type(self.negotiated_capability) is NegotiatedCapability
            )
        ):
            raise ContractValidationError("invalid negotiated provider source")
        expected_key = SourceKey(
            self.registration.provider_id.value,
            self.registration.adapter_id.value,
            self.registration.source_instance_id.value,
            self.declared_capability_id.value,
        )
        if self.source_key != expected_key:
            raise ContractValidationError("invalid negotiated provider source")

    @property
    def observation_invocation_allowed(self) -> bool:
        """Whether this exact capability row is eligible for read invocation."""
        return (
            self.negotiated_capability is not None
            and self.negotiated_capability.authority
            in {CapabilityAuthority.DISCOVERY, CapabilityAuthority.OBSERVATION}
            and self.contract.observation_invocation_allowed
        )


def default_log_path(provider: str, home: Path | None = None) -> Path:
    suffix = "jsonl"
    return default_state_dir(home) / f"{provider}.{suffix}"


def default_codex_config_path(home: Path | None = None) -> Path:
    """Codex's ``config.toml``. With no ``home`` it is the default instance's:
    inside ``CODEX_HOME`` when the environment names a folder, else
    ``~/.codex`` (provider_homes). A given ``home`` stands in for the user's
    home folder (a test, a dry run elsewhere), and the environment is not
    consulted for it."""
    if home is None:
        from .provider_homes import primary_codex_home

        return primary_codex_home() / "config.toml"
    return home / ".codex" / "config.toml"


def detect_codex_config(home: Path | None = None) -> ProviderConfig:
    config_path = default_codex_config_path(home)
    if not config_path.exists():
        return ProviderConfig("codex", config_path, False, False, (), ())

    try:
        text = config_path.read_text()
    except (OSError, UnicodeDecodeError):
        # Unreadable is "exists, can't confirm hooks" -- every other
        # detector degrades this way instead of raising into the sweep.
        return ProviderConfig("codex", config_path, True, False, (), ())
    try:
        if tomllib is None:
            raise RuntimeError("tomllib unavailable")
        data = tomllib.loads(text)
    except Exception:
        return detect_codex_config_from_text(config_path, text)

    features = data.get("features") or {}
    hooks = data.get("hooks") or {}
    hook_events: list[str] = []
    paths: list[Path] = []

    def owned(command: str) -> bool:
        return is_jrbar_hook_command(command, "codex")

    if isinstance(hooks, dict):
        for event_name, entries in hooks.items():
            if event_name not in CODEX_EVENTS or not isinstance(entries, list):
                continue
            event_paths = _paths_from_hook_entries(entries, owned)
            if _hook_entries_contain_command(entries, owned):
                hook_events.append(event_name)
                paths.extend(event_paths)

    return ProviderConfig(
        "codex",
        config_path,
        True,
        bool(features.get("hooks")),
        tuple(sorted(set(hook_events))),
        _dedupe_paths(paths),
        bool(hook_events),
    )


def detect_codex_config_from_text(config_path: Path, text: str) -> ProviderConfig:
    hook_events: list[str] = []
    for match in re.finditer(
        r"^\s*\[\[hooks\.([A-Za-z0-9_]+)\]\]\s*$(.*?)(?=^\s*\[\[hooks\.|\Z)",
        text,
        re.MULTILINE | re.DOTALL,
    ):
        event = match.group(1)
        commands = re.findall(r"command\s*=\s*(?:'''(.*?)'''|\"(.*?)\")", match.group(2), re.DOTALL)
        if event in CODEX_EVENTS and any(
            is_jrbar_hook_command(a or b, "codex") for a, b in commands
        ):
            hook_events.append(event)

    paths: list[Path] = []
    for match in re.finditer(r"command\s*=\s*'''(.*?)'''", text, re.DOTALL):
        paths.extend(extract_log_paths_from_command(match.group(1)))
    for match in re.finditer(r'command\s*=\s*"(.*?)"', text):
        paths.extend(extract_log_paths_from_command(match.group(1)))

    return ProviderConfig(
        "codex",
        config_path,
        True,
        codex_hooks_feature_enabled(text),
        tuple(sorted(set(hook_events))),
        _dedupe_paths(paths),
        bool(hook_events),
    )


def codex_hooks_feature_enabled(text: str) -> bool:
    match = re.search(r"^\s*\[features\]\s*$(.*?)(?=^\s*\[|\Z)", text, re.MULTILINE | re.DOTALL)
    if not match:
        return False
    return bool(re.search(r"^\s*hooks\s*=\s*true\s*$", match.group(1), re.MULTILINE))


def default_claude_config_path(home: Path | None = None) -> Path:
    """Claude Code's ``settings.json``. With no ``home`` it is the default
    instance's: inside ``CLAUDE_CONFIG_DIR`` when the environment names a
    folder, else ``~/.claude`` (provider_homes). A given ``home`` stands in
    for the user's home folder, and the environment is not consulted."""
    if home is None:
        from .provider_homes import primary_claude_home

        return primary_claude_home() / "settings.json"
    return home / ".claude" / "settings.json"


def detect_json_hook_config(
    provider: str,
    config_path: Path,
    allowed_events: tuple[str, ...],
    command_filter: Callable[[str], bool] | None = None,
) -> ProviderConfig:
    if not config_path.exists():
        return ProviderConfig(provider, config_path, False, False, (), ())

    try:
        data = json.loads(config_path.read_text())
    except Exception:
        return ProviderConfig(provider, config_path, True, False, (), ())
    if not isinstance(data, dict):
        return ProviderConfig(provider, config_path, True, False, (), ())

    hooks = data.get("hooks") or {}
    hook_events: list[str] = []
    paths: list[Path] = []
    active_events: list[str] = []

    if isinstance(hooks, dict):
        for event_name, entries in hooks.items():
            canonical = canonical_event_name(event_name)
            if (
                event_name not in allowed_events
                and canonical not in allowed_events
            ) or not isinstance(entries, list):
                continue
            event_paths = _paths_from_hook_entries(entries, command_filter)
            if command_filter is not None and not _hook_entries_contain_command(entries, command_filter):
                continue
            hook_events.append(canonical)
            paths.extend(event_paths)
            active_events.append(canonical)

    if provider == "claude" and data.get("disableAllHooks") is True:
        active_events.clear()
    return ProviderConfig(
        provider,
        config_path,
        True,
        bool(active_events),
        tuple(sorted(set(hook_events))),
        _dedupe_paths(paths),
        bool(hook_events),
        active_hook_events=tuple(sorted(set(active_events))),
    )


def detect_claude_config(home: Path | None = None) -> ProviderConfig:
    return detect_json_hook_config(
        "claude", default_claude_config_path(home), CLAUDE_EVENTS,
        lambda command: is_jrbar_hook_command(command, "claude"),
    )


def default_devin_config_path(home: Path | None = None) -> Path:
    base = home or Path.home()
    return base / ".config" / "devin" / "config.json"


def detect_devin_config(home: Path | None = None) -> ProviderConfig:
    return detect_json_hook_config(
        "devin",
        default_devin_config_path(home),
        DEVIN_EVENTS,
        is_jrbar_devin_command,
    )


def default_grok_hook_config_path(home: Path | None = None) -> Path:
    base = home or Path.home()
    return base / ".grok" / "hooks" / "jrbar.json"


def detect_grok_config(home: Path | None = None) -> ProviderConfig:
    config_path = default_grok_hook_config_path(home)
    return detect_json_hook_config(
        "grok", config_path, GROK_EVENTS,
        lambda command: is_jrbar_hook_command(command, "grok"),
    )


def is_jrbar_hook_command(command: str, provider: str) -> bool:
    """True when `command` is one of JR-Bar's own hook commands for
    `provider` -- the generic form of is_jrbar_devin_command, used by
    installers/uninstallers and detectors that must never count or touch
    another tool's hooks in a shared config file."""
    try:
        parts = shlex.split(command)
    except ValueError:
        return False
    stage = _jrbar_hook_stage(parts)
    if stage is None:
        return False
    return any(
        (part == "--provider" and index + 1 < len(stage) and stage[index + 1] == provider)
        or part == f"--provider={provider}"
        for index, part in enumerate(stage)
    )


def default_cursor_config_path(home: Path | None = None) -> Path:
    base = home or Path.home()
    return base / ".cursor" / "hooks.json"


def detect_cursor_config(home: Path | None = None) -> ProviderConfig:
    """Cursor's hooks.json holds FLAT entries ({"command": ...} directly,
    not Claude's nested {"hooks": [...]} shape) and is a shared user-level
    file other tools also write to -- only JR-Bar's own commands count
    toward installed-ness here."""
    config_path = default_cursor_config_path(home)
    if not config_path.exists():
        return ProviderConfig("cursor", config_path, False, False, (), ())
    try:
        data = json.loads(config_path.read_text())
    except Exception:
        return ProviderConfig("cursor", config_path, True, False, (), ())

    hooks = data.get("hooks") or {}
    hook_events: list[str] = []
    paths: list[Path] = []
    if isinstance(hooks, dict):
        for event_name, entries in hooks.items():
            if event_name not in CURSOR_EVENTS or not isinstance(entries, list):
                continue
            event_paths: list[Path] = []
            owned = False
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                command = entry.get("command")
                if isinstance(command, str) and is_jrbar_hook_command(command, "cursor"):
                    owned = True
                    event_paths.extend(extract_log_paths_from_command(command))
            if owned:
                hook_events.append(event_name)
                paths.extend(event_paths)

    return ProviderConfig(
        "cursor",
        config_path,
        True,
        bool(hook_events),
        tuple(sorted(set(hook_events))),
        _dedupe_paths(paths),
        bool(hook_events),
    )


def default_hermes_config_path(home: Path | None = None) -> Path:
    base = home or Path.home()
    return base / ".hermes" / "config.yaml"


def detect_hermes_config(home: Path | None = None) -> ProviderConfig:
    config_path = default_hermes_config_path(home)
    if not config_path.exists():
        return ProviderConfig("hermes", config_path, False, False, (), ())
    try:
        from ruamel.yaml import YAML

        data = YAML(typ="safe").load(config_path.read_text()) or {}
    except Exception:
        return ProviderConfig("hermes", config_path, True, False, (), ())

    hooks = data.get("hooks") if isinstance(data, dict) else {}
    hook_events: list[str] = []
    paths: list[Path] = []
    if isinstance(hooks, dict):
        for event_name, entries in hooks.items():
            if event_name not in HERMES_EVENTS or not isinstance(entries, list):
                continue
            event_paths: list[Path] = []
            owned = False
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                command = entry.get("command")
                if isinstance(command, str) and is_jrbar_hook_command(command, "hermes"):
                    owned = True
                    event_paths.extend(extract_log_paths_from_command(command))
            if owned:
                hook_events.append(event_name)
                paths.extend(event_paths)

    return ProviderConfig(
        "hermes",
        config_path,
        True,
        bool(hook_events),
        tuple(sorted(set(hook_events))),
        _dedupe_paths(paths),
        bool(hook_events),
    )


OPENCLAW_HOOK_NAME = "jrbar-status"
LEGACY_OPENCLAW_HOOK_NAME = "sidepulse-status"


def default_openclaw_config_path(home: Path | None = None) -> Path:
    base = home or Path.home()
    return base / ".openclaw" / "openclaw.json"


def openclaw_hook_dir(home: Path | None = None) -> Path:
    base = home or Path.home()
    return base / ".openclaw" / "hooks" / OPENCLAW_HOOK_NAME


def legacy_openclaw_hook_dir(home: Path | None = None) -> Path:
    """Handler directory written before the rename; the installer removes it."""
    base = home or Path.home()
    return base / ".openclaw" / "hooks" / LEGACY_OPENCLAW_HOOK_NAME


def detect_openclaw_config(home: Path | None = None) -> ProviderConfig:
    """Installed-ness for OpenClaw means BOTH halves are present: the
    handler directory under ~/.openclaw/hooks/ AND the enabled entry in
    openclaw.json -- either alone does nothing (the gateway only loads
    enabled entries, and an entry without its handler is dead config)."""
    config_path = default_openclaw_config_path(home)
    if not config_path.exists():
        return ProviderConfig("openclaw", config_path, False, False, (), ())
    try:
        data = json.loads(config_path.read_text())
    except Exception:
        return ProviderConfig("openclaw", config_path, True, False, (), ())

    entry_enabled = False
    internal_enabled = False
    if isinstance(data, dict):
        internal = ((data.get("hooks") or {}).get("internal")) or {}
        if isinstance(internal, dict):
            internal_enabled = internal.get("enabled", True) is not False
            entries = internal.get("entries") or {}
            entry = entries.get(OPENCLAW_HOOK_NAME)
            if not isinstance(entry, dict):
                entry = entries.get(LEGACY_OPENCLAW_HOOK_NAME)
            entry_enabled = bool(isinstance(entry, dict) and entry.get("enabled"))

    handler = openclaw_hook_dir(home) / "handler.ts"
    if not handler.exists():
        legacy_handler = legacy_openclaw_hook_dir(home) / "handler.ts"
        if legacy_handler.exists():
            handler = legacy_handler
    managed_log_path: Path | None = None
    try:
        handler_text = read_private_text(
            handler,
            tighten=False,
            max_bytes=_OPENCLAW_HANDLER_MAX_SOURCE_BYTES,
        )
        managed_log_path = managed_openclaw_handler_log_path(handler_text)
    except (OSError, UnicodeError):
        pass

    managed = managed_log_path is not None
    installed = internal_enabled and entry_enabled and managed
    return ProviderConfig(
        "openclaw",
        config_path,
        True,
        installed,
        OPENCLAW_EVENTS if managed else (),
        () if managed_log_path is None else (managed_log_path,),
        managed,
    )


def default_antigravity_config_path(home: Path | None = None) -> Path:
    """Antigravity's GLOBAL customization root is ~/.gemini/config/.

    Not ~/.antigravity/ (that is only the editor's extension directory) and
    not the app bundle: the shipped documentation names `~/.gemini/config/`
    as the global customization root, and the same tree already holds the
    plugins/ directory that root is defined to contain.
    """
    base = home or Path.home()
    return base / ".gemini" / "config" / "hooks.json"


def _antigravity_handler_commands(entries: object) -> list[str]:
    """Pull JR-Bar's own commands out of either hooks.json handler shape."""
    commands: list[str] = []
    if not isinstance(entries, list):
        return commands
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        # Grouped shape: {"matcher": ..., "hooks": [handler, ...]}.
        grouped = entry.get("hooks")
        handlers = grouped if isinstance(grouped, list) else [entry]
        for handler in handlers:
            if not isinstance(handler, dict):
                continue
            command = handler.get("command")
            if isinstance(command, str) and is_jrbar_hook_command(command, "antigravity"):
                commands.append(command)
    return commands


def detect_antigravity_config(home: Path | None = None) -> ProviderConfig:
    """hooks.json is keyed by hook NAME, not by event.

    Every other provider's config nests events under a "hooks" object; here
    the top level is a map of named hooks, each of which then holds its own
    event keys. It is a shared user-level file -- other tools' named hooks
    and unknown keys must survive untouched -- so only JR-Bar's own named
    entry, and only its own commands inside it, count toward installed-ness.
    """
    config_path = default_antigravity_config_path(home)
    if not config_path.exists():
        return ProviderConfig("antigravity", config_path, False, False, (), ())
    try:
        data = json.loads(config_path.read_text())
    except Exception:
        return ProviderConfig("antigravity", config_path, True, False, (), ())

    entry = None
    if isinstance(data, dict):
        entry = data.get(ANTIGRAVITY_HOOK_NAME)
        if entry is None:
            entry = data.get(LEGACY_ANTIGRAVITY_HOOK_NAME)
    hook_events: list[str] = []
    paths: list[Path] = []
    if isinstance(entry, dict):
        for event_name in ANTIGRAVITY_EVENTS:
            event_paths: list[Path] = []
            for command in _antigravity_handler_commands(entry.get(event_name)):
                event_paths.extend(extract_log_paths_from_command(command))
            if event_paths:
                hook_events.append(event_name)
                paths.extend(event_paths)

    return ProviderConfig(
        "antigravity",
        config_path,
        True,
        bool(hook_events) and entry.get("enabled", True) is not False,
        tuple(sorted(set(hook_events))),
        _dedupe_paths(paths),
        bool(hook_events),
    )


def default_opencode_plugin_path(home: Path | None = None) -> Path:
    base = home or Path.home()
    return base / ".config" / "opencode" / "plugins" / "jrbar.js"


def legacy_opencode_plugin_path(home: Path | None = None) -> Path:
    """Plugin file written before the rename; the installer removes it."""
    base = home or Path.home()
    return base / ".config" / "opencode" / "plugins" / "sidepulse.js"


def _managed_opencode_plugin_at(plugin_path: Path) -> Path | None:
    """The log path of an exact JR-Bar-managed plugin at ``plugin_path``, else None."""
    try:
        info = plugin_path.lstat()
        if not stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode):
            raise OSError(f"refusing non-regular OpenCode plugin: {plugin_path}")
        if info.st_size > _OPENCODE_PLUGIN_MAX_SOURCE_BYTES:
            raise OSError(f"OpenCode plugin exceeds private read limit: {plugin_path}")
        text = read_private_text(
            plugin_path,
            tighten=False,
            max_bytes=_OPENCODE_PLUGIN_MAX_SOURCE_BYTES,
        )
        return managed_opencode_plugin_log_path(text)
    except (FileNotFoundError, OSError, UnicodeError):
        return None


def detect_opencode_plugin(home: Path | None = None) -> ProviderConfig:
    """Recognize only the exact JR-Bar-managed OpenCode global plugin.

    The current file name is checked first; a plugin still under the
    pre-rename name counts too, so an un-migrated install reads as ours.
    """
    plugin_path = default_opencode_plugin_path(home)
    log_path = _managed_opencode_plugin_at(plugin_path)
    if log_path is None:
        legacy_path = legacy_opencode_plugin_path(home)
        legacy_log_path = _managed_opencode_plugin_at(legacy_path)
        if legacy_log_path is not None:
            plugin_path, log_path = legacy_path, legacy_log_path
    installed = log_path is not None
    return ProviderConfig(
        "opencode",
        plugin_path,
        installed,
        installed,
        OPENCODE_EVENTS if installed else (),
        (log_path,) if log_path is not None else (),
        installed,
    )


def default_kiro_agent_config_path(home: Path | None = None) -> Path:
    base = home or Path.home()
    return base / ".kiro" / "agents" / "jrbar.json"


def legacy_kiro_agent_config_path(home: Path | None = None) -> Path:
    """Agent file written before the rename; the installer removes it."""
    base = home or Path.home()
    return base / ".kiro" / "agents" / "sidepulse.json"


def detect_kiro_config(home: Path | None = None) -> ProviderConfig:
    config_path = default_kiro_agent_config_path(home)
    if not config_path.exists():
        legacy_path = legacy_kiro_agent_config_path(home)
        if legacy_path.exists():
            return _detect_kiro_config_at(legacy_path)
        return ProviderConfig("kiro", config_path, False, False, (), ())
    return _detect_kiro_config_at(config_path)


def _detect_kiro_config_at(config_path: Path) -> ProviderConfig:
    try:
        data = json.loads(config_path.read_text())
    except Exception:
        return ProviderConfig("kiro", config_path, True, False, (), ())
    hooks = data.get("hooks") if isinstance(data, dict) else {}
    events: list[str] = []
    paths: list[Path] = []
    if isinstance(hooks, dict):
        for event_name, entries in hooks.items():
            canonical = canonical_event_name(event_name)
            if canonical not in KIRO_EVENTS or not isinstance(entries, list):
                continue
            event_paths: list[Path] = []
            owned = False
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                command = entry.get("command")
                if isinstance(command, str) and is_jrbar_hook_command(
                    command, "kiro"
                ):
                    owned = True
                    event_paths.extend(extract_log_paths_from_command(command))
            if owned:
                events.append(canonical)
                paths.extend(event_paths)
    enabled = (
        isinstance(data, dict)
        and data.get("description") == KIRO_MANAGED_DESCRIPTION
        and bool(events)
    )
    return ProviderConfig(
        "kiro",
        config_path,
        True,
        enabled,
        tuple(sorted(set(events))),
        _dedupe_paths(paths),
        bool(events),
    )


def default_pi_extension_path(home: Path | None = None) -> Path:
    base = home or Path.home()
    return base / ".pi" / "agent" / "extensions" / "jrbar.ts"


_PI_HOOK_COMMAND_LINE = re.compile(r"^const HOOK_COMMAND = (\[.*\]);$", re.MULTILINE)


def managed_pi_extension_command(text: str) -> list[str] | None:
    """The shim argv baked into a managed pi extension, or None when the
    file is not ours (no marker, or a command that is not JR-Bar's)."""
    if not isinstance(text, str) or PI_EXTENSION_MARKER not in text:
        return None
    match = _PI_HOOK_COMMAND_LINE.search(text)
    if match is None:
        return None
    try:
        arguments = json.loads(match.group(1))
    except ValueError:
        return None
    if (
        not isinstance(arguments, list)
        or not arguments
        or not all(isinstance(item, str) and item for item in arguments)
        or not is_jrbar_hook_command(" ".join(shlex.quote(item) for item in arguments), "pi")
    ):
        return None
    return list(arguments)


def detect_pi_config(home: Path | None = None) -> ProviderConfig:
    path = default_pi_extension_path(home)
    if not path.exists():
        return ProviderConfig("pi", path, False, False, (), ())
    try:
        if path.is_symlink() or path.stat().st_size > _PI_EXTENSION_MAX_SOURCE_BYTES:
            return ProviderConfig("pi", path, True, False, (), ())
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return ProviderConfig("pi", path, True, False, (), ())
    command = managed_pi_extension_command(text)
    if command is None:
        return ProviderConfig("pi", path, True, False, (), ())
    paths = extract_log_paths_from_command(" ".join(shlex.quote(item) for item in command))
    return ProviderConfig("pi", path, True, True, tuple(sorted(PI_EVENTS)), _dedupe_paths(list(paths)), True)


PROVIDER_SPECS = (
    ProviderSpec("codex", "Codex", CODEX_EVENTS, "codex-toml", default_codex_config_path, detect_codex_config),
    ProviderSpec("claude", "Claude", CLAUDE_EVENTS, "claude-json", default_claude_config_path, detect_claude_config),
    ProviderSpec("devin", "Devin", DEVIN_EVENTS, "devin-json", default_devin_config_path, detect_devin_config),
    ProviderSpec("grok", "Grok", GROK_EVENTS, "grok-json", default_grok_hook_config_path, detect_grok_config),
    ProviderSpec("cursor", "Cursor", CURSOR_EVENTS, "cursor-json", default_cursor_config_path, detect_cursor_config),
    ProviderSpec("hermes", "Hermes Agent", HERMES_EVENTS, "hermes-yaml", default_hermes_config_path, detect_hermes_config),
    ProviderSpec(
        "openclaw", "OpenClaw", OPENCLAW_EVENTS, "openclaw-handler", default_openclaw_config_path, detect_openclaw_config
    ),
    ProviderSpec(
        "opencode", "OpenCode", OPENCODE_EVENTS, "opencode-plugin", default_opencode_plugin_path, detect_opencode_plugin
    ),
    ProviderSpec(
        "antigravity",
        "Antigravity",
        ANTIGRAVITY_EVENTS,
        "antigravity-json",
        default_antigravity_config_path,
        detect_antigravity_config,
    ),
    ProviderSpec(
        "kiro",
        "Kiro",
        KIRO_EVENTS,
        "kiro-json",
        default_kiro_agent_config_path,
        detect_kiro_config,
    ),
    ProviderSpec("pi", "Pi", PI_EVENTS, "pi-extension", default_pi_extension_path, detect_pi_config),

)
PROVIDER_REGISTRY = {spec.provider: spec for spec in PROVIDER_SPECS}
HOOK_PROVIDERS = tuple(PROVIDER_REGISTRY)

# Answering is a PRODUCT capability bound to one reviewed local surface
# (``local.answer_in_place``); it grants no provider mutation authority and is
# not derived from any read capability. A source may declare it only where
# JR-Bar has a measured way to answer that provider's own permission prompt
# -- see ``answer_local.ANSWER_KEYS``, the keys drilled against the real CLIs.
# Declaring it anywhere else would make the Approve button look live and do
# nothing, which is the bug this replaced.
_ANSWERING_DECLARATION = ProductCapabilityDeclaration(
    ProductCapability.ANSWERING,
    supported=True,
    binding=ProductCapabilityBinding.local("local.answer_in_place"),
)
_ANSWERING_SOURCES = frozenset(
    {
        (ProviderIdentifier("codex"), AdapterIdentifier("hooks")),
        (ProviderIdentifier("claude"), AdapterIdentifier("hooks")),
    }
)


def _product_capabilities_for(
    registration: ProviderSourceRegistration,
) -> tuple[ProductCapabilityDeclaration, ...]:
    """The product declarations this exact source is allowed to carry."""
    if (registration.provider_id, registration.adapter_id) not in _ANSWERING_SOURCES:
        return ()
    # Answering an ask presupposes seeing one: no request lane, no answering.
    if not any(
        capability_id == CapabilityIdentifier("actionable_requests")
        for capability_id, _versions in registration.capability_versions
    ):
        return ()
    return (_ANSWERING_DECLARATION,)


_PROVIDER_SOURCE_REGISTRATIONS = (
    ProviderSourceRegistration(
        ProviderIdentifier("codex"),
        AdapterIdentifier("hooks"),
        SourceInstanceIdentifier("global"),
        ObservationAuthority.DIRECT_PROVIDER_OBSERVATION,
        (
            (
                CapabilityIdentifier("live_agent_events"),
                (SchemaVersion(1, 0), SchemaVersion(1, 1)),
            ),
            (
                CapabilityIdentifier("actionable_requests"),
                (SchemaVersion(1, 0),),
            ),
        ),
    ),
    ProviderSourceRegistration(
        ProviderIdentifier("codex"),
        AdapterIdentifier("transcripts"),
        SourceInstanceIdentifier("local"),
        ObservationAuthority.FALLBACK_OBSERVATION,
        (
            (
                CapabilityIdentifier("transcript_usage"),
                (SchemaVersion(1, 0),),
            ),
        ),
    ),
    ProviderSourceRegistration(
        ProviderIdentifier("codex"),
        AdapterIdentifier("quota"),
        SourceInstanceIdentifier("local"),
        ObservationAuthority.DIRECT_PROVIDER_OBSERVATION,
        (
            (
                CapabilityIdentifier("remote_quota_windows"),
                (SchemaVersion(1, 0),),
            ),
        ),
    ),
    ProviderSourceRegistration(
        ProviderIdentifier("claude"),
        AdapterIdentifier("hooks"),
        SourceInstanceIdentifier("global"),
        ObservationAuthority.DIRECT_PROVIDER_OBSERVATION,
        (
            (
                CapabilityIdentifier("live_agent_events"),
                (SchemaVersion(1, 0), SchemaVersion(1, 1)),
            ),
            (
                CapabilityIdentifier("actionable_requests"),
                (SchemaVersion(1, 0),),
            ),
        ),
    ),
    ProviderSourceRegistration(
        ProviderIdentifier("claude"),
        AdapterIdentifier("transcripts"),
        SourceInstanceIdentifier("local"),
        ObservationAuthority.FALLBACK_OBSERVATION,
        (
            (
                CapabilityIdentifier("transcript_usage"),
                (SchemaVersion(1, 0),),
            ),
        ),
    ),
    # `oauth`, not `local`: this instance is the remote subscription endpoint
    # read with Claude Code's own credential, and the instance id is what
    # keeps its retry state separate from claude/transcripts/local.
    ProviderSourceRegistration(
        ProviderIdentifier("claude"),
        AdapterIdentifier("quota"),
        SourceInstanceIdentifier("oauth"),
        ObservationAuthority.DIRECT_PROVIDER_OBSERVATION,
        (
            (
                CapabilityIdentifier("remote_quota_windows"),
                (SchemaVersion(1, 0),),
            ),
        ),
    ),
    ProviderSourceRegistration(
        ProviderIdentifier("devin"),
        AdapterIdentifier("hooks"),
        SourceInstanceIdentifier("global"),
        ObservationAuthority.DIRECT_PROVIDER_OBSERVATION,
        (
            (
                CapabilityIdentifier("live_agent_events"),
                (SchemaVersion(1, 0), SchemaVersion(1, 1)),
            ),
            (
                CapabilityIdentifier("actionable_requests"),
                (SchemaVersion(1, 0),),
            ),
        ),
    ),
    ProviderSourceRegistration(
        ProviderIdentifier("grok"),
        AdapterIdentifier("hooks"),
        SourceInstanceIdentifier("global"),
        ObservationAuthority.DIRECT_PROVIDER_OBSERVATION,
        (
            (
                CapabilityIdentifier("live_agent_events"),
                (SchemaVersion(1, 0), SchemaVersion(1, 1)),
            ),
            (
                CapabilityIdentifier("actionable_requests"),
                (SchemaVersion(1, 0),),
            ),
        ),
    ),
    ProviderSourceRegistration(
        ProviderIdentifier("cursor"),
        AdapterIdentifier("hooks"),
        SourceInstanceIdentifier("global"),
        ObservationAuthority.DIRECT_PROVIDER_OBSERVATION,
        (
            (
                CapabilityIdentifier("live_agent_events"),
                (SchemaVersion(1, 0), SchemaVersion(1, 1)),
            ),
        ),
    ),
    ProviderSourceRegistration(
        ProviderIdentifier("hermes"),
        AdapterIdentifier("hooks"),
        SourceInstanceIdentifier("global"),
        ObservationAuthority.DIRECT_PROVIDER_OBSERVATION,
        (
            (
                CapabilityIdentifier("live_agent_events"),
                (SchemaVersion(1, 0), SchemaVersion(1, 1)),
            ),
        ),
    ),
    ProviderSourceRegistration(
        ProviderIdentifier("openclaw"),
        AdapterIdentifier("hooks"),
        SourceInstanceIdentifier("global"),
        ObservationAuthority.DIRECT_PROVIDER_OBSERVATION,
        (
            (
                CapabilityIdentifier("live_agent_events"),
                (SchemaVersion(1, 0), SchemaVersion(1, 1)),
            ),
        ),
    ),
    ProviderSourceRegistration(
        ProviderIdentifier("opencode"),
        AdapterIdentifier("hooks"),
        SourceInstanceIdentifier("global"),
        ObservationAuthority.DIRECT_PROVIDER_OBSERVATION,
        (
            (
                CapabilityIdentifier("live_agent_events"),
                (SchemaVersion(1, 0), SchemaVersion(1, 1)),
            ),
            (
                CapabilityIdentifier("actionable_requests"),
                (SchemaVersion(1, 0),),
            ),
        ),
    ),
    # live_agent_events only. NO actionable_requests: the one Antigravity
    # event that carries a user-facing decision is PreToolUse, which JR-Bar
    # refuses to install (see ANTIGRAVITY_EVENTS), so nothing in this feed can
    # ever name a live request. Declaring the capability anyway would let the
    # request lane look supported and permanently empty.
    ProviderSourceRegistration(
        ProviderIdentifier("antigravity"),
        AdapterIdentifier("hooks"),
        SourceInstanceIdentifier("global"),
        ObservationAuthority.DIRECT_PROVIDER_OBSERVATION,
        (
            (
                CapabilityIdentifier("live_agent_events"),
                (SchemaVersion(1, 0), SchemaVersion(1, 1)),
            ),
        ),
    ),
    # live_agent_events only: Kiro's hook set carries no ask-shaped event
    # (no PermissionRequest), so actionable_requests would be a lane that
    # looks supported and stays permanently empty.
    ProviderSourceRegistration(
        ProviderIdentifier("kiro"),
        AdapterIdentifier("hooks"),
        SourceInstanceIdentifier("global"),
        ObservationAuthority.DIRECT_PROVIDER_OBSERVATION,
        (
            (
                CapabilityIdentifier("live_agent_events"),
                (SchemaVersion(1, 0), SchemaVersion(1, 1)),
            ),
        ),
    ),
    # live_agent_events only: pi 0.73.1 has no human tool-permission event
    # be named until a pi that emits them ships.
    ProviderSourceRegistration(
        ProviderIdentifier("pi"),
        AdapterIdentifier("hooks"),
        SourceInstanceIdentifier("global"),
        ObservationAuthority.DIRECT_PROVIDER_OBSERVATION,
        (
            (
                CapabilityIdentifier("live_agent_events"),
                (SchemaVersion(1, 0), SchemaVersion(1, 1)),
            ),
        ),
    ),

)


# The negotiation is a pure function of the registrations, and every hook
# asked for it three times (0.47 ms a call). One answer per registrations
# tuple; a test that swaps the tuple gets a fresh negotiation.
_NEGOTIATED_CACHE: tuple[object, tuple[NegotiatedProviderSource, ...]] | None = None


def negotiated_provider_sources() -> tuple[NegotiatedProviderSource, ...]:
    """Negotiate one visible canonical row per declared read capability."""
    global _NEGOTIATED_CACHE
    registrations = _PROVIDER_SOURCE_REGISTRATIONS
    cached = _NEGOTIATED_CACHE
    if cached is not None and cached[0] is registrations:
        return cached[1]
    rows = _negotiate_provider_sources(registrations)
    _NEGOTIATED_CACHE = (registrations, rows)
    return rows


def _negotiate_provider_sources(registrations) -> tuple[NegotiatedProviderSource, ...]:
    rows: list[NegotiatedProviderSource] = []
    for registration in registrations:
        contract = negotiate_provider_contract(
            provider_contract_document(
                registration,
                _product_capabilities_for(registration),
            )
        )
        negotiated_by_id = {
            capability.identifier: capability
            for capability in (
                *contract.discovery_capabilities,
                *contract.observation_capabilities,
            )
        }
        for capability_id, versions in registration.capability_versions:
            rows.append(
                NegotiatedProviderSource(
                    source_key=SourceKey(
                        registration.provider_id.value,
                        registration.adapter_id.value,
                        registration.source_instance_id.value,
                        capability_id.value,
                    ),
                    registration=registration,
                    contract=contract,
                    declared_capability_id=capability_id,
                    declared_capability_version=max(versions),
                    negotiated_capability=negotiated_by_id.get(capability_id),
                )
            )
    return tuple(rows)


KNOWN_EVENTS = tuple(
    dict.fromkeys(
        event
        for events in (
            CODEX_EVENTS,
            CLAUDE_EVENTS,
            ("ClaudeActivity",),
            GROK_EVENTS,
            DEVIN_EVENTS,
            OPENCLAW_EVENTS,
            OPENCODE_EVENTS,
        )
        for event in events
    )
)


def provider_spec(provider: str) -> ProviderSpec:
    try:
        return PROVIDER_REGISTRY[provider]
    except KeyError as exc:
        raise ValueError(f"Unsupported hook provider: {provider}") from exc


def detect_provider_configs(home: Path | None = None) -> list[ProviderConfig]:
    return [spec.detector(home) for spec in PROVIDER_SPECS]


def is_legacy_log_path(path: Path) -> bool:
    """True for a hook log under the pre-rename ``sidepulse`` state tree.

    Hooks registered before the rename still name those logs; installs must
    replace them with the current location instead of adopting them.
    """
    return "sidepulse" in Path(path).expanduser().parts


def detect_log_path(provider: str, home: Path | None = None) -> Path:
    try:
        config = provider_spec(provider).detector(home)
    except ValueError:
        config = ProviderConfig(provider, default_log_path(provider, home), False, False, (), ())
    current = [path for path in config.log_paths if not is_legacy_log_path(path)]
    if current:
        return current[0]
    return default_log_path(provider, home)


def parse_log_line(provider: str, line: str, *, infer_provider: bool = True) -> HookEvent | None:
    from .provider_ids import canonical_provider_id

    provider = canonical_provider_id(provider)
    line = line.strip()
    if not line:
        return None

    try:
        obj = json.loads(line)
    except (RecursionError, ValueError):
        return None

    if not isinstance(obj, dict):
        return None
    if "record_kind" in obj:
        from .provider_adapters import normalized_provider_record_from_payload

        normalized = normalized_provider_record_from_payload(obj)
        if normalized is None:
            return None
        if provider in PROVIDER_REGISTRY and normalized.source_key.provider_id != provider:
            return None
        if getattr(normalized, "identity_aliases", ()):
            from .lineage_adapters import remember_hermes_aliases
            remember_hermes_aliases(normalized.identity_aliases)


    if provider == "codex" and isinstance(obj.get("event"), dict):
        raw = obj["event"]
        logged_at = obj.get("logged_at") or raw.get("logged_at")
    else:
        raw = obj
        logged_at = raw.get("logged_at") or raw.get("timestamp")
    parsed_time = parse_utc_datetime(logged_at)
    if parsed_time is None:
        parsed_time = parse_utc_datetime(raw.get("timestamp"))
    if parsed_time is None:
        epoch = obj.get("occurred_at_epoch")
        if epoch is None:
            epoch = raw.get("occurred_at_epoch")
        if type(epoch) in (int, float):
            try:
                parsed_time = datetime.fromtimestamp(epoch, timezone.utc)
            except (OverflowError, OSError, ValueError):
                return None
        elif epoch is not None or logged_at is not None or raw.get("timestamp") is not None:
            # The ledger has no trustworthy time. Do not replay it as new work.
            return None
        else:
            parsed_time = datetime.now(timezone.utc)
    if infer_provider:
        provider = infer_provider_from_payload(provider, raw)

    event_name = canonical_event_name(
        raw.get("hook_event_name")
        or raw.get("hookEventName")
        or raw.get("event_name")
        or raw.get("eventName")
    )
    if not event_name:
        return None
    normalized_raw = normalize_event_payload(raw, event_name, logged_at)
    if (
        provider == "grok"
        and event_name == "StopCancelled"
        and _first_string(normalized_raw, "subagentType", "subagent_type")
    ):
        # Grok's guide: "A subagent's stop is not the session's". A worker's
        # own turn limit or declined prompt also fires StopCancelled, always
        # carrying its subagentType. Dropping it here (not marking it inert,
        # which would read as the source going quiet) keeps a busy session
        # from flipping to Idle.
        return None

    session_id = _first_string(normalized_raw, "session_id", "sessionId")
    agent_id = _first_string(normalized_raw, "agent_id", "agentId")
    if provider == "cursor" and normalized_raw.get("subagent_id"):
        # Cursor's envelope still names the parent conversation on a start.
        # The work belongs to the declared child, using the normal hash domain.
        normalized_raw["conversation_id"] = normalized_raw["subagent_id"]
        session_id = normalized_raw["subagent_id"]
        for alias in ("session_id", "sessionId"):
            normalized_raw.pop(alias, None)
    if provider == "hermes" and ("child_session_id" in normalized_raw or "child_subagent_id" in normalized_raw):
        session_id = _first_string(normalized_raw, "child_session_id")
        agent_id = None if session_id else _first_string(normalized_raw, "child_subagent_id")
        # The plugin callback's session_id, when present, still names the parent.
        normalized_raw.pop("session_id", None)
    # Normalized ledger records carry identity as WORK ids: the work IS
    # the session for a main, and the agent for a sub-agent (whose
    # parent_work_id names its session). Reading only session_id/agent_id
    # collapsed every session into one provider:unknown row -- one
    # working agent per provider however many were running, flapping
    # completed whenever any of them stopped (2026-08-27 owner report).
    work_id = _first_string(raw, "provider_work_id")
    if work_id:
        parent_id = _first_string(raw, "parent_work_id")
        if parent_id:
            agent_id = agent_id or work_id
            session_id = session_id or parent_id
        else:
            session_id = session_id or work_id

    return HookEvent(
        provider=provider,
        logged_at=parsed_time,
        event_name=event_name,
        raw=normalized_raw,
        session_id=session_id,
        turn_id=_first_string(normalized_raw, "turn_id", "turnId"),
        agent_id=agent_id,
        cwd=_first_string(normalized_raw, "cwd", "workspaceRoot"),
        tool_name=_first_string(normalized_raw, "tool_name", "toolName"),
        message=_first_string(normalized_raw, "message", "last_assistant_message", "lastAssistantMessage"),
        origin=origin_label_from_payload(provider, normalized_raw),
    )


def infer_provider_from_payload(provider: str, raw: dict[str, Any]) -> str:
    if provider == "claude" and grok_payload_looks_compatible(raw):
        return "grok"
    return provider


def grok_payload_looks_compatible(raw: dict[str, Any]) -> bool:
    transcript_path = str(raw.get("transcriptPath") or raw.get("transcript_path") or "")
    if "/.grok/" in transcript_path or "\\.grok\\" in transcript_path:
        return True

    camel_grok_keys = {"hookEventName", "sessionId", "workspaceRoot"}
    return "hookEventName" in raw and bool(camel_grok_keys.intersection(raw))


def canonical_event_name(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text:
        return None
    if text == "PostCompaction":
        return "PostCompact"
    if text in KNOWN_EVENTS:
        return text

    normalized = re.sub(r"[^a-zA-Z0-9]+", "_", text)
    normalized = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", normalized)
    normalized = normalized.strip("_").lower()
    aliases = {_event_alias_key(event): event for event in KNOWN_EVENTS}
    aliases.update(
        {
            "pre_tool_use": "PreToolUse",
            "post_tool_use": "PostToolUse",
            "post_tool_use_failure": "PostToolUseFailure",
            "permission_request": "PermissionRequest",
            "permission_denied": "PermissionDenied",
            "user_prompt_submit": "UserPromptSubmit",
            "session_start": "SessionStart",
            "session_end": "SessionEnd",
            "interrupt": "Interrupt",
            "subagent_start": "SubagentStart",
            "subagent_stop": "SubagentStop",
            "subagent_end": "SubagentStop",
            "pre_compact": "PreCompact",
            "post_compact": "PostCompact",
            "post_compaction": "PostCompact",
            # Kiro natives (camelCase normalizes to snake_case first).
            "agent_spawn": "SessionStart",
            "stop_failure": "StopFailure",
            "before_agent": "UserPromptSubmit",
            "before_tool": "PreToolUse",
            "after_tool": "PostToolUse",
            "after_agent": "Stop",
            # Cursor natives (camelCase normalizes to snake_case first).
            "before_shell_execution": "PreToolUse",
            "after_shell_execution": "PostToolUse",
            "before_mcp_execution": "PreToolUse",
            "after_mcp_execution": "PostToolUse",
            "before_submit_prompt": "UserPromptSubmit",
            "pre_tool_call": "PreToolUse",
            "post_tool_call": "PostToolUse",
            "pre_llm_call": "UserPromptSubmit",
            "on_session_start": "SessionStart",
            "on_session_end": "HermesTurnEnd",
            "on_session_finalize": "SessionFinalize",
            "api_request_error": "ApiRequestError",
        }
    )
    return aliases.get(normalized)


def normalize_event_payload(raw: dict[str, Any], event_name: str, logged_at: Any) -> dict[str, Any]:
    normalized = dict(raw)
    normalized.setdefault("hook_event_name", event_name)
    if logged_at is not None:
        normalized.setdefault("logged_at", logged_at)

    _copy_alias(normalized, "sessionId", "session_id")
    _copy_alias(normalized, "turnId", "turn_id")
    _copy_alias(normalized, "prompt_id", "turn_id")
    _copy_alias(normalized, "agentId", "agent_id")
    _copy_alias(normalized, "workspaceRoot", "cwd")
    _copy_alias(normalized, "toolName", "tool_name")
    _copy_alias(normalized, "toolInput", "tool_input")
    _copy_alias(normalized, "toolResponse", "tool_response")
    _copy_alias(normalized, "lastAssistantMessage", "last_assistant_message")
    _copy_alias(normalized, "notificationType", "notification_type")
    _copy_alias(normalized, "agentOrigin", "agent_origin")
    _copy_alias(normalized, "agentOriginKind", "agent_origin_kind")
    _copy_alias(normalized, "sidepulseOrigin", "sidepulse_origin")
    return normalized


def _event_alias_key(event_name: str) -> str:
    return re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", event_name).lower()


def _copy_alias(data: dict[str, Any], source: str, target: str) -> None:
    if target not in data and source in data:
        data[target] = data[source]


def _paths_from_hook_entries(
    entries: list[Any],
    command_filter: Callable[[str], bool] | None = None,
) -> list[Path]:
    paths: list[Path] = []
    for hook in _command_hook_handlers(entries):
        command = hook.get("command")
        if isinstance(command, str) and (command_filter is None or command_filter(command)):
            paths.extend(extract_log_paths_from_command(command))
    return paths


def _hook_entries_contain_command(
    entries: list[Any], command_filter: Callable[[str], bool]
) -> bool:
    return any(
        isinstance(hook.get("command"), str)
        and command_filter(hook["command"])
        for hook in _command_hook_handlers(entries)
    )


def _command_hook_handlers(entries: list[Any]):
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get("hooks"), list):
            continue
        for hook in entry["hooks"]:
            if isinstance(hook, dict) and hook.get("type", "command") == "command":
                yield hook


def is_jrbar_devin_command(command: str) -> bool:
    try:
        parts = shlex.split(command)
    except ValueError:
        return False

    has_devin_provider = any(
        (part == "--provider" and index + 1 < len(parts) and parts[index + 1] == "devin")
        or part == "--provider=devin"
        for index, part in enumerate(parts)
    )
    if not has_devin_provider:
        return False

    return _is_jrbar_hook_invocation(parts)


def extract_log_paths_from_command(command: str) -> list[Path]:
    paths: list[Path] = []

    for match in re.finditer(r">>\s+(['\"]?)([^'\"\s]+)\1", command):
        paths.append(Path(match.group(2)).expanduser())

    try:
        parts = shlex.split(command)
    except ValueError:
        parts = []

    for index, part in enumerate(parts):
        if part == "--log" and index + 1 < len(parts):
            paths.append(Path(parts[index + 1].rstrip(";")).expanduser())
        elif part.startswith("--log="):
            paths.append(Path(part.split("=", 1)[1].rstrip(";")).expanduser())

    return _dedupe_paths(paths)


def _dedupe_paths(paths: list[Path]) -> tuple[Path, ...]:
    seen: set[str] = set()
    result: list[Path] = []
    for path in paths:
        key = str(path)
        if key in seen:
            continue
        seen.add(key)
        result.append(path)
    return tuple(result)


def _string_or_none(value: Any) -> str | None:
    if value is None:
        return None
    return str(value)


def _first_string(data: dict[str, Any], *keys: str) -> str | None:
    for key in keys:
        value = _string_or_none(data.get(key))
        if value:
            return value
    return None


def legacy_opencode_plugin_is_ours(text: str) -> bool:
    """Ownership test for a plugin under the pre-rename file name.

    Older installs may carry an earlier generation of the plugin body, so an
    exact source comparison is too strict for *removal*. The pre-rename
    marker line followed by our exact argument vector (a trusted executable
    resolving to this interpreter, our module, ``--provider opencode``) is
    evidence enough that JR-Bar wrote the file; nothing else writes that.
    """
    marker = f"// {LEGACY_OPENCODE_PLUGIN_MARKER}\nconst SIDEPULSE_HOOK_ARGS = Object.freeze("
    if not text.startswith(marker):
        return False
    end = text.find(");\n", len(marker))
    if end < 0:
        return False
    try:
        arguments = json.loads(text[len(marker):end])
    except json.JSONDecodeError:
        return False
    return _valid_opencode_hook_arguments(arguments) is not None


def legacy_opencode_plugin_source_for_arguments(arguments) -> str:
    """The OpenCode plugin exactly as the pre-rename installer wrote it.

    The rename touched only the marker line, the ``SIDEPULSE_*`` constants
    and the plugin object name, so the old source is the frozen v1 template
    with those tokens restored. Detection compares a file that opens with
    the old marker against this, so a pre-rename install is still
    recognised as ours (and replaced) instead of being refused as foreign.
    """
    return (
        _opencode_plugin_v1_source_for_arguments(arguments)
        .replace(f"// {_OPENCODE_PLUGIN_V1_MARKER}\n", f"// {LEGACY_OPENCODE_PLUGIN_MARKER}\n", 1)
        .replace("JRBAR_", "SIDEPULSE_")
        .replace("JRBarPlugin", "SidePulsePlugin")
    )


def legacy_openclaw_handler_source_for_arguments(arguments) -> str:
    """The OpenClaw handler exactly as the pre-rename installer wrote it."""
    return (
        _openclaw_handler_v2_source_for_arguments(arguments)
        .replace(
            f"// Managed by JR-Bar -- {_OPENCLAW_HANDLER_V2_MARKER}\n",
            f"// Managed by SidePulse -- {LEGACY_OPENCLAW_HANDLER_MARKER}\n",
            1,
        )
        .replace("JRBAR_", "SIDEPULSE_")
    )
