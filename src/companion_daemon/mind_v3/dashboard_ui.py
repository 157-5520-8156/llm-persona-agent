"""Mind v3 — Midnight-Aurora Gardenia Dashboard UI.

Reuses the iconic dark midnight-aurora Gardenia visual language (`STAGE_CSS`)
originally crafted for port 18941, natively powered by Mind v3's live runtime:
- 01 THE PRESENT: dynamic dawn/day/dusk/night sky, petals, 24h Day Dial SVG, 6-KPI odometer
- 02 INNER VOICE: phone chat bubbles side-by-side with real `<想>` inner monologue
- 03 LIFE ARCS & TIMELINE: macro horizon, cross-month life chapters, world events & ToM badges
- 04 BONDS: SVG orbital NPC constellation + relational_feel / stable_portrait / idioculture
- 05 MIND & MEMORY: glowing mood orb, dominant_tide, undercurrents, lingering thoughts, self_narrative
- 06 WHAT SHE SAW: live Bilibili/Douban/Zhihu cards, Polaroid photo wall (SFW/LoRA), voice player
- 07 ACROSS THE DISTANCE: universal real-world interaction station (transfer / takeaway / parcel / custom)
- 08 THE ENGINE: Mind v3 live health, cache hit %, 7-day cost chart, recent LLM calls
"""
from __future__ import annotations

from companion_daemon.world_v2.dashboard_stage_css import STAGE_CSS

_GARDENIA_MARK = (
    '<svg viewBox="0 0 40 40" aria-hidden="true" class="gardenia">'
    '<g transform="translate(20 20)">'
    + "".join(
        f'<path d="M0 -3 C 6 -6 7 -15 0 -18 C -7 -15 -6 -6 0 -3Z" transform="rotate({angle})"/>'
        for angle in (0, 60, 120, 180, 240, 300)
    )
    + '<circle r="3.4"/></g></svg>'
)
_PETALS = "".join(f'<i style="--i:{i}"></i>' for i in range(9))

_MIND_V3_EXTRA_CSS = r"""
.tide-banner{margin:0 0 18px;padding:16px 20px;border-radius:18px;background:radial-gradient(120% 100% at 0% 0%,rgba(246,166,193,.18),transparent 65%),rgba(246,166,193,.06);border:1px solid rgba(246,166,193,.35)}
.tide-banner strong{display:block;font-size:11.5px;letter-spacing:.18em;color:var(--rose);margin-bottom:6px}
.tide-banner p{margin:0;font-family:var(--serif);font-size:15.5px;line-height:1.85;color:#fff}
.ix-kind-tabs{display:grid;grid-template-columns:repeat(4,1fr);gap:8px;margin-bottom:4px}
.ix-kind-tab{padding:9px 8px;border-radius:12px;border:1px solid var(--line2);background:rgba(255,255,255,.03);color:var(--ink2);font-size:12px;cursor:pointer;text-align:center;transition:all .2s var(--ease)}
.ix-kind-tab:hover{border-color:rgba(244,234,213,.4);color:var(--ink)}
.ix-kind-tab.active{background:linear-gradient(135deg,rgba(244,234,213,.18),rgba(126,232,198,.14));border-color:var(--cream);color:#fff;font-weight:600}
.ix-amount-pill{display:inline-flex;align-items:center;gap:4px;padding:2px 10px;border-radius:999px;background:rgba(255,207,134,.16);border:1px solid rgba(255,207,134,.45);color:var(--amber);font-family:var(--mono);font-size:12px;font-weight:600}
.ix-actions{display:flex;gap:8px;flex-wrap:wrap;margin-top:4px;align-items:center}
.arc-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));gap:16px;margin-bottom:18px}
.arc-card{padding:18px 20px;border-radius:18px;background:rgba(198,180,255,.05);border:1px solid rgba(198,180,255,.2)}
.arc-card h3{margin:0 0 8px;font-family:var(--serif);font-size:17px;color:#fff}
.arc-card p{margin:0;font-size:13px;color:var(--ink2);line-height:1.7}
.arc-next{margin-top:8px!important;font-size:12px!important;color:var(--violet)!important}
.ev-feed{display:grid;gap:10px;max-height:540px;overflow-y:auto;scrollbar-width:thin}
.ev-card{padding:14px 16px;border-radius:14px;background:rgba(255,255,255,.028);border:1px solid var(--line)}
.ev-card.causal{border-color:rgba(198,180,255,.28);background:rgba(198,180,255,.045)}
.ev-card-head{display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-bottom:6px;font-size:11.5px;color:var(--ink3)}
.ev-card-head time{font-family:var(--mono)}
.ev-card p{margin:0;font-size:13.5px;line-height:1.75;color:var(--ink)}
.ev-unknown{margin-top:6px!important;font-size:12px!important;color:var(--ink3)!important}
.mem-list{list-style:none;margin:0;padding:0;display:grid;gap:9px;max-height:360px;overflow-y:auto;scrollbar-width:thin}
.mem-list li{padding:10px 13px;border-radius:12px;background:rgba(255,255,255,.03);border:1px solid var(--line);font-size:13px;line-height:1.7;color:var(--ink2)}
.mem-list li.warm{border-color:rgba(246,166,193,.24);background:rgba(246,166,193,.05);color:var(--ink)}
.pol-badge{position:absolute;top:12px;right:12px;padding:2px 7px;border-radius:999px;font-family:var(--mono);font-size:9.5px;font-weight:700;background:rgba(8,11,17,.75);color:var(--cream);backdrop-filter:blur(4px)}
.pol-badge.lora{background:rgba(198,180,255,.88);color:#141022}
.split-2{display:grid;grid-template-columns:minmax(0,1.2fr) minmax(0,.8fr);gap:22px}
@media(max-width:960px){.split-2{grid-template-columns:1fr}.ix-kind-tabs{grid-template-columns:repeat(2,1fr)}}
"""


def _scene_head(index: str, eyebrow: str, title: str, lede: str, tools: str = "") -> str:
    return (
        '<header class="scene-head">'
        f'<div class="scene-title"><p class="eyebrow"><span class="idx">{index}</span>{eyebrow}</p>'
        f'<h2>{title}</h2><p class="lede">{lede}</p></div>'
        f'<div class="scene-tools">{tools}</div></header>'
    )


_BODY_HTML = (
    '<div class="backdrop" aria-hidden="true"><div class="aurora a1"></div><div class="aurora a2"></div>'
    '<div class="aurora a3"></div><div class="grain"></div></div>'
    '<header class="topbar" id="topbar">'
    f'<a class="brand" href="#now">{_GARDENIA_MARK}<span class="brand-text"><strong>沈知栀</strong>'
    "<small>MIND V3 · A LIFE, CONTINUING</small></span></a>"
    '<nav class="nav" id="sectionNav" aria-label="页面章节">'
    '<a href="#now" data-nav="now" class="active">此刻</a>'
    '<a href="#inner" data-nav="inner">心声</a>'
    '<a href="#life" data-nav="life">生活轨迹</a>'
    '<a href="#bonds" data-nav="bonds">羁绊</a>'
    '<a href="#mind" data-nav="mind">心绪记忆</a>'
    '<a href="#seen" data-nav="seen">所见</a>'
    '<a href="#station" data-nav="station">现实交互</a>'
    '<a href="#engine" data-nav="engine" class="operator-only">引擎</a>'
    "</nav>"
    '<div class="top-tools">'
    '<div class="sync" id="syncPill" data-state="loading"><i class="sync-dot" aria-hidden="true"></i>'
    '<span id="captureState" class="capture-state" role="status">正在连接</span>'
    '<span id="syncAgo" class="sync-ago"></span></div>'
    '<span id="headerClock" class="top-clock"></span>'
    '<button id="refreshNow" class="tool" type="button">刷新</button>'
    '<button id="pauseDisplay" class="tool" type="button" aria-pressed="false">暂停轮询</button>'
    '<button id="presentToggle" class="tool primary" type="button" aria-pressed="false">演示模式</button>'
    "</div></header>"
    '<p id="pauseLabel" class="pause-label" hidden>画面已暂停轮询 · 不影响角色后台进程</p>'
    '<main class="wrap">'
    # 01 HERO
    '<section id="now" class="scene hero reveal in" data-scene="now">'
    f'<div class="sky" aria-hidden="true"><div class="sky-stars"></div><div class="sky-sun"></div>'
    f'<div class="sky-haze"></div><div class="petals">{_PETALS}</div></div>'
    '<div class="hero-grid"><div class="hero-copy">'
    '<p class="eyebrow"><span class="idx">01</span>THE PRESENT · <span id="heroDate">北京时间读取中</span></p>'
    '<h1 class="hero-name"><span>沈知栀</span><em>她的生活，从不因你离线而暂停。</em></h1>'
    '<p class="hero-kicker" id="heroLocation">读取地点…</p>'
    '<p class="hero-activity" id="heroActivity">正在同步 Mind v3 实时具身状态…</p>'
    '<div class="hero-meta" id="heroMeta"></div>'
    '<div class="hero-context" id="heroContext"></div>'
    '</div><div class="hero-dial"><div id="dayDial" class="day-dial"></div></div></div>'
    '<div class="odometer" id="heroStats"></div>'
    "</section>"
    # 02 INNER VOICE
    '<section id="inner" class="scene reveal in" data-scene="inner">'
    + _scene_head(
        "02",
        "INNER VOICE",
        "嘴上说的，和心里想的",
        "点开手机里的任意一轮对话或独处唤醒，对照查看她没发出口的真实内心独白 <想> 与实际发出的 QQ 气泡。",
        '<div id="innerLive" class="live-pills"></div>',
    )
    + '<div id="dominantTideBanner" class="tide-banner" hidden><strong>浮出水面的主导心潮 · DOMINANT TIDE</strong><p id="dominantTideText"></p></div>'
    '<div class="inner-grid">'
    '<div class="phone card"><div class="phone-head"><span class="phone-avatar" aria-hidden="true">栀</span>'
    '<div><strong>沈知栀</strong><small id="phoneStatus">实时会话</small></div>'
    '<span class="phone-hint">点任意一轮看她的 &lt;想&gt;</span></div>'
    '<div class="phone-body" id="innerChat" role="list"></div></div>'
    '<article class="thought card" id="innerThought" aria-live="polite"></article>'
    "</div></section>"
    # 03 LIFE ARCS & TIMELINE
    '<section id="life" class="scene reveal in" data-scene="life">'
    + _scene_head(
        "03",
        "LIFE ARCS & TIMELINE",
        "阶段主线与真实生活轨迹",
        "跨月章节记忆、大三/返乡宏观主线、以及独立世界引擎里持续发生的事件（明确标注哪些已聊过、哪些仍属私下未提）。",
    )
    + '<div id="lifeChaptersRibbon" class="chapters"></div>'
    '<div id="macroArcsGrid" class="arc-grid"></div>'
    '<div class="split-2">'
    '<section class="card"><h3 class="card-title">近期世界事件 <small>WorldEngine · 心智边界 ToM</small></h3><div id="worldEventsList" class="ev-feed"></div></section>'
    '<section class="card"><h3 class="card-title">手账具体锚点 <small>Concrete Anchors</small></h3><ul id="anchorsList" class="mem-list"></ul></section>'
    "</div></section>"
    # 04 BONDS
    '<section id="bonds" class="scene reveal in" data-scene="bonds">'
    + _scene_head("04", "BONDS", "羁绊与关系底色", "她的现实熟人星图，以及她对你逐渐沉淀下来的真实感受、长期画像与共同老梗。")
    + '<div class="bonds-grid">'
    '<div class="card constellation" id="bondsMap"></div>'
    '<div class="card bond-you" id="bondsYou"></div>'
    "</div></section>"
    # 05 MIND & MEMORY
    '<section id="mind" class="scene reveal in" data-scene="mind">'
    + _scene_head("05", "MIND & MEMORY", "心绪、暗流与自我叙事", "当下情绪余温、沉在水下的长期暗流、没翻篇的小挂念与对自己的稳定察觉。")
    + '<div class="mind-grid">'
    '<div class="card mood" id="moodOrb"></div>'
    '<div class="card"><h3 class="card-title">长期暗流 &amp; 挂念 <small>Undercurrents &amp; Lingering</small></h3><ul id="undercurrentsList" class="mem-list"></ul></div>'
    '<div class="card"><h3 class="card-title">自我叙事 &amp; 待触发日程 <small>Self Narrative &amp; Wakes</small></h3><ul id="selfNarrativeList" class="mem-list"></ul></div>'
    "</div></section>"
    # 06 WHAT SHE SAW
    '<section id="seen" class="scene reveal in" data-scene="seen">'
    + _scene_head("06", "WHAT SHE SAW", "她看见的世界", "她后台刷到的 B 站热门（带原视频链接）、豆瓣书评/电影、知乎长文，以及双轨生活拍立得与语音。")
    + '<div id="signalTicker" class="ticker" aria-label="外部热点"></div>'
    '<div class="seen-grid">'
    '<div id="perceptionFeed" class="feed"></div>'
    '<div class="seen-side">'
    '<div class="card"><h3 class="card-title">留住的瞬间 <small>SFW / LoRA 双轨相册</small></h3><div id="photoWall" class="photo-wall"></div></div>'
    '<div class="card"><h3 class="card-title">她的声音 <small>Seed-ICL 2.0</small></h3><div id="voiceList" class="voice-list"></div></div>'
    "</div></div></section>"
    # 07 ACROSS THE DISTANCE — UNIVERSAL REAL-WORLD INTERACTION STATION
    '<section id="station" class="scene reveal in" data-scene="station">'
    + _scene_head(
        "07",
        "ACROSS THE DISTANCE",
        "跨过距离，现实交互站",
        "转账红包、点外卖奶茶、跨城寄快递、帮抢门票或任何自定义现实心意——作为客观因果事件注入她的现实世界，她按真实脾气与关系温度自由反应。",
        '<div id="interactionSummaryBadges" class="ix-badges"></div>',
    )
    + '<div class="station-grid">'
    '<div id="interactionInboxList" class="ix-list"></div>'
    '<form id="interactionDispatchForm" class="card ix-form" autocomplete="off">'
    '<h3 class="card-title">发起一次现实交互</h3>'
    '<div class="ix-kind-tabs" id="ixKindTabs" role="tablist">'
    '<button type="button" class="ix-kind-tab active" data-kind="transfer">💸 转账/红包</button>'
    '<button type="button" class="ix-kind-tab" data-kind="instant_delivery">🍱 外卖/闪送</button>'
    '<button type="button" class="ix-kind-tab" data-kind="counterpart_parcel">📦 邮递包裹</button>'
    '<button type="button" class="ix-kind-tab" data-kind="custom">✨ 自由交互</button>'
    "</div>"
    '<div id="interactionPresetBar" class="ix-presets"></div>'
    '<input id="ixKindInput" type="hidden" value="transfer">'
    '<div class="ix-row" id="ixAmountRow">'
    '<label>金额（元，转账必填/其他可选）<input id="ixAmountInput" type="number" step="0.01" min="0.01" placeholder="例如：52 或 200"></label>'
    '<label>到达时间<select id="ixEtaSelect"><option value="0" selected>立即到达</option><option value="2">2 分钟后</option>'
    '<option value="10">10 分钟后</option><option value="15">15 分钟后</option><option value="30">30 分钟后</option><option value="60">1 小时后</option></select></label>'
    "</div>"
    '<label>标题 / 物品名称<input id="ixTitleInput" type="text" placeholder="例如：请喝热桂花拿铁 / 把子肉盖饭 / 美术馆特展票" required></label>'
    '<label>客观细节（可选）<input id="ixDetailInput" type="text" placeholder="例如：去冰微甜 + 栗子小蛋糕，送到宿舍楼下外卖柜"></label>'
    '<label>给她的附言（可选）<input id="ixNoteInput" type="text" placeholder="例如：天气凉了，拿去买杯热的喝"></label>'
    '<label>送达途径 / 地点<input id="ixPlaceInput" type="text" value="微信 / QQ 钱包"></label>'
    '<button id="ixSubmitBtn" type="submit" class="tool primary wide">发送到她的现实世界</button>'
    '<p id="ixFeedbackMsg" class="ix-feedback" hidden></p>'
    "</form></div></section>"
    # 08 ENGINE & COST
    '<section id="engine" class="scene reveal in operator-only" data-scene="engine">'
    + _scene_head(
        "08",
        "THE ENGINE",
        "Mind v3 运行引擎与成本",
        "极简缸中之脑架构：前台纯语感直出 + 后台静默手账与世界引擎，实时追踪缓存命中率、延迟、成本与断线补录状态。",
    )
    + '<div class="engine-grid">'
    '<div class="card"><h3 class="card-title">运行状态</h3><div id="runtimeSignals" class="signals"></div></div>'
    '<div class="card"><h3 class="card-title">模型路由 &amp; 记忆底盘</h3><div id="engineSpecs" class="ledger-grid"></div></div>'
    '<div class="card"><h3 class="card-title">待触发调度 &amp; 补录</h3><div id="wakesBackfill" class="signals"></div></div>'
    "</div>"
    '<div class="card cost"><div id="governorPanel"></div></div>'
    '<div class="card cost"><div id="costPanel"></div></div>'
    "</section>"
    '<footer class="footer"><span>Mind v3 本地只读/交互看板 · 仅限本机 Loopback 访问</span>'
    '<span id="footerMeta"></span></footer>'
    "</main>"
    '<div id="lightbox" class="lightbox" hidden><figure class="lightbox-fig"><img id="lbImg" alt=""><figcaption><strong id="lbCap"></strong><span id="lbMeta"></span></figcaption></figure></div>'
)

_APP_JS = r"""'use strict';
(() => {
  const $ = id => document.getElementById(id);
  const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const state = {
    data: null,
    selectedTurnIdx: -1,
    paused: false,
    presenting: false,
    lastSyncMs: 0,
    audio: null,
    playingFile: null,
  };

  function fmtTime(iso) {
    if (!iso) return '—';
    const m = String(iso).match(/(\d{2}-\d{2})T(\d{2}:\d{2})/);
    return m ? `${m[1]} ${m[2]}` : String(iso).slice(0, 16);
  }
  function fmtHM(iso) {
    const m = String(iso || '').match(/T(\d{2}:\d{2})/);
    return m ? m[1] : '--:--';
  }
  function computePhase(iso) {
    const m = String(iso || '').match(/T(\d{2}):/);
    const h = m ? parseInt(m[1], 10) : new Date().getHours();
    if (h >= 5 && h < 8) return 'dawn';
    if (h >= 8 && h < 17) return 'day';
    if (h >= 17 && h < 20) return 'dusk';
    return 'night';
  }

  function renderDayDial(nowIso, events, asleep) {
    const hm = fmtHM(nowIso);
    const [hh, mm] = hm.includes(':') ? hm.split(':').map(n => parseInt(n, 10) || 0) : [12, 0];
    const frac = (hh * 60 + mm) / 1440;
    const angle = frac * 360 - 90;
    const rad = angle * Math.PI / 180;
    const cx = 160, cy = 160, r = 122;
    const ox = cx + r * Math.cos(rad), oy = cy + r * Math.sin(rad);
    const isNight = hh < 6 || hh >= 19;
    let ticks = '';
    for (let h = 0; h < 24; h++) {
      const a = (h / 24 * 360 - 90) * Math.PI / 180;
      const major = h % 6 === 0;
      const r1 = major ? 104 : (h % 3 === 0 ? 110 : 114);
      const r2 = 120;
      ticks += `<line class="dial-tick ${major ? 'major' : ''}" x1="${(cx + r1*Math.cos(a)).toFixed(1)}" y1="${(cy + r1*Math.sin(a)).toFixed(1)}" x2="${(cx + r2*Math.cos(a)).toFixed(1)}" y2="${(cy + r2*Math.sin(a)).toFixed(1)}"/>`;
      if (major) {
        const rl = 91;
        ticks += `<text class="dial-hour major" x="${(cx + rl*Math.cos(a)).toFixed(1)}" y="${(cy + rl*Math.sin(a) + 4).toFixed(1)}">${String(h).padStart(2,'0')}</text>`;
      }
    }
    const todayPrefix = String(nowIso || '').slice(0, 10);
    let dots = '';
    (events || []).forEach(ev => {
      if (!String(ev.occurred_at || '').startsWith(todayPrefix)) return;
      const ehm = fmtHM(ev.occurred_at);
      const [eh, em] = ehm.split(':').map(n => parseInt(n, 10) || 0);
      const ea = ((eh * 60 + em) / 1440 * 360 - 90) * Math.PI / 180;
      const dr = ev.causal_weight === 'causal' ? 132 : 128;
      const col = ev.causal_weight === 'causal' ? '#c6b4ff' : '#7ee8c6';
      dots += `<circle cx="${(cx + dr*Math.cos(ea)).toFixed(1)}" cy="${(cy + dr*Math.sin(ea)).toFixed(1)}" r="${ev.causal_weight === 'causal' ? 4.5 : 3}" fill="${col}" opacity="0.9"><title>${esc(ehm + ' ' + ev.summary.slice(0, 50))}</title></circle>`;
    });
    return `<svg class="dial-svg" viewBox="0 0 320 320" role="img" aria-label="24小时生活表盘">
      <circle class="dial-rim" cx="${cx}" cy="${cy}" r="136"/>
      <circle class="dial-daylight" cx="${cx}" cy="${cy}" r="122" stroke-dasharray="383 383" stroke-dashoffset="191"/>
      ${ticks}${dots}
      <line class="dial-hand" x1="${cx}" y1="${cy}" x2="${ox.toFixed(1)}" y2="${oy.toFixed(1)}"/>
      <circle class="dial-orb-glow ${isNight?'night':''}" cx="${ox.toFixed(1)}" cy="${oy.toFixed(1)}" r="10"/>
      <circle class="dial-orb ${isNight?'night':''}" cx="${ox.toFixed(1)}" cy="${oy.toFixed(1)}" r="5"/>
      <text class="dial-time" x="${cx}" y="${cy + 12}">${esc(hm)}</text>
      <text class="dial-sub" x="${cx}" y="${cy + 34}">${asleep ? '正在熟睡' : '清醒生活'}</text>
      <text class="dial-sub dim" x="${cx}" y="${cy + 52}">ASIA / SHANGHAI</text>
    </svg>`;
  }

  function renderHero(d) {
    const emb = d.embodied || {};
    const nb = d.notebook || {};
    const bio = d.bio || {};
    const u24 = d.usage_24h || {};
    const h = d.health || {};
    document.body.dataset.phase = computePhase(d.now);
    $('headerClock').textContent = fmtTime(d.now) + ' CST';
    $('heroDate').textContent = `${fmtTime(d.now)} · ${bio.age || 21}岁 · ${bio.life_stage || ''}`;
    $('heroLocation').textContent = `${emb.location || '上海'} · ${emb.asleep ? '睡眠中' : '清醒约 ' + Number(emb.awake_hours || 0).toFixed(1) + 'h'}`;
    $('heroActivity').textContent = emb.current_activity || '安静地过着自己的一天';

    const metaChips = [
      emb.weather ? `<span class="chip warm">${esc(emb.weather)}</span>` : '',
      emb.co_presence ? `<span class="chip">${esc(emb.co_presence)}</span>` : '',
      emb.physical_feel ? `<span class="chip status">${esc(emb.physical_feel)}</span>` : '',
    ].filter(Boolean);
    $('heroMeta').innerHTML = metaChips.join('');

    const ctxCards = [];
    if (emb.appearance) ctxCards.push(`<div class="ctx"><span class="ctx-label">穿着与外观</span><p class="ctx-text">${esc(emb.appearance)}</p></div>`);
    if (emb.physical_friction) ctxCards.push(`<div class="ctx"><span class="ctx-label">当下现实限制</span><p class="ctx-text">${esc(emb.physical_friction)}</p></div>`);
    if (nb.current_mood) ctxCards.push(`<div class="ctx wait"><span class="ctx-label">此刻心境</span><p class="ctx-text">${esc(nb.current_mood)}</p></div>`);
    $('heroContext').innerHTML = ctxCards.join('');
    $('dayDial').innerHTML = renderDayDial(d.now, d.world_events, emb.asleep);

    const stats = [
      { n: (d.recent_messages || []).length, l: '近期消息', sub: 'QQ 窗口切片' },
      { n: (d.world_events || []).length, l: '世界事件', sub: '因果与日常纹理' },
      { n: (d.life_chapters || []).length, l: '跨月章节', sub: '长期记忆河归档' },
      { n: h.bge_prehistory_matched || 0, l: '20年成长锚', sub: 'BGE 联想底盘' },
      { n: (u24.cache_hit_pct ?? 0) + '%', l: '24h 缓存命中', sub: `${u24.calls || 0} 次调用` },
      { n: '¥' + Number(u24.cost_cny || 0).toFixed(3), l: '24h 真实花费', sub: `${Math.round(u24.avg_latency_ms || 0)}ms 均延迟` },
    ];
    $('heroStats').innerHTML = stats.map(s => `<div class="odo"><span class="odo-num">${esc(s.n)}</span><span class="odo-label">${esc(s.l)}</span><span class="odo-note">${esc(s.sub)}</span></div>`).join('');
  }

  function renderInnerVoice(d) {
    const nb = d.notebook || {};
    const turns = d.turn_studio || [];
    const msgs = d.recent_messages || [];
    const pills = [];
    if (nb.dominant_tide) pills.push(`<span class="live-pill" style="--hue:var(--rose)"><i class="pulse"></i>主导心潮浮面</span>`);
    pills.push(`<span class="live-pill" style="--hue:var(--jade)"><i class="pulse"></i>${esc(d.health?.model || 'mind_v3')}</span>`);
    $('innerLive').innerHTML = pills.join('');

    if (nb.dominant_tide) {
      $('dominantTideBanner').hidden = false;
      $('dominantTideText').textContent = nb.dominant_tide;
    } else {
      $('dominantTideBanner').hidden = true;
    }

    const chatEl = $('innerChat');
    if (turns.length) {
      $('phoneStatus').textContent = `已记录 ${turns.length} 个思维回合`;
      if (state.selectedTurnIdx < 0 || state.selectedTurnIdx >= turns.length) {
        state.selectedTurnIdx = turns.length - 1;
      }
      chatEl.innerHTML = turns.map((t, i) => {
        const isSel = i === state.selectedTurnIdx;
        const wk = String(t.wakeup_kind || '');
        const isIn = wk.includes('inbound');
        let html = `<div class="turn ${isSel ? 'sel' : ''}" role="button" tabindex="0" data-turn-idx="${i}">`;
        html += `<span class="turn-time">${esc(fmtTime(t.at))} · ${esc(wk)}</span>`;
        if (t.user_text) {
          if (isIn) html += `<div class="bubble you">${esc(t.user_text)}</div>`;
          else html += `<span class="turn-sys">${esc(t.user_text.slice(0, 72))}</span>`;
        }
        const outs = t.self_messages || [];
        if (outs.length) {
          html += outs.map(b => `<div class="bubble her">${esc(b)}</div>`).join('');
        } else if (t.voice_text) {
          html += `<div class="bubble her">🎙️ ${esc(t.voice_text)}</div>`;
        } else if (!t.sticker) {
          html += `<span class="turn-sys muted">（保持沉默 / 自己消化）</span>`;
        }
        if (t.sticker) {
          html += `<div class="bubble her" style="font-size:12px;color:var(--amber)">[表情包：${esc(t.sticker)}]</div>`;
        }
        html += `</div>`;
        return html;
      }).join('');
      if (!chatEl.dataset.scrolledOnce || state.selectedTurnIdx === turns.length - 1) {
        chatEl.scrollTop = chatEl.scrollHeight;
        chatEl.dataset.scrolledOnce = '1';
      }
      chatEl.querySelectorAll('[data-turn-idx]').forEach(el => {
        el.addEventListener('click', () => {
          state.selectedTurnIdx = parseInt(el.dataset.turnIdx, 10);
          renderInnerVoice(state.data);
        });
      });
      const sel = turns[state.selectedTurnIdx];
      const extras = [];
      if (sel.sticker) extras.push(`<span class="thought-chip">表情包：${esc(sel.sticker)}</span>`);
      if (sel.voice_text) extras.push(`<span class="thought-chip warm">语音：${esc(sel.voice_text)}</span>`);
      if (sel.photo_scene) extras.push(`<span class="thought-chip warm">拍照：${esc(sel.photo_scene)}</span>`);
      if (sel.life_intention) extras.push(`<span class="thought-chip">现实去做：${esc(sel.life_intention)}</span>`);
      $('innerThought').innerHTML = `
        <div class="thought-head"><span class="thought-badge">真实内心 &lt;想&gt;</span><span class="thought-when">${esc(fmtTime(sel.at))} · ${esc(sel.wakeup_kind)}</span></div>
        <p class="thought-main">${esc(sel.inner_thought || '（本轮未记录内心独白）')}</p>
        ${extras.length ? `<div class="thought-row"><span class="thought-label">本轮触发动作</span>${extras.join('')}</div>` : ''}
        <div class="thought-pair">
          <div><span class="thought-label">此刻心境</span><p>${esc(nb.current_mood || '—')}</p></div>
          <div><span class="thought-label">对你的感觉</span><p>${esc(nb.relational_feel || '—')}</p></div>
        </div>
        <span class="thought-foot">Mind v3 · 零表演真实内省（发声边界隔离）</span>`;
    } else if (msgs.length) {
      $('phoneStatus').textContent = `历史消息 ${msgs.length} 条（新回合将同步 <想>）`;
      chatEl.innerHTML = msgs.map(m => `<div class="turn"><span class="turn-time">${esc(fmtTime(m.at))}</span><div class="bubble ${m.speaker === 'self' ? 'her' : 'you'}">${esc(m.text)}</div></div>`).join('');
      $('innerThought').innerHTML = `
        <div class="thought-head"><span class="thought-badge">当前心境快照</span><span class="thought-when">${esc(fmtTime(nb.updated_at))}</span></div>
        <p class="thought-main">${esc(nb.current_mood || '平静地过着自己的一天')}</p>
        <div class="thought-pair">
          <div><span class="thought-label">对你的感觉</span><p>${esc(nb.relational_feel || '—')}</p></div>
          <div><span class="thought-label">心里挂念</span><p>${esc((nb.lingering_thoughts || []).slice(-1)[0] || '暂无')}</p></div>
        </div>
        <span class="thought-foot">下一次聊天或世界事件唤醒后，这里将实时呈现逐轮 &lt;想&gt; 独白</span>`;
    } else {
      chatEl.innerHTML = '<p class="empty">还没有聊天记录——这是个干干净净的全新存档。</p>';
      $('innerThought').innerHTML = `<div class="thought-head"><span class="thought-badge">全新起步</span></div><p class="thought-main">${esc(nb.current_mood || '安静待机中')}</p>`;
    }
  }

  function renderLife(d) {
    const chapters = d.life_chapters || [];
    const ribbon = $('lifeChaptersRibbon');
    if (chapters.length) {
      const w = 100 / chapters.length;
      ribbon.innerHTML = `<div class="chapter-track">${chapters.map((c, idx) =>
        `<div class="chapter ${idx === chapters.length - 1 ? 'current' : ''}" style="left:${(idx*w).toFixed(2)}%;width:${w.toFixed(2)}%" title="${esc(c)}"><span class="ch-no">CH.${String(idx+1).padStart(2,'0')}</span><span class="ch-title">${esc(c)}</span></div>`
      ).join('')}</div>`;
    } else {
      ribbon.innerHTML = '<p class="empty">跨月阶段章节将在长期相处沉淀后自动归档到这里。</p>';
    }

    const mh = d.macro_horizon || {};
    const arcs = Array.isArray(mh.life_arcs) ? mh.life_arcs : [];
    const ms = Array.isArray(mh.settled_milestones) ? mh.settled_milestones : [];
    const arcCards = arcs.map(a => `<div class="arc-card"><p class="eyebrow">LIFE ARC</p><h3>${esc(a.arc)}</h3><p>${esc(a.stage)}</p>${a.next_inflection ? `<p class="arc-next">下一步：${esc(a.next_inflection)}</p>` : ''}</div>`);
    if (ms.length) {
      arcCards.push(`<div class="arc-card"><p class="eyebrow">MILESTONES</p><h3>已落定节点</h3><p>${ms.map(x => '· ' + esc(x)).join('<br>')}</p></div>`);
    }
    $('macroArcsGrid').innerHTML = arcCards.join('');

    const evs = [...(d.world_events || [])].reverse();
    $('worldEventsList').innerHTML = evs.length ? evs.map(ev => `
      <div class="ev-card ${ev.causal_weight === 'causal' ? 'causal' : ''}">
        <div class="ev-card-head">
          <time>${esc(fmtTime(ev.occurred_at))}</time>
          <span class="chip ${ev.causal_weight === 'causal' ? 'q' : ''}">${ev.causal_weight === 'causal' ? '因果事件' : '日常纹理'}</span>
          <span class="chip ${ev.shared_with_user ? 'ok' : 'warm'}">${ev.shared_with_user ? '已聊过' : '私下未提'}</span>
          ${(ev.involved_npcs || []).map(n => `<span class="chip">${esc(n)}</span>`).join('')}
        </div>
        <p>${esc(ev.summary)}</p>
        ${ev.unknown_boundary ? `<p class="ev-unknown">客观未知边界：${esc(ev.unknown_boundary)}</p>` : ''}
      </div>`).join('') : '<p class="empty">暂无近期世界事件。</p>';

    const anchors = [...((d.notebook || {}).concrete_anchors || [])].reverse();
    $('anchorsList').innerHTML = anchors.length
      ? anchors.map(a => `<li>${esc(a)}</li>`).join('')
      : '<li class="muted">暂无具体锚点。</li>';
  }

  function renderBonds(d) {
    const npcs = d.npcs || [];
    const nb = d.notebook || {};
    const cp = d.counterpart_name || '你';
    const cx = 240, cy = 190;
    const nodes = [{ name: cp, rel: 'QQ 聊天对象', you: true, r: 108, angle: -Math.PI / 2 }];
    npcs.forEach((n, i) => {
      const a = -Math.PI / 2 + ((i + 1) / (npcs.length + 1)) * Math.PI * 2;
      nodes.push({ name: n.name, rel: n.relation, state: n.recent_state, you: false, r: i % 2 === 0 ? 132 : 162, angle: a });
    });
    let svgEdges = '', svgNodes = '';
    nodes.forEach((n, idx) => {
      const x = cx + n.r * Math.cos(n.angle), y = cy + n.r * Math.sin(n.angle);
      svgEdges += `<line class="bond-edge ${n.you ? 'you' : ''}" x1="${cx}" y1="${cy}" x2="${x.toFixed(1)}" y2="${y.toFixed(1)}"/>`;
      svgNodes += `<g class="bond-node ${n.you ? 'you' : ''} float" style="--d:${(idx*0.6).toFixed(1)}s">
        <circle class="bond-halo" cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="${n.you ? 22 : 16}"/>
        <circle class="bond-core" cx="${x.toFixed(1)}" cy="${y.toFixed(1)}" r="${n.you ? 7 : 5}"/>
        <text class="bond-name" x="${x.toFixed(1)}" y="${(y + (n.you ? 36 : 28)).toFixed(1)}">${esc(n.name)}</text>
        <text class="bond-stage" x="${x.toFixed(1)}" y="${(y + (n.you ? 49 : 41)).toFixed(1)}">${esc((n.rel || '').slice(0, 12))}</text>
        <title>${esc(n.name + '｜' + (n.rel || '') + (n.state ? '：' + n.state : ''))}</title>
      </g>`;
    });
    $('bondsMap').innerHTML = `
      <svg class="constellation-svg" viewBox="0 0 480 380">
        <circle class="orbit" cx="${cx}" cy="${cy}" r="108" style="--dur:80s"/>
        <circle class="orbit" cx="${cx}" cy="${cy}" r="148" style="--dur:120s"/>
        ${svgEdges}${svgNodes}
        <g transform="translate(${cx} ${cy})"><g class="me-petals">${[0,60,120,180,240,300].map(a => `<path d="M0 -3 C 7 -7 8 -18 0 -22 C -8 -18 -7 -7 0 -3Z" transform="rotate(${a})"/>`).join('')}</g><circle class="me-heart" r="4.5"/></g>
        <text class="bond-name me" x="${cx}" y="${cy + 36}">沈知栀</text>
      </svg>
      <p class="map-note">共 ${npcs.length} 位现实熟人 + 1 位 QQ 聊天对象，悬停节点查看近况。</p>`;

    const portrait = nb.stable_portrait || [];
    const idio = nb.idioculture || [];
    $('bondsYou').innerHTML = `
      <p class="eyebrow">TOWARD YOU · ${esc(cp)}</p>
      <figure class="bond-quote"><blockquote>${esc(nb.relational_feel || '关系正在真实相处中自然生长')}</blockquote><figcaption>更新于 ${esc(fmtTime(nb.updated_at))}</figcaption></figure>
      <div class="bond-threads">
        <span class="thought-label">长期稳定画像（stable_portrait）</span>
        ${portrait.length ? portrait.map(p => `<div class="thread-item">${esc(p)}</div>`).join('') : '<p class="muted" style="margin:4px 0">暂无沉淀（需真实跨多天双向相处后自动形成）</p>'}
      </div>
      <div class="bond-threads">
        <span class="thought-label">共同老梗与默契（idioculture）</span>
        ${idio.length ? idio.map(c => `<div class="thread-item">${esc(c)}</div>`).join('') : '<p class="muted" style="margin:4px 0">等待你们聊出新的专属默契…</p>'}
      </div>`;
  }

  function renderMind(d) {
    const nb = d.notebook || {};
    const hue = nb.dominant_tide ? '#f6a6c1' : '#7ee8c6';
    $('moodOrb').innerHTML = `
      <h3 class="card-title">心境共振球</h3>
      <svg class="orb-svg" viewBox="0 0 240 240">
        <defs><radialGradient id="orbGrad" cx="45%" cy="40%"><stop offset="0%" stop-color="#fff"/><stop offset="45%" stop-color="${hue}"/><stop offset="100%" stop-color="transparent"/></radialGradient></defs>
        <circle class="orb-ring" cx="120" cy="120" r="96"/>
        <circle class="orb-aura" cx="120" cy="120" r="82" fill="url(#orbGrad)" opacity="0.28"/>
        <circle class="orb-core" cx="120" cy="120" r="46" fill="url(#orbGrad)" opacity="0.88"/>
      </svg>
      <p class="orb-label">${nb.dominant_tide ? '情绪浮面' : '自然流淌'}</p>
      <p style="text-align:center;color:var(--ink2);font-size:13px;margin:8px 0 0">${esc(nb.current_mood || '—')}</p>
      <div class="mini-kpis">
        <div><strong>${(nb.undercurrents || []).length}</strong><span>长期暗流</span></div>
        <div><strong>${(nb.lingering_thoughts || []).length}</strong><span>心头挂念</span></div>
        <div><strong>${(nb.self_narrative || []).length}</strong><span>自我察觉</span></div>
      </div>`;

    const unders = nb.undercurrents || [];
    const lings = nb.lingering_thoughts || [];
    const ul = [];
    unders.forEach(u => ul.push(`<li class="warm"><strong style="color:var(--rose);font-size:11px;display:block;margin-bottom:2px">暗流 · UNDERCURRENT</strong>${esc(u)}</li>`));
    lings.forEach(t => ul.push(`<li><strong style="color:var(--amber);font-size:11px;display:block;margin-bottom:2px">挂念 · LINGERING</strong>${esc(t)}</li>`));
    $('undercurrentsList').innerHTML = ul.length ? ul.join('') : '<li class="muted">此刻心里没有沉重的暗流或挂念。</li>';

    const selfs = nb.self_narrative || [];
    const wakes = d.pending_wakes || [];
    const sl = selfs.map(s => `<li><strong style="color:var(--sky);font-size:11px;display:block;margin-bottom:2px">自我察觉</strong>${esc(s)}</li>`);
    wakes.forEach(w => sl.push(`<li class="warm"><strong style="color:var(--jade);font-size:11px;display:block;margin-bottom:2px">待触发调度 · ${esc(w.kind)} @ ${esc(fmtTime(w.due_at))}</strong>${esc(w.note || (w.messages || []).join(' / '))}</li>`));
    $('selfNarrativeList').innerHTML = sl.length ? sl.join('') : '<li class="muted">暂无自我叙事与待触发调度。</li>';
  }

  function renderSeen(d) {
    const feed = d.passive_feed || [];
    const tickerEl = $('signalTicker');
    if (feed.length) {
      const chips = feed.map(line => {
        const m = line.match(/^\[([^\]]+)\]\s*(.*)$/);
        const src = m ? m[1] : '动态';
        const body = (m ? m[2] : line).split('｜')[0].slice(0, 64);
        return `<span class="tick-item"><b>${esc(src)}</b>${esc(body)}</span>`;
      }).join('');
      tickerEl.innerHTML = `<span class="ticker-label">LIVE FEED</span><div class="ticker-lane" style="--dur:${Math.max(24, feed.length * 6)}s">${chips}${chips}</div>`;
    } else {
      tickerEl.innerHTML = '<span class="ticker-label">LIVE FEED</span><span class="muted">等待下一次外部信息流拉取…</span>';
    }

    $('perceptionFeed').innerHTML = feed.length ? feed.map(line => {
      const m = line.match(/^\[([^\]]+)\]\s*(.*)$/);
      const src = m ? m[1] : '见闻';
      const rest = m ? m[2] : line;
      const urlMatch = rest.match(/https?:\/\/[^\s｜)]+/);
      const url = urlMatch ? urlMatch[0] : '';
      const cleanRest = url ? rest.replace(url, '').trim() : rest;
      const parts = cleanRest.split('｜');
      const title = parts[0] || cleanRest;
      const excerpt = parts.slice(1).join('｜').trim();
      const isBili = src.includes('B站') || url.includes('bilibili.com');
      return `<article class="card video">
        <div class="video-head"><span class="video-badge" style="${isBili ? '' : 'background:rgba(134,204,255,.22);color:var(--sky)'}">${esc(src)}</span></div>
        <h3 class="video-title">${esc(title)}</h3>
        ${excerpt ? `<p class="video-take">${esc(excerpt.slice(0, 180))}</p>` : ''}
        <div class="video-foot">${url ? `<a class="video-link" href="${esc(url)}" target="_blank" rel="noopener noreferrer">打开原链接 ↗</a>` : ''}</div>
      </article>`;
    }).join('') : '<p class="empty">暂无外部刷屏见闻。</p>';

    const photos = d.photos || [];
    const pw = $('photoWall');
    pw.innerHTML = photos.length ? photos.map((p, idx) => {
      const rot = ((idx % 5) - 2) * 1.4;
      const isLora = p.track === 'civitai_lora';
      return `<button type="button" class="polaroid" style="--r:${rot}deg" data-photo-idx="${idx}">
        <span class="pol-badge ${isLora ? 'lora' : ''}">${isLora ? 'LoRA' : 'SFW'}</span>
        <img src="${esc(p.url)}" alt="${esc(p.caption)}" loading="lazy">
        <span class="pol-cap">${esc(p.caption || '随手拍')}</span>
        <span class="pol-meta">${esc(fmtTime(p.created_at))}</span>
      </button>`;
    }).join('') : '<p class="empty" style="grid-column:1/-1">还没有生成生活照片（聊天触发 [拍照] 后会出现在这里）。</p>';
    pw.querySelectorAll('[data-photo-idx]').forEach(btn => {
      btn.addEventListener('click', () => {
        const p = photos[parseInt(btn.dataset.photoIdx, 10)];
        if (!p) return;
        $('lbImg').src = p.url;
        $('lbCap').textContent = p.caption || '随手拍';
        $('lbMeta').textContent = `${fmtTime(p.created_at)} · ${p.track === 'civitai_lora' ? 'Civitai Celia LoRA 轨道' : '日常 SFW 轨道'}`;
        $('lightbox').hidden = false;
      });
    });

    const voices = d.voices || [];
    const vl = $('voiceList');
    vl.innerHTML = voices.length ? voices.map((v, idx) => {
      const bars = Array.from({length: 14}, (_, k) => `<i style="height:${6 + ((k * 7 + idx * 5) % 14)}px"></i>`).join('');
      const playing = state.playingFile === v.filename;
      return `<div class="voice ${playing ? 'playing' : ''}" data-voice-file="${esc(v.filename)}" data-voice-url="${esc(v.url)}">
        <button type="button" class="voice-play">${playing ? '❚❚' : '▶'}</button>
        <div><p class="voice-text">${esc(v.filename)}</p><div class="wave">${bars}</div></div>
        <span class="voice-dur">${esc(v.size_kb)} KB</span>
      </div>`;
    }).join('') : '<p class="empty">还没有发出的语音消息。</p>';
    vl.querySelectorAll('.voice').forEach(row => {
      row.querySelector('.voice-play').addEventListener('click', () => {
        const url = row.dataset.voiceUrl, fname = row.dataset.voiceFile;
        if (state.audio) { state.audio.pause(); state.audio = null; }
        if (state.playingFile === fname) {
          state.playingFile = null;
          renderSeen(state.data);
          return;
        }
        const audio = new Audio(url);
        state.audio = audio;
        state.playingFile = fname;
        renderSeen(state.data);
        audio.play().catch(() => {});
        audio.onended = () => { state.playingFile = null; state.audio = null; renderSeen(state.data); };
      });
    });
  }

  function setInteractionKind(kind) {
    $('ixKindInput').value = kind;
    document.querySelectorAll('.ix-kind-tab').forEach(b => b.classList.toggle('active', b.dataset.kind === kind));
    const placeEl = $('ixPlaceInput');
    const etaEl = $('ixEtaSelect');
    if (kind === 'transfer') {
      if (!placeEl.dataset.dirty) placeEl.value = '微信 / QQ 钱包';
      etaEl.value = '0';
      $('ixTitleInput').placeholder = '例如：请喝热桂花拿铁 / 周末加餐红包';
    } else if (kind === 'instant_delivery') {
      if (!placeEl.dataset.dirty) placeEl.value = '华东师大宿舍楼下外卖柜';
      if (etaEl.value === '0') etaEl.value = '15';
      $('ixTitleInput').placeholder = '例如：东北菜 · 把子肉盖饭 + 青菜豆腐热汤';
    } else if (kind === 'counterpart_parcel') {
      if (!placeEl.dataset.dirty) placeEl.value = '华东师大校园快递驿站';
      if (etaEl.value === '0') etaEl.value = '30';
      $('ixTitleInput').placeholder = '例如：从成都寄出的小零食与手写卡片礼盒';
    } else {
      if (!placeEl.dataset.dirty) placeEl.value = '上海 · 现实心意';
      etaEl.value = '0';
      $('ixTitleInput').placeholder = '例如：帮抢上海当代艺术博物馆特展票 / 给书店订束花';
    }
  }

  function renderStation(d) {
    const items = d.interactions || [];
    const presets = d.interaction_presets || [];
    const inTransit = items.filter(i => i.status === 'in_transit').length;
    const delivered = items.filter(i => i.status === 'delivered' || i.status === 'received').length;
    $('interactionSummaryBadges').innerHTML = `
      <span class="chip">共 ${items.length} 次现实交互</span>
      ${inTransit ? `<span class="chip cool">配送/在途 ${inTransit}</span>` : ''}
      <span class="chip ok">已送达 ${delivered}</span>`;

    const presetBar = $('interactionPresetBar');
    if (!presetBar.dataset.built && presets.length) {
      presetBar.dataset.built = '1';
      presetBar.innerHTML = presets.map((p, idx) => `<button type="button" class="ix-preset" data-preset-idx="${idx}">${esc(p.label)}</button>`).join('');
      presetBar.querySelectorAll('[data-preset-idx]').forEach(btn => {
        btn.addEventListener('click', () => {
          const p = presets[parseInt(btn.dataset.presetIdx, 10)];
          if (!p) return;
          $('ixPlaceInput').dataset.dirty = '';
          setInteractionKind(p.kind);
          $('ixTitleInput').value = p.title || '';
          $('ixDetailInput').value = p.detail || '';
          $('ixNoteInput').value = p.sender_note || '';
          $('ixPlaceInput').value = p.target_place || '';
          $('ixAmountInput').value = p.amount_cny != null ? String(p.amount_cny) : '';
          $('ixEtaSelect').value = String(p.eta_minutes ?? 0);
        });
      });
    }

    const listEl = $('interactionInboxList');
    if (!items.length) {
      listEl.innerHTML = '<div class="card"><p class="empty">还没有发起过现实交互。在右侧一键试着给她转个奶茶钱、点份外卖或寄个快递吧。</p></div>';
      return;
    }
    listEl.innerHTML = items.map(it => {
      const s = it.status;
      const done1 = true;
      const done2 = s === 'delivered' || s === 'received' || it.progress_pct >= 50;
      const done3 = s === 'delivered' || s === 'received';
      const stepLabels = it.kind === 'transfer' ? ['已发起转账', '通知送达', '已唤醒她'] : ['已下单/寄出', '配送/在途', '送达与反应'];
      return `<article class="card ix-item s-${esc(s)}">
        <div class="ix-top">
          <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap">
            <span class="chip">${esc((it.icon || '✨') + ' ' + (it.kind_label || it.kind))}</span>
            ${it.amount_cny != null ? `<span class="ix-amount-pill">¥${Number(it.amount_cny).toFixed(2)}</span>` : ''}
            <span class="chip ${done3 ? 'ok' : 'cool'}">${done3 ? (s === 'received' ? '已签收' : '已送达') : `预计 ${it.remaining_minutes} 分钟`}</span>
          </div>
          <span class="ix-dir">${esc(it.direction || '你 → 她')} · ${esc(fmtTime(it.created_at))}</span>
        </div>
        <h3 class="ix-title">${esc(it.title)}</h3>
        ${it.detail ? `<p class="ix-detail">${esc(it.detail)}</p>` : ''}
        ${it.sender_note ? `<p class="ix-note">附言：“${esc(it.sender_note)}”</p>` : ''}
        <div class="ix-progress"><i style="width:${Number(it.progress_pct || 0)}%"></i></div>
        <ol class="ix-steps">
          <li class="${done1?'done':''}">${esc(stepLabels[0])}</li>
          <li class="${done2?'done':''}">${esc(stepLabels[1])}</li>
          <li class="${done3?'done':''}">${esc(stepLabels[2])}</li>
        </ol>
        <div class="ix-meta"><span>地点：${esc(it.target_place || '—')}</span>${it.delivered_at ? `<span>送达于：${esc(fmtTime(it.delivered_at))}</span>` : ''}</div>
        ${it.character_reaction ? `<p class="ix-outcome"><strong style="color:var(--jade)">她的反应：</strong>${esc(it.character_reaction)}</p>` : ''}
        ${s === 'in_transit' ? `<div class="ix-actions"><button type="button" class="tool sm primary" data-deliver-id="${esc(it.interaction_id)}">立即送达并唤醒她</button></div>` : ''}
        ${it.kind === 'companion_parcel' && s !== 'received' ? `<div class="ix-actions"><input type="text" class="ix-input" style="max-width:260px" placeholder="写一句签收反馈…" id="rcv-${esc(it.interaction_id)}"><button type="button" class="tool sm primary" data-receive-id="${esc(it.interaction_id)}">我签收拆箱了</button></div>` : ''}
      </article>`;
    }).join('');

    listEl.querySelectorAll('[data-deliver-id]').forEach(btn => {
      btn.addEventListener('click', async () => {
        btn.disabled = true;
        btn.textContent = '送达中…';
        try {
          await fetch(`/mind-v3/interactions/${encodeURIComponent(btn.dataset.deliverId)}/deliver`, { method: 'POST' });
          await fetchAndRender();
        } finally { btn.disabled = false; }
      });
    });
    listEl.querySelectorAll('[data-receive-id]').forEach(btn => {
      btn.addEventListener('click', async () => {
        const id = btn.dataset.receiveId;
        const note = ($(`rcv-${id}`)?.value || '').trim();
        btn.disabled = true;
        try {
          await fetch(`/mind-v3/interactions/${encodeURIComponent(id)}/receive`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ receiver_note: note }),
          });
          await fetchAndRender();
        } finally { btn.disabled = false; }
      });
    });
  }

  function renderEngine(d) {
    const h = d.health || {};
    const u24 = d.usage_24h || {};
    const u7 = d.usage_7d || {};
    const bf = d.backfill;
    $('runtimeSignals').innerHTML = [
      { k: '守护进程', s: h.status === 'ok' ? 'ready' : 'unavailable', v: h.status || 'unknown' },
      { k: '后台调度', s: h.scheduler?.running ? 'ready' : 'stale', v: h.scheduler?.running ? 'running' : 'stopped' },
      { k: '24h 错误', s: (u24.errors || 0) === 0 ? 'ready' : 'degraded', v: String(u24.errors || 0) },
      { k: '待归档回合', s: 'ready', v: String(h.pending_bookkeep_turns || 0) },
    ].map(x => `<div class="signal" data-state="${x.s}"><i class="light"></i><span>${esc(x.k)}</span><em>${esc(x.v)}</em></div>`).join('');

    $('engineSpecs').innerHTML = [
      { v: h.model || '—', l: `前台声线 (${h.provider || ''})` },
      { v: h.bookkeeper_model || '—', l: `后台手账 (${h.bookkeeper_provider || ''})` },
      { v: h.output_mode || 'plain_tags', l: '前台输出模式' },
      { v: String(h.bge_prehistory_matched || 0), l: '20年 BGE 记忆数' },
    ].map(c => `<div class="ledger-cell"><strong style="font-size:14px">${esc(c.v)}</strong><span>${esc(c.l)}</span></div>`).join('');

    $('wakesBackfill').innerHTML = [
      { k: '待触发 Wake', s: 'ready', v: String(h.scheduler?.pending_wakes || 0) },
      { k: '上次世界推进', s: 'ready', v: fmtHM(h.scheduler?.last_world_tick_at) },
      { k: '开机断线补录', s: bf ? (bf.status === 'unavailable' ? 'degraded' : 'ready') : 'warming', v: bf ? `${bf.status} (${bf.replayed || 0}条)` : '待检' },
      { k: '双轨生图', s: 'ready', v: 'SFW + Civitai LoRA' },
    ].map(x => `<div class="signal" data-state="${x.s}"><i class="light"></i><span>${esc(x.k)}</span><em>${esc(x.v)}</em></div>`).join('');

    const gov = d.outreach_governor || h.outreach_governor || {};
    const byPath = gov.by_path || {};
    const byTool = gov.by_tool_24h || {};
    const agState = gov.afterglow_state || {};
    const pathEntries = Object.entries(byPath).sort((a, b) => ((b[1]?.fired || 0) + (b[1]?.suppressed || 0)) - ((a[1]?.fired || 0) + (a[1]?.suppressed || 0)));
    const toolEntries = Object.entries(byTool).sort((a, b) => b[1] - a[1]);
    const toolLabels = { sticker: '表情包', poke: '拍一拍', react_emoji: '贴表情', recall: '撤回', voice: '语音', photo: '随手拍', micro_followup: '补一句', rapid_burst: '连珠炮' };
    const pendAg = (agState.pending || []).map(w => `${w.kind} @ ${fmtHM(w.due_at)}`).join(' · ') || '无';
    $('governorPanel').innerHTML = `
      <div class="cost-head"><h3 class="card-title">Ring 3 主动通道总控 &amp; 表达观测 <small>零干涉角色意愿</small></h3><span class="chip">指数半衰期 ${esc(gov.half_life_hours ?? 3)}h</span></div>
      <div class="cost-kpis">
        <div class="cost-kpi"><span>基础社交气压 P</span><strong>${Number(gov.social_pressure || 0).toFixed(2)}</strong><small>互动即释放 75%</small></div>
        <div class="cost-kpi"><span>有效气压 (含未回阻力)</span><strong>${Number(gov.effective_pressure || 0).toFixed(2)}</strong><small>连续未回 ${gov.unanswered_rounds || 0} 轮</small></div>
        <div class="cost-kpi"><span>注意力余波阶段</span><strong>${agState.w2_done ? 'Wave 2 完成' : (agState.w1_done ? (agState.w1_spoke ? 'Wave 1 已开口' : 'Wave 1 静思') : '待命')}</strong><small>挂起：${esc(pendAg)}</small></div>
        <div class="cost-kpi"><span>24h 表达玩具统计</span><strong>${toolEntries.reduce((a, b) => a + b[1], 0)} 次</strong><small>${toolEntries.slice(0, 3).map(([k, v]) => `${toolLabels[k] || k}:${v}`).join(' · ') || '暂无'}</small></div>
      </div>
      <div class="cost-recent">${pathEntries.length ? pathEntries.map(([k, v]) => `<div class="cost-rec"><span>${esc(k)}</span><span class="muted">触发 ${v.fired || 0}</span><span style="color:var(--jade)">开口 ${v.spoke || 0}</span><span class="muted">沉默 ${v.silent || 0}</span><span style="color:var(--amber)">总控抑制 ${v.suppressed || 0}</span></div>`).join('') : '<p class="muted" style="margin:6px 0">暂无主动通道统计（有主动唤醒后自动累计）。</p>'}</div>`;

    const days = u7.by_day || [];
    const maxC = Math.max(0.05, ...days.map(x => x.total_cny || 0));
    const barsSvg = days.length ? `<svg class="cost-svg" viewBox="0 0 460 150">${days.map((day, idx) => {
      const bw = Math.min(44, Math.floor(400 / Math.max(1, days.length)) - 8);
      const x = 36 + idx * ((400) / Math.max(1, days.length));
      const hTot = Math.max(3, (day.total_cny / maxC) * 100);
      const hFg = (day.fg_cny / maxC) * 100;
      const hBg = Math.max(0, hTot - hFg);
      return `<g class="cost-bar">
        <rect class="cost-bg" x="${x.toFixed(1)}" y="${(118 - hTot).toFixed(1)}" width="${bw}" height="${hBg.toFixed(1)}" rx="3"><title>${esc(day.day)} 后台 ¥${day.bg_cny}</title></rect>
        <rect class="cost-fg" x="${x.toFixed(1)}" y="${(118 - hFg).toFixed(1)}" width="${bw}" height="${hFg.toFixed(1)}" rx="3"><title>${esc(day.day)} 前台 ¥${day.fg_cny} / 总 ¥${day.total_cny}</title></rect>
        <text class="cost-axis" x="${(x + bw/2).toFixed(1)}" y="138">${esc(day.day.slice(5))}</text>
      </g>`;
    }).join('')}</svg>` : '<p class="muted">暂无近 7 日花费记录。</p>';

    const total7d = days.reduce((a, b) => a + (b.total_cny || 0), 0);
    const models = u7.by_model || [];
    const recents = (u7.recent_calls || []).slice(0, 10);
    $('costPanel').innerHTML = `
      <div class="cost-head"><h3 class="card-title">真实成本与缓存仪表盘 <small>近 7 天</small></h3><span class="chip">琥珀色=前台聊天 · 翡翠色=后台世界/手账</span></div>
      <div class="cost-kpis">
        <div class="cost-kpi"><span>24h 总花费</span><strong>¥${Number(u24.cost_cny || 0).toFixed(4)}</strong><small>${u24.calls || 0} 次调用</small></div>
        <div class="cost-kpi"><span>7日累计花费</span><strong>¥${total7d.toFixed(4)}</strong><small>${days.length} 天记录</small></div>
        <div class="cost-kpi"><span>24h 缓存命中</span><strong>${u24.cache_hit_pct ?? 0}%</strong><small>KV Prefix Cache</small></div>
        <div class="cost-kpi"><span>24h 平均延迟</span><strong>${Math.round(u24.avg_latency_ms || 0)} ms</strong><small>含后台调用</small></div>
      </div>
      <div class="cost-body">
        <div>${barsSvg}</div>
        <div class="cost-models">${models.map(m => `<div class="cost-model"><strong>${esc(m.name)}</strong><span class="muted">${m.calls}次 · 缓存${m.cache_hit_pct}%</span><div class="cost-model-bar"><i style="width:${Math.min(100, Math.round(100 * m.cost_cny / Math.max(0.001, total7d)))}%;background:var(--amber)"></i></div><span class="cost-num">¥${m.cost_cny.toFixed(4)}</span></div>`).join('')}</div>
      </div>
      <div class="cost-recent">${recents.map(r => `<div class="cost-rec"><time>${esc(fmtTime(r.recorded_at))}</time><span>${esc(r.purpose)}</span><span class="muted">${esc(r.model)}</span><span class="cost-num">${r.latency_ms}ms</span><strong>¥${r.cost_cny.toFixed(4)}</strong></div>`).join('')}</div>`;
  }

  async function fetchAndRender() {
    try {
      const resp = await fetch('/mind-v3/dashboard/data', { cache: 'no-store' });
      if (!resp.ok) throw new Error('HTTP ' + resp.status);
      const data = await resp.json();
      state.data = data;
      state.lastSyncMs = Date.now();
      $('syncPill').dataset.state = 'ready';
      $('captureState').textContent = '实时同步';
      renderHero(data);
      renderInnerVoice(data);
      renderLife(data);
      renderBonds(data);
      renderMind(data);
      renderSeen(data);
      renderStation(data);
      renderEngine(data);
      $('footerMeta').textContent = `最近同步 ${fmtTime(data.now)} · PID 运行中`;
    } catch (err) {
      $('syncPill').dataset.state = 'unavailable';
      $('captureState').textContent = '连接断开';
    }
  }

  // Event bindings
  document.querySelectorAll('.ix-kind-tab').forEach(btn => {
    btn.addEventListener('click', () => {
      $('ixPlaceInput').dataset.dirty = '';
      setInteractionKind(btn.dataset.kind);
    });
  });
  $('ixPlaceInput').addEventListener('input', () => { $('ixPlaceInput').dataset.dirty = '1'; });
  $('interactionDispatchForm').addEventListener('submit', async e => {
    e.preventDefault();
    const btn = $('ixSubmitBtn');
    const fb = $('ixFeedbackMsg');
    btn.disabled = true;
    fb.hidden = false;
    fb.textContent = '正在写入她的现实世界…';
    try {
      const payload = {
        kind: $('ixKindInput').value,
        title: $('ixTitleInput').value.trim(),
        detail: $('ixDetailInput').value.trim(),
        sender_note: $('ixNoteInput').value.trim(),
        target_place: $('ixPlaceInput').value.trim(),
        amount_cny: $('ixAmountInput').value ? parseFloat($('ixAmountInput').value) : null,
        eta_minutes: parseInt($('ixEtaSelect').value || '0', 10),
      };
      const resp = await fetch('/mind-v3/interactions', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload),
      });
      const out = await resp.json();
      if (!resp.ok) throw new Error(out.detail || out.error || '提交失败');
      fb.textContent = payload.eta_minutes === 0
        ? '已立即送达她的现实世界，她正在看手机反应中（稍后自动刷新）！'
        : `已发出！将在 ${payload.eta_minutes} 分钟后自动送达并唤醒她，也可点击“立即送达”。`;
      $('ixTitleInput').value = '';
      $('ixDetailInput').value = '';
      $('ixNoteInput').value = '';
      $('ixAmountInput').value = '';
      await fetchAndRender();
    } catch (err) {
      fb.textContent = '发送失败：' + err.message;
    } finally {
      btn.disabled = false;
    }
  });

  $('refreshNow').addEventListener('click', fetchAndRender);
  $('pauseDisplay').addEventListener('click', () => {
    state.paused = !state.paused;
    document.body.classList.toggle('paused', state.paused);
    $('pauseDisplay').setAttribute('aria-pressed', String(state.paused));
    $('pauseDisplay').textContent = state.paused ? '恢复轮询' : '暂停轮询';
    $('pauseLabel').hidden = !state.paused;
  });
  $('presentToggle').addEventListener('click', () => {
    state.presenting = !state.presenting;
    document.body.classList.toggle('presenting', state.presenting);
    $('presentToggle').setAttribute('aria-pressed', String(state.presenting));
    $('presentToggle').textContent = state.presenting ? '退出演示' : '演示模式';
  });
  $('lightbox').addEventListener('click', () => { $('lightbox').hidden = true; });
  document.addEventListener('keydown', e => {
    if (e.key === 'Escape') {
      $('lightbox').hidden = true;
      if (state.presenting) $('presentToggle').click();
    }
  });

  // Nav active state on scroll
  const navLinks = [...document.querySelectorAll('#sectionNav a')];
  const observer = new IntersectionObserver(entries => {
    entries.forEach(en => {
      if (en.isIntersecting) {
        const id = en.target.id;
        navLinks.forEach(a => a.classList.toggle('active', a.dataset.nav === id));
      }
    });
  }, { rootMargin: '-35% 0px -55% 0px' });
  document.querySelectorAll('section[data-scene]').forEach(sec => observer.observe(sec));

  // Mouse spotlight glow on cards
  document.addEventListener('pointermove', e => {
    const card = e.target.closest?.('.card');
    if (!card) return;
    const r = card.getBoundingClientRect();
    card.style.setProperty('--mx', (e.clientX - r.left) + 'px');
    card.style.setProperty('--my', (e.clientY - r.top) + 'px');
  }, { passive: true });

  setInterval(() => {
    if (!state.lastSyncMs) return;
    const sec = Math.max(0, Math.floor((Date.now() - state.lastSyncMs) / 1000));
    $('syncAgo').textContent = sec < 2 ? '刚刚' : `${sec}s 前`;
  }, 1000);

  setInterval(() => { if (!state.paused) fetchAndRender(); }, 6000);
  fetchAndRender();
})();
"""


def render_mind_v3_dashboard_html() -> str:
    """Render the complete Mind v3 Midnight-Aurora Gardenia Dashboard HTML document."""
    return (
        '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        "<title>沈知栀 · Mind v3 生命看板与现实交互站</title>"
        f"<style>{STAGE_CSS}\n{_MIND_V3_EXTRA_CSS}</style>"
        '</head><body data-phase="night">'
        f"{_BODY_HTML}"
        f"<script>{_APP_JS}</script>"
        "</body></html>"
    )


__all__ = ["render_mind_v3_dashboard_html"]
