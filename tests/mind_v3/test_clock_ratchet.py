"""Ratchet and unit tests for injectable Mind v3 Shanghai Clock."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import re

from companion_daemon.mind_v3.app import create_mind_v3_app
from companion_daemon.mind_v3.clock import SHANGHAI_TZ, Clock, FakeClock, SystemClock
from companion_daemon.mind_v3.config import MindV3Config, REPO_ROOT
from companion_daemon.mind_v3.runtime import MindV3Runtime

_WALL_CLOCK_RE = re.compile(r"now_shanghai\(\)|datetime\.now\(|\btime\.time\(\)")
_ALLOWED_OUTSIDE_CLOCK = 0


def _make_config(tmp_path: Path) -> MindV3Config:
    return MindV3Config(
        primary_provider="deepseek",
        deepseek_api_key="test-key",
        deepseek_base_url="https://api.deepseek.com",
        deepseek_model="deepseek-chat",
        gemini_api_key="",
        gemini_base_url="https://generativelanguage.googleapis.com",
        gemini_model="gemini-3.8-flash",
        openai_proxy_url=None,
        db_path=tmp_path / "mind_v3.sqlite",
        prehistory_db_path=tmp_path / "missing_prehistory.sqlite",
        character_yaml_path=REPO_ROOT / "configs" / "character.yaml",
        sticker_vault_dir=tmp_path / "stickers",
        bge_base_url="",
        bge_model="bge-m3",
        onebot_api_url="http://127.0.0.1:1",
        onebot_access_token=None,
        onebot_event_token="secret-token",
        target_user_id="123456",
        counterpart_name="对方",
        ingress_coalesce_seconds=0.0,
        bookkeeper_debounce_seconds=0.0,
    )


def test_clock_ratchet_zero_direct_wall_clock_outside_clock_module() -> None:
    mind_v3_dir = REPO_ROOT / "src" / "companion_daemon" / "mind_v3"
    hits: list[str] = []
    for path in sorted(mind_v3_dir.rglob("*.py")):
        if path.name == "clock.py":
            continue
        for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            matches = _WALL_CLOCK_RE.findall(line)
            for _ in matches:
                hits.append(f"{path.name}:{lineno}: {line.strip()}")

    assert len(hits) <= _ALLOWED_OUTSIDE_CLOCK, (
        f"Found {len(hits)} direct wall-clock call(s) outside clock.py "
        f"(allowed <= {_ALLOWED_OUTSIDE_CLOCK}):\n" + "\n".join(hits)
    )


def test_system_and_fake_clock_contract() -> None:
    sys_clock = SystemClock()
    assert isinstance(sys_clock, Clock)
    sys_now = sys_clock.now()
    assert sys_now.tzinfo is not None
    assert sys_now.utcoffset() == timedelta(hours=8)

    # Naive datetime coerced to Asia/Shanghai; UTC datetime converted to +08:00
    naive_start = datetime(2025, 5, 10, 9, 30)
    fake = FakeClock(naive_start)
    assert isinstance(fake, Clock)
    assert fake.now() == datetime(2025, 5, 10, 9, 30, tzinfo=SHANGHAI_TZ)
    assert fake.now().utcoffset() == timedelta(hours=8)

    fake.advance(timedelta(hours=1), minutes=45)
    assert fake.now() == datetime(2025, 5, 10, 11, 15, tzinfo=SHANGHAI_TZ)

    utc_target = datetime(2025, 5, 11, 0, 0, tzinfo=timezone.utc)
    fake.set(utc_target)
    assert fake.now() == datetime(2025, 5, 11, 8, 0, tzinfo=SHANGHAI_TZ)


def test_runtime_and_app_propagate_single_clock_instance(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path)
    fake = FakeClock(datetime(2025, 5, 10, 10, 0, tzinfo=SHANGHAI_TZ))
    app = create_mind_v3_app(config=cfg, start_scheduler=False, clock=fake)
    rt: MindV3Runtime = app.state.mind_v3_runtime
    try:
        assert rt.clock is fake
        assert rt.store._clock is fake
        assert rt.llm._clock is fake
        assert rt.background_llm._clock is fake
        assert rt.memory._clock is fake
        assert rt.feeds._wall_clock is fake
        assert rt.world._clock is fake
        assert rt.media._clock is fake
        assert rt.qq._clock is fake
        assert rt.mind._clock is fake
        assert rt.governor._clock is fake
        assert rt.state_snapshot()["now"] == "2025-05-10T10:00:00+08:00"
    finally:
        rt.store.close()
