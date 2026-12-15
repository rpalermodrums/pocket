# SPDX-License-Identifier: AGPL-3.0-only
"""Compat shims for MCP Python SDK v1 and v2 model field aliases in client tests."""

try:
    from mcp.types import CallToolResult, Tool, ToolAnnotations
except ImportError:
    pass
else:
    if "input_schema" in Tool.model_fields and "inputSchema" not in Tool.model_fields:
        Tool.inputSchema = property(lambda self: self.input_schema)  # type: ignore[attr-defined]
        Tool.outputSchema = property(lambda self: self.output_schema)  # type: ignore[attr-defined]
    if "is_error" in CallToolResult.model_fields and "isError" not in CallToolResult.model_fields:
        CallToolResult.isError = property(lambda self: self.is_error)  # type: ignore[attr-defined]
        CallToolResult.structuredContent = property(lambda self: self.structured_content)  # type: ignore[attr-defined]
    if "read_only_hint" in ToolAnnotations.model_fields and "readOnlyHint" not in ToolAnnotations.model_fields:
        ToolAnnotations.readOnlyHint = property(lambda self: self.read_only_hint)  # type: ignore[attr-defined]
        ToolAnnotations.destructiveHint = property(lambda self: self.destructive_hint)  # type: ignore[attr-defined]
        ToolAnnotations.idempotentHint = property(lambda self: self.idempotent_hint)  # type: ignore[attr-defined]
        ToolAnnotations.openWorldHint = property(lambda self: self.open_world_hint)  # type: ignore[attr-defined]
