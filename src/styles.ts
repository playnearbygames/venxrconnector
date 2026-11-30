/**
 * Design system for the whole site (marketing + app).
 *
 * Layout concept: an airy, centred product page. Soft ambient light behind a live product demo,
 * then calm sections with a bento grid; the app reuses the same tokens in a denser, quieter form.
 * Type: Source Serif 4 (headings, a free stand-in for Claude's serif), Inter (UI and text), JetBrains Mono (tool names, IDs).
 * Color: every colour token comes from src/theme.ts (palette presets); this file has none of its own.
 */
export const FONTS_HREF =
  'https://fonts.googleapis.com/css2?family=Source+Serif+4:opsz,wght@8..60,400;8..60,500;8..60,600&family=Inter:wght@400;500;600;700&family=JetBrains+Mono:wght@400;500&display=swap';

export const CSS = `
:root{
  --shadow-sm:0 1px 2px rgba(20,20,19,.05);
  --shadow:0 1px 2px rgba(20,20,19,.04),0 8px 24px -10px rgba(20,20,19,.12);
  --shadow-lg:0 2px 4px rgba(20,20,19,.04),0 24px 56px -18px rgba(40,30,25,.22);
  --radius:14px;--radius-lg:18px;
  --f-display:"Source Serif 4","Source Serif Pro",Georgia,"Times New Roman",serif;
  --f-text:"Inter",system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;
  --f-mono:"JetBrains Mono",ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;
}
@media (prefers-color-scheme:dark){:root:not([data-theme="light"]){
  --shadow-sm:0 1px 2px rgba(0,0,0,.3);--shadow:0 1px 2px rgba(0,0,0,.3),0 10px 30px -10px rgba(0,0,0,.5);
  --shadow-lg:0 2px 4px rgba(0,0,0,.3),0 30px 70px -20px rgba(0,0,0,.6);
}}
:root[data-theme="dark"]{
  --shadow-sm:0 1px 2px rgba(0,0,0,.3);--shadow:0 1px 2px rgba(0,0,0,.3),0 10px 30px -10px rgba(0,0,0,.5);
  --shadow-lg:0 2px 4px rgba(0,0,0,.3),0 30px 70px -20px rgba(0,0,0,.6);
}

*{box-sizing:border-box}
html{scroll-behavior:smooth;-webkit-text-size-adjust:100%}
body{margin:0;background:var(--bg);color:var(--text);font:14.5px/1.6 var(--f-text);-webkit-font-smoothing:antialiased;text-rendering:optimizeLegibility;overflow-x:hidden}
body::before{content:"";position:fixed;inset:0 0 auto;height:env(safe-area-inset-top,0px);z-index:30;background:var(--bg)}
a{color:var(--brand-text);text-decoration:none}a:hover{text-decoration:underline;text-underline-offset:3px}
h1,h2,h3,h4{font-family:var(--f-display);letter-spacing:-.02em;line-height:1.15;margin:0;font-weight:600;text-wrap:balance}
p{margin:0}
:focus-visible{outline:2px solid var(--brand);outline-offset:2px;border-radius:6px}
.i{flex:none;vertical-align:-3px}
.container{max-width:1180px;margin:0 auto;padding-left:max(20px,env(safe-area-inset-left,0px));padding-right:max(20px,env(safe-area-inset-right,0px))}
.narrow{max-width:860px}
.muted{color:var(--muted)}.faint{color:var(--faint)}.small{font-size:13px}.mono{font-family:var(--f-mono);font-size:.92em}
.tnum{font-variant-numeric:tabular-nums}

/* ---------- header ---------- */
.site-header{position:sticky;top:env(safe-area-inset-top,0px);z-index:20;background:color-mix(in srgb,var(--bg) 78%,transparent);backdrop-filter:saturate(170%) blur(14px);-webkit-backdrop-filter:saturate(170%) blur(14px);border-bottom:1px solid color-mix(in srgb,var(--border) 70%,transparent)}
.site-header .container{display:flex;align-items:center;justify-content:space-between;height:58px;gap:12px}
.brand{display:flex;align-items:center;gap:10px;color:var(--text);font-family:var(--f-display);font-weight:700;font-size:18px;letter-spacing:-.02em}
.brand:hover{text-decoration:none}.brand .tag{font-family:var(--f-text);font-weight:500;color:var(--faint);font-size:13px;letter-spacing:0;padding-left:10px;border-left:1px solid var(--border)}
.nav{display:flex;align-items:center;gap:4px}
.nav a.link{color:var(--muted);padding:8px 12px;border-radius:9px;font-weight:500;font-size:14px}
.nav a.link:hover,.nav a.link.active{color:var(--text);background:var(--surface-2);text-decoration:none}
.nav .sep{width:1px;height:22px;background:var(--border);margin:0 8px}
.user-chip{display:flex;align-items:center;gap:8px;padding-left:12px;margin-left:6px;border-left:1px solid var(--border)}
.avatar{width:30px;height:30px;border-radius:50%;display:grid;place-items:center;background:var(--brand);color:var(--brand-ink);font-weight:700;font-size:13px}
@media (max-width:720px){.brand .tag,.nav a.hide-sm,.hide-sm,.nav .sep{display:none}.nav a.link{padding:8px 8px}.user-chip{padding-left:8px;margin-left:2px;gap:6px}}
/* App nav: links scroll sideways on phones, the account chip stays put. */
.site-header .nav{min-width:0}
.nav-scroll{display:flex;align-items:center;gap:2px;min-width:0;overflow-x:auto;scrollbar-width:none;-webkit-mask-image:linear-gradient(90deg,#000 85%,transparent);mask-image:linear-gradient(90deg,#000 85%,transparent)}
.nav-scroll::-webkit-scrollbar{display:none}
.nav-scroll a.link{white-space:nowrap}
@media (min-width:721px){.nav-scroll{-webkit-mask-image:none;mask-image:none}}
/* Public site: a menu button replaces the hidden links on phones. */
.mnav{position:relative;display:none}
.mnav summary{list-style:none;cursor:pointer;width:38px;height:38px;border-radius:10px;display:grid;place-items:center;border:1px solid var(--border);background:var(--surface);color:var(--text)}
.mnav summary::-webkit-details-marker{display:none}
.mnav .panel{position:absolute;right:0;top:46px;min-width:220px;padding:8px;border-radius:14px;background:var(--surface);border:1px solid var(--border);box-shadow:var(--shadow-lg);display:grid;gap:2px;z-index:40}
.mnav .panel a{display:block;padding:10px 12px;border-radius:9px;color:var(--text);font-weight:500;font-size:15px}
.mnav .panel a:hover{background:var(--surface-2);text-decoration:none}
.mnav .panel hr{border:0;border-top:1px solid var(--border);margin:6px 4px}
@media (max-width:720px){.mnav{display:block}.nav a.link.site-only{display:none}}
@media (max-width:980px){.hide-md{display:none!important}}

/* ---------- buttons ---------- */
.btn{display:inline-flex;align-items:center;justify-content:center;gap:8px;border:1px solid transparent;border-radius:10px;padding:9px 16px;
  background:var(--brand);color:var(--brand-ink);font:inherit;font-weight:600;font-size:14px;line-height:1.2;cursor:pointer;transition:background .15s,border-color .15s,box-shadow .15s,transform .06s;white-space:nowrap}
.btn:hover{background:var(--brand-hover);text-decoration:none}.btn:active{transform:translateY(1px)}
.btn-dark{background:var(--text);color:var(--bg)}.btn-dark:hover{background:color-mix(in srgb,var(--text) 86%,var(--brand))}
.btn-lg{padding:11px 20px;font-size:14.5px;border-radius:11px}
.btn-sm{padding:6px 11px;font-size:13px;border-radius:8px}
.btn-ghost{background:var(--surface);color:var(--text);border-color:var(--border);box-shadow:var(--shadow-sm)}.btn-ghost:hover{background:var(--surface-2);border-color:var(--border-strong)}
.btn-danger{background:transparent;color:var(--danger);border-color:var(--border)}.btn-danger:hover{background:var(--danger-soft)}
.btn-block{width:100%}
.btn[aria-disabled=true]{opacity:.45;pointer-events:none}
form.inline{display:inline;margin:0}

/* ---------- cards / badges ---------- */
.card{background:var(--surface);border:1px solid var(--border);border-radius:var(--radius);box-shadow:var(--shadow-sm)}
.card-pad{padding:18px}
.card-head{display:flex;align-items:center;justify-content:space-between;gap:10px;padding:12px 16px;border-bottom:1px solid var(--border);flex-wrap:wrap}
.card-head h2{font-size:16px;display:flex;align-items:center;gap:10px}
.card-body{padding:16px}
.badge{display:inline-flex;align-items:center;gap:6px;padding:3px 9px;border-radius:999px;font-size:12px;font-weight:600;background:var(--surface-2);color:var(--muted);white-space:nowrap}
.badge::before{content:"";width:6px;height:6px;border-radius:50%;background:currentColor}
.badge.ok{background:var(--ok-soft);color:var(--ok)}.badge.warn,.badge.blocked{background:var(--warn-soft);color:var(--warn)}.badge.danger{background:var(--danger-soft);color:var(--danger)}
.badge.plain::before{display:none}
.icon-tile{width:30px;height:30px;border-radius:10px;display:grid;place-items:center;background:var(--brand-soft);color:var(--brand-text);flex:none}

/* ---------- flash ---------- */
.flash{display:flex;align-items:flex-start;gap:10px;padding:10px 14px;border-radius:10px;margin:14px 0 0;font-size:14px;font-weight:500}
.flash.ok{background:var(--ok-soft);color:var(--ok)}.flash.err{background:var(--danger-soft);color:var(--danger)}
.flash button{margin-left:auto;background:none;border:0;color:inherit;cursor:pointer;padding:0;opacity:.7}

/* ---------- forms ---------- */
label{display:block;font-weight:600;font-size:13px;margin:12px 0 5px}
.input{width:100%;padding:9px 12px;border:1px solid var(--border);border-radius:10px;background:var(--surface);color:var(--text);font:inherit;transition:border-color .15s,box-shadow .15s}
.input:focus{outline:none;border-color:var(--brand);box-shadow:0 0 0 4px var(--brand-soft)}

/* ---------- tables / code ---------- */
.table-wrap{overflow-x:auto}
table{width:100%;border-collapse:collapse;font-size:14px}
th{font-size:12px;font-weight:600;text-transform:uppercase;letter-spacing:.06em;color:var(--faint);text-align:left;padding:8px 12px;border-bottom:1px solid var(--border);white-space:nowrap}
td{padding:8px 12px;border-bottom:1px solid var(--border);vertical-align:middle;font-variant-numeric:tabular-nums}
tr:last-child td{border-bottom:0}
code{font-family:var(--f-mono);font-size:12.5px;background:var(--code);border:1px solid var(--border);padding:1px 6px;border-radius:6px}
pre{font-family:var(--f-mono);font-size:12.5px;background:var(--code);border:1px solid var(--border);border-radius:10px;padding:14px 16px;overflow-x:auto;margin:12px 0 0;line-height:1.65}

/* ---------- section scaffolding ---------- */
.section{padding-block:60px}
.section.tight{padding-block:40px}
.section.alt{background:var(--surface);border-block:1px solid var(--border)}
.section-head{text-align:center;max-width:640px;margin:0 auto 28px}
.section-head h2{font-size:clamp(24px,2.8vw,34px);letter-spacing:-.025em;margin-top:12px}
.section-head p{margin-top:12px;font-size:15.5px;color:var(--muted)}
.pill{display:inline-flex;align-items:center;gap:8px;padding:4px 11px;border-radius:999px;background:var(--brand-soft);color:var(--brand-text);font-size:12.5px;font-weight:600}
.pill .new{background:var(--brand);color:var(--brand-ink);border-radius:999px;padding:1px 8px;font-size:12px}
.kicker{font-size:12px;font-weight:600;letter-spacing:.1em;text-transform:uppercase;color:var(--brand-text)}
.warm{color:var(--warm)}

/* ---------- hero ---------- */
.hero{position:relative;overflow:hidden;padding-block:40px 24px;text-align:center}
.hero::before{content:"";position:absolute;inset:-20% -10% auto;height:900px;pointer-events:none;z-index:0;
  background:radial-gradient(40% 45% at 22% 30%,var(--glow-1),transparent 70%),radial-gradient(35% 40% at 78% 18%,var(--glow-2),transparent 70%),radial-gradient(45% 40% at 70% 70%,var(--glow-3),transparent 70%)}
.hero>*{position:relative;z-index:1}
.hero h1{font-size:clamp(30px,4vw,48px);line-height:1.1;letter-spacing:-.035em;font-weight:600;margin:16px auto 14px;max-width:26ch}
.hero .lead{font-size:16px;color:var(--muted);max-width:620px;margin:0 auto}
.cta{display:flex;gap:10px;flex-wrap:wrap;justify-content:center;margin-top:22px}
.trust{display:flex;gap:10px 22px;flex-wrap:wrap;justify-content:center;margin-top:16px;color:var(--muted);font-size:13px}
.trust span{display:inline-flex;align-items:center;gap:6px}.trust .i{color:var(--ok)}

/* ---------- brand logos ---------- */
.brand-ico{flex:none;display:block;color:var(--text)}
.logo-chip{width:22px;height:22px;border-radius:6px;display:grid;place-items:center;background:var(--surface)}

/* ---------- live demo ---------- */
/* Each skin recreates a real client's look, so its colors are fixed on purpose (not theme tokens). */
.demo{max-width:1000px;margin:30px auto 0}
.demo-tabs{display:inline-flex;gap:4px;padding:4px;border-radius:999px;background:color-mix(in srgb,var(--surface) 80%,transparent);border:1px solid var(--border);box-shadow:var(--shadow);margin-bottom:14px}
.demo-tabs button{border:0;background:none;padding:6px 14px 6px 7px;border-radius:999px;font:inherit;font-size:13.5px;font-weight:600;color:var(--muted);cursor:pointer;display:inline-flex;align-items:center;gap:8px}
.demo-tabs button[aria-selected=true]{background:var(--text);color:var(--bg)}
.demo-tabs .logo-chip{width:24px;height:24px;border-radius:7px;display:grid;place-items:center;background:#fff;box-shadow:0 0 0 1px rgba(0,0,0,.06)}
.demo-tabs .logo-chip .brand-ico{color:#111}
.demo-stage{position:relative}
.skin[hidden]{display:none}
.win{text-align:left;border-radius:16px;box-shadow:var(--shadow-lg);overflow:hidden;border:1px solid rgba(0,0,0,.08)}
.win-bar{display:flex;align-items:center;gap:12px;padding:9px 14px;font-size:12px}
.win-bar .dots{display:flex;gap:6px}.win-bar .dots i{width:11px;height:11px;border-radius:50%;background:#ff5f57}
.win-bar .dots i:nth-child(2){background:#febc2e}.win-bar .dots i:nth-child(3){background:#28c840}
.win-bar .addr{flex:1;max-width:420px;margin:0 auto;text-align:center;padding:4px 12px;border-radius:7px;font-family:var(--f-text);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.win-body{position:relative;height:440px;overflow:hidden}
.scene{position:absolute;inset:0;transition:opacity .45s ease,transform .45s ease}
.scene[data-off]{opacity:0;transform:translateY(8px);pointer-events:none}
[data-step][data-hide]{display:none!important}
.caret::after{content:"";display:inline-block;width:1.5px;height:1.05em;background:currentColor;vertical-align:-2px;margin-left:1px;animation:blink 1s steps(1) infinite}
@keyframes blink{50%{opacity:0}}
.press{animation:press .35s ease}
@keyframes press{40%{transform:scale(.93);filter:brightness(.9)}}
@keyframes spin{to{transform:rotate(360deg)}}
.st{width:16px;height:16px;display:grid;place-items:center;flex:none;border-radius:50%}
.run .st{border:2px solid rgba(127,127,127,.35);border-top-color:currentColor;animation:spin .8s linear infinite}
.run .st svg{display:none}
.mono{font-family:var(--f-mono)}
.waste{width:100%;margin-top:10px;border-radius:10px;overflow:hidden;font-size:13px;border-collapse:separate;border-spacing:0}
.waste td{padding:8px 12px;border-bottom:1px solid rgba(127,127,127,.18)}.waste tr:last-child td{border-bottom:0}
.waste td:last-child{text-align:right;font-family:var(--f-mono);font-size:12.5px;white-space:nowrap}
.waste .tagp{font-family:var(--f-text);font-size:12px;font-weight:700;letter-spacing:.04em;text-transform:uppercase;opacity:.55;margin-right:6px}
.app-side{display:flex;flex-direction:column;gap:2px;padding:18px 12px;font-size:13px;width:190px;flex:none}
.app-side b{font-size:13px;padding:0 10px 10px}
.app-side span{padding:7px 10px;border-radius:8px}
.modal-wrap{position:absolute;inset:0;display:grid;place-items:center;padding:16px;background:rgba(10,10,10,.28)}
.mbtns{display:flex;justify-content:flex-end;gap:8px;margin-top:16px}
.mbtn{display:inline-flex;align-items:center;padding:7px 14px;border-radius:9px;font-size:13px;font-weight:600;border:1px solid rgba(0,0,0,.14);background:#fff;color:#141413;cursor:default}
.mbtn.dark{background:#141413;color:#fff;border-color:#141413}
.mbtn.black{background:#0d0d0d;color:#fff;border-color:#0d0d0d;border-radius:999px}
.mbtn.blue{background:#3b82f6;color:#fff;border-color:#3b82f6}
.fld{margin-top:12px}.fld small{display:block;font-size:12px;font-weight:600;margin-bottom:5px;opacity:.75}
.box{border-radius:9px;padding:9px 11px;font-size:13px;min-height:38px;transition:border-color .2s,box-shadow .2s}
.beta{font-size:10.5px;font-weight:700;letter-spacing:.05em;padding:2px 6px;border-radius:5px;vertical-align:2px;margin-left:6px}
.cl-ico{width:34px;height:34px;flex:none;display:grid;place-items:center}
.cl-ico svg{width:30px;height:30px}

/* venxr consent popup (same in every client) */
.popup{width:min(380px,100%);border-radius:12px;overflow:hidden;background:#fff;color:#141413;box-shadow:0 30px 80px -20px rgba(0,0,0,.45);font-family:var(--f-text)}
.popup-bar{display:flex;align-items:center;gap:10px;padding:8px 12px;background:#f1efe8;border-bottom:1px solid #e6e3d9;font-size:11.5px;color:#5e5d59}
.popup-bar .dots{display:flex;gap:5px}.popup-bar .dots i{width:9px;height:9px;border-radius:50%;background:#d6d2c4}
.popup-bar .addr{display:inline-flex;align-items:center;gap:5px}
.popup-body{padding:20px 22px}
.popup-body h4{font-family:"Source Serif 4",Georgia,serif;font-weight:500;font-size:19px;margin:12px 0 4px;color:#141413}
.popup-body p{font-size:13px;color:#5e5d59}
.popup-body ul{margin:10px 0 0;padding-left:18px;font-size:12.5px;color:#5e5d59;display:grid;gap:4px}
.popup-btns{display:flex;gap:8px;margin-top:16px}
.pbtn{flex:1;text-align:center;padding:9px;border-radius:9px;font-size:13px;font-weight:600;border:1px solid #d6d2c4;color:#141413}
.pbtn.primary{flex:2;background:var(--brand);border-color:var(--brand);color:var(--brand-ink)}

/* Claude */
.skin-claude{background:#faf9f5;color:#141413}
.skin-claude .win-bar{background:#f0eee6;border-bottom:1px solid #e6e3d9;color:#5e5d59}
.skin-claude .win-bar .addr{background:#faf9f5;border:1px solid #e6e3d9}
.cl-settings,.gp-settings,.cu-settings{display:flex;height:100%}
.skin-claude .app-side{background:#f5f4ee;border-right:1px solid #e9e6dc;color:#5e5d59}
.skin-claude .app-side b{color:#141413}.skin-claude .app-side .on{background:#e9e6dc;color:#141413;font-weight:600}
.cl-main{flex:1;padding:22px 28px;min-width:0}
.cl-main h3,.cl-modal h4{font-family:"Source Serif 4",Georgia,serif;font-weight:500;font-size:20px;color:#141413;letter-spacing:-.01em}
.cl-main .sub,.cl-modal .sub{font-size:13px;color:#5e5d59;margin-top:4px}
.cl-conn{display:flex;align-items:center;gap:12px;margin-top:18px;padding:12px 14px;border:1px solid #e6e3d9;border-radius:12px;background:#fff}
.cl-conn b{display:block;font-size:14px}.cl-conn small{font-size:12px;color:#5e5d59}
.cl-badge{margin-left:auto;font-size:12px;font-weight:600;color:#3f7d4b;background:#e5f0e4;padding:3px 9px;border-radius:999px}
.cl-cfg{font-size:12.5px;padding:5px 10px;border:1px solid #e6e3d9;border-radius:8px}
.cl-addbtn{display:inline-block;margin-top:16px;padding:8px 14px;border:1px solid #d6d2c4;border-radius:9px;font-size:13px;font-weight:600;background:#fff}
.cl-modal{width:min(440px,100%);background:#fff;border-radius:16px;padding:22px;box-shadow:0 30px 80px -20px rgba(0,0,0,.35)}
.skin-claude .beta{background:#f0eee6;color:#5e5d59}
.skin-claude .box{border:1px solid #d6d2c4;background:#fff;color:#141413}
.skin-claude .box.focus{border-color:#5e5d59;box-shadow:0 0 0 3px #e9e6dc}
.skin-claude .box:empty::before{color:#8f8d86}
.cl-modal .fld:first-of-type .box:empty::before{content:"Name"}
.adv{display:block;margin-top:12px;font-size:12.5px;color:#5e5d59}
.warn-line{font-size:12px;color:#8f8d86;margin-top:8px}
.cl-chat{display:flex;flex-direction:column;height:100%;max-width:720px;margin:0 auto;padding:18px 22px 14px}
.cl-thread{flex:1;display:flex;flex-direction:column;gap:12px;overflow:hidden}
.cl-user{align-self:flex-end;max-width:80%;background:#f0eee6;padding:10px 14px;border-radius:14px;font-size:14px;color:#141413}
.cl-tools{display:grid;gap:6px}
.cl-tool{display:flex;align-items:center;gap:9px;padding:8px 12px;border:1px solid #e6e3d9;border-radius:10px;font-size:13px;color:#3d3d3a;background:#fff;width:fit-content;max-width:100%}
.cl-tool .st{color:#3f7d4b}.cl-tool .src{color:#8f8d86;font-size:12px}.cl-tool .chev{color:#8f8d86}
.cl-answer{font-family:"Source Serif 4",Georgia,serif;font-size:15.5px;line-height:1.55;color:#141413}
.cl-answer .waste{font-family:var(--f-text);background:#fff;border:1px solid #e6e3d9}
.cl-perm{border:1px solid #e6e3d9;background:#fff;border-radius:14px;padding:14px 16px;box-shadow:0 8px 24px -12px rgba(0,0,0,.18)}
.cl-perm-h{display:flex;align-items:center;gap:8px;font-size:13.5px;color:#141413;flex-wrap:wrap}
.cl-perm-args{font-size:12px;color:#5e5d59;margin-top:6px;background:#f5f4ee;padding:6px 9px;border-radius:7px}
.cl-perm-btns{display:flex;justify-content:flex-end;gap:8px;margin-top:12px;flex-wrap:wrap}
.cl-input{border:1px solid #e6e3d9;background:#fff;border-radius:18px;padding:12px 14px 10px;box-shadow:0 4px 18px -10px rgba(0,0,0,.18);margin-top:12px}
.cl-input .ph{font-size:14px;color:#8f8d86}
.cl-input .row{display:flex;align-items:center;gap:8px;margin-top:10px}
.cl-input .ib{width:28px;height:28px;display:grid;place-items:center;border:1px solid #e6e3d9;border-radius:8px;color:#5e5d59;font-size:15px}
.cl-input .model{margin-left:auto;font-size:12.5px;color:#5e5d59}
.cl-input .send{width:30px;height:30px;border-radius:9px;display:grid;place-items:center;background:#c6613f;color:#fff;font-weight:700}

/* ChatGPT */
.skin-gpt{background:#fff;color:#0d0d0d;font-family:ui-sans-serif,-apple-system,"Segoe UI",Inter,sans-serif}
.skin-gpt .win-bar{background:#f4f4f4;border-bottom:1px solid #e5e5e5;color:#5d5d5d}
.skin-gpt .win-bar .addr{background:#fff;border:1px solid #e5e5e5}
.skin-gpt .app-side{background:#f9f9f9;border-right:1px solid #ececec;color:#5d5d5d}
.skin-gpt .app-side b{color:#0d0d0d}.skin-gpt .app-side .on{background:#ececec;color:#0d0d0d;font-weight:600}
.gp-main{flex:1;padding:22px 28px;min-width:0}
.gp-main h3{font-size:18px;font-weight:600;color:#0d0d0d;font-family:inherit;letter-spacing:-.01em}
.gp-form{margin-top:14px;border:1px solid #e5e5e5;border-radius:14px;padding:16px 18px;max-width:440px}
.gp-title{font-size:14px}
.skin-gpt .beta{background:#f4f4f4;color:#5d5d5d}
.skin-gpt .box{border:1px solid #e5e5e5;background:#fff;color:#0d0d0d}
.skin-gpt .box.focus{border-color:#0d0d0d;box-shadow:0 0 0 3px #ececec}
.skin-gpt .box.sel{display:flex;justify-content:space-between}
.gp-check{display:flex;align-items:center;gap:8px;font-size:13px;margin-top:12px;font-weight:500;color:#0d0d0d}
.gp-check .cb{width:16px;height:16px;border-radius:4px;background:#0d0d0d;color:#fff;display:grid;place-items:center}
.gp-conn{display:flex;align-items:center;gap:12px;margin-top:14px;padding:12px 14px;border:1px solid #e5e5e5;border-radius:12px}
.gp-conn b{display:block;font-size:14px}.gp-conn small{font-size:12px;color:#5d5d5d}
.gp-badge{margin-left:auto;font-size:12px;font-weight:600;color:#10a37f}
.gp-chat{display:flex;flex-direction:column;height:100%;max-width:700px;margin:0 auto;padding:18px 22px 14px}
.gp-thread{flex:1;display:flex;flex-direction:column;gap:12px;overflow:hidden}
.gp-user{align-self:flex-end;max-width:78%;background:#f4f4f4;padding:10px 16px;border-radius:22px;font-size:14.5px}
.gp-tools{display:grid;gap:4px}
.gp-tool{display:flex;align-items:center;gap:8px;font-size:13px;color:#5d5d5d;flex-wrap:wrap}
.gp-tool b{color:#0d0d0d;font-weight:600}.gp-tool .mono{font-size:12px;color:#8f8f8f}
.gp-tool .st{color:#10a37f}
.gp-answer{font-size:14.5px;line-height:1.6}
.gp-answer .waste{border:1px solid #e5e5e5}
.gp-confirm{border:1px solid #e5e5e5;border-radius:16px;padding:14px 16px;font-size:13.5px}
.gp-confirm pre{background:#f9f9f9;border:1px solid #ececec;border-radius:8px;padding:8px 10px;font-size:12px;margin:8px 0 0;color:#0d0d0d}
.gp-input{display:flex;align-items:center;gap:10px;border:1px solid #e5e5e5;border-radius:999px;padding:9px 10px 9px 14px;box-shadow:0 4px 18px -10px rgba(0,0,0,.18);margin-top:12px}
.gp-input .ph{flex:1;font-size:14.5px;color:#8f8f8f}
.gp-input .ib{color:#5d5d5d;font-size:16px;display:grid;place-items:center}
.gp-input .send{width:30px;height:30px;border-radius:50%;background:#0d0d0d;color:#fff;display:grid;place-items:center;font-weight:700}

/* Cursor */
.skin-cursor{background:#181818;color:#e4e4e4;font-family:Inter,system-ui,sans-serif}
.skin-cursor .win-bar{background:#1f1f1f;border-bottom:1px solid #2b2b2b;color:#9d9d9d}
.skin-cursor .win-bar .addr{background:transparent}
.skin-cursor .app-side{background:#1b1b1b;border-right:1px solid #2b2b2b;color:#9d9d9d}
.skin-cursor .app-side b{color:#e4e4e4}.skin-cursor .app-side .on{background:#2a2a2a;color:#fff;font-weight:600}
.cu-main{flex:1;padding:20px 26px;min-width:0}
.cu-main h3{font-size:16px;font-weight:600;color:#fff;font-family:inherit}
.cu-file{margin-top:14px;border:1px solid #2b2b2b;border-radius:10px;overflow:hidden;background:#1e1e1e}
.cu-tab{font-size:12px;color:#9d9d9d;padding:7px 12px;border-bottom:1px solid #2b2b2b;background:#181818;font-family:var(--f-mono)}
.cu-code{margin:0;border:0;border-radius:0;background:transparent;color:#d4d4d4;font-size:12.5px;padding:12px 14px;line-height:1.7}
.cu-code [data-name],.cu-code [data-url]{color:#ce9178}
.cu-code .focus{outline:1px solid #3b82f6;outline-offset:2px;border-radius:2px}
.cu-file .mbtns{padding:0 12px 12px;margin-top:0}
.skin-cursor .mbtn{background:#2a2a2a;color:#e4e4e4;border-color:#3a3a3a}
.skin-cursor .mbtn.blue{background:#3b82f6;border-color:#3b82f6;color:#fff}
.cu-conn{display:flex;align-items:center;gap:10px;margin-top:14px;padding:11px 14px;border:1px solid #2b2b2b;border-radius:10px;background:#1e1e1e;font-size:13px}
.cu-conn .dot{width:8px;height:8px;border-radius:50%;background:#22c55e}
.cu-conn small{color:#9d9d9d;font-size:12px}
.cu-conn .tog{margin-left:auto;width:30px;height:17px;border-radius:999px;background:#3b82f6;position:relative}
.cu-conn .tog::after{content:"";position:absolute;right:2px;top:2px;width:13px;height:13px;border-radius:50%;background:#fff}
.cu-chat{display:flex;flex-direction:column;height:100%;padding:16px 18px 12px;max-width:760px;margin:0 auto}
.cu-thread{flex:1;display:flex;flex-direction:column;gap:10px;overflow:hidden}
.cu-user{background:#252525;border:1px solid #333;border-radius:10px;padding:10px 12px;font-size:13.5px}
.cu-tools{display:grid;gap:4px}
.cu-tool{display:flex;align-items:center;gap:8px;font-size:12.5px;color:#9d9d9d}
.cu-tool .mono{color:#e4e4e4;font-size:12px}.cu-tool .st{color:#22c55e}
.cu-answer{font-size:13.5px;line-height:1.6;color:#e4e4e4}
.cu-answer .waste{border:1px solid #2f2f2f;background:#1e1e1e}
.cu-run{display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;border:1px solid #3a3a3a;background:#1f1f1f;border-radius:10px;padding:10px 12px;font-size:13px}
.cu-run .mbtns{margin-top:0}
.cu-input{border:1px solid #333;background:#1f1f1f;border-radius:12px;padding:10px 12px;margin-top:10px}
.cu-input .ph{font-size:13.5px;color:#6f6f6f}
.cu-input .row{display:flex;align-items:center;gap:8px;margin-top:8px}
.cu-input .chip{font-size:12px;color:#9d9d9d;background:#2a2a2a;border-radius:6px;padding:3px 8px}
.cu-input .send{margin-left:auto;width:24px;height:24px;border-radius:50%;background:#e4e4e4;color:#181818;display:grid;place-items:center;font-size:12px;font-weight:700}

/* shared progress bar under the window */
.demo-foot{display:flex;align-items:center;gap:16px;margin-top:14px;padding:0 4px;font-size:12.5px;color:var(--faint)}
.steps-ind{display:flex;gap:18px;flex:1;min-width:0;justify-content:center}
.steps-ind span{display:flex;align-items:center;gap:8px;white-space:nowrap}
.steps-ind span b{font-weight:600}
.steps-ind span i{display:block;width:44px;height:3px;border-radius:3px;background:var(--surface-3);overflow:hidden;position:relative}
.steps-ind span i::after{content:"";position:absolute;inset:0;width:var(--p,0%);background:var(--brand);transition:width .3s linear}
.steps-ind span.cur{color:var(--text)}
.demo-foot button{display:inline-flex;align-items:center;gap:6px;border:1px solid var(--border);background:var(--surface);color:var(--muted);border-radius:8px;padding:5px 10px;font:inherit;font-size:12.5px;font-weight:600;cursor:pointer}
@media (max-width:700px){.app-side{display:none}.win-body{height:500px}.cl-chat,.gp-chat,.cu-chat{padding:14px}.cl-main,.gp-main,.cu-main{padding:16px}.steps-ind span i{display:none}.cl-user,.gp-user{max-width:92%}}

/* ---------- client & platform strip ---------- */
.strip{display:flex;flex-wrap:wrap;justify-content:center;gap:10px 28px;align-items:center;color:var(--faint);font-size:13px;font-weight:500}
.strip .item{display:inline-flex;align-items:center;gap:9px;color:var(--muted);font-weight:600;font-size:14px}
.strip .glyph{width:24px;height:24px;border-radius:7px;display:grid;place-items:center;font-size:11px;font-weight:700;background:var(--surface);border:1px solid var(--border);color:var(--text)}

/* ---------- bento ---------- */
.bento{display:grid;grid-template-columns:repeat(6,1fr);gap:14px}
.tile{background:var(--surface);border:1px solid var(--border);border-radius:var(--radius-lg);padding:18px;display:flex;flex-direction:column;gap:12px;min-width:0;overflow:hidden}
.tile h3{font-size:18px;letter-spacing:-.02em}
.tile p{color:var(--muted);font-size:14px}
.tile .art{margin-top:auto;border-radius:12px;background:var(--surface-2);border:1px solid var(--border);padding:12px;min-width:0}
.span-3{grid-column:span 3}.span-2{grid-column:span 2}.span-4{grid-column:span 4}
.mini-chat{display:grid;gap:8px;font-size:13px}
.mini-chat .u{justify-self:end;background:var(--brand);color:var(--brand-ink);border-radius:12px 12px 3px 12px;padding:8px 12px;max-width:85%}
.mini-chat .a{background:var(--surface);border:1px solid var(--border);border-radius:12px 12px 12px 3px;padding:8px 12px;max-width:92%}
.mini-chat .t{font-family:var(--f-mono);font-size:12px;color:var(--faint)}
.chips{display:flex;flex-wrap:wrap;gap:8px}
.chips span{display:inline-flex;align-items:center;gap:7px;padding:6px 11px;border-radius:999px;border:1px solid var(--border);background:var(--surface);font-size:12.5px;font-weight:600}
.spark{width:100%;height:84px;display:block}
.spark .area{fill:color-mix(in srgb,var(--warm) 18%,transparent)}
.spark .line{fill:none;stroke:var(--warm);stroke-width:2}
.spark .base{fill:none;stroke:var(--border-strong);stroke-width:1;stroke-dasharray:3 4}
.spark .dot{fill:var(--warm)}
.spark text{fill:var(--faint);font:500 12px var(--f-text)}
.log{font-family:var(--f-mono);font-size:12px;display:grid}
.log div{display:grid;grid-template-columns:44px minmax(0,1fr) auto;gap:10px;align-items:center;padding:7px 0;border-bottom:1px dashed var(--border)}
.log div:last-child{border-bottom:0}
.log .tn{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--text)}
@media (max-width:900px){.bento{grid-template-columns:1fr 1fr}.span-3,.span-2,.span-4{grid-column:span 2}}
@media (max-width:560px){.bento{grid-template-columns:1fr}.span-3,.span-2,.span-4{grid-column:span 1}}

/* ---------- quickstart ---------- */
.qs{max-width:860px;margin:0 auto}
.qs-tabs{display:flex;justify-content:center;flex-wrap:wrap;gap:6px;margin-bottom:22px}
.qs-tabs button{display:inline-flex;align-items:center;gap:7px;border:1px solid var(--border);background:var(--surface);color:var(--muted);border-radius:999px;padding:8px 15px;font:inherit;font-size:13.5px;font-weight:600;cursor:pointer}
.qs-tabs button[aria-selected=true]{border-color:var(--brand);color:var(--brand-text);background:var(--brand-soft)}
.qs-card{padding:22px}
.qs-card h3{font-size:19px;margin:6px 0 18px}
.qs-steps{list-style:none;margin:0;padding:0;display:grid}
.qs-steps li{display:grid;grid-template-columns:30px 1fr;gap:12px;padding:10px 0;border-top:1px solid var(--border)}
.qs-steps li:first-child{border-top:0;padding-top:0}
.qs-steps .n{width:26px;height:26px;border-radius:50%;display:grid;place-items:center;font-size:12.5px;font-weight:700;border:1px solid var(--border-strong);color:var(--text)}
.qs-steps b{display:block;font-size:14.5px}.qs-steps span{color:var(--muted);font-size:14px}
.try{display:flex;align-items:center;gap:12px;margin-top:20px;padding:12px 14px;border-radius:12px;background:var(--surface-2);border:1px solid var(--border);font-family:var(--f-mono);font-size:13px;min-width:0}
.try .lbl{font-family:var(--f-text);font-size:12px;font-weight:700;letter-spacing:.08em;text-transform:uppercase;color:var(--faint);flex:none}
.try code{background:none;border:0;padding:0;overflow-x:auto;white-space:nowrap;flex:1;min-width:0}

/* ---------- process ---------- */
.process{display:grid;grid-template-columns:repeat(3,1fr);gap:0;border:1px solid var(--border);border-radius:var(--radius-lg);background:var(--surface);overflow:hidden}
.process>div{padding:22px;border-left:1px solid var(--border)}
.process>div:first-child{border-left:0}
.process .k{font-family:var(--f-mono);font-size:12px;color:var(--brand);font-weight:500}
.process h3{font-size:18px;margin:10px 0 8px}
.process p{color:var(--muted);font-size:14px}
@media (max-width:860px){.process{grid-template-columns:1fr}.process>div{border-left:0;border-top:1px solid var(--border)}.process>div:first-child{border-top:0}}

/* ---------- split / trace ---------- */
.split{display:grid;grid-template-columns:1fr 1.1fr;gap:40px;align-items:center}
.split h2{font-size:clamp(24px,2.6vw,32px);letter-spacing:-.025em;margin:12px 0 14px}
.checks{display:grid;gap:10px;margin-top:22px;font-size:14px}
.checks div{display:flex;gap:10px;align-items:flex-start}.checks .i{color:var(--brand);margin-top:3px}
.trace{overflow:hidden}
.trace .row{display:grid;grid-template-columns:54px minmax(0,1fr) 78px 62px;gap:12px;padding:11px 18px;border-bottom:1px solid var(--border);align-items:center;font-size:13px}
.trace .row:last-child{border-bottom:0}
.trace .row.h{font-size:12px;font-weight:600;text-transform:uppercase;letter-spacing:.06em;color:var(--faint);background:var(--surface-2)}
.trace .tool{font-family:var(--f-mono);font-size:12px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.trace .num{font-family:var(--f-mono);font-size:12px;color:var(--muted);text-align:right}
.trace .detail{padding:16px 18px;background:var(--code);border-top:1px solid var(--border);font-family:var(--f-mono);font-size:12px;color:var(--muted);line-height:1.7}
.trace .detail b{color:var(--brand);font-weight:500}
@media (max-width:900px){.split{grid-template-columns:1fr;gap:36px}}
@media (max-width:520px){.trace .row{grid-template-columns:44px minmax(0,1fr) 64px}.trace .row>:nth-child(4){display:none}}

/* ---------- guarantees ---------- */
.guarantees{display:grid;grid-template-columns:repeat(4,1fr);gap:14px}
.guarantees>div{padding:18px;border-radius:var(--radius);background:var(--surface);border:1px solid var(--border)}
.guarantees h3{font-size:15px;margin:14px 0 6px;font-family:var(--f-text);font-weight:600;letter-spacing:-.01em}
.guarantees p{color:var(--muted);font-size:14px}
@media (max-width:980px){.guarantees{grid-template-columns:1fr 1fr}}
@media (max-width:560px){.guarantees{grid-template-columns:1fr}}

/* ---------- closing band ---------- */
.band{background:var(--ink);color:var(--ink-text);border-radius:20px;padding:40px 24px;text-align:center;position:relative;overflow:hidden}
.band::before{content:"";position:absolute;inset:0;background:radial-gradient(50% 80% at 85% 0%,var(--glow-band-1),transparent 70%),radial-gradient(40% 70% at 10% 100%,var(--glow-band-2),transparent 70%);pointer-events:none}
.band>*{position:relative}
.band h2{font-size:clamp(24px,3vw,36px);letter-spacing:-.03em;max-width:22ch;margin:0 auto 12px}
.band p{color:var(--ink-muted);font-size:15.5px;margin-bottom:24px}
.band .btn-ghost{background:transparent;color:var(--ink-text);border-color:color-mix(in srgb,var(--ink-text) 25%,transparent);box-shadow:none}
.band .btn-ghost:hover{background:color-mix(in srgb,var(--ink-text) 8%,transparent)}
.band .btn-light{background:var(--ink-text);color:var(--ink)}.band .btn-light:hover{background:color-mix(in srgb,var(--ink-text) 88%,var(--ink))}

/* ---------- FAQ ---------- */
.faq{max-width:780px;margin:0 auto;border-top:1px solid var(--border)}
.faq details{border-bottom:1px solid var(--border);padding:14px 4px}
.faq summary{cursor:pointer;font-weight:600;font-size:15.5px;list-style:none;display:flex;justify-content:space-between;gap:16px;font-family:var(--f-display);letter-spacing:-.01em}
.faq summary::-webkit-details-marker{display:none}
.faq summary::after{content:"+";color:var(--faint);font-size:22px;line-height:1;font-weight:400;transition:transform .2s}
.faq details[open] summary::after{transform:rotate(45deg)}
.faq details p{margin-top:10px;color:var(--muted);max-width:68ch}

/* ---------- footer ---------- */
.site-footer{padding-block:36px 22px;margin-top:24px;border-top:1px solid var(--border)}
.footer-grid{display:grid;grid-template-columns:1.8fr 1fr 1fr 1fr;gap:32px}
.footer-grid b{display:block;color:var(--text);font-size:13px;margin-bottom:12px;font-weight:600}
.footer-grid a:not(.brand){display:block;color:var(--muted);padding:4px 0;font-size:14px}
.footer-base{display:flex;justify-content:space-between;gap:12px;flex-wrap:wrap;margin-top:28px;padding-top:16px;border-top:1px solid var(--border);color:var(--faint);font-size:13px}
@media (max-width:760px){.footer-grid{grid-template-columns:1fr 1fr}}

/* ---------- pricing ---------- */
.page-hero{position:relative;overflow:hidden;text-align:center;padding-block:44px 4px}
.page-hero::before{content:"";position:absolute;inset:-40% -10% auto;height:640px;pointer-events:none;background:radial-gradient(40% 50% at 30% 40%,var(--glow-1),transparent 70%),radial-gradient(35% 45% at 75% 30%,var(--glow-2),transparent 70%)}
.page-hero>*{position:relative}
.page-hero h1{font-size:clamp(30px,4vw,46px);letter-spacing:-.035em;line-height:1.08;margin:14px auto;max-width:20ch}
.page-hero p{color:var(--muted);font-size:15.5px;max-width:580px;margin:0 auto}
.toggle{display:inline-flex;padding:4px;border-radius:999px;background:var(--surface);border:1px solid var(--border);gap:2px;box-shadow:var(--shadow-sm)}
.toggle button{border:0;background:none;padding:8px 18px;border-radius:999px;font:inherit;font-weight:600;font-size:14px;color:var(--muted);cursor:pointer}
.toggle button[aria-pressed=true]{background:var(--text);color:var(--bg)}
.save{font-size:12px;font-weight:700;color:var(--ok);background:var(--ok-soft);padding:2px 7px;border-radius:999px;margin-left:6px}
.toggle button[aria-pressed=true] .save{background:color-mix(in srgb,var(--bg) 20%,transparent);color:inherit}
.plans{display:grid;grid-template-columns:repeat(4,1fr);gap:14px;margin-top:28px;align-items:stretch}
.plan{padding:22px 20px;display:flex;flex-direction:column;position:relative;border-radius:var(--radius-lg)}
.plan.hl{border:1.5px solid var(--brand);box-shadow:var(--shadow-lg)}
.plan .ribbon{position:absolute;top:-12px;left:50%;transform:translateX(-50%);background:var(--brand);color:var(--brand-ink);font-size:12px;font-weight:700;padding:4px 12px;border-radius:999px;white-space:nowrap}
.plan h3{font-size:18px}.plan .tl{color:var(--muted);font-size:13.5px;min-height:42px;margin-top:6px}
.price{margin:20px 0 4px;display:flex;align-items:baseline;gap:6px}.price .amt{font-family:var(--f-display);font-size:38px;font-weight:600;letter-spacing:-.045em;font-variant-numeric:tabular-nums}
.price-note{font-size:12.5px;color:var(--faint);min-height:18px}
.plan ul{list-style:none;padding:0;margin:16px 0 20px;display:grid;gap:8px;font-size:14px;flex:1;border-top:1px solid var(--border);padding-top:16px}
.plan li{display:flex;gap:9px;align-items:flex-start}.plan li .i{color:var(--brand);margin-top:3px}
.compare td,.compare th{text-align:center}.compare td:first-child,.compare th:first-child{text-align:left}
.compare td:first-child{color:var(--muted)}
.enterprise{display:flex;justify-content:space-between;align-items:center;gap:20px;padding:18px 22px;margin-top:16px;flex-wrap:wrap;border-radius:var(--radius-lg)}
@media (max-width:1040px){.plans{grid-template-columns:1fr 1fr;row-gap:28px}}
@media (max-width:600px){.plans{grid-template-columns:1fr}}

/* ---------- docs / legal ---------- */
.doc{display:grid;grid-template-columns:210px minmax(0,1fr);gap:40px;padding-block:32px 48px}
.doc-nav{position:sticky;top:calc(env(safe-area-inset-top,0px) + 84px);align-self:start;display:grid;gap:2px;font-size:14px}
.doc-nav .h{font-size:12px;font-weight:600;letter-spacing:.08em;text-transform:uppercase;color:var(--faint);padding:0 10px 8px}
.doc-nav a{color:var(--muted);padding:6px 10px;border-radius:8px}.doc-nav a:hover{background:var(--surface-2);text-decoration:none;color:var(--text)}
.prose{max-width:740px;min-width:0}.prose h1{font-size:clamp(28px,3vw,34px);letter-spacing:-.03em;margin-bottom:12px}
.prose h2{font-size:21px;margin:32px 0 10px;scroll-margin-top:90px;letter-spacing:-.025em}
.prose h3{font-size:17px;margin:28px 0 8px}.prose p,.prose li{color:var(--muted);line-height:1.75}.prose p{margin:12px 0}
.prose ul,.prose ol{padding-left:22px}.prose li+li{margin-top:4px}.prose b,.prose strong{color:var(--text)}
.prose .updated{font-size:13px;color:var(--faint)}
.tool-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(250px,1fr));gap:6px 18px;font-size:12.5px;margin-top:12px}
.tool-grid code{background:none;border:0;padding:0}
@media (max-width:860px){.doc{grid-template-columns:1fr;gap:24px}.doc-nav{position:static;display:flex;flex-wrap:wrap}.doc-nav .h{display:none}}

/* ---------- auth ---------- */
.auth-wrap{min-height:calc(100vh - 59px);display:grid;place-items:center;padding:32px 16px;position:relative;overflow:hidden}
.auth-wrap::before{content:"";position:absolute;inset:0;pointer-events:none;background:radial-gradient(35% 40% at 30% 30%,var(--glow-1),transparent 70%),radial-gradient(30% 35% at 75% 70%,var(--glow-2),transparent 70%)}
.auth-card{width:100%;max-width:400px;padding:28px;position:relative;box-shadow:var(--shadow-lg);border-radius:var(--radius-lg)}
.auth-card h1{font-size:23px;margin:18px 0 6px;letter-spacing:-.025em}
.auth-points{margin:26px 0 0;padding:18px 0 0;border-top:1px solid var(--border);display:grid;gap:8px;font-size:13px;color:var(--muted)}
.auth-points span{display:flex;gap:8px;align-items:center}.auth-points .i{color:var(--ok)}
.consent ul{padding-left:20px;color:var(--muted);font-size:14px;display:grid;gap:6px;margin:16px 0}

/* ---------- sign-in ---------- */
.social{display:grid;gap:8px;margin-top:18px}
.social-btn{justify-content:center;gap:10px;padding:10px 14px;font-weight:600}
.social-btn .brand-ico{flex:none}
.or{display:flex;align-items:center;gap:12px;margin:16px 0 2px;color:var(--faint);font-size:12px;text-transform:uppercase;letter-spacing:.08em}
.or::before,.or::after{content:"";flex:1;height:1px;background:var(--border)}
label .label-link{float:right;font-weight:500;font-size:12.5px}
.pw{position:relative}
.pw .input{padding-right:74px}
.pw-toggle{position:absolute;right:6px;top:50%;transform:translateY(-50%);display:inline-flex;align-items:center;gap:5px;border:0;background:none;color:var(--muted);font:inherit;font-size:12.5px;font-weight:600;cursor:pointer;padding:6px 8px;border-radius:7px}
.pw-toggle:hover{background:var(--surface-2)}.pw-toggle .i{display:none}
.method{display:flex;align-items:center;gap:12px;min-width:0}
.method>span{display:grid;min-width:0}
a.avatar{text-decoration:none;overflow:hidden}a.avatar img{width:100%;height:100%;object-fit:cover}

/* ---------- app (dashboard) ---------- */
.page-head{padding-block:22px 2px;display:flex;justify-content:space-between;align-items:flex-end;gap:16px;flex-wrap:wrap}
.page-head h1{font-size:24px;margin-bottom:2px;letter-spacing:-.025em}
.progress{display:grid;grid-template-columns:repeat(3,1fr);gap:10px;margin:14px 0}
.pstep{display:flex;align-items:center;gap:10px;padding:9px 12px;border-radius:10px;background:var(--surface);border:1px solid var(--border)}
.pstep .dot{width:24px;height:24px;border-radius:50%;display:grid;place-items:center;font-weight:700;font-size:13px;background:var(--surface-2);color:var(--muted);flex:none}
.pstep.done .dot{background:var(--ok);color:var(--bg)}
.pstep.current{border-color:var(--brand);box-shadow:0 0 0 3px var(--brand-soft)}
.pstep.current .dot{background:var(--brand);color:var(--brand-ink)}
.pstep b{display:block;font-size:14px}.pstep span{font-size:12px;color:var(--muted)}
.dash{display:grid;grid-template-columns:minmax(0,1fr) 320px;gap:16px;padding-bottom:40px;align-items:start}
.dash .col{display:grid;gap:16px;grid-template-columns:minmax(0,1fr)}
.dash>*,.dash .col>*{min-width:0}
@media (max-width:960px){.dash{grid-template-columns:minmax(0,1fr)!important}.progress{grid-template-columns:1fr}}
@media (max-width:560px){.card-body,.card-pad{padding:14px}.card-head{padding:11px 14px}.stats{grid-template-columns:1fr 1fr}.page-head h1{font-size:24px}.auth-card{padding:26px}}
.connect-empty{text-align:center;padding:22px 20px}
.connect-empty .icon-tile{width:42px;height:42px;border-radius:12px;margin:0 auto 12px}
.connect-empty h3{font-size:18px;margin-bottom:8px}
.connect-empty p{max-width:460px;margin:0 auto 16px}
.meta-line{display:flex;flex-wrap:wrap;gap:6px 18px;font-size:14px;color:var(--muted);margin-bottom:12px}
.meta-line b{color:var(--text);font-weight:600}
.actions{display:flex;gap:8px;flex-wrap:wrap}
.copy-field{display:flex;align-items:center;gap:8px;padding:6px 6px 6px 14px;border:1px solid var(--border);border-radius:12px;background:var(--code)}
.copy-field input{flex:1;min-width:0;border:0;background:transparent;color:var(--text);font:13px var(--f-mono);outline:none}
.secret{filter:blur(4px);transition:filter .15s}body.show-secrets .secret{filter:none}
.note{display:flex;gap:10px;align-items:flex-start;padding:9px 12px;border-radius:9px;background:var(--warn-soft);color:var(--warn);font-size:13px;margin-top:12px}
.tabs{display:flex;gap:4px;border-bottom:1px solid var(--border);margin-top:16px;overflow-x:auto}
.tab{background:none;border:0;border-bottom:2px solid transparent;padding:8px 12px;font:inherit;font-size:14px;font-weight:600;color:var(--muted);cursor:pointer;white-space:nowrap}
.tab[aria-selected=true]{color:var(--brand-text);border-bottom-color:var(--brand)}
.panel{padding-top:12px;font-size:14px}.panel[hidden]{display:none}
.panel ol{margin:0;padding-left:20px;display:grid;gap:6px}
.stats{display:grid;grid-template-columns:repeat(3,1fr);gap:10px}
.stat{padding:11px 13px;border-radius:10px;background:var(--surface);border:1px solid var(--border)}
.card .stat{background:var(--surface-2);border:0}
.stat .v{font-family:var(--f-display);font-size:22px;font-weight:600;letter-spacing:-.03em;font-variant-numeric:tabular-nums}.stat .l{font-size:12px;color:var(--muted);font-weight:500}
.bars{display:flex;align-items:flex-end;gap:5px;height:84px;margin-top:16px;padding:0 2px}
.bars div{flex:1;background:var(--brand);border-radius:5px 5px 2px 2px;min-height:3px;opacity:.85;transition:opacity .15s}
.bars div:hover{opacity:1}
.bars div.zero{background:var(--border);opacity:1}
.bars-axis{display:flex;justify-content:space-between;font-size:12px;color:var(--faint);margin-top:6px}
.prompt{display:flex;align-items:center;justify-content:space-between;gap:10px;width:100%;text-align:left;padding:8px 11px;border-radius:10px;border:1px solid var(--border);background:var(--surface);color:var(--text);font:inherit;font-size:13.5px;cursor:pointer}
.prompt:hover{border-color:var(--brand);background:var(--brand-soft)}
.prompt .i{color:var(--faint)}
.list{display:grid;gap:6px}
.kv{display:grid;gap:10px;font-size:13.5px}
.kv div{display:flex;gap:10px;align-items:flex-start}.kv .i{color:var(--brand);margin-top:2px}
.empty{padding:20px;text-align:center;color:var(--muted);font-size:14px}
.meter{height:8px;border-radius:999px;background:var(--surface-2);overflow:hidden;margin-top:10px}
.meter div{height:100%;background:var(--brand);border-radius:999px}.meter.warn div{background:var(--warn)}.meter.full div{background:var(--danger)}
.filters{display:flex;gap:8px;flex-wrap:wrap;align-items:center}
.filters .input{width:auto;padding:8px 11px;font-size:13px}
.pager{display:flex;gap:8px;justify-content:flex-end;align-items:center;padding:10px 16px;border-top:1px solid var(--border);flex-wrap:wrap}
tr.clickable{cursor:pointer}tr.clickable:hover td{background:var(--surface-2)}
.json{max-height:520px;overflow:auto;white-space:pre}
.upstream{display:grid;gap:8px}.upstream .u{border:1px solid var(--border);border-radius:10px;padding:10px 12px;font-size:12.5px;overflow-x:auto}
.upstream .u .m{font-weight:700;color:var(--brand);margin-right:8px}

/* ---------- serif headings ---------- */
.hero h1,.page-hero h1,.section-head h2,.split h2,.band h2,.tile h3,.process h3,.qs-card h3,.prose h1,.prose h2,.prose h3,
.page-head h1,.auth-card h1,.plan h3,.dialog h4,.connect-empty h3,.guarantees h3{font-weight:500;letter-spacing:-.012em}
.price .amt,.stat .v{font-weight:500;letter-spacing:-.02em}
.brand{font-family:var(--f-text);font-weight:700;letter-spacing:-.03em}
.faq summary{font-family:var(--f-text);font-weight:600;letter-spacing:-.005em}
.card-head h2,.card-pad h2{font-family:var(--f-text);font-weight:600;letter-spacing:-.01em}
.hero h1 .warm{font-style:italic}
.toggle button[aria-pressed=true]{background:var(--text);color:var(--bg)}
.btn-dark{background:var(--text);color:var(--bg)}


/* ---------- admin ---------- */
.admin-tabs{display:flex;gap:2px;border-bottom:1px solid var(--border);margin:12px 0 16px;overflow-x:auto;scrollbar-width:none}
.admin-tabs::-webkit-scrollbar{display:none}
.admin-tabs a{padding:8px 12px;font-size:14px;font-weight:600;color:var(--muted);border-bottom:2px solid transparent;white-space:nowrap}
.admin-tabs a:hover{color:var(--text);text-decoration:none}
.admin-tabs a.on{color:var(--brand-text);border-bottom-color:var(--brand)}
.kpis{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:10px;margin-bottom:16px}
.kpis.small-kpis{grid-template-columns:repeat(auto-fit,minmax(170px,1fr))}
.kpi{padding:12px 14px;border-radius:12px;background:var(--surface);border:1px solid var(--border);min-width:0}
.kpi .l{font-size:12px;font-weight:600;color:var(--muted)}
.kpi .v{font-family:var(--f-display);font-size:22px;font-weight:500;letter-spacing:-.02em;margin-top:2px;font-variant-numeric:tabular-nums;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.kpi .h{font-size:12px;color:var(--faint);margin-top:2px}
.kpi.warn{border-color:color-mix(in srgb,var(--warn) 45%,var(--border));background:var(--warn-soft)}
.kpi.warn .v{color:var(--warn)}
.admin-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:16px;margin-bottom:16px}
.admin-grid.three{grid-template-columns:repeat(3,minmax(0,1fr))}
.admin-grid>*{min-width:0}
.chart{display:block;width:100%}
.chart .grid{stroke:var(--border);stroke-width:1;stroke-dasharray:3 4;vector-effect:non-scaling-stroke}
.chart .s-ok{fill:color-mix(in srgb,var(--ok) 80%,var(--bg))}.chart .s-err{fill:var(--danger)}.chart .s-warn{fill:var(--warn)}.chart .s-brand{fill:var(--brand)}
.chart-axis{display:flex;justify-content:space-between;font-size:12px;color:var(--faint);margin-top:6px}
.legend{display:flex;gap:14px;font-size:12px;color:var(--muted);margin-top:6px}
.legend i{display:inline-block;width:9px;height:9px;border-radius:3px;margin-right:6px;vertical-align:-1px}
.legend i.s-ok{background:color-mix(in srgb,var(--ok) 80%,var(--bg))}.legend i.s-err{background:var(--danger)}.legend i.s-warn{background:var(--warn)}.legend i.s-brand{background:var(--brand)}
.hbar{margin-bottom:9px}.hbar:last-child{margin-bottom:0}
.hbar .hl{display:flex;justify-content:space-between;gap:8px;font-size:13px;margin-bottom:3px}
.hbar .hl span:first-child{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;min-width:0}
.hbar .ht{height:6px;border-radius:99px;background:var(--surface-2);overflow:hidden}.hbar .ht div{height:100%;background:var(--brand);border-radius:99px}
.row-item{display:flex;justify-content:space-between;align-items:center;gap:10px;padding:7px 0;border-bottom:1px solid var(--border)}
.row-item:last-child{border-bottom:0}
.link-row{color:var(--text)}.link-row:hover{text-decoration:none;background:var(--surface-2)}
.ell{max-width:240px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
td.ell,div.ell{max-width:260px}
.hours{display:flex;align-items:flex-end;gap:2px;height:84px}
.hours div{flex:1;background:var(--brand);border-radius:3px 3px 1px 1px;opacity:.85}.hours div.zero{background:var(--border);opacity:1}
.admin-table td{white-space:nowrap}.admin-table td.ell{white-space:nowrap}
.act-body{display:grid;gap:14px}
.act-group{display:grid;gap:8px}.act-group>b{font-size:12px;text-transform:uppercase;letter-spacing:.06em;color:var(--faint)}
.act-group+.act-group{padding-top:12px;border-top:1px solid var(--border)}
.act-grid{display:grid;grid-template-columns:1fr 1fr;gap:6px}
.act-grid .input,.act-inline .input{padding:7px 10px;font-size:13px}
.act-inline{display:flex;gap:6px}.act-inline .input{flex:1;min-width:0}
.act-form{display:inline}
.danger-zone>b{color:var(--danger)}
@media (max-width:1000px){.kpi .v{white-space:normal;font-size:19px}.kpis{grid-template-columns:repeat(2,minmax(0,1fr))}.admin-grid,.admin-grid.three{grid-template-columns:minmax(0,1fr)}}

@media (prefers-reduced-motion:reduce){*,*::before,*::after{animation-duration:.01ms!important;animation-iteration-count:1!important;transition-duration:.01ms!important;scroll-behavior:auto!important}}
`;
