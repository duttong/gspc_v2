"""The task names GSPC knows, read from gspc_v2's gspc/tasks/__init__.py.

The file is parsed, not imported (importing it needs GSPC's hardware
packages). It understands what that file does today:
    register_task("Flask 1", Flask(1))
    for i in range(1, 13):
        register_task(f"PFP1 Flask {i}", PFPFlask(i, 1))
Commented-out tasks (#register_task("Tank 0", ...)) are not tasks.
"""
import ast
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def candidate_files(configured=""):
    """Where gspc/tasks/__init__.py may be, best first."""
    out = []
    if configured:
        out.append(Path(configured))
    # this program lives in gspc_v2/m4_runtable: the GSPC of the same checkout first
    out.append(HERE.parent / "gspc" / "tasks" / "__init__.py")
    try:
        import importlib.util
        spec = importlib.util.find_spec("gspc")
        if spec and spec.submodule_search_locations:
            out += [Path(p) / "tasks" / "__init__.py" for p in spec.submodule_search_locations]
    except (ImportError, ValueError):
        pass
    for root in (HERE.parent, Path.home(), Path.home() / "Documents", Path("C:/"), Path("D:/")):
        for name in ("gspc_v2", "gspc"):
            out.append(root / name / "gspc" / "tasks" / "__init__.py")
    return out


def _range_values(node):
    if not (isinstance(node, ast.Call) and getattr(node.func, "id", "") == "range"):
        return None
    try:
        args = [ast.literal_eval(a) for a in node.args]
    except ValueError:
        return None
    return list(range(*args))


def _names(node, env):
    """Task name(s) of a register_task first argument."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    if isinstance(node, ast.JoinedStr):
        parts = []
        for v in node.values:
            if isinstance(v, ast.Constant):
                parts.append(str(v.value))
            elif isinstance(v, ast.FormattedValue) and isinstance(v.value, ast.Name) and v.value.id in env:
                parts.append(str(env[v.value.id]))
            else:
                return []
        return ["".join(parts)]
    return []


def parse_tasks(text):
    tasks = []

    def walk(stmts, env):
        for st in stmts:
            if isinstance(st, ast.For) and isinstance(st.target, ast.Name):
                vals = _range_values(st.iter)
                if vals is not None:
                    for v in vals:
                        walk(st.body, {**env, st.target.id: v})
                continue
            for node in ast.walk(st) if not isinstance(st, ast.For) else []:
                if (isinstance(node, ast.Call) and getattr(node.func, "id", "") == "register_task"
                        and node.args):
                    tasks.extend(_names(node.args[0], env))

    walk(ast.parse(text).body, {})
    return tasks


def load_gspc_tasks(configured=""):
    """(set of task names, path) or (None, message)."""
    for p in candidate_files(configured):
        try:
            if p.is_file():
                tasks = parse_tasks(p.read_text(encoding="utf-8"))
                if tasks:
                    return set(tasks), str(p)
        except (OSError, SyntaxError, ValueError):
            continue
    return None, "GSPC's task list (gspc/tasks/__init__.py) not found: set gspc_tasks_file"


if __name__ == "__main__":
    tasks, where = load_gspc_tasks(sys.argv[1] if len(sys.argv) > 1 else "")
    print(where)
    print(sorted(tasks or [], key=lambda t: (t.split()[0], len(t), t)))
