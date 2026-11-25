"""Short JSON schemas used for every structured LLM response.

The schemas are deliberately shallow: free-tier models are unreliable with
deeply nested grammars, and shallow objects are cheap to validate and repair.
"""

from __future__ import annotations

CITATION = {
    "type": "object",
    "properties": {
        "file": {"type": "string"},
        "start_line": {"type": "integer"},
        "end_line": {"type": "integer"},
        "symbol": {"type": "string"},
    },
    "required": ["file", "start_line", "end_line"],
}

SCHEMAS: dict[str, dict] = {
    "explore_plan": {
        "type": "object",
        "properties": {
            "tools": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "name": {
                            "type": "string",
                            "enum": [
                                "read_function",
                                "find_references",
                                "get_callers",
                                "get_callees",
                                "search_symbols",
                                "trace_call_path",
                            ],
                        },
                        "argument": {"type": "string"},
                    },
                    "required": ["name", "argument"],
                },
            },
            "rationale": {"type": "string"},
        },
        "required": ["tools"],
    },
    "write_doc": {
        "type": "object",
        "properties": {
            "summary": {"type": "string"},
            "claims": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "text": {"type": "string"},
                        "kind": {
                            "type": "string",
                            "enum": ["purpose", "logic", "design", "behavior"],
                        },
                        "citations": {"type": "array", "items": CITATION},
                    },
                    "required": ["text", "kind", "citations"],
                },
            },
        },
        "required": ["summary", "claims"],
    },
    # Interactive fast mode only. The frozen evaluation never uses these tasks.
    "batch_explore_plan": {
        "type": "object",
        "properties": {
            "plans": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "string"},
                        "tools": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "properties": {
                                    "name": {"type": "string"},
                                    "argument": {"type": "string"},
                                },
                                "required": ["name", "argument"],
                            },
                        },
                    },
                    "required": ["id", "tools"],
                },
            },
        },
        "required": ["plans"],
    },
    "batch_write_doc": {
        "type": "object",
        "properties": {
            "docs": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "string"},
                        "summary": {"type": "string"},
                        "claims": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "properties": {
                                    "text": {"type": "string"},
                                    "kind": {
                                        "type": "string",
                                        "enum": ["purpose", "logic", "design", "behavior"],
                                    },
                                    "citations": {"type": "array", "items": CITATION},
                                },
                                "required": ["text", "kind", "citations"],
                            },
                        },
                    },
                    "required": ["id", "summary", "claims"],
                },
            },
        },
        "required": ["docs"],
    },
    "verify": {
        "type": "object",
        "properties": {
            "results": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "string"},
                        "supported": {"type": "boolean"},
                        "reason": {"type": "string"},
                        "rewrite": {"type": "string"},
                    },
                    "required": ["id", "supported", "reason"],
                },
            },
        },
        "required": ["results"],
    },
    "answer": {
        "type": "object",
        "properties": {
            "answer": {"type": "string"},
            "citations": {"type": "array", "items": CITATION},
        },
        "required": ["answer"],
    },
    "baseline_summary": {
        "type": "object",
        "properties": {"summary": {"type": "string"}},
        "required": ["summary"],
    },
}
