"""Lexicon MCP server: a thin local stdio layer over the engine operations.

One vault per process, resolved once at startup by the ``mcp`` command.
Newline-delimited JSON-RPC 2.0 over stdio, stdlib only. Every tool calls
the same engine function as its CLI counterpart and returns the same
result dict. Owner approval (``approve``/``reject``) is never exposed.

Logs go to stderr only; stdout carries protocol responses.
"""

from __future__ import annotations

import json
import sys
import traceback

from lexicon import __version__
from lexicon import index as index_mod
from lexicon.capture import FORMATS, capture
from lexicon.commands import read as read_cmd
from lexicon.commands import sync as sync_cmd
from lexicon.commands.search import SCOPES
from lexicon.errors import LexiconError
from lexicon import guides as guides_mod
from lexicon.lint import lint_paths
from lexicon.note_templates import get_template, list_templates
from lexicon.search import search_vault
from lexicon.triage.approval import list_pending, withdraw
from lexicon.triage.queue import build_queue
from lexicon.triage.submit import submit_plan
from lexicon.vault import Vault

SERVER_NAME = "lexicon"

SUPPORTED_PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
LATEST_PROTOCOL_VERSION = SUPPORTED_PROTOCOL_VERSIONS[0]

_MISSING = object()


def log(message: str) -> None:
    """Write a diagnostic line to stderr (never stdout)."""
    print(f"lexicon mcp: {message}", file=sys.stderr, flush=True)


# ------------------------------------------------------------------- tools ---


def _need_str(args: dict, key: str) -> str:
    value = args.get(key)
    if not isinstance(value, str) or not value:
        raise LexiconError("invalid_params", f"{key} must be a non-empty string")
    return value


def _opt_str(args: dict, key: str) -> str | None:
    value = args.get(key)
    if value is not None and not isinstance(value, str):
        raise LexiconError("invalid_params", f"{key} must be a string")
    return value


def _opt_bool(args: dict, key: str) -> bool:
    value = args.get(key, False)
    if value is None:
        return False
    if not isinstance(value, bool):
        raise LexiconError("invalid_params", f"{key} must be a boolean")
    return value


def _tool_search(vault: Vault, args: dict) -> dict:
    query = args.get("query")
    if not isinstance(query, str) or not query.strip():
        raise LexiconError("invalid_params", "query must be a non-empty string")
    scope = args.get("scope", "default")
    if scope is None:
        scope = "default"
    limit = args.get("limit", 10)
    if limit is None:
        limit = 10
    return search_vault(
        vault, query, scope=scope, limit=limit, area=_opt_str(args, "area"))
    # ``search_vault`` validates scope membership and the limit range.


def _tool_read(vault: Vault, args: dict) -> dict:
    return read_cmd.read_note(
        vault, _need_str(args, "path"), _opt_str(args, "heading"))


def _tool_capture(vault: Vault, args: dict) -> dict:
    kind = _need_str(args, "kind")
    if kind in ("chat", "transcript"):
        # Chat/transcript callers keep their contract: origin required.
        origin: str | None = _need_str(args, "origin")
    else:
        origin = _opt_str(args, "origin")
    raw = args.get("input")
    if not isinstance(raw, str):
        raise LexiconError("invalid_params", "input must be inline export text")
    fmt = args.get("format", "auto")
    if fmt is None:
        fmt = "auto"
    redact = args.get("redact")
    if isinstance(redact, str):
        redact = [redact]
    if redact is not None and not (
            isinstance(redact, list)
            and all(isinstance(entry, str) for entry in redact)):
        raise LexiconError(
            "invalid_params", "redact must be a string or a list of strings")
    return capture(
        vault,
        kind=kind,
        origin=origin,
        raw=raw,
        fmt=fmt,
        stable_id_override=_opt_str(args, "id"),
        area=_opt_str(args, "area"),
        title=_opt_str(args, "title"),
        redact=redact,
        account=_opt_str(args, "account"),
        source=_opt_str(args, "source"),
        url=_opt_str(args, "url"),
        date=_opt_str(args, "date"),
        actor=_opt_str(args, "actor"),
    )


def _tool_lint(vault: Vault, args: dict) -> dict:
    paths = args.get("paths")
    if paths is not None:
        if not isinstance(paths, list) or not all(
                isinstance(entry, str) for entry in paths):
            raise LexiconError("invalid_params", "paths must be a list of strings")
        paths = paths or None  # like the CLI: no paths means the whole vault
    return lint_paths(vault, rels=paths, area=_opt_str(args, "area"))


def _tool_sync(vault: Vault, args: dict) -> dict:
    result, _exit_code = sync_cmd.run_sync(vault)
    return result


def _tool_index(vault: Vault, args: dict) -> dict:
    if _opt_bool(args, "status"):
        return index_mod.index_status(vault)
    return index_mod.build_index(vault)


def _tool_triage_queue(vault: Vault, args: dict) -> dict:
    return build_queue(vault, area=_opt_str(args, "area"))


def _tool_triage_submit(vault: Vault, args: dict) -> dict:
    plan = args.get("plan")
    if not isinstance(plan, dict):
        raise LexiconError("invalid_plan", "plan must be a JSON object")
    result, _exit_code = submit_plan(vault, plan, actor=_opt_str(args, "actor"))
    return result


def _tool_triage_withdraw(vault: Vault, args: dict) -> dict:
    result, _exit_code = withdraw(
        vault,
        _need_str(args, "id"),
        actor=_opt_str(args, "actor"),
        note=_opt_str(args, "note"),
        owner_quote=_opt_str(args, "owner_quote"),
        source=_opt_str(args, "source"),
    )
    return result


def _tool_triage_pending(vault: Vault, args: dict) -> dict:
    return list_pending(
        vault, area=_opt_str(args, "area"), include_all=_opt_bool(args, "all"))


def _tool_template_list(vault: Vault, args: dict) -> dict:
    return {"ok": True, "templates": list_templates()}


def _tool_template_get(vault: Vault, args: dict) -> dict:
    kind = _need_str(args, "kind")
    return {"ok": True, "kind": kind, "text": get_template(kind)}


def _tool_guide(vault: Vault, args: dict) -> dict:
    name = _need_str(args, "name")
    return {"ok": True, "name": name, "text": guides_mod.get_guide(name)}


def list_prompts() -> list[dict]:
    """Describe every packaged workflow guide as an MCP prompt."""
    return [
        {"name": entry["name"], "description": entry["description"],
         "arguments": []}
        for entry in guides_mod.list_guides()
    ]


def get_prompt(name: object) -> dict:
    """Return one prompt payload, or raise ``LexiconError`` when unknown."""
    if not isinstance(name, str) or not name:
        raise LexiconError("invalid_params", "name must be a non-empty string")
    text = guides_mod.get_guide(name)  # raises unknown_guide with valid names
    entry = guides_mod.describe_guide(name)
    return {
        "description": entry["description"],
        "messages": [
            {"role": "user",
             "content": {"type": "text", "text": text}},
        ],
    }


TOOLS: list[dict] = [
    {
        "name": "lexicon_search",
        "description": "Search the vault (curated Synthesis first, then Evidence).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Search query."},
                "area": {"type": "string",
                         "description": "Only hits in this area."},
                "scope": {"type": "string", "enum": list(SCOPES),
                          "description": "Tier scope (default: curated first)."},
                "limit": {"type": "integer", "minimum": 1, "maximum": 50,
                          "description": "Maximum results, 1-50 (default: 10)."},
            },
            "required": ["query"],
        },
    },
    {
        "name": "lexicon_read",
        "description": "Read a vault-relative path, optionally one heading section.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {"type": "string",
                         "description": "Vault-relative path to read."},
                "heading": {"type": "string",
                            "description": "Return only this heading's section."},
            },
            "required": ["path"],
        },
    },
    {
        "name": "lexicon_capture",
        "description": "Validate and store a chat, transcript, meeting, "
                       "idea, or clipping record.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "kind": {"type": "string", "enum": [
                    "chat", "transcript", "meeting", "idea", "clipping"]},
                "origin": {"type": "string",
                           "description": "Source namespace "
                           "(required for chat/transcript; optional for "
                           "meeting/idea/clipping)."},
                "input": {"type": "string",
                          "description": "Inline export text to capture."},
                "format": {"type": "string", "enum": list(FORMATS),
                           "description": "Export format (default: auto)."},
                "id": {"type": "string",
                       "description": "Stable ID override (chat/transcript) "
                       "or filename stem (meeting/idea/clipping)."},
                "area": {"type": "string",
                         "description": "Area hint (chat/transcript) or "
                         "registered area, required "
                         "(meeting/idea/clipping)."},
                "title": {"type": "string",
                          "description": "Note title (required for "
                          "meeting/idea/clipping)."},
                "account": {
                    "type": "string",
                    "description": "Transcript account subfolder (transcripts only).",
                },
                "source": {
                    "type": "string",
                    "description": "Clipping source name (clipping only).",
                },
                "url": {
                    "type": "string",
                    "description": "Clipping URL (clipping only).",
                },
                "date": {
                    "type": "string",
                    "description": "Note date YYYY-MM-DD (meeting/idea/clipping; "
                    "default: today in the vault timezone).",
                },
                "redact": {
                    "anyOf": [
                        {"type": "string"},
                        {"type": "array", "items": {"type": "string"}},
                    ],
                    "description": "Extra redaction patterns.",
                },
                "actor": {
                    "type": "string",
                    "description": "Caller actor recorded as captured_by "
                    "(default: LEXICON_ACTOR).",
                },
            },
            "required": ["kind", "input"],
        },
    },
    {
        "name": "lexicon_lint",
        "description": "Report schema, provenance, and link issues.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "paths": {"type": "array", "items": {"type": "string"},
                          "description": "Vault-relative paths (default: whole vault)."},
                "area": {"type": "string",
                         "description": "Limit to one area slug."},
            },
        },
    },
    {
        "name": "lexicon_sync",
        "description": "Commit vault changes, pull with rebase, and push.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "lexicon_index",
        "description": "Build the search index, or report its status.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "status": {"type": "boolean",
                           "description": "Report freshness without running QMD."},
            },
        },
    },
    {
        "name": "lexicon_triage_queue",
        "description": "List source revisions awaiting triage.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "area": {"type": "string",
                         "description": "Limit to one area slug."},
            },
        },
    },
    {
        "name": "lexicon_triage_submit",
        "description": "Validate a triage plan and apply it under the vault policy. "
                       "A note_retire operation proposes deleting one or more "
                       "Markdown notes (single target/expected_revision, or batch "
                       "targets/expected_revisions) under one pending ID; it "
                       "waits for owner approval except for an eligible "
                       "own-capture retire under [triage.self_retire].",
        "inputSchema": {
            "type": "object",
            "properties": {
                "plan": {"type": "object",
                         "description": "Triage plan object."},
                "actor": {"type": "string",
                          "description": "Submitter actor recorded as submitted_by "
                          "(default: LEXICON_ACTOR)."},
            },
            "required": ["plan"],
        },
    },
    {
        "name": "lexicon_triage_withdraw",
        "description": "Withdraw a submitted triage record. Cancels the "
                       "record and its waiting/pending dependents; never "
                       "touches knowledge files.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "id": {"type": "string",
                       "description": "Approval item ID to withdraw."},
                "actor": {"type": "string",
                          "description": "Caller actor (default: LEXICON_ACTOR)."},
                "note": {"type": "string",
                         "description": "Withdrawal note for the log."},
            },
            "required": ["id"],
        },
    },
    {
        "name": "lexicon_triage_pending",
        "description": "List approval items with proposed diffs and sources.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "area": {"type": "string",
                         "description": "Limit to one area slug."},
                "all": {"type": "boolean",
                        "description": "Include resolved records."},
            },
        },
    },
    {
        "name": "lexicon_template_list",
        "description": "List packaged note templates with suggested paths.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "lexicon_template_get",
        "description": "Return one packaged note template by kind.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "kind": {"type": "string",
                         "description": "Template kind (see lexicon_template_list)."},
            },
            "required": ["kind"],
        },
    },
    {
        "name": "lexicon_guide",
        "description": "Return one packaged workflow guide by name.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string",
                         "description": "Guide name (see prompts/list)."},
            },
            "required": ["name"],
        },
    },
]

TOOL_HANDLERS = {
    "lexicon_search": _tool_search,
    "lexicon_read": _tool_read,
    "lexicon_capture": _tool_capture,
    "lexicon_lint": _tool_lint,
    "lexicon_sync": _tool_sync,
    "lexicon_index": _tool_index,
    "lexicon_triage_queue": _tool_triage_queue,
    "lexicon_triage_submit": _tool_triage_submit,
    "lexicon_triage_withdraw": _tool_triage_withdraw,
    "lexicon_triage_pending": _tool_triage_pending,
    "lexicon_template_list": _tool_template_list,
    "lexicon_template_get": _tool_template_get,
    "lexicon_guide": _tool_guide,
}

TOOL_NAMES = tuple(tool["name"] for tool in TOOLS)


# ---------------------------------------------------------------- protocol ---


def negotiate_protocol_version(requested: object) -> str:
    """Echo a supported version, else the latest."""
    if requested in SUPPORTED_PROTOCOL_VERSIONS:
        return str(requested)
    return LATEST_PROTOCOL_VERSION


def tool_result_envelope(result: dict) -> dict:
    """Wrap an engine result dict as an MCP ``tools/call`` result."""
    return {
        "content": [{"type": "text", "text": json.dumps(result)}],
        "structuredContent": result,
        "isError": not result.get("ok", False),
    }


def error_result_envelope(exc: LexiconError) -> dict:
    """Wrap an engine failure exactly like the CLI ``--json`` payload."""
    return tool_result_envelope({"ok": False, "error": exc.to_dict()})


def handle_message(vault: Vault, message: object) -> dict | None:
    """Handle one decoded JSON-RPC message. ``None`` means no response."""
    if not isinstance(message, dict):
        return {"jsonrpc": "2.0", "id": None,
                "error": {"code": -32600, "message": "Invalid Request"}}
    method = message.get("method")
    request_id = message.get("id", _MISSING)
    params = message.get("params", {})
    if message.get("jsonrpc") != "2.0" or not isinstance(method, str):
        if request_id is _MISSING:
            return None
        return {"jsonrpc": "2.0", "id": request_id,
                "error": {"code": -32600, "message": "Invalid Request"}}
    if not isinstance(params, (dict, list)):
        if request_id is _MISSING:
            return None
        return {"jsonrpc": "2.0", "id": request_id,
                "error": {"code": -32602, "message": "Invalid params"}}
    if not isinstance(params, dict):
        params = {}

    if method == "notifications/initialized":
        if request_id is _MISSING:
            return None
        return {"jsonrpc": "2.0", "id": request_id, "result": {}}
    if request_id is _MISSING:
        return None  # notifications never get a response

    if method == "initialize":
        requested = params.get("protocolVersion") if params else None
        return {
            "jsonrpc": "2.0",
            "id": request_id,
            "result": {
                "protocolVersion": negotiate_protocol_version(requested),
                "capabilities": {"tools": {}, "prompts": {}},
                "serverInfo": {"name": SERVER_NAME, "version": __version__},
            },
        }
    if method == "ping":
        return {"jsonrpc": "2.0", "id": request_id, "result": {}}
    if method == "prompts/list":
        return {"jsonrpc": "2.0", "id": request_id,
                "result": {"prompts": list_prompts()}}
    if method == "prompts/get":
        try:
            payload = get_prompt(params.get("name"))
        except LexiconError as exc:
            return {"jsonrpc": "2.0", "id": request_id,
                    "error": {"code": -32602, "message": exc.message,
                              "data": {"code": exc.code}}}
        except Exception as exc:  # never break the stream on a bug
            log(f"prompt get failed: {exc}\n{traceback.format_exc()}")
            return {"jsonrpc": "2.0", "id": request_id,
                    "error": {"code": -32603, "message": "Internal error"}}
        return {"jsonrpc": "2.0", "id": request_id, "result": payload}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": request_id,
                "result": {"tools": TOOLS}}
    if method == "tools/call":
        name = params.get("name")
        arguments = params.get("arguments", {})
        if not isinstance(name, str) or name not in TOOL_HANDLERS:
            return {"jsonrpc": "2.0", "id": request_id,
                    "error": {"code": -32602,
                              "message": f"Unknown tool: {name!r}"}}
        if not isinstance(arguments, dict):
            return {"jsonrpc": "2.0", "id": request_id,
                    "error": {"code": -32602,
                              "message": "tools/call arguments must be an object"}}
        try:
            result = TOOL_HANDLERS[name](vault, arguments)
        except LexiconError as exc:
            return {"jsonrpc": "2.0", "id": request_id,
                    "result": error_result_envelope(exc)}
        except Exception as exc:  # never break the stream on a bug
            log(f"tool {name} failed: {exc}\n{traceback.format_exc()}")
            return {"jsonrpc": "2.0", "id": request_id,
                    "error": {"code": -32603, "message": "Internal error"}}
        return {"jsonrpc": "2.0", "id": request_id,
                "result": tool_result_envelope(result)}
    return {"jsonrpc": "2.0", "id": request_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"}}


def serve(vault: Vault, stdin=None, stdout=None) -> int:
    """Serve newline-delimited JSON-RPC until stdin closes."""
    stdin = stdin if stdin is not None else sys.stdin
    stdout = stdout if stdout is not None else sys.stdout
    log(f"serving vault {vault.root} (vault_id={vault.vault_id})")
    while True:
        line = stdin.readline()
        if line == "":
            return 0
        if not line.strip():
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError as exc:
            stdout.write(json.dumps({
                "jsonrpc": "2.0", "id": None,
                "error": {"code": -32700,
                          "message": f"Parse error: {exc}"}}) + "\n")
            stdout.flush()
            continue
        try:
            response = handle_message(vault, message)
        except Exception as exc:  # a handler bug must not kill the server
            log(f"handler failed: {exc}\n{traceback.format_exc()}")
            request_id = None
            if isinstance(message, dict) and message.get("id") is not _MISSING:
                request_id = message.get("id")
            response = {"jsonrpc": "2.0", "id": request_id,
                        "error": {"code": -32603, "message": "Internal error"}}
        if response is not None:
            stdout.write(json.dumps(response) + "\n")
            stdout.flush()
