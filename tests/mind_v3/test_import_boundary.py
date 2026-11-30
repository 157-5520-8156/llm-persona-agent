"""Import boundary guard preventing Mind v3 from accreting new World V2 dependencies.

注：目前 `mind_v3` 对 `world_v2` 的直接引用在传递闭包下会牵出 494 个 `world_v2` 模块
（共 679 个 v2 模块，约 26 万行代码），因此暂不做物理归档，需先逐步解耦这些直接依赖；
任何向 `src/companion_daemon/mind_v3/` 新增 `companion_daemon.world_v2` 依赖前必须先讨论。
"""
from __future__ import annotations

import ast
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
SRC_ROOT = REPOSITORY_ROOT / "src"
MIND_V3_ROOT = SRC_ROOT / "companion_daemon" / "mind_v3"

# 当前实际情况（截至 2026-11-30）：只允许以下已盘点的直接依赖；
# 传递闭包涉及 494 个 v2 模块，物理归档前必须先解耦；新增任何条目均需先讨论对齐。
ALLOWED_WORLD_V2_IMPORTS: frozenset[tuple[str, str]] = frozenset(
    {
        ("channel_qq.py", "companion_daemon.world_v2.beat_composition_pacing"),
        ("channel_qq.py", "companion_daemon.world_v2.character_interior.fuzzy_trace_hygiene"),
        ("dashboard_ui.py", "companion_daemon.world_v2.dashboard_stage_css"),
        ("external_feeds.py", "companion_daemon.world_v2.external_world_perception.bilibili"),
        ("media_plugin.py", "companion_daemon.world_v2.external_world_perception.bilibili"),
        ("media_plugin.py", "companion_daemon.world_v2.qq_attachment_archive"),
        ("media_plugin.py", "companion_daemon.world_v2.qq_inbound_enrichment"),
        ("media_plugin.py", "companion_daemon.world_v2.qq_voice"),
        ("media_plugin.py", "companion_daemon.world_v2.sticker_vault"),
        ("media_plugin.py", "companion_daemon.world_v2.web_search_executor"),
        ("memory_river.py", "companion_daemon.world_v2.autobiographical_traces"),
        ("mind_core.py", "companion_daemon.world_v2.character_interior.counterpart_rhythm_contrast"),
        ("mind_core.py", "companion_daemon.world_v2.character_interior.fuzzy_trace_hygiene"),
        ("runtime.py", "companion_daemon.world_v2.qq_history_backfill"),
    }
)


def _resolve_from_module(pkg_parts: tuple[str, ...], level: int, module: str | None) -> str:
    if level == 0:
        return module or ""
    if level - 1 > len(pkg_parts):
        return module or ""
    base = pkg_parts[: len(pkg_parts) - (level - 1)]
    return ".".join((*base, module)) if module else ".".join(base)


def _is_module_path(dotted: str, *, src_root: Path = SRC_ROOT) -> bool:
    parts = dotted.split(".")
    target = src_root.joinpath(*parts)
    return target.with_suffix(".py").is_file() or (target / "__init__.py").is_file()


def collect_world_v2_imports_from_source(
    source: str,
    *,
    package_parts: tuple[str, ...] = ("companion_daemon", "mind_v3"),
    src_root: Path = SRC_ROOT,
    filename: str = "<string>",
) -> list[tuple[str, int]]:
    """Collect direct `companion_daemon.world_v2...` module imports via AST (including deferred imports)."""
    tree = ast.parse(source, filename=filename)
    hits: list[tuple[str, int]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                name = alias.name
                if name == "companion_daemon.world_v2" or name.startswith("companion_daemon.world_v2."):
                    hits.append((name, node.lineno))
        elif isinstance(node, ast.ImportFrom):
            base = _resolve_from_module(package_parts, node.level, node.module)
            if base == "companion_daemon":
                for alias in node.names:
                    if alias.name == "world_v2":
                        hits.append(("companion_daemon.world_v2", node.lineno))
                    elif alias.name == "*":
                        hits.append(("companion_daemon.*", node.lineno))
            elif base == "companion_daemon.world_v2" or base.startswith("companion_daemon.world_v2."):
                for alias in node.names:
                    if alias.name == "*":
                        hits.append((f"{base}.*", node.lineno))
                        continue
                    candidate = f"{base}.{alias.name}"
                    if _is_module_path(candidate, src_root=src_root):
                        hits.append((candidate, node.lineno))
                    else:
                        hits.append((base, node.lineno))
    return hits


def collect_mind_v3_world_v2_imports(
    mind_v3_root: Path = MIND_V3_ROOT,
    *,
    src_root: Path = SRC_ROOT,
) -> dict[tuple[str, str], list[int]]:
    """Scan all Python files under `mind_v3/` for direct `world_v2` imports."""
    found: dict[tuple[str, str], list[int]] = {}
    for py_path in sorted(mind_v3_root.rglob("*.py")):
        rel_file = py_path.relative_to(mind_v3_root).as_posix()
        rel_to_src = py_path.relative_to(src_root)
        pkg_parts = rel_to_src.parent.parts
        hits = collect_world_v2_imports_from_source(
            py_path.read_text(encoding="utf-8"),
            package_parts=pkg_parts,
            src_root=src_root,
            filename=str(py_path),
        )
        for mod, lineno in hits:
            found.setdefault((rel_file, mod), []).append(lineno)
    return found


def test_mind_v3_world_v2_imports_stay_within_allowlist() -> None:
    observed = collect_mind_v3_world_v2_imports()
    observed_pairs = set(observed)
    unexpected = sorted(observed_pairs - ALLOWED_WORLD_V2_IMPORTS)
    assert not unexpected, (
        "Detected unapproved direct import(s) from `mind_v3` into `companion_daemon.world_v2` "
        "(transitive closure already pulls 494/679 v2 modules; discuss before adding new deps): "
        + ", ".join(f"{file}:{mod}@L{observed[(file, mod)]}" for file, mod in unexpected)
    )


def test_ast_scanner_catches_deferred_and_relative_world_v2_imports(tmp_path: Path) -> None:
    sample = '''
# import companion_daemon.world_v2.in_comment
DOC = "from companion_daemon.world_v2 import in_string"
from companion_daemon.config import Settings
from companion_daemon.llm import GeminiNativeCharacterChatModel
from companion_daemon.world_v2 import autobiographical_traces
import companion_daemon.world_v2.sqlite_ledger

async def inner() -> None:
    if True:
        from ..world_v2.qq_voice import synthesize_companion_voice_note
        from .. import world_v2
'''
    hits = {mod for mod, _lineno in collect_world_v2_imports_from_source(sample)}
    assert hits == {
        "companion_daemon.world_v2.autobiographical_traces",
        "companion_daemon.world_v2.sqlite_ledger",
        "companion_daemon.world_v2.qq_voice",
        "companion_daemon.world_v2",
    }

    fake_src = tmp_path / "src"
    fake_v3 = fake_src / "companion_daemon" / "mind_v3"
    fake_v3.mkdir(parents=True)
    (fake_v3 / "sample_mod.py").write_text(
        "def f():\n    from companion_daemon.world_v2.new_dep import x\n",
        encoding="utf-8",
    )
    found = collect_mind_v3_world_v2_imports(fake_v3, src_root=fake_src)
    unexpected = set(found) - ALLOWED_WORLD_V2_IMPORTS
    assert unexpected == {("sample_mod.py", "companion_daemon.world_v2.new_dep")}
