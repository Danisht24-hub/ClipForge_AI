"""V1.9 local Studio design system. Presentation only: no network or state changes."""

# Appended after the existing page-specific styles. Preserve all DOM hooks,
# input names, action URLs, accessibility labels and existing JavaScript.
STUDIO_CSS = r'''
:root{color-scheme:light;--cf-bg:#f2f5fa;--cf-card:#fff;--cf-line:#dce3ed;--cf-text:#14223b;--cf-muted:#46566e;--cf-yellow:#c5f4e1;--cf-blue:#284c9f;--cf-green:#137452;--cf-red:#a1283a;--cf-soft:#f3f6fb;--cf-navy:#101b32;--cf-accent:#315acb}
html{background:var(--cf-bg);scroll-behavior:auto;scroll-padding-top:96px}
body{font:15px/1.6 system-ui,-apple-system,"Segoe UI",sans-serif!important;max-width:1560px!important;padding:clamp(14px,2.5vw,36px)!important}
h1{font-size:clamp(26px,3vw,40px)!important;font-weight:750;letter-spacing:-.045em}h2{font-weight:720}h3{font-weight:680}
section{border-radius:16px!important;box-shadow:0 3px 12px #14223b09;scroll-margin-top:96px}
.cf-hero{background:linear-gradient(120deg,#101b32,#233c68);border:1px solid #243b65;border-bottom:4px solid #80e7be;box-shadow:0 10px 30px #14223b20;border-radius:18px;margin-bottom:16px}.cf-hero p{color:#d6e4f5!important}.cf-hero .eyebrow{color:#98ebcc!important}
.cf-nav{background:#101b32;border:1px solid #223554;border-radius:13px;gap:5px;padding:10px 13px;box-shadow:0 6px 18px #101b3220}.cf-nav a{padding:9px 12px;font-weight:650;color:#e1eafa!important}.cf-nav a:hover,.cf-nav a[aria-current=page]{background:#c5f4e1;color:#102b25!important}.cf-profile{color:#a0ebcd!important;letter-spacing:.02em}.cf-nav a:focus-visible{outline-color:#a0ebcd}
button,.cf-button{background:#315acb!important;border-color:#315acb!important;color:#fff!important;border-radius:9px;min-height:42px;font-weight:650}button:hover,.cf-button:hover{background:#2548ad!important;border-color:#2548ad!important;box-shadow:0 4px 10px #315acb25}button:disabled{opacity:.55}
.refresh,.chip,.cf-details-toggle{background:#f3f6fb!important;color:#284c9f!important;border-color:#cbd6e9!important}.refresh:hover,.chip:hover,.cf-details-toggle:hover{background:#e4ecfa!important}
form:has(input[name=action][value=start]) button,form:has(input[name=action][value=start_all]) button,form:has(input[name=action][value=resume]) button{background:#137452!important;border-color:#137452!important;color:#fff!important}
form:has(input[name=action][value=stop]) button,form:has(input[name=action][value=stop_all]) button,form:has(input[name=action][value=emergency_stop]) button,form:has(input[name=action][value=delete]) button{background:#fff!important;border-color:#d69aa3!important;color:#a1283a!important}
input,select,textarea{border-color:#b9c6d9!important;background:#fff!important}input::placeholder,textarea::placeholder{color:#607088}a:focus-visible,button:focus-visible,input:focus-visible,select:focus-visible,textarea:focus-visible,summary:focus-visible{outline:3px solid #315acb;outline-offset:3px}
th{background:#e9eff8!important;color:#334965!important;letter-spacing:.045em}tbody tr:nth-child(even){background:#f5f8fc}tbody tr:hover{background:#eaf1fd}.counts div,.cf-metrics span{background:#f3f6fb!important;border-color:#dce3ed;border-radius:10px}.counts strong,.cf-metrics strong{color:#284c9f!important;font-variant-numeric:tabular-nums}
.cf-master-grid{grid-template-columns:repeat(auto-fit,minmax(min(100%,420px),1fr));gap:20px}.cf-master-grid section{border-top:3px solid #315acb!important}.cf-master-grid section[data-lifecycle]{border-top-color:#8a96a8!important}.cf-channel-heading{padding-bottom:12px;border-bottom:1px solid var(--cf-line)}.cf-channel-name{overflow-wrap:anywhere}.cf-oauth,.cf-cal-wrap,.cf-channel-details,.cf-music-grid article{background:#f3f6fb;border-color:#dce3ed}.cf-oauth[data-state=verified]{background:#e1f5eb;border-color:#a2d5bb;color:#137452!important}.cf-oauth[data-state=mismatch],.cf-oauth[data-state=unverified],.cf-oauth[data-state=changed]{background:#fff0f0;color:#a1283a!important}.cf-live{background:#e8edf5;color:#45556c}.cf-live[data-state=running]{background:#e1f5eb;color:#137452}.cf-cal span{color:#46566e}.cf-upload{color:#76500c}.cf-yt-schedule{font-variant-numeric:tabular-nums}.cf-yt-number{color:#284c9f!important}.cf-notice:not(:empty){background:#fff4d9;color:#694500!important;border-color:#ddbd75}.note,#message,#caption-status{color:#76500c!important}
#cf-action-result:not(:empty){padding:12px 16px;border-radius:10px;background:#e8effb;border:1px solid #c6d5ee;color:#203d75!important}#cf-action-toast{border-radius:12px;background:#fff;color:#14223b;box-shadow:0 8px 35px #14223b33}#cf-action-toast button{min-height:32px}
.cf-master-nav .cf-profile{margin-right:auto}.cf-master-nav a:first-of-type{border:0}.cf-workspace-banner{margin:0 0 14px;padding:10px 14px;border:1px solid #cbd6e9;border-radius:10px;background:#fff;font-size:13px}.cf-master-grid:empty::after{content:'No active channel cards yet. Use Add channel to create your first profile.';padding:22px;border:1px dashed #aabbd4;border-radius:14px;color:#46566e;background:#fff}.cf-hero{scroll-margin-top:96px}#cf-channels,#cf-source-transfer,#cf-add-channel{scroll-margin-top:96px}
video,canvas{background:#101b32;max-width:100%}.range{background:#dce3ed!important}#selected-range{background:#80e7be!important}#layout-diagram{background:#e8eef7!important;color:#14223b!important;border-color:#aebdd0!important}
@media(max-width:760px){.cf-nav{position:relative;flex-wrap:wrap;padding:9px;gap:4px}.cf-nav a{padding:8px;font-size:12px}.cf-master-nav .cf-profile{flex-basis:100%}.cf-master-grid{grid-template-columns:minmax(0,1fr)}.cf-hero{padding:20px}.cf-tools{gap:8px}.cf-tools button{width:100%}.cf-tools form{flex:1 1 140px}.cf-master-grid section{min-width:0}html{scroll-padding-top:12px}section,#cf-channels,#cf-source-transfer,#cf-add-channel{scroll-margin-top:12px}}
@media(prefers-reduced-motion:reduce){*,*::before,*::after{transition:none!important;animation:none!important}}
'''

AUTH_CSS = r'''
:root{color-scheme:light}*{box-sizing:border-box}html{min-height:100%;background:#101b32}body{font:15px/1.6 system-ui,-apple-system,"Segoe UI",sans-serif!important;color:#14223b!important;background:transparent!important;max-width:720px!important;padding:24px!important;margin:clamp(24px,5vh,70px) auto!important}section{background:#fff!important;border:1px solid #dce3ed!important;border-radius:20px!important;box-shadow:0 20px 70px #0004;padding:clamp(22px,5vw,40px)!important}h1{font-size:clamp(27px,4vw,36px);line-height:1.2;letter-spacing:-.04em;color:#14223b;margin:6px 0 12px}h2{font-size:20px;color:#284c9f}p,small,label{color:#46566e!important}label{display:block;font-weight:650;margin:14px 0!important}input:not([type=checkbox]):not([type=hidden]){display:block;width:100%!important;border:1px solid #aebdd0!important;border-radius:9px!important;background:#f7f9fc!important;color:#14223b!important;padding:11px 13px!important;font:inherit!important;margin:6px 0!important;min-height:46px}input[type=checkbox]{accent-color:#315acb}button{background:#315acb!important;color:#fff!important;border:0!important;border-radius:9px!important;padding:12px 18px!important;font:inherit!important;font-weight:700!important;min-height:46px;cursor:pointer;width:100%}button:hover{background:#2548ad!important}a{color:#284c9f!important}button:focus-visible,input:focus-visible,a:focus-visible{outline:3px solid #315acb;outline-offset:3px}p[role=status]:not(:empty){color:#a1283a!important;background:#fff0f0;border:1px solid #e6b7bf;border-radius:9px;padding:10px 12px}code{overflow-wrap:anywhere}.cf-auth-brand{font-size:12px;letter-spacing:.12em;font-weight:800;color:#284c9f!important;margin:0}.cf-auth-footer{border-top:1px solid #dce3ed;padding-top:12px;font-size:12px;color:#46566e!important;margin-top:20px}small{display:block}@media(max-width:480px){body{margin:8px auto!important;padding:12px!important}section{padding:20px!important}}
'''

MASTER_NAV = ('<nav class="cf-nav cf-master-nav" aria-label="Master control navigation">'
              '<span class="cf-profile">CLIPFORGE / STUDIO</span>'
              '<a href="#cf-channels">Channels</a><a href="#cf-source-transfer">Transfer sources</a>'
              '<a href="#cf-add-channel">Add channel</a></nav>')


def master_page(markup):
    # Direct-child sections and the existing grid must stay in place for
    # asynchronous action updates and scroll restoration.
    return markup.replace('<body>', '<body>'+MASTER_NAV, 1).replace(
        '<div class="cf-master-grid">', '<div id="cf-channels" class="cf-master-grid">', 1).replace(
        '<section><h2>Add an independent channel', '<section id="cf-add-channel"><h2>Add an independent channel', 1)


def auth_page(markup):
    # Pure static additions. Never read, transform or duplicate form fields.
    if '<body><section>' not in markup:
        return markup
    return markup.replace('<body><section>', '<body><style>'+AUTH_CSS+'</style><section><p class="cf-auth-brand">CLIPFORGE / STUDIO</p>', 1).replace(
        '</section></body></html>', '<p class="cf-auth-footer">Local workspace · No cloud password required · v1.9</p></section></body></html>', 1)
