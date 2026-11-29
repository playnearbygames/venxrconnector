import { config } from './config.js';
import { brand } from './brandIcons.js';
import { LOGO, esc, icon } from './views.js';

/**
 * Hero demo: the real setup and use of venxr inside each AI client, recreated in HTML.
 *   Claude  → Settings › Connectors › Add custom connector, then a chat with tool use and Claude's permission prompt
 *   ChatGPT → Settings › Apps & Connectors › New connector, then a chat with "Called tool" rows and a Confirm card
 *   Cursor  → Cursor Settings › MCP (mcp.json), then the Agent panel with "Run tool"
 * Every client signs in through venxr's own consent screen (the real /oauth/consent page design).
 * The markup is the finished state; DEMO_JS replays it as Connect → Ask → Approve.
 */

interface DemoOpts {
  total: number;
  google: boolean;
}

const BRAND = config.company.name;

export function demoHtml(p: DemoOpts) {
  const url = esc(`${config.publicUrl}/mcp`);
  const host = esc(new URL(config.publicUrl).host);
  const name = `${esc(BRAND)} Ads`;
  const q = 'Which campaigns wasted the most money last week? Check Meta and Google.';
  const rows = `
    <tr><td><span class="tagp">Meta</span>Prospecting · Broad 25–54</td><td>$1,240 · 0 purchases</td></tr>
    <tr><td><span class="tagp">${p.google ? 'Google' : 'Meta'}</span>${p.google ? 'Search terms containing “free”' : 'Interest stack · Fitness'}</td><td>${p.google ? '$410 · 0 conv.' : '$380 · 0 purchases'}</td></tr>
    <tr><td><span class="tagp">Meta</span>Retargeting · 30 days</td><td>frequency 7.8</td></tr>`;

  // venxr's real consent screen, opened by every client in a browser popup.
  const consent = (client: string) => `
    <div class="modal-wrap" data-step="consent"><div class="popup">
      <div class="popup-bar"><span class="dots"><i></i><i></i><i></i></span><span class="addr">${icon('lock', 11)} ${host}/oauth/consent</span></div>
      <div class="popup-body">
        ${LOGO}
        <h4>Connect ${client}?</h4>
        <p><b>${client}</b> wants to use your ${esc(BRAND)} account.</p>
        <ul><li>Read campaigns and performance in the ad accounts you enabled</li><li>Create, edit and pause ads when you approve it in the app</li></ul>
        <div class="popup-btns"><span class="pbtn primary" data-allow>Allow access</span><span class="pbtn">Cancel</span></div>
      </div>
    </div></div>`;

  // ---------------- Claude ----------------
  const claude = `
  <div class="win skin skin-claude" data-skin="claude" data-addr-connect="claude.ai/settings/connectors" data-addr-chat="claude.ai/chat/q3-waste-review">
    <div class="win-bar"><span class="dots"><i></i><i></i><i></i></span><span class="addr" data-addr>claude.ai/chat/q3-waste-review</span></div>
    <div class="win-body">
      <div class="scene" data-scene="connect" data-off>
        <div class="cl-settings">
          <aside class="app-side"><b>Settings</b><span>General</span><span>Account</span><span>Privacy</span><span>Billing</span><span>Capabilities</span><span class="on">Connectors</span></aside>
          <main class="cl-main">
            <h3>Connectors</h3><p class="sub">Allow Claude to reference other apps and services for more context.</p>
            <div class="cl-conn" data-step="connected"><span class="cl-ico">${LOGO}</span><div><b>${name}</b><small>Custom · ${p.total} tools</small></div><span class="cl-badge">Connected</span><span class="cl-cfg">Configure</span></div>
            <span class="cl-addbtn">+ Add custom connector</span>
          </main>
        </div>
        <div class="modal-wrap" data-step="add"><div class="cl-modal">
          <h4>Add custom connector <span class="beta">BETA</span></h4>
          <p class="sub">Connect Claude to your data and tools.</p>
          <div class="fld"><div class="box" data-name>${name}</div></div>
          <div class="fld"><div class="box" data-url>${url}</div></div>
          <span class="adv">Advanced settings ›</span>
          <p class="warn-line">Only use connectors from developers you trust.</p>
          <div class="mbtns"><span class="mbtn">Cancel</span><span class="mbtn dark" data-add>Add</span></div>
        </div></div>
        ${consent('Claude')}
      </div>
      <div class="scene" data-scene="chat">
        <div class="cl-chat">
          <div class="cl-thread">
            <div class="cl-user" data-step="ask" data-text="${esc(q)}">${esc(q)}</div>
            <div class="cl-tools" data-step="calls1">
              <div class="cl-tool" data-call><span class="st">${icon('check', 12)}</span><span>Get account insights</span><span class="src">${name}</span><span class="chev">›</span></div>
              ${p.google ? `<div class="cl-tool" data-call><span class="st">${icon('check', 12)}</span><span>Get search terms report</span><span class="src">${name}</span><span class="chev">›</span></div>` : ''}
            </div>
            <div class="cl-answer" data-step="answer"><p>Three items spent money last week without results:</p><table class="waste"><tbody>${rows}</tbody></table></div>
            <div class="cl-perm" data-step="approve">
              <div class="cl-perm-h">${brand('claude', 14)} Claude wants to use <b>Update ad set</b> from <b>${name}</b></div>
              <div class="cl-perm-args mono">adset_id: 23851… · status: PAUSED</div>
              <div class="cl-perm-btns"><span class="mbtn">Deny</span><span class="mbtn">Always allow</span><span class="mbtn dark" data-approve>Allow once</span></div>
            </div>
            <div class="cl-tools" data-step="calls2">
              <div class="cl-tool" data-call><span class="st">${icon('check', 12)}</span><span>Update ad set</span><span class="src">${name}</span><span class="chev">›</span></div>
              ${p.google ? `<div class="cl-tool" data-call><span class="st">${icon('check', 12)}</span><span>Add negative keyword</span><span class="src">${name}</span><span class="chev">›</span></div>` : ''}
            </div>
            <div class="cl-answer" data-step="done"><p>Done. I paused <b>Prospecting · Broad</b>${p.google ? ' and added <b>6 negative keywords</b>' : ''}. Both changes are in your ${esc(BRAND)} call log.</p></div>
          </div>
          <div class="cl-input"><span class="ph">Reply to Claude…</span><div class="row"><span class="ib">+</span><span class="ib">${icon('search', 13)}</span><span class="model">Opus 4.5 ⌄</span><span class="send">↑</span></div></div>
        </div>
      </div>
    </div>
  </div>`;

  // ---------------- ChatGPT ----------------
  const chatgpt = `
  <div class="win skin skin-gpt" data-skin="chatgpt" hidden data-addr-connect="chatgpt.com/#settings/Connectors" data-addr-chat="chatgpt.com/c/ad-spend-review">
    <div class="win-bar"><span class="dots"><i></i><i></i><i></i></span><span class="addr" data-addr>chatgpt.com/c/ad-spend-review</span></div>
    <div class="win-body">
      <div class="scene" data-scene="connect" data-off>
        <div class="gp-settings">
          <aside class="app-side"><b>Settings</b><span>General</span><span>Notifications</span><span>Personalization</span><span class="on">Apps &amp; Connectors</span><span>Data controls</span><span>Security</span></aside>
          <main class="gp-main">
            <h3>Apps &amp; Connectors</h3>
            <div class="gp-conn" data-step="connected"><span class="cl-ico">${LOGO}</span><div><b>${name}</b><small>DEV · ${p.total} tools</small></div><span class="gp-badge">Connected</span></div>
            <div class="gp-form" data-step="add">
              <b class="gp-title">New Connector <span class="beta">BETA</span></b>
              <div class="fld"><small>Name</small><div class="box" data-name>${name}</div></div>
              <div class="fld"><small>MCP Server URL</small><div class="box" data-url>${url}</div></div>
              <div class="fld"><small>Authentication</small><div class="box sel">OAuth <span>⌄</span></div></div>
              <label class="gp-check"><span class="cb">${icon('check', 11)}</span> I trust this application</label>
              <div class="mbtns"><span class="mbtn black" data-add>Create</span></div>
            </div>
          </main>
        </div>
        ${consent('ChatGPT')}
      </div>
      <div class="scene" data-scene="chat">
        <div class="gp-chat">
          <div class="gp-thread">
            <div class="gp-user" data-step="ask" data-text="${esc(q)}">${esc(q)}</div>
            <div class="gp-tools" data-step="calls1">
              <div class="gp-tool" data-call><span class="st">${icon('check', 12)}</span>Called tool <b>${name}</b><span class="mono">meta_get_account_insights</span></div>
              ${p.google ? `<div class="gp-tool" data-call><span class="st">${icon('check', 12)}</span>Called tool <b>${name}</b><span class="mono">google_ads_get_search_terms_report</span></div>` : ''}
            </div>
            <div class="gp-answer" data-step="answer"><p>Three items spent money last week without results:</p><table class="waste"><tbody>${rows}</tbody></table></div>
            <div class="gp-confirm" data-step="approve">
              <div><b>${name}</b> wants to run <span class="mono">meta_update_adset</span></div>
              <pre class="mono">{ "adset_id": "23851…", "status": "PAUSED" }</pre>
              <div class="mbtns"><span class="mbtn">Deny</span><span class="mbtn black" data-approve>Confirm</span></div>
            </div>
            <div class="gp-tools" data-step="calls2">
              <div class="gp-tool" data-call><span class="st">${icon('check', 12)}</span>Called tool <b>${name}</b><span class="mono">meta_update_adset</span></div>
              ${p.google ? `<div class="gp-tool" data-call><span class="st">${icon('check', 12)}</span>Called tool <b>${name}</b><span class="mono">google_ads_add_negative_keyword</span></div>` : ''}
            </div>
            <div class="gp-answer" data-step="done"><p>Done. Both changes are live and logged in ${esc(BRAND)}.</p></div>
          </div>
          <div class="gp-input"><span class="ib">+</span><span class="ph">Ask anything</span><span class="ib">${icon('chat', 13)}</span><span class="send">↑</span></div>
        </div>
      </div>
    </div>
  </div>`;

  // ---------------- Cursor ----------------
  const cursor = `
  <div class="win skin skin-cursor" data-skin="cursor" hidden data-addr-connect="Cursor Settings — MCP" data-addr-chat="ads-report.ts — Agent">
    <div class="win-bar"><span class="dots"><i></i><i></i><i></i></span><span class="addr" data-addr>ads-report.ts — Agent</span></div>
    <div class="win-body">
      <div class="scene" data-scene="connect" data-off>
        <div class="cu-settings">
          <aside class="app-side"><b>Cursor Settings</b><span>General</span><span>Models</span><span>Rules &amp; Memories</span><span class="on">Tools &amp; MCP</span><span>Indexing</span></aside>
          <main class="cu-main">
            <h3>MCP Tools</h3>
            <div class="cu-conn" data-step="connected"><span class="dot"></span><b>venxr-ads</b><small>${p.total} tools enabled</small><span class="tog on"></span></div>
            <div class="cu-file" data-step="add">
              <div class="cu-tab">~/.cursor/mcp.json</div>
<pre class="cu-code">{
  "mcpServers": {
    "<span data-name>venxr-ads</span>": {
      "url": "<span data-url>${url}</span>"
    }
  }
}</pre>
              <div class="mbtns"><span class="mbtn blue" data-add>Save</span></div>
            </div>
          </main>
        </div>
        ${consent('Cursor')}
      </div>
      <div class="scene" data-scene="chat">
        <div class="cu-chat">
          <div class="cu-thread">
            <div class="cu-user" data-step="ask" data-text="${esc(q)}">${esc(q)}</div>
            <div class="cu-tools" data-step="calls1">
              <div class="cu-tool" data-call><span class="st">${icon('check', 12)}</span>Called MCP tool <span class="mono">meta_get_account_insights</span></div>
              ${p.google ? `<div class="cu-tool" data-call><span class="st">${icon('check', 12)}</span>Called MCP tool <span class="mono">google_ads_get_search_terms_report</span></div>` : ''}
            </div>
            <div class="cu-answer" data-step="answer"><p>Three items spent money last week without results:</p><table class="waste"><tbody>${rows}</tbody></table></div>
            <div class="cu-run" data-step="approve"><span>Run MCP tool <span class="mono">meta_update_adset</span>?</span><span class="mbtns"><span class="mbtn">Skip</span><span class="mbtn blue" data-approve>Run ⏎</span></span></div>
            <div class="cu-tools" data-step="calls2">
              <div class="cu-tool" data-call><span class="st">${icon('check', 12)}</span>Called MCP tool <span class="mono">meta_update_adset</span></div>
              ${p.google ? `<div class="cu-tool" data-call><span class="st">${icon('check', 12)}</span>Called MCP tool <span class="mono">google_ads_add_negative_keyword</span></div>` : ''}
            </div>
            <div class="cu-answer" data-step="done"><p>Done. Paused the ad set${p.google ? ' and added the negatives' : ''}.</p></div>
          </div>
          <div class="cu-input"><span class="ph">Plan, search, build anything</span><div class="row"><span class="chip">∞ Agent ⌄</span><span class="chip">claude-4.5-sonnet ⌄</span><span class="send">↑</span></div></div>
        </div>
      </div>
    </div>
  </div>`;

  const tab = (id: string, b: Parameters<typeof brand>[0], label: string, on = false) =>
    `<button role="tab" aria-selected="${on}" data-client="${id}"><span class="logo-chip">${brand(b, 15)}</span>${label}</button>`;

  return `
  <div class="demo" data-demo>
    <div class="demo-tabs" role="tablist" aria-label="AI client">${tab('claude', 'claude', 'Claude', true)}${tab('chatgpt', 'openai', 'ChatGPT')}${tab('cursor', 'cursor', 'Cursor')}</div>
    <div class="demo-stage" aria-label="Product demo: connecting ${esc(BRAND)} to an AI client and using it">${claude}${chatgpt}${cursor}</div>
    <div class="demo-foot">
      <div class="steps-ind"><span data-ind="0"><b>Connect</b><i></i></span><span data-ind="1"><b>Ask</b><i></i></span><span data-ind="2" class="cur"><b>Approve</b><i></i></span></div>
      <button type="button" data-replay>${icon('refresh', 12)} Replay</button>
    </div>
  </div>`;
}

/** Replays the active client's skin: Connect → Ask → Approve. Static (finished) when motion is reduced. */
export const DEMO_JS = `
(() => {
  const root = document.querySelector('[data-demo]');
  if (!root || matchMedia('(prefers-reduced-motion: reduce)').matches) return;
  let skin = root.querySelector('[data-skin=claude]');
  let run = 0, visible = false;
  const $ = (s) => skin.querySelector(s), $$ = (s) => [...skin.querySelectorAll(s)];
  const wait = (ms, id) => new Promise((res, rej) => setTimeout(() => (id === run ? res() : rej('stop')), ms));
  const thread = (el) => el && el.closest('.cl-thread,.gp-thread,.cu-thread');
  const follow = (el) => { const t = thread(el); if (t) t.scrollTo({ top: t.scrollHeight, behavior: 'smooth' }); };
  const show = (el) => { if (!el) return; el.removeAttribute('data-hide'); follow(el); };
  const hide = (el) => el && el.setAttribute('data-hide', '');
  const press = (el) => { if (!el) return; el.classList.remove('press'); void el.offsetWidth; el.classList.add('press'); };
  const ind = (i, pct) => root.querySelectorAll('[data-ind]').forEach((s, n) => { s.classList.toggle('cur', n === i); s.querySelector('i').style.setProperty('--p', (n < i ? 100 : n === i ? pct : 0) + '%'); });
  const addr = (scene) => { const a = $('[data-addr]'); if (a) a.textContent = skin.dataset['addr' + (scene === 'chat' ? 'Chat' : 'Connect')]; };
  const original = new WeakMap();
  const text = (el) => { if (!original.has(el)) original.set(el, el.dataset.text || el.textContent); return original.get(el); };
  async function type(el, id, speed) { const t = text(el); el.textContent = ''; el.classList.add('caret'); for (const ch of t) { el.textContent += ch; await wait(speed, id); } el.classList.remove('caret'); }
  async function calls(group, id) {
    show(group); const items = [...group.querySelectorAll('[data-call]')];
    items.forEach(c => c.classList.add('run'));
    for (const c of items) { await wait(700, id); c.classList.remove('run'); }
  }
  function scene(name) {
    $('[data-scene=connect]').toggleAttribute('data-off', name !== 'connect');
    $('[data-scene=chat]').toggleAttribute('data-off', name !== 'chat');
    addr(name);
  }
  function reset() {
    scene('connect');
    $$('[data-step]').forEach(hide); show($('[data-step=add]'));
    $$('.cl-thread,.gp-thread,.cu-thread').forEach(t => t.scrollTop = 0);
    const n = $('[data-name]'), u = $('[data-url]'); text(n); text(u); n.textContent = ''; u.textContent = '';
    ind(0, 0);
  }
  async function play() {
    const id = ++run; reset();
    try {
      const n = $('[data-name]'), u = $('[data-url]');
      await wait(600, id); n.classList.add('focus'); await type(n, id, 45); n.classList.remove('focus'); ind(0, 25);
      u.classList.add('focus'); await type(u, id, 28); u.classList.remove('focus'); ind(0, 50);
      await wait(400, id); press($('[data-add]')); await wait(500, id);
      show($('[data-step=consent]')); ind(0, 70);
      await wait(1300, id); press($('[data-allow]')); await wait(450, id);
      hide($('[data-step=consent]')); hide($('[data-step=add]')); show($('[data-step=connected]')); ind(0, 100);
      await wait(1600, id);
      scene('chat'); ind(1, 0);
      const ask = $('[data-step=ask]');
      await wait(500, id); show(ask); await type(ask, id, 22); ind(1, 30);
      await wait(400, id); await calls($('[data-step=calls1]'), id); ind(1, 70);
      await wait(300, id); show($('[data-step=answer]')); ind(1, 100);
      await wait(1400, id); show($('[data-step=approve]')); ind(2, 30);
      await wait(1600, id); press($('[data-approve]')); await wait(450, id);
      hide($('[data-step=approve]')); await calls($('[data-step=calls2]'), id); ind(2, 80);
      await wait(300, id); show($('[data-step=done]')); ind(2, 100);
      await wait(5000, id); if (visible) play(); else run++;
    } catch (e) { /* replaced by a newer run */ }
  }
  root.querySelector('.demo-tabs').addEventListener('click', (e) => {
    const t = e.target.closest('[data-client]'); if (!t) return;
    root.querySelectorAll('[data-client]').forEach(b => b.setAttribute('aria-selected', String(b === t)));
    root.querySelectorAll('[data-skin]').forEach(w => w.hidden = w.dataset.skin !== t.dataset.client);
    skin = root.querySelector('[data-skin=' + t.dataset.client + ']');
    play();
  });
  root.querySelector('[data-replay]').addEventListener('click', play);
  // Show the finished conversation until the demo is mostly on screen, then play it.
  const io = new IntersectionObserver(([en]) => { const was = visible; visible = en.isIntersecting; if (visible && !was) play(); }, { threshold: 0.55 });
  io.observe(root.querySelector('.demo-stage'));
})();
`;
