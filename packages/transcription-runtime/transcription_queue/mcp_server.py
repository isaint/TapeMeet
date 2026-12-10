"""Minimal newline-delimited JSON-RPC 2.0 MCP server over stdio."""

from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path
from typing import Any, Mapping, TextIO

from . import markdown_library
from .meeting_journal import JournalError

PROTOCOL_VERSION = "2025-06-18"


def _tool_result(payload: Any, *, error: bool = False) -> dict[str, Any]:
    text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    result: dict[str, Any] = {
        "content": [{"type": "text", "text": text}],
        "structuredContent": payload,
    }
    if error:
        result["isError"] = True
    return result


def _tools() -> list[dict[str, Any]]:
    path = {"type": "string", "description": "Library-relative Markdown path"}
    scope = {"type": "string", "enum": ["all", "meetings", "inbox"]}
    limit = {"type": "integer", "minimum": 1, "maximum": markdown_library.MAX_LIMIT}
    return [
        {
            "name": "list_documents",
            "description": "List canonical AIMeetings Markdown documents.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "scope": scope,
                    "query": {"type": "string"},
                    "limit": limit,
                },
                "additionalProperties": False,
            },
        },
        {
            "name": "search_documents",
            "description": "Search canonical AIMeetings Markdown documents.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "query": {"type": "string"},
                    "scope": scope,
                    "limit": limit,
                },
                "required": ["query"],
                "additionalProperties": False,
            },
        },
        {
            "name": "read_document",
            "description": "Read one canonical Markdown document.",
            "inputSchema": {
                "type": "object",
                "properties": {"path": path},
                "required": ["path"],
                "additionalProperties": False,
            },
        },
        {
            "name": "write_document",
            "description": "Atomically write one canonical Markdown document.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "path": path,
                    "text": {"type": "string"},
                    "expected_sha256": {
                        "type": "string",
                        "description": "Current hash, or empty for a new document",
                    },
                },
                "required": ["path", "text", "expected_sha256"],
                "additionalProperties": False,
            },
        },
        {
            "name": "publish_document",
            "description": "Publish one canonical document to a configured connector.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "path": path,
                    "target": {
                        "type": "string",
                        "description": "Optional connector id; omitted uses the default",
                    },
                },
                "required": ["path"],
                "additionalProperties": False,
            },
        },
    ]


def _arguments(value: Any) -> Mapping[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise markdown_library.LibraryValidationError("arguments must be an object")
    return value


def _call(
    config: Mapping[str, Any], name: Any, arguments: Any, *, base: Path | None
) -> dict[str, Any]:
    args = _arguments(arguments)
    if not isinstance(name, str):
        raise markdown_library.LibraryValidationError("tool name must be a string")
    allowed = {
        "list_documents": {"scope", "query", "limit"},
        "search_documents": {"query", "scope", "limit"},
        "read_document": {"path"},
        "write_document": {"path", "text", "expected_sha256"},
        "publish_document": {"path", "target"},
    }.get(name)
    if allowed is None:
        raise markdown_library.LibraryValidationError("unknown tool")
    if set(args) - allowed:
        raise markdown_library.LibraryValidationError("unknown tool argument")
    if name == "list_documents":
        return markdown_library.list_documents(
            config,
            scope=args.get("scope", "all"),
            query=args.get("query", ""),
            limit=args.get("limit", markdown_library.DEFAULT_LIMIT),
            base=base,
        )
    if name == "search_documents":
        return markdown_library.search_documents(
            config,
            args.get("query", ""),
            scope=args.get("scope", "all"),
            limit=args.get("limit", markdown_library.DEFAULT_LIMIT),
            base=base,
        )
    if name == "read_document":
        return markdown_library.read_document(config, args.get("path"), base=base)
    if name == "write_document":
        return markdown_library.write_document(
            config,
            args.get("path"),
            args.get("text"),
            args.get("expected_sha256"),
            base=base,
        )
    if name == "publish_document":
        return markdown_library.publish_document(
            config,
            args.get("path"),
            requested_target=args.get("target"),
            base=base,
        )
    raise markdown_library.LibraryValidationError("unknown tool")


def handle(
    config: Mapping[str, Any], request: Any, *, base: Path | None = None
) -> dict[str, Any] | None:
    if not isinstance(request, Mapping) or request.get("jsonrpc") != "2.0":
        return {
            "jsonrpc": "2.0",
            "id": request.get("id") if isinstance(request, Mapping) else None,
            "error": {"code": -32600, "message": "Invalid Request"},
        }
    request_id = request.get("id")
    method = request.get("method")
    if method == "notifications/initialized":
        return None
    if request_id is None:
        return None
    if method == "initialize":
        result = {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "aimeetings-markdown-library", "version": "1.0"},
        }
    elif method == "tools/list":
        result = {"tools": _tools()}
    elif method == "ping":
        result = {}
    elif method == "tools/call":
        params = request.get("params")
        if not isinstance(params, Mapping):
            return {
                "jsonrpc": "2.0",
                "id": request_id,
                "error": {"code": -32602, "message": "Invalid params"},
            }
        try:
            result = _tool_result(
                _call(config, params.get("name"), params.get("arguments"), base=base)
            )
        except (
            markdown_library.LibraryError,
            JournalError,
            OSError,
            sqlite3.Error,
        ) as exc:
            result = _tool_result(
                {"error": exc.code if isinstance(exc, markdown_library.LibraryError)
                 else "journal_unavailable" if isinstance(exc, JournalError)
                 else "library_index_failed" if isinstance(exc, sqlite3.Error)
                 else "library_io_failed",
                 "detail": str(exc)[:300] if isinstance(
                     exc, markdown_library.LibraryError
                 ) else "library operation failed"},
                error=True,
            )
    else:
        return {
            "jsonrpc": "2.0",
            "id": request_id,
            "error": {"code": -32601, "message": "Method not found"},
        }
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def run(
    config: Mapping[str, Any],
    *,
    base: Path | None = None,
    input_stream: TextIO = sys.stdin,
    output_stream: TextIO = sys.stdout,
) -> int:
    for line in input_stream:
        if not line.strip():
            continue
        try:
            request = json.loads(line)
        except json.JSONDecodeError:
            response = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": "Parse error"},
            }
        else:
            response = handle(config, request, base=base)
        if response is not None:
            output_stream.write(
                json.dumps(response, ensure_ascii=False, separators=(",", ":")) + "\n"
            )
            output_stream.flush()
    return 0


__all__ = ["PROTOCOL_VERSION", "handle", "run"]
