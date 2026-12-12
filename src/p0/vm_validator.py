"""Static AST validator and sandboxed runner for the Space Race v18.3 Python-subset VM."""

from __future__ import annotations

import ast
import json
import math
from dataclasses import dataclass, field
from typing import Any, Callable


MAX_SOURCE_BYTES = 24_576
FLIGHT_MAX_MEM_BYTES = 65_536
SITE_MAX_MEM_BYTES = 16_384

ALLOWED_BUILTINS: dict[str, Any] = {
    "abs": abs,
    "fabs": math.fabs,
    "sqrt": math.sqrt,
    "sin": math.sin,
    "cos": math.cos,
    "tan": math.tan,
    "asin": math.asin,
    "acos": math.acos,
    "atan": math.atan,
    "atan2": math.atan2,
    "hypot": math.hypot,
    "exp": math.exp,
    "log": math.log,
    "log10": math.log10,
    "pow": pow,
    "floor": math.floor,
    "ceil": math.ceil,
    "round": round,
    "radians": math.radians,
    "degrees": math.degrees,
    "clamp": lambda x, lo, hi: lo if x < lo else (hi if x > hi else x),
    "min": min,
    "max": max,
    "sum": sum,
    "len": len,
    "int": int,
    "float": float,
    "bool": bool,
    "isnan": math.isnan,
    "isinf": math.isinf,
    "range": range,
    "True": True,
    "False": False,
    "None": None,
}

FORBIDDEN_NODES = (
    ast.Lambda,
    ast.ClassDef,
    ast.Try,
    ast.With,
    ast.AsyncWith,
    ast.AsyncFor,
    ast.AsyncFunctionDef,
    ast.Await,
    ast.Global,
    ast.Nonlocal,
    ast.Delete,
    ast.Assert,
    ast.Yield,
    ast.YieldFrom,
    ast.Raise,
)

ALLOWED_AUG_OPS = (ast.Add, ast.Sub, ast.Mult, ast.Div)


@dataclass
class ValidationResult:
    ok: bool
    source_bytes: int
    errors: list[str] = field(default_factory=list)


def validate_vm_source(source: str, *, entry_point: str = "step") -> ValidationResult:
    """Statically validate source against Space Race v18.3 Python-subset VM rules."""
    errors: list[str] = []
    raw = source.encode("utf-8")
    if len(raw) > MAX_SOURCE_BYTES:
        errors.append(f"Source exceeds {MAX_SOURCE_BYTES} bytes ({len(raw)} bytes)")

    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        return ValidationResult(ok=False, source_bytes=len(raw), errors=[f"SyntaxError line {exc.lineno}: {exc.msg}"])

    has_entry = False
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == entry_point:
            if len(node.args.args) == 2:
                has_entry = True
            else:
                errors.append(f"Entry point '{entry_point}' must take exactly 2 args (telem, mem)")
        if isinstance(node, FORBIDDEN_NODES):
            errors.append(f"Line {getattr(node, 'lineno', '?')}: unsupported VM construct '{type(node).__name__}'")
        if isinstance(node, ast.Compare):
            for op in node.ops:
                if isinstance(op, (ast.Is, ast.IsNot)):
                    errors.append(
                        f"Line {node.lineno}: 'is' / 'is not' unsupported in VM (use '== None' / '!= None')"
                    )
        if isinstance(node, ast.AugAssign) and not isinstance(node.op, ALLOWED_AUG_OPS):
            errors.append(
                f"Line {node.lineno}: unsupported augmented assignment '{type(node.op).__name__}' (only += -= *= /=)"
            )
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name != "math":
                    errors.append(f"Line {node.lineno}: unsupported import '{alias.name}' (only 'import math')")
        if isinstance(node, ast.ImportFrom):
            errors.append(f"Line {node.lineno}: 'from ... import ...' unsupported in VM (use 'import math')")

    if not has_entry:
        errors.append(f"Missing required entry point 'def {entry_point}(telem, mem):'")

    return ValidationResult(ok=len(errors) == 0, source_bytes=len(raw), errors=errors)


def compile_vm_program(source: str, *, entry_point: str = "step") -> Callable[[dict[str, Any], dict[str, Any]], dict[str, Any]]:
    """Validate and compile a VM program into a sandboxed callable."""
    res = validate_vm_source(source, entry_point=entry_point)
    if not res.ok:
        raise ValueError("VM validation failed: " + "; ".join(res.errors))

    safe_globals: dict[str, Any] = {"__builtins__": dict(ALLOWED_BUILTINS), "math": math}
    # Allow `import math` inside script
    def _restricted_import(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "math":
            return math
        raise ImportError(f"VM forbids importing '{name}'")

    safe_globals["__builtins__"]["__import__"] = _restricted_import
    code = compile(source, f"<vm:{entry_point}>", "exec")
    exec(code, safe_globals)
    fn = safe_globals[entry_point]
    max_mem = FLIGHT_MAX_MEM_BYTES if entry_point == "step" else SITE_MAX_MEM_BYTES

    def _wrapped(telem: dict[str, Any], mem: dict[str, Any]) -> dict[str, Any]:
        out = fn(telem, mem)
        if not isinstance(out, dict):
            raise TypeError(f"{entry_point} must return dict, got {type(out).__name__}")
        mem_bytes = len(json.dumps(mem).encode("utf-8"))
        if mem_bytes > max_mem:
            raise MemoryError(f"VM mem exceeded {max_mem} bytes ({mem_bytes})")
        return out

    return _wrapped
