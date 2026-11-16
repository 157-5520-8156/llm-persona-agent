"""Tests for unified private QQ inbound enrichment (forward, video, file, links)."""

from __future__ import annotations

from datetime import UTC, datetime
import io
import zipfile

import httpx
import pytest

from companion_daemon.config import Settings
from companion_daemon.world_v2.qq_inbound_enrichment import enrich_inbound_qq_fragment
from companion_daemon.world_v2.qq_ingress_policy import normalize_onebot_qq_ingress


NOW = datetime(2026, 11, 15, 8, 0, tzinfo=UTC)


@pytest.mark.asyncio
async def test_enrich_inbound_forward_bundle_and_nested_messages() -> None:
    raw_event = {
        "post_type": "message",
        "message_type": "private",
        "user_id": 10001,
        "message_id": 501,
        "time": NOW.timestamp(),
        "message": [
            {"type": "text", "data": {"text": "你看他俩在聊啥 "}},
            {"type": "forward", "data": {"id": "fwd-root-1"}},
        ],
    }
    fragment = normalize_onebot_qq_ingress(raw_event)
    assert fragment is not None and "[QQ合并转发聊天记录(id=fwd-root-1)]" in (fragment.text or "")

    async def fake_forward_fetcher(fid: str) -> dict[str, object]:
        if fid == "fwd-root-1":
            return {
                "messages": [
                    {
                        "sender": {"nickname": "阿明"},
                        "content": [{"type": "text", "data": {"text": "周末去郊区露营吗"}}],
                    },
                    {
                        "sender": {"nickname": "小林"},
                        "content": [
                            {"type": "text", "data": {"text": "带相机！"}},
                            {"type": "forward", "data": {"id": "fwd-nested-2"}},
                        ],
                    },
                ]
            }
        if fid == "fwd-nested-2":
            return {
                "messages": [
                    {
                        "sender": {"nickname": "老王"},
                        "content": [{"type": "location", "data": {"title": "怀柔水库"}}],
                    }
                ]
            }
        return {}

    cfg = Settings(
        napcat_api_url="http://127.0.0.1:3000",
        voice_enabled=False,
        qwen_api_key="",
    )
    enriched = await enrich_inbound_qq_fragment(
        fragment,
        raw_event=raw_event,
        settings=cfg,
        forward_fetcher=fake_forward_fetcher,
    )
    assert enriched.text is not None
    assert "阿明：周末去郊区露营吗" in enriched.text
    assert "小林：带相机！" in enriched.text
    assert "老王：[QQ位置：怀柔水库]" in enriched.text
    assert "[QQ合并转发聊天记录(id=fwd-root-1)]" not in enriched.text


@pytest.mark.asyncio
async def test_enrich_inbound_file_text_docx_zip_and_binary(tmp_path) -> None:
    cfg = Settings(
        napcat_api_url="http://127.0.0.1:3000",
        voice_enabled=False,
        qwen_api_key="",
    )

    # 1. Text/code file resolved via file_fetcher -> extracted excerpt & mixed shape.
    py_path = tmp_path / "hello.py"
    py_path.write_text("def greet():\n    return '你好世界'\n", encoding="utf-8")
    raw_py = {
        "post_type": "message",
        "message_type": "private",
        "user_id": 10001,
        "message_id": 601,
        "time": NOW.timestamp(),
        "message": [{"type": "file", "data": {"name": "hello.py", "file_id": "f-py", "file_size": 36}}],
    }
    frag_py = normalize_onebot_qq_ingress(raw_py)
    assert frag_py is not None and frag_py.content_shape == "attachment"
    enriched_py = await enrich_inbound_qq_fragment(
        frag_py,
        raw_event=raw_py,
        settings=cfg,
        file_fetcher=lambda **_: _async_return({"file": str(py_path), "file_name": "hello.py"}),
    )
    assert enriched_py.content_shape == "mixed"
    assert enriched_py.text is not None
    assert "《hello.py》" in enriched_py.text
    assert "def greet():" in enriched_py.text

    # 2. DOCX archive -> extracted Word paragraph text via stdlib zipfile.
    docx_buf = io.BytesIO()
    with zipfile.ZipFile(docx_buf, "w") as zf:
        zf.writestr(
            "word/document.xml",
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            "<w:body><w:p><w:r><w:t>周六下午去猫咖</w:t></w:r></w:p></w:body></w:document>",
        )
    docx_path = tmp_path / "plan.docx"
    docx_path.write_bytes(docx_buf.getvalue())
    raw_docx = {
        "post_type": "message",
        "message_type": "private",
        "user_id": 10001,
        "message_id": 602,
        "time": NOW.timestamp(),
        "message": [{"type": "file", "data": {"name": "plan.docx", "file_id": "f-docx"}}],
    }
    frag_docx = normalize_onebot_qq_ingress(raw_docx)
    assert frag_docx is not None
    enriched_docx = await enrich_inbound_qq_fragment(
        frag_docx,
        raw_event=raw_docx,
        settings=cfg,
        file_fetcher=lambda **_: _async_return({"file": str(docx_path)}),
    )
    assert enriched_docx.content_shape == "mixed"
    assert "周六下午去猫咖" in (enriched_docx.text or "")

    # 3. Unknown binary / PDF without parser -> honest metadata, never fabricated prose.
    pdf_path = tmp_path / "paper.pdf"
    pdf_path.write_bytes(b"%PDF-1.7\x00\xff\xfe binary bytes")
    raw_pdf = {
        "post_type": "message",
        "message_type": "private",
        "user_id": 10001,
        "message_id": 603,
        "time": NOW.timestamp(),
        "message": [{"type": "file", "data": {"name": "paper.pdf", "file_id": "f-pdf"}}],
    }
    frag_pdf = normalize_onebot_qq_ingress(raw_pdf)
    assert frag_pdf is not None
    enriched_pdf = await enrich_inbound_qq_fragment(
        frag_pdf,
        raw_event=raw_pdf,
        settings=cfg,
        file_fetcher=lambda **_: _async_return({"file": str(pdf_path)}),
    )
    assert enriched_pdf.content_shape == "mixed"
    assert "未直接解析该格式正文" in (enriched_pdf.text or "")


@pytest.mark.asyncio
async def test_enrich_inbound_short_video_uses_omni_and_falls_back_honestly(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import companion_daemon.world_v2.qq_inbound_enrichment as qie

    monkeypatch.setattr(qie, "_INBOUND_VIDEO_CACHE_DIR", tmp_path / "vid-cache")
    video_file = tmp_path / "clip_unique_test.mp4"
    video_file.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x01" * 2048)

    async def fake_omni(**kwargs):  # type: ignore[no-untyped-def]
        return "一只橘猫突然跳上键盘按下了发送键，旁边人笑喷了"

    monkeypatch.setattr(qie, "remux_or_transcode_video_clip_sync", lambda *a, **k: b"\x00" * 2048)
    monkeypatch.setattr(qie, "analyze_video_clip_with_omni", fake_omni)

    raw_video = {
        "post_type": "message",
        "message_type": "private",
        "user_id": 10001,
        "message_id": 701,
        "time": NOW.timestamp(),
        "message": [{"type": "video", "data": {"file": str(video_file), "name": "cat_clip.mp4"}}],
    }
    frag = normalize_onebot_qq_ingress(raw_video)
    assert frag is not None and frag.content_shape == "attachment"

    cfg_vision = Settings(
        napcat_api_url="http://127.0.0.1:3000",
        voice_enabled=False,
        qwen_api_key="test-key",
    )
    enriched = await enrich_inbound_qq_fragment(
        frag,
        raw_event=raw_video,
        settings=cfg_vision,
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(lambda req: httpx.Response(200))),
    )
    assert enriched.content_shape == "mixed"
    assert "橘猫突然跳上键盘" in (enriched.text or "")

    # Without API key & uncached ref -> honest unavailable fallback.
    raw_uncached = {
        **raw_video,
        "message": [{"type": "video", "data": {"file": "missing_other.mp4", "file_id": "v-404"}}],
    }
    frag2 = normalize_onebot_qq_ingress(raw_uncached)
    assert frag2 is not None
    cfg_no_key = Settings(
        napcat_api_url="http://127.0.0.1:3000",
        voice_enabled=False,
        qwen_api_key="",
    )
    enriched_no_key = await enrich_inbound_qq_fragment(
        frag2,
        raw_event=raw_uncached,
        settings=cfg_no_key,
        file_fetcher=lambda **_: _async_return({}),
    )
    assert enriched_no_key.content_shape == "mixed"
    assert "未能获取到可播放画面内容" in (enriched_no_key.text or "")


async def _async_return(val: dict[str, object]) -> dict[str, object]:
    return val
