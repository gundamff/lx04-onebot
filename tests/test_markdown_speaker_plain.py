"""Tests for Markdown -> compact speaker plain-text sanitization across Python host, TTS, and orb JS."""

from __future__ import annotations

import asyncio
import json
import re
import shutil
import subprocess
import tempfile
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from lx04_onebot.config import OneBotConfig, PipelineConfig
from lx04_onebot.onebot import MockOneBotClient
from lx04_onebot.phonebox import build_custom_html_orb_snippet, build_orb_push_payload
from lx04_onebot.pipeline import TurnBasedPipeline
from lx04_onebot.text import markdown_to_speaker_plain
from lx04_onebot.tts import ConsoleStubTTS
from lx04_onebot.tts.base import TTSProvider
from lx04_onebot.models import TTSResult
from lx04_onebot.web import PreviewRuntime

REPO_ROOT = Path(__file__).resolve().parents[1]
ORB_HTML_PATH = REPO_ROOT / "src" / "lx04_onebot" / "web" / "static" / "phonebox-orb.html"


# ---------------------------------------------------------------------------
# 1. Pure Python helper unit tests
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        # Plain Chinese text stays completely unchanged
        ("今天北京晴，最高24度，微风。", "今天北京晴，最高24度，微风。"),
        ("第一句。\n第二句。", "第一句。\n第二句。"),
        ("第一段。\n\n第二段。", "第一段。\n\n第二段。"),
        # Empty / whitespace
        ("", ""),
        ("   \n\t  ", ""),
        # Headings
        ("# 今日摘要\n## 天气\n### 出行建议 ###", "今日摘要\n天气\n出行建议"),
        # Bold / italic / bold+italic / strikethrough (Chinese & English)
        ("这是**重点**，还有*提醒*和__强调__以及_说明_。", "这是重点，还有提醒和强调以及说明。"),
        ("***非常重要***，不要~~忘记~~。", "非常重要，不要忘记。"),
        ("**外层加粗包含 *内层斜体* 内容**", "外层加粗包含 内层斜体 内容"),
        # Lists (unordered, ordered, task)
        ("- 记得带伞\n* 多喝热水\n+ 早点休息", "记得带伞\n多喝热水\n早点休息"),
        ("1. 先检查电源\n2. 再重启服务\n3) 观察指示灯", "先检查电源\n再重启服务\n观察指示灯"),
        ("- [x] 已完成\n- [ ] 待处理", "已完成\n待处理"),
        # Inline code & fenced code blocks (keep inner code lines)
        ("运行 `pytest -q` 即可验证。", "运行 pytest -q 即可验证。"),
        ("示例：\n```python\nprint('hello')\nx = 1 + 2\n```\n结束。", "示例：\nprint('hello')\nx = 1 + 2\n结束。"),
        ("~~~bash\necho ok\n~~~", "echo ok"),
        # Links & images -> label only
        ("详情看[官方文档](https://example.com/docs)和![天气图标](https://example.com/sun.png)。", "详情看官方文档和天气图标。"),
        # Blockquotes & horizontal rules
        ("> 小贴士：多喝水\n---\n祝你开心", "小贴士：多喝水\n\n祝你开心"),
        # Simple pipe table
        ("| 城市 | 天气 |\n| --- | :---: |\n| 北京 | 晴 |", "城市 · 天气\n\n北京 · 晴"),
        # Preserve arithmetic and snake_case identifiers
        ("2 * 3 = 6，配置项 use_url_widget 和 mimo_v2_tts 保持原样。", "2 * 3 = 6，配置项 use_url_widget 和 mimo_v2_tts 保持原样。"),
        # Collapse excess blank lines & trim trailing spaces
        ("第一段   \n\n\n\n第二段  \n", "第一段\n\n第二段"),
    ],
)
def test_markdown_to_speaker_plain_cases(raw: str, expected: str) -> None:
    out = markdown_to_speaker_plain(raw)
    assert out == expected
    # Idempotency check
    assert markdown_to_speaker_plain(out) == expected


def test_markdown_to_speaker_plain_none_input() -> None:
    assert markdown_to_speaker_plain(None) == ""


# ---------------------------------------------------------------------------
# 2. Host pipeline, runtime captions, thinking stream, and proactive TTS
# ---------------------------------------------------------------------------


def test_pipeline_sanitizes_markdown_before_tts_and_captions() -> None:
    md_reply = "## 今日安排\n- **上午**：看[周报](https://example.com/r)\n- 运行 `pytest`\n```py\nprint(1)\n```"
    expected_plain = "今日安排\n上午：看周报\n运行 pytest\nprint(1)"

    async def _run() -> None:
        gateway = MockOneBotClient(responder=lambda _: md_reply)
        tts = ConsoleStubTTS(echo_stdout=False)
        seen_subtitles: list[tuple[str, str]] = []
        pipeline = TurnBasedPipeline(
            pipeline_config=PipelineConfig(),
            onebot_config=OneBotConfig(),
            gateway=gateway,
            tts=tts,
            on_state_change=lambda ps, os_, sub: seen_subtitles.append((ps.value, sub)),
        )
        await gateway.start()
        try:
            rec = await pipeline.submit_text_turn("今天有什么安排")
            assert rec is not None
            assert rec.reply_text == expected_plain
            assert tts.spoken_texts == [expected_plain]
            assert "**" not in tts.spoken_texts[0]
            assert "https://" not in tts.spoken_texts[0]
            assert "```" not in tts.spoken_texts[0]
            speaking_subs = [sub for st, sub in seen_subtitles if st == "speaking"]
            assert speaking_subs == [expected_plain]
        finally:
            await gateway.stop()

    asyncio.run(_run())


def test_runtime_sanitizes_captions_thinking_and_proactive_tts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = PreviewRuntime(
        example_config_path=REPO_ROOT / "config" / "config.example.toml",
        local_config_path=tmp_path / "config.local.toml",
        secrets_path=tmp_path / "secrets.local.json",
        plugins_dir=REPO_ROOT / "plugins",
    )
    runtime.config = replace(
        runtime.config,
        onebot=replace(runtime.config.onebot, mode="mock"),
        tts=replace(runtime.config.tts, provider="wav_fallback", output_dir=str(tmp_path / "audio"), play_audio=False),
    )

    try:
        # 1. set_preview_orb_state sanitizes subtitle, user_text, thinking_text, thinking_detail
        snap = runtime.set_preview_orb_state(
            "speaking",
            subtitle="### **天气提醒**\n- 记得[带伞](https://weather.example.com)",
            user_text="**今天**天气",
        )
        assert snap["subtitle"] == "天气提醒\n记得带伞"
        assert snap["caption_ai"] == "天气提醒\n记得带伞"
        assert snap["caption_user"] == "今天天气"

        runtime.set_preview_orb_state("thinking", subtitle="思考中…", user_text="请问天气")
        think_snap = runtime.push_thinking_update(
            "1. 先查询**天气数据**\n2. 整理 `简洁` 口语回复",
            append=False,
            detail="**深度思考**中…",
        )
        assert think_snap["thinking_text"] == "先查询天气数据\n整理 简洁 口语回复"
        assert think_snap["thinking_detail"] == "深度思考中…"

        # 2. build_orb_push_payload defensively strips raw Markdown even on hand-built dicts
        pushed = build_orb_push_payload(
            {
                "orb_state": "speaking",
                "caption_ai": "**加粗**和`代码`",
                "subtitle": "**加粗**和`代码`",
                "caption_user": "问句",
            }
        )
        assert pushed["caption_ai"] == "加粗和代码"
        assert pushed["subtitle"] == "加粗和代码"

        # 3. Proactive speak TTS path (/api/internal/apk/tts -> synthesize_tts_for_apk) sanitizes before tts.speak
        # Real WAV-producing providers segment multi-line plain text in parallel and concat into one WAV.
        spoken_calls: list[str] = []

        class _CapturingTTS(TTSProvider):
            async def speak(self, text: str) -> TTSResult:
                spoken_calls.append(text)
                wav_path = tmp_path / "audio" / f"captured_{len(spoken_calls)}.wav"
                wav_path.parent.mkdir(parents=True, exist_ok=True)
                # Minimal valid PCM16 WAV header + 160 samples
                import wave

                with wave.open(str(wav_path), "wb") as wf:
                    wf.setnchannels(1)
                    wf.setsampwidth(2)
                    wf.setframerate(16000)
                    wf.writeframes(b"\x00\x10" * 160)
                return TTSResult(text=text, provider="capture", audio_path=str(wav_path), played_locally=False)

            async def stop(self) -> None:
                return

        monkeypatch.setattr(
            "lx04_onebot.web.runtime.create_tts_provider", lambda _cfg, *, secrets_file: _CapturingTTS()
        )
        proactive_res = runtime.synthesize_tts_for_apk("### **下午提醒**\n- 喝口水\n- 查看[日程](https://cal.example.com)")
        assert proactive_res["ok"] is True
        assert proactive_res["text"] == "下午提醒\n喝口水\n查看日程"
        assert spoken_calls == ["下午提醒", "喝口水", "查看日程"]
        assert "\n".join(spoken_calls) == "下午提醒\n喝口水\n查看日程"
        for seg in spoken_calls:
            assert "###" not in seg
            assert "**" not in seg
            assert "https://" not in seg
            assert "[" not in seg and "]" not in seg
        assert proactive_res["tts_seg_count"] == 3
        assert proactive_res["tts_concat_used"] is True
        assert proactive_res["audio_url"] and proactive_res["audio_url"].endswith(".wav")
    finally:
        runtime.close()


# ---------------------------------------------------------------------------
# 3. PhoneBox orb HTML & Custom HTML snippet JS parity + WebView 61 safety
# ---------------------------------------------------------------------------


def _run_node_script(node: str, code: str) -> subprocess.CompletedProcess:
    """Run JS via a temp file: `node -e <code>` exceeds the Windows 32K command-line limit."""
    with tempfile.TemporaryDirectory() as td:
        js = Path(td) / "harness.js"
        js.write_text(code, encoding="utf-8")
        return subprocess.run(
            [node, str(js)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
            timeout=10,
        )


def test_orb_html_and_custom_html_js_strip_markdown_and_stay_webview61_safe() -> None:
    orb_html = ORB_HTML_PATH.read_text(encoding="utf-8")
    custom_html = build_custom_html_orb_snippet("http://127.0.0.1:8875", home_page="home", idle_return_seconds=120)

    # No innerHTML assignment of captions, no WebView 61-breaking JS syntax (lookbehind, replaceAll, ?., ??)
    for name, doc in (("phonebox-orb.html", orb_html), ("custom_html_orb_snippet", custom_html)):
        m = re.search(r"<script>(.*)</script>", doc, re.S)
        assert m is not None, f"missing <script> in {name}"
        js = m.group(1)
        assert "innerHTML" not in js, f"{name} must not use innerHTML"
        assert "(?<!" not in js, f"{name} must not use regex lookbehind (breaks Android 8.1 WebView 61)"
        assert "replaceAll(" not in js, f"{name} must not call replaceAll"
        assert "?." not in js, f"{name} must not use optional chaining"
        assert "??" not in js, f"{name} must not use nullish coalescing"
        assert "function mdToPlain" in js, f"{name} missing mdToPlain helper"

    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")

    vectors = [
        "今天北京晴，最高24度，微风。",
        "## 今日建议\n- **多喝水**\n- 查看[文档](https://example.com)\n- 运行 `pytest -q`",
        "示例：\n```python\nprint('hi')\n```\n结果：`2 * 3 = 6`，字段 `use_url_widget`",
        "***核心***提示：不要~~错过~~，还有__重点__和_补充_。",
        "1. 第一步\n2. 第二步\n> 备注信息",
    ]
    expected_map = [markdown_to_speaker_plain(v) for v in vectors]

    # Run phonebox-orb.html script in Node and test both mdToPlain parity and applySnapshot rendering
    orb_script = re.search(r"<script>(.*)</script>", orb_html, re.S).group(1)  # type: ignore[union-attr]
    harness_orb = (
        """
        function makeClassList(el) {
          const set = new Set();
          return {
            add(c) { set.add(c); el.className = Array.from(set).join(' '); },
            remove(c) { set.delete(c); el.className = Array.from(set).join(' '); },
            toggle(c, force) {
              const on = force === undefined ? !set.has(c) : !!force;
              if (on) set.add(c); else set.delete(c);
              el.className = Array.from(set).join(' ');
            },
            contains(c) { return set.has(c); }
          };
        }
        function makeEl(id) {
          const el = {
            id, className: '', textContent: '', style: {}, attrs: {},
            scrollTop: 0, scrollHeight: 80, clientHeight: 40, children: [],
            setAttribute(k, v) { this.attrs[k] = String(v); },
            removeAttribute(k) { delete this.attrs[k]; },
            hasAttribute(k) { return Object.prototype.hasOwnProperty.call(this.attrs, k); },
            getAttribute(k) { return this.attrs[k]; },
            addEventListener() {},
            querySelectorAll() { return this.children; },
          };
          el.classList = makeClassList(el);
          return el;
        }
        const ids = [
          'pbStage','pbWave','pbWaveMirror','pbMouth','pbUserLine',
          'pbThinkLabel','pbThinkElapsed','pbThinkBar','pbThinkScroll','pbThinkText',
          'pbAiScroll','pbAiLine','pbHomeBtn','pbOrb'
        ];
        const els = {};
        for (const id of ids) els[id] = makeEl(id);
        for (let i = 0; i < 5; i++) { els.pbWave.children.push(makeEl('l'+i)); els.pbWaveMirror.children.push(makeEl('r'+i)); }
        global.document = { getElementById: (id) => els[id] || null };
        global.window = { location: { search: '' }, phonebox: { goto: () => {}, on: () => {} } };
        global.fetch = () => Promise.resolve({ ok: false, json: () => Promise.resolve(null) });
        global.requestAnimationFrame = () => 1;
        global.setInterval = () => 1;
        global.setTimeout = () => 1;
        global.clearTimeout = () => {};
        """
        + orb_script
        + f"""
        const vectors = {json.dumps(vectors, ensure_ascii=False)};
        const expected = {json.dumps(expected_map, ensure_ascii=False)};
        const api = global.window.Lx04PhoneBoxOrb;
        for (let i = 0; i < vectors.length; i++) {{
          const got = api.mdToPlain(vectors[i]);
          if (got !== expected[i]) {{
            throw new Error('orb.html mismatch #' + i + ': got=' + JSON.stringify(got) + ' expected=' + JSON.stringify(expected[i]));
          }}
        }}
        api.applySnapshot({{
          orb_state: 'speaking',
          caption_user: '**请问**天气',
          caption_ai: '## 今日天气\\n- **晴朗**，查看[详情](https://example.com)',
          tts_active: true,
          state_seq: 1,
        }});
        if (els.pbUserLine.textContent !== '请问天气') throw new Error('user caption not plain: ' + els.pbUserLine.textContent);
        if (els.pbAiLine.textContent !== '今日天气\\n晴朗，查看详情') throw new Error('ai caption not plain: ' + els.pbAiLine.textContent);
        api.applySnapshot({{
          orb_state: 'thinking',
          caption_user: '请问天气',
          thinking_stage: 'thinking_stream',
          thinking_text: '1. 检索**天气**\\n2. 生成 `口语` 回复',
          state_seq: 2,
        }});
        if (els.pbThinkText.textContent !== '检索天气\\n生成 口语 回复') throw new Error('thinking not plain: ' + els.pbThinkText.textContent);
        console.log('ORB_HTML_MD_OK');
        """
    )
    proc = _run_node_script(node, harness_orb)
    assert "ORB_HTML_MD_OK" in proc.stdout

    # Run Custom HTML snippet script in Node and verify parity too
    custom_script = re.search(r"<script>(.*)</script>", custom_html, re.S).group(1)  # type: ignore[union-attr]
    harness_custom = (
        """
        function makeClassList(el) {
          const set = new Set();
          return {
            add(c) { set.add(c); el.className = Array.from(set).join(' '); },
            remove(c) { set.delete(c); el.className = Array.from(set).join(' '); },
            toggle(c, force) {
              const on = force === undefined ? !set.has(c) : !!force;
              if (on) set.add(c); else set.delete(c);
              el.className = Array.from(set).join(' ');
            },
            contains(c) { return set.has(c); }
          };
        }
        function makeEl(id) {
          const el = {
            id, className: '', textContent: '', style: {}, attrs: {},
            scrollTop: 0, scrollHeight: 80, clientHeight: 40, children: [],
            setAttribute(k, v) { this.attrs[k] = String(v); },
            getAttribute(k) { return this.attrs[k]; },
            addEventListener() {},
            querySelectorAll() { return this.children; },
          };
          el.classList = makeClassList(el);
          return el;
        }
        const ids = ['w','q','abox','a','wingL','wingR','mouth','orb','homeBtn','tlabel','telapsed','tbar','tscroll','ttext'];
        const els = {};
        for (const id of ids) els[id] = makeEl(id);
        for (let i = 0; i < 5; i++) { els.wingL.children.push(makeEl('l'+i)); els.wingR.children.push(makeEl('r'+i)); }
        global.document = { getElementById: (id) => els[id] || null };
        global.window = { phonebox: { goto: () => {}, on: () => {} } };
        global.fetch = () => Promise.resolve({ ok: false, json: () => Promise.resolve(null) });
        global.requestAnimationFrame = () => 1;
        global.setInterval = () => 1;
        global.setTimeout = () => 1;
        global.clearTimeout = () => {};
        """
        + custom_script
        + f"""
        const vectors = {json.dumps(vectors, ensure_ascii=False)};
        const expected = {json.dumps(expected_map, ensure_ascii=False)};
        const api = global.window.Lx04CustomOrb;
        for (let i = 0; i < vectors.length; i++) {{
          const got = api.mdToPlain(vectors[i]);
          if (got !== expected[i]) {{
            throw new Error('custom_html mismatch #' + i + ': got=' + JSON.stringify(got) + ' expected=' + JSON.stringify(expected[i]));
          }}
        }}
        console.log('CUSTOM_HTML_MD_OK');
        """
    )
    proc2 = _run_node_script(node, harness_custom)
    assert "CUSTOM_HTML_MD_OK" in proc2.stdout
