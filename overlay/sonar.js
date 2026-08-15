/* overlay/sonar.js — Sonar's shadow-DOM overlay (Draft card · Playbook · Activity).
 *
 * The entire UI mounts inside host.attachShadow({mode:'open'}). All styling is
 * injected as a <style> element inside the shadow root (NOT a <link> and never
 * a page stylesheet), so LinkedIn's CSS cannot destroy the panel and the
 * panel's CSS cannot leak into LinkedIn. The token block from tokens.css is
 * duplicated under `:host` (see SONAR_CSS below, sourced from overlay/sonar.css)
 * so the CSS variables resolve inside the shadow tree.
 *
 * JS → Python bridge: user actions are pushed onto window.__sonar_q as plain
 * JSON objects; Python polls and drains the queue (~200ms).
 * Python → JS: SonarOverlay.update(state) / showDraft(draft) / clear().
 *
 * Loads as a plain script — no ES modules, no fetch, no CDN.
 */
(function (global) {
  'use strict';

  /* The stylesheet injected into the shadow root. It is the verbatim contents
   * of overlay/sonar.css (kept on disk for the live surface); shipping it here
   * lets the whole module load as one plain <script> with no fetch. */
    var SONAR_CSS_FULL = ":host{--color-bg:#0a1128;--color-surface:#131c33;--color-border:#24314f;--color-accent-blue:#2f7bf7;--color-accent-green:#2fe6a0;--color-text:#eef2f8;--color-text-dim:#97a3b8;--color-danger:#ff5470;--font-data:'IBM Plex Mono',ui-monospace,monospace;--font-prose:'DM Sans',system-ui,sans-serif;--safe-top:env(safe-area-inset-top);--safe-bottom:env(safe-area-inset-bottom);--safe-left:env(safe-area-inset-left);--safe-right:env(safe-area-inset-right);--radius:10px;--tap:44px;--gap:0.75rem}[hidden]{display:none !important}.sonar-overlay{color:var(--color-text);font-family:var(--font-prose);font-size:0.95rem;line-height:1.5}.sonar-overlay .btn{min-height:var(--tap);min-width:var(--tap);padding:0 1rem;border:1px solid transparent;border-radius:var(--radius);background:var(--color-accent-blue);color:#06101f;font-family:var(--font-prose);font-size:0.95rem;font-weight:700;cursor:pointer}.sonar-overlay .btn:hover{filter:brightness(1.08)}.sonar-overlay .btn:disabled{opacity:0.5;cursor:default}.sonar-overlay .btn-ghost{background:transparent;color:var(--color-text);border-color:var(--color-border);font-weight:400}.sonar-overlay .btn-ghost:hover{background:var(--color-surface)}.sonar-overlay:where(button,input,select,textarea):focus-visible{outline:2px solid var(--color-accent-green);outline-offset:2px}.sonar-overlay .input{flex:1;min-height:var(--tap);padding:0 0.85rem;border:1px solid var(--color-border);border-radius:var(--radius);background:var(--color-surface);color:var(--color-text);font-family:var(--font-prose);font-size:16px}.sonar-overlay .input::placeholder{color:var(--color-text-dim)}.sonar-overlay .muted{color:var(--color-text-dim);font-size:0.9rem}.sonar-overlay{position:fixed;top:0;right:0;bottom:0;z-index:1000;width:27rem;max-width:94vw;display:flex;flex-direction:column;background:var(--color-bg);border-left:1px solid var(--color-border);box-shadow:-12px 0 40px rgb(0 0 0 / 45%)}.sonar-shell{flex:1;min-height:0;display:flex;flex-direction:column}.sonar-head{flex:none;display:flex;align-items:center;gap:0.6rem;padding:0.6rem 0.75rem;border-bottom:1px solid var(--color-border);background:var(--color-surface)}.sonar-logo{display:flex;align-items:center;gap:0.45rem;font-size:0.95rem;font-weight:700;letter-spacing:0.01em}.sonar-logo-dot{width:9px;height:9px;border-radius:50%;background:var(--color-accent-green);box-shadow:0 0 0 3px color-mix(in srgb,var(--color-accent-green) 22%,transparent)}.sonar-version{margin-left:auto;font-family:var(--font-data);font-size:0.66rem;color:var(--color-text-dim);white-space:nowrap}.sonar-close{flex:none;min-width:var(--tap);min-height:var(--tap);display:grid;place-items:center;border:none;background:transparent;color:var(--color-text-dim);font-size:1.1rem;cursor:pointer;border-radius:var(--radius)}.sonar-close:hover{background:var(--color-border);color:var(--color-text)}.sonar-tabs{flex:none;display:flex;gap:0.25rem;padding:0.55rem 0.75rem 0;border-bottom:1px solid var(--color-border)}.sonar-tab{flex:1;min-height:var(--tap);display:flex;align-items:center;justify-content:center;gap:0.35rem;background:transparent;border:1px solid transparent;border-bottom:none;border-radius:var(--radius) var(--radius) 0 0;color:var(--color-text-dim);font-size:0.82rem;font-weight:600;cursor:pointer}.sonar-tab:hover{color:var(--color-text);background:color-mix(in srgb,var(--color-border) 30%,transparent)}.sonar-tab-active{color:var(--color-accent-green);background:var(--color-surface);border-color:var(--color-border)}.sonar-tab-count{font-family:var(--font-data);font-size:0.64rem;color:var(--color-text-dim)}.sonar-tab-active .sonar-tab-count{color:var(--color-accent-green)}.sonar-body{flex:1;min-height:0;overflow-y:auto}.sonar-panel{padding:var(--gap) 0 1rem}.sonar-panel .brain-wrap,.sonar-panel .activity-wrap{padding-bottom:1rem}.sonar-footer{flex:none;display:flex;justify-content:space-between;gap:0.6rem;padding:0.5rem 0.75rem;border-top:1px solid var(--color-border);background:var(--color-surface);font-family:var(--font-data);font-size:0.64rem;color:var(--color-text-dim)}@media (max-width:720px){.sonar-overlay{left:0;right:0;width:auto;max-width:none;border-left:none;border-top:1px solid var(--color-border);box-shadow:0 -12px 40px rgb(0 0 0 / 45%)}}.sonar-draft-card{display:flex;flex-direction:column;gap:0.8rem;background:var(--color-surface);border:1px solid var(--color-border);border-radius:var(--radius);padding:0.8rem}.sonar-draft-avatar{flex:none;width:36px;height:36px;border-radius:50%;display:grid;place-items:center;color:#06101f;font-weight:700;font-size:0.8rem;background:linear-gradient(135deg,var(--color-accent-blue),var(--color-accent-green))}.sonar-objective{background:var(--color-bg);border:1px solid color-mix(in srgb,var(--color-accent-blue) 45%,var(--color-border));border-left:3px solid var(--color-accent-blue);border-radius:var(--radius);padding:0.6rem 0.75rem}.sonar-objective-label{display:block;margin-bottom:0.2rem;font-family:var(--font-data);font-size:0.64rem;font-weight:700;text-transform:uppercase;letter-spacing:0.14em;color:var(--color-accent-blue)}.sonar-objective-text{margin:0;font-size:0.9rem;overflow-wrap:anywhere}.sonar-discard:hover{color:var(--color-danger);border-color:color-mix(in srgb,var(--color-danger) 50%,transparent)}.sonar-section{display:flex;flex-direction:column;gap:0.55rem}.sonar-axis{display:flex;flex-direction:column;gap:0.4rem;background:var(--color-surface);border:1px solid var(--color-border);border-radius:var(--radius);padding:0.55rem 0.65rem}.sonar-axis-top{display:flex;flex-wrap:wrap;align-items:center;gap:0.5rem}.sonar-axis-match{flex:1 1 10rem;min-width:10rem;font-size:0.88rem;overflow-wrap:anywhere}.sonar-axis-foot{display:flex;align-items:center;gap:0.6rem;flex-wrap:wrap}.sonar-evidence{flex:1;min-width:0;font-family:var(--font-data);font-size:0.7rem;color:var(--color-text-dim);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}.sonar-state{flex:none;font-family:var(--font-data);font-size:0.6rem;font-weight:700;text-transform:uppercase;letter-spacing:0.06em;padding:0.15rem 0.45rem;border-radius:999px;color:var(--color-text-dim);background:var(--color-bg);border:1px solid var(--color-border)}.sonar-state-preferred{color:var(--color-accent-green);background:color-mix(in srgb,var(--color-accent-green) 12%,transparent);border-color:color-mix(in srgb,var(--color-accent-green) 45%,transparent)}.sonar-state-avoided{color:var(--color-danger);background:color-mix(in srgb,var(--color-danger) 12%,transparent);border-color:color-mix(in srgb,var(--color-danger) 45%,transparent)}.sonar-axis-select{flex:none;font-family:var(--font-data);font-size:0.62rem;font-weight:700;text-transform:uppercase;letter-spacing:0.05em;color:var(--color-text);background:var(--color-bg);border:1px solid var(--color-border);border-radius:6px;padding:0.15rem 0.35rem;cursor:pointer}.sonar-pin,.sonar-edit{flex:none;display:grid;place-items:center;width:var(--tap);height:var(--tap);border:none;background:transparent;border-radius:var(--radius);color:var(--color-text-dim);cursor:pointer;transition:color 0.15s ease,background 0.15s ease}.sonar-pin svg,.sonar-edit svg{width:15px;height:15px}.sonar-pin:hover,.sonar-edit:hover{background:var(--color-border);color:var(--color-text)}.sonar-pin-on{color:var(--color-accent-green)}.sonar-pin-on svg{fill:var(--color-accent-green);stroke:var(--color-accent-green)}.sonar-rule-editor{flex:1;min-width:0;font-family:var(--font-prose);font-size:0.9rem;padding:0.3rem 0.5rem;background:var(--color-bg);color:var(--color-text);border:1px solid color-mix(in srgb,var(--color-accent-blue) 60%,var(--color-border));border-radius:var(--radius)}.activity-row-promotion{border-color:color-mix(in srgb,var(--color-accent-green) 45%,var(--color-border))}.promotion{font-family:var(--font-data);font-size:0.8rem;color:var(--color-accent-green);white-space:pre-wrap}.activity-status{flex:none;margin-top:0.15rem;font-family:var(--font-data);font-size:0.6rem;font-weight:600;text-transform:uppercase;letter-spacing:0.05em;padding:0.15rem 0.45rem;border-radius:999px;color:var(--color-text-dim);background:var(--color-bg);border:1px solid var(--color-border);white-space:nowrap}.activity-status-ok,.activity-status-learned{color:var(--color-accent-green);border-color:color-mix(in srgb,var(--color-accent-green) 40%,transparent);background:color-mix(in srgb,var(--color-accent-green) 10%,transparent)}.activity-status-failure{color:var(--color-danger);border-color:color-mix(in srgb,var(--color-danger) 40%,transparent);background:color-mix(in srgb,var(--color-danger) 10%,transparent)}.activity-status-pending,.activity-status-discard{color:var(--color-text-dim)}.activity-chip-edited,.activity-chip-sent{color:var(--color-accent-blue);background:color-mix(in srgb,var(--color-accent-blue) 12%,transparent);border-color:color-mix(in srgb,var(--color-accent-blue) 40%,transparent)}.activity-chip-discarded{color:var(--color-danger);background:color-mix(in srgb,var(--color-danger) 12%,transparent);border-color:color-mix(in srgb,var(--color-danger) 40%,transparent)}.activity-chip-promotion{color:var(--color-accent-green);background:color-mix(in srgb,var(--color-accent-green) 16%,transparent);border-color:color-mix(in srgb,var(--color-accent-green) 45%,transparent)}.brain-wrap{max-width:42rem;margin:0 auto;padding:var(--gap) 1rem 4rem;display:flex;flex-direction:column;gap:var(--gap)}.brain-persona{background:var(--color-surface);border:1px solid var(--color-border);border-radius:var(--radius);padding:1rem 1.1rem}.brain-persona-head{display:flex;align-items:center;justify-content:space-between;gap:var(--gap)}.brain-label{font-family:var(--font-data);font-size:0.68rem;font-weight:700;text-transform:uppercase;letter-spacing:0.14em;color:var(--color-accent-green)}.brain-immutable{display:inline-flex;align-items:center;gap:0.3rem;font-family:var(--font-data);font-size:0.62rem;font-weight:600;text-transform:uppercase;letter-spacing:0.08em;color:var(--color-text-dim)}.brain-immutable svg{width:13px;height:13px;flex:none}.brain-persona-text{margin:0.6rem 0 0;font-size:0.94rem;line-height:1.6;overflow-wrap:anywhere}.brain-hint{margin:0;font-size:0.85rem}.brain-list{display:flex;flex-direction:column;gap:0.55rem}.brain-list-head{display:flex;align-items:baseline;justify-content:space-between;gap:var(--gap);padding:0.25rem 0.1rem 0.1rem}.brain-count{font-family:var(--font-data);font-size:0.72rem;color:var(--color-text-dim)}.brain-rule{display:flex;flex-wrap:wrap;align-items:center;gap:0.5rem;min-height:var(--tap);background:var(--color-surface);border:1px solid var(--color-border);border-radius:var(--radius);padding:0.4rem 0.4rem 0.4rem 0.5rem;transition:border-color 0.15s ease,opacity 0.15s ease}.brain-rule:hover{border-color:color-mix(in srgb,var(--color-border) 65%,var(--color-text-dim))}.brain-rule-off{opacity:0.55}.brain-rule-body{flex:1 1 11rem;min-width:11rem;display:flex;flex-direction:column;gap:0.1rem}.brain-rule-text{font-size:0.92rem;overflow-wrap:anywhere}.brain-rule-off .brain-rule-text{text-decoration:line-through;color:var(--color-text-dim)}.brain-rule-source{display:block;font-size:0.76rem;color:var(--color-text-dim);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.brain-rule-used{flex:none;font-family:var(--font-data);font-size:0.68rem;color:var(--color-text-dim);white-space:nowrap}.brain-rule-off .brain-rule-used{opacity:0.8}.brain-switch{position:relative;flex:none;width:var(--tap);height:var(--tap);background:transparent;border:none;padding:0;cursor:pointer}.brain-switch::before{content:\"\";position:absolute;left:1px;top:10px;width:42px;height:24px;border-radius:999px;background:var(--color-bg);border:1px solid var(--color-border);transition:background 0.18s ease,border-color 0.18s ease}.brain-switch::after{content:\"\";position:absolute;left:4px;top:13px;width:18px;height:18px;border-radius:50%;background:var(--color-text-dim);box-shadow:0 1px 3px rgb(0 0 0 / 45%);transition:left 0.18s ease,background 0.18s ease}.brain-switch:hover::before{border-color:color-mix(in srgb,var(--color-border) 60%,var(--color-text-dim))}.brain-switch[aria-checked=\"true\"]::before{background:var(--color-accent-green);border-color:var(--color-accent-green)}.brain-switch[aria-checked=\"true\"]::after{left:20px;background:#06101f}.brain-rule-delete{flex:none;display:grid;place-items:center;width:var(--tap);height:var(--tap);border:none;background:transparent;border-radius:var(--radius);color:var(--color-text-dim);cursor:pointer;transition:color 0.15s ease,background 0.15s ease}.brain-rule-delete svg{width:18px;height:18px}.brain-rule-delete:hover,.brain-rule-delete:active{color:var(--color-danger);background:var(--color-border)}.brain-undo{display:flex;align-items:center;gap:0.5rem;padding:0.4rem 0.4rem 0.4rem 0.7rem;background:var(--color-surface);border:1px dashed var(--color-border);border-radius:var(--radius)}.brain-undo-text{flex:1;min-width:0;font-size:0.85rem;color:var(--color-text-dim);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.brain-undo-btn{flex:none;font-family:var(--font-data);font-size:0.7rem;font-weight:700;text-transform:uppercase;letter-spacing:0.08em;color:var(--color-accent-green);background:transparent;border:none;padding:0.4rem 0.6rem;border-radius:var(--radius);cursor:pointer;transition:background 0.15s ease}.brain-undo-btn:hover,.brain-undo-btn:active{background:var(--color-border)}.brain-empty{display:flex;flex-direction:column;align-items:center;gap:0.65rem;margin:0;padding:2.5rem 1rem;text-align:center;color:var(--color-text-dim);font-size:0.9rem;background:var(--color-surface);border:1px dashed var(--color-border);border-radius:var(--radius)}.brain-empty svg{width:22px;height:22px;color:var(--color-border)}.brain-add{display:flex;flex-direction:column;gap:0.5rem}.brain-add-btn{display:flex;align-items:center;justify-content:center;gap:0.4rem;min-height:var(--tap);background:transparent;border:1px dashed var(--color-border);border-radius:var(--radius);color:var(--color-accent-green);font-family:var(--font-prose);font-size:0.9rem;font-weight:700;cursor:pointer;transition:border-color 0.15s ease,background 0.15s ease}.brain-add-btn:hover{border-color:color-mix(in srgb,var(--color-accent-green) 60%,transparent);background:color-mix(in srgb,var(--color-accent-green) 8%,transparent)}.brain-add-form{display:flex;align-items:center;gap:0.5rem}.brain-add-input{min-width:0}.brain-add-go{flex:none;background:var(--color-accent-green);color:#06101f}.activity-wrap{max-width:42rem;margin:0 auto;padding:var(--gap) 1rem 4rem;display:flex;flex-direction:column;gap:var(--gap)}.activity-head{display:flex;align-items:center;justify-content:space-between;gap:var(--gap)}.activity-head-text{min-width:0}.activity-title{margin:0.1rem 0 0;font-family:var(--font-data);font-size:1.05rem;font-weight:700;letter-spacing:0.02em}.activity-actions{flex:none;display:flex;align-items:center;gap:0.5rem}.activity-reset{flex:none}.activity-clear{flex:none;color:var(--color-text-dim)}.activity-list{display:flex;flex-direction:column;gap:0.6rem}.activity-row{position:relative;display:flex;gap:var(--gap);align-items:flex-start;background:var(--color-surface);border:1px solid var(--color-border);border-radius:var(--radius);padding:0.85rem 0.95rem;overflow:hidden}.activity-row-auto::before{content:\"\";position:absolute;left:0;top:0;bottom:0;width:3px;border-radius:var(--radius) 0 0 var(--radius);background:var(--color-accent-green)}.activity-chip{flex:none;display:inline-flex;align-items:center;gap:0.3rem;margin-top:0.15rem;white-space:nowrap;font-family:var(--font-data);font-size:0.64rem;font-weight:600;text-transform:uppercase;letter-spacing:0.06em;padding:0.2rem 0.5rem;border-radius:999px;color:var(--color-text-dim);background:var(--color-bg);border:1px solid var(--color-border)}.activity-chip svg{width:12px;height:12px}.activity-chip-reply{color:var(--color-accent-blue);background:color-mix(in srgb,var(--color-accent-blue) 12%,transparent);border-color:color-mix(in srgb,var(--color-accent-blue) 40%,transparent)}.activity-chip-rule{color:var(--color-accent-green);background:color-mix(in srgb,var(--color-accent-green) 10%,transparent);border-color:color-mix(in srgb,var(--color-accent-green) 38%,transparent)}.activity-chip-autopilot{color:var(--color-accent-green);background:color-mix(in srgb,var(--color-accent-green) 16%,transparent);border-color:color-mix(in srgb,var(--color-accent-green) 45%,transparent)}.activity-body{flex:1;min-width:0}.activity-text{margin:0;font-size:0.9rem;overflow-wrap:anywhere}.activity-meta{margin-top:0.25rem;font-size:0.75rem;color:var(--color-text-dim)}.activity-empty{display:flex;flex-direction:column;align-items:center;gap:0.65rem;margin:0;padding:2.5rem 1rem;text-align:center;color:var(--color-text-dim);font-size:0.9rem;background:var(--color-surface);border:1px dashed var(--color-border);border-radius:var(--radius)}.activity-empty svg{width:22px;height:22px;color:var(--color-border)}.sheet-head{display:flex;align-items:center;gap:var(--gap)}.sheet-head-title{flex:1;min-width:0}.sheet-head-row{display:flex;align-items:center;gap:0.5rem}.sheet-head-title strong{display:block;font-size:0.95rem}.sheet-head-sub{font-size:0.8rem;color:var(--color-text-dim)}.sheet-source{font-size:0.68rem;font-weight:700;text-transform:uppercase;letter-spacing:0.04em;padding:0.1rem 0.45rem;border-radius:999px;border:1px solid var(--color-border);color:var(--color-text-dim);background:transparent}.sheet-source-live{color:var(--color-accent-green);background:color-mix(in srgb,var(--color-accent-green) 14%,transparent);border-color:color-mix(in srgb,var(--color-accent-green) 45%,transparent)}.sheet-source-demo{color:var(--color-text-dim)}.sheet-close{flex:none;min-width:var(--tap);min-height:var(--tap);border:none;background:transparent;color:var(--color-text-dim);font-size:1.1rem;cursor:pointer;border-radius:var(--radius)}.sheet-close:hover{background:var(--color-border)}.sheet-draft{position:relative;background:var(--color-bg);border:1px solid var(--color-border);border-radius:var(--radius);padding:0.8rem;min-height:5rem;max-height:9rem;overflow-y:auto}.sheet-draft-text{margin:0;font-size:0.95rem;white-space:pre-wrap;overflow-wrap:anywhere}.sheet-editor{width:100%;min-height:7rem;resize:vertical;background:transparent;border:none;color:var(--color-text);font-family:var(--font-prose);font-size:0.95rem;line-height:1.55;padding:0}.sheet-editor:focus{outline:2px solid var(--color-accent-green);outline-offset:2px}.sheet-why-toggle{display:flex;align-items:center;gap:0.5rem;width:100%;min-height:var(--tap);padding:0 0.25rem;background:transparent;border:none;color:var(--color-text);font-family:var(--font-prose);font-size:0.86rem;font-weight:600;cursor:pointer;text-align:left}.sheet-caret{margin-left:auto;color:var(--color-text-dim);transition:transform 0.2s ease;display:inline-flex}.sheet-caret svg{width:18px;height:18px}.sheet-why-open .sheet-caret{transform:rotate(90deg)}.sheet-why-body{display:flex;flex-direction:column;gap:0.5rem;padding:0.6rem 0.75rem;background:var(--color-bg);border:1px solid var(--color-border);border-radius:var(--radius)}.sheet-why-row{display:flex;gap:0.75rem;align-items:baseline}.sheet-why-label{flex:none;width:8rem;font-size:0.72rem;font-weight:700;text-transform:uppercase;letter-spacing:0.04em;color:var(--color-text-dim)}.sheet-why-value{flex:1;font-size:0.88rem;overflow-wrap:anywhere}.sheet-actions{display:flex;gap:var(--gap)}.sheet-actions .btn{flex:1}.sheet-send{background:var(--color-accent-green);color:#06101f}.sheet-instruct{display:flex;gap:var(--gap)}.sheet-instruct .input{flex:1;min-width:0}.sheet-instruct-input{background:var(--color-bg);border-color:color-mix(in srgb,var(--color-accent-blue) 55%,var(--color-border))}.sheet-learn-btn{flex:none}.sheet-learn-note{margin:0;padding:0.6rem 0.75rem;font-size:0.86rem;color:var(--color-accent-green);background:color-mix(in srgb,var(--color-accent-green) 14%,transparent);border:1px solid color-mix(in srgb,var(--color-accent-green) 50%,transparent);border-radius:var(--radius);overflow-wrap:anywhere}.sonar-collapse{flex:none;min-width:var(--tap);min-height:var(--tap);display:grid;place-items:center;border:none;background:transparent;color:var(--color-text-dim);font-size:1rem;font-weight:700;cursor:pointer;border-radius:var(--radius)}.sonar-collapse:hover{background:var(--color-border);color:var(--color-text)}.sonar-overlay.sonar-collapsed{width:3.25rem;min-width:3.25rem}.sonar-collapsed .sonar-tabs,.sonar-collapsed .sonar-body,.sonar-collapsed .sonar-footer,.sonar-collapsed .sonar-logo,.sonar-collapsed .sonar-version,.sonar-collapsed .sonar-close{display:none !important}.sonar-collapsed .sonar-head{padding:0.6rem 0.25rem;justify-content:center}.activity-sub{font-size:0.75rem;color:var(--color-text-dim);margin-top:0.1rem}.activity-filters{display:flex;gap:0.35rem;flex-wrap:wrap}.activity-filter{display:inline-flex;align-items:center;gap:0.35rem;padding:0.25rem 0.6rem;border-radius:999px;border:1px solid var(--color-border);background:transparent;color:var(--color-text-dim);font-family:var(--font-prose);font-size:0.78rem;font-weight:600;cursor:pointer}.activity-filter:hover{color:var(--color-text);background:var(--color-surface)}.activity-filter-on{color:var(--color-accent-green);border-color:color-mix(in srgb,var(--color-accent-green) 50%,transparent);background:color-mix(in srgb,var(--color-accent-green) 12%,transparent)}.activity-filter-count{font-family:var(--font-data);font-size:0.66rem;opacity:0.8}.activity-main{flex:1;min-width:0;display:flex;flex-direction:column;gap:0.35rem}.activity-top{display:flex;align-items:center;gap:0.4rem;flex-wrap:wrap}.activity-when{margin-left:auto;font-family:var(--font-data);font-size:0.68rem;color:var(--color-text-dim);white-space:nowrap}.activity-quote{margin:0;padding:0.4rem 0.65rem;border-left:2px solid var(--color-border);background:var(--color-bg);border-radius:0 var(--radius) var(--radius) 0;font-size:0.85rem;color:var(--color-text-dim);overflow-wrap:anywhere}.activity-details{margin-top:0.1rem}.activity-details summary{cursor:pointer;font-family:var(--font-data);font-size:0.66rem;text-transform:uppercase;letter-spacing:0.08em;color:var(--color-text-dim);list-style:none;padding:0.15rem 0}.activity-details summary::-webkit-details-marker{display:none}.activity-details summary::before{content:\"\\25b8 \";display:inline-block;transition:transform 0.15s ease}.activity-details[open] summary::before{content:\"\\25be \"}.activity-details summary:hover{color:var(--color-text)}.activity-json{margin:0.35rem 0 0;padding:0.6rem;max-height:16rem;overflow:auto;background:var(--color-bg);border:1px solid var(--color-border);border-radius:var(--radius);font-family:var(--font-data);font-size:0.68rem;line-height:1.45;color:var(--color-text-dim);white-space:pre}.activity-status-awaitingyou{color:var(--color-accent-blue);border-color:color-mix(in srgb,var(--color-accent-blue) 40%,transparent);background:color-mix(in srgb,var(--color-accent-blue) 10%,transparent)}.sonar-status{flex:none;padding:0.4rem 0.85rem;border-bottom:1px solid var(--color-border);background:var(--color-bg);font-size:0.78rem;color:var(--color-text-dim)}.sonar-status-live{color:var(--color-accent-green)}.sonar-collapsed .sonar-status{display:none !important}.sonar-bar{position:relative;height:6px;border-radius:999px;background:var(--color-bg);border:1px solid var(--color-border);overflow:hidden}.sonar-bar-empty{opacity:0.5}.sonar-bar-fill{height:100%;border-radius:999px;background:linear-gradient(90deg,color-mix(in srgb,var(--color-accent-blue) 80%,transparent),var(--color-accent-green));transition:width 0.3s ease}.sonar-bar-notch{position:absolute;top:-2px;width:2px;height:10px;background:var(--color-text);opacity:0.85;border-radius:1px}.sonar-footer svg{width:12px;height:12px;flex:none}.sonar-footer{align-items:center}.sonar-overlay .sheet-send{background:var(--color-accent-green);color:#06101f}.sonar-overlay .sheet-learn-btn{background:transparent;color:var(--color-accent-blue);border-color:color-mix(in srgb,var(--color-accent-blue) 55%,transparent);font-weight:700}.sonar-overlay .sheet-learn-btn:hover{background:color-mix(in srgb,var(--color-accent-blue) 14%,transparent)}.sheet-actions{gap:0.4rem}.sonar-overlay .sheet-actions .btn{padding:0 0.6rem;font-size:0.86rem;white-space:nowrap}.sonar-objective-head{display:flex;align-items:baseline;gap:0.5rem}.sonar-objective-hint{margin-left:auto;font-family:var(--font-data);font-size:0.6rem;text-transform:uppercase;letter-spacing:0.08em;color:var(--color-text-dim)}.sonar-objective-btn{display:block;width:100%;text-align:left;margin-top:0.25rem;padding:0.3rem 0.4rem;background:transparent;border:1px solid transparent;border-radius:6px;color:var(--color-text);font-family:var(--font-prose);font-size:0.9rem;cursor:pointer}.sonar-objective-btn:hover{background:color-mix(in srgb,var(--color-accent-blue) 12%,transparent);border-color:color-mix(in srgb,var(--color-accent-blue) 40%,transparent)}.sonar-objective-btn::after{content:\" \\25be\";color:var(--color-text-dim)}.sonar-objective-open{border-color:var(--color-accent-blue)}.sonar-objective-picker{display:flex;flex-direction:column;gap:0.3rem;margin-top:0.5rem;padding-top:0.5rem;border-top:1px solid var(--color-border)}.sonar-objective-option{text-align:left;padding:0.45rem 0.55rem;border-radius:6px;border:1px solid var(--color-border);background:var(--color-surface);color:var(--color-text);font-family:var(--font-prose);font-size:0.86rem;cursor:pointer}.sonar-objective-option:hover{border-color:color-mix(in srgb,var(--color-accent-green) 50%,transparent);background:color-mix(in srgb,var(--color-accent-green) 10%,transparent)}.sonar-objective-option-on{border-color:var(--color-accent-green);color:var(--color-accent-green)}.sonar-objective-custom{display:flex;gap:0.4rem;margin-top:0.15rem}.sonar-objective-input{flex:1;min-width:0;font-size:0.86rem}.sonar-overlay .sonar-objective-go{flex:none;min-width:auto;padding:0 0.9rem;background:var(--color-accent-green);color:#06101f;font-size:0.86rem}";
  /* ── icon paths (feather-style, stroke=currentColor) ─────────────────── */

  /* Icon geometry as data, so svg() can build real SVG DOM nodes. */
  /* Four objectives that cover what a GTM reply is actually for, plus a
     free-text option. Kept short: these are read at a glance mid-demo. */
  var OBJECTIVES = [
    'Start a genuine conversation about their post',
    'Learn how they solved a specific problem',
    'Build credibility with a useful observation',
    'Open the door to working together later',
  ];

  var ICON_PATHS = {
    lock: [{t: 'path', d: 'M6 11h12v9H6z'},
           {t: 'path', d: 'M8 11V7a4 4 0 0 1 8 0v4'}],
    trash: [{t: 'path', d: 'M4 7h16'},
            {t: 'path', d: 'M9.5 7V4.5h5V7'},
            {t: 'path', d: 'M6.5 7 7.5 20h9l1-13'},
            {t: 'path', d: 'M10 10.5v6.5M14 10.5v6.5'}],
    book: [{t: 'path', d: 'M4 19.5A2.5 2.5 0 0 1 6.5 17H20V4H6.5A2.5 2.5 0 0 0 4 6.5v13Z'},
           {t: 'path', d: 'M4 19.5A2.5 2.5 0 0 0 6.5 22H20v-5'}],
    bolt: [{t: 'path', d: 'M13 2 4 14h6l-1 8 9-12h-6l1-8z'}],
    clock: [{t: 'circle', cx: '12', cy: '12', r: '9'},
            {t: 'path', d: 'M12 7v5l3 2'}],
    pin: [{t: 'path', d: 'M12 21s-7-6.3-7-11a7 7 0 0 1 14 0c0 4.7-7 11-7 11z'},
          {t: 'circle', cx: '12', cy: '10', r: '2.5'}],
    pencil: [{t: 'path', d: 'M17 3a2.85 2.83 0 1 1 4 4L7.5 20.5 2 22l1.5-5.5Z'}],
    caret: [{t: 'polyline', points: '9 18 15 12 9 6'}],
    sparkle: [{t: 'path', d: 'M12 3l1.9 5.8L20 10.7l-5.1 1.9L13 18l-1.9-5.4L6 10.7l5.1-1.9Z'}],
  };

  var SVG_NS = 'http://www.w3.org/2000/svg';

  /* Build icons through the SVG DOM rather than innerHTML.
     Setting .innerHTML on an <svg> element goes through the HTML fragment
     parser, and whether the children land in the SVG namespace (and therefore
     paint at all) depends on the browser and on the surrounding document. It
     rendered fine in a bare test page and not on LinkedIn. createElementNS is
     unambiguous. Width/height are set as attributes as well as CSS so the icon
     still has intrinsic size if a stylesheet rule ever fails to apply. */
  function svg(name, size) {
    var node = document.createElementNS(SVG_NS, 'svg');
    node.setAttribute('viewBox', '0 0 24 24');
    node.setAttribute('width', String(size || 16));
    node.setAttribute('height', String(size || 16));
    node.setAttribute('fill', 'none');
    node.setAttribute('stroke', 'currentColor');
    node.setAttribute('stroke-width', '2');
    node.setAttribute('stroke-linecap', 'round');
    node.setAttribute('stroke-linejoin', 'round');
    node.setAttribute('aria-hidden', 'true');
    node.setAttribute('focusable', 'false');
    var defs = ICON_PATHS[name] || [];
    for (var i = 0; i < defs.length; i++) {
      var spec = defs[i];
      var child = document.createElementNS(SVG_NS, spec.t);
      for (var k in spec) {
        if (k !== 't' && Object.prototype.hasOwnProperty.call(spec, k)) {
          child.setAttribute(k, spec[k]);
        }
      }
      node.appendChild(child);
    }
    return node;
  }

  function el(tag, className, text) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    if (text != null) node.textContent = String(text);
    return node;
  }

  function pct(x) {
    var n = Number(x);
    if (!isFinite(n)) return 0;
    return Math.round(n * 100);
  }

  /* ── bridge: JS → Python ─────────────────────────────────────────────── */

  function q() {
    global.__sonar_q = global.__sonar_q || [];
    return global.__sonar_q;
  }

  function emit(evt) {
    if (evt && typeof evt === 'object') {
      evt.ts = evt.ts || new Date().toISOString();
      q().push(evt);
    }
    return evt;
  }

  /* ── internal state ──────────────────────────────────────────────────── */

  var S = {
    host: null,
    root: null,
    playbook: null,
    activity: [],
    draft: null,
    badge: 'demo',
    demo: true,
    tab: 'draft',
    openedOnce: false,
    undo: null,
    undoSeq: 0,
    note: '',        // transient message pushed by the host
    activityFilter: 'all',
    openDetails: {}, // activity rows the user expanded, by key
    lastSig: null,     // signature of the last applied state push
    pending: null,     // state that arrived while the user was interacting
    collapsed: false,
  };

  var CACHE = {};   // element handles rebuilt on mount()

  /* ── mount ───────────────────────────────────────────────────────────── */

  function mount(hostEl, opts) {
    opts = opts || {};
    var host = hostEl || document.body.appendChild(document.createElement('div'));
    if (host.__sonarOverlay) return host.__sonarOverlay;

    var root = host.attachShadow({ mode: 'open' });
    var style = document.createElement('style');
    style.textContent = SONAR_CSS_FULL;
    root.appendChild(style);

    var overlay = el('div', 'sonar-overlay');
    overlay.setAttribute('role', 'region');
    overlay.setAttribute('aria-label', 'Sonar');
    root.appendChild(overlay);

    var shell = el('div', 'sonar-shell');
    overlay.appendChild(shell);

    /* header */
    var head = el('header', 'sonar-head');
    var logo = el('div', 'sonar-logo');
    logo.append(el('span', 'sonar-logo-dot'), el('span', 'sonar-logo', 'Sonar'));
    var version = el('span', 'sonar-version');
    version.textContent = '—';
    var closeBtn = el('button', 'sonar-close', '\u00d7');
    closeBtn.type = 'button';
    closeBtn.setAttribute('aria-label', 'Close Sonar');
    var collapseBtn = el('button', 'sonar-collapse', '\u00bb');
    collapseBtn.type = 'button';
    collapseBtn.title = 'Collapse panel';
    collapseBtn.setAttribute('aria-label', 'Collapse Sonar panel');
    head.append(collapseBtn, logo, version, closeBtn);
    shell.appendChild(head);

    var status = el('div', 'sonar-status');
    status.setAttribute('role', 'status');
    shell.appendChild(status);

    /* tabs */
    var tabs = el('nav', 'sonar-tabs');
    tabs.setAttribute('aria-label', 'Sonar panels');
    var tabDefs = [
      { key: 'draft', label: 'Draft', count: null },
      { key: 'playbook', label: 'Playbook', count: null },
      { key: 'activity', label: 'Activity', count: null },
    ];
    var tabEls = {};
    for (var i = 0; i < tabDefs.length; i++) {
      (function (def) {
        var btn = el('button', 'sonar-tab', def.label);
        btn.type = 'button';
        btn.setAttribute('role', 'tab');
        btn.setAttribute('aria-selected', String(def.key === S.tab));
        btn.setAttribute('aria-label', def.label + ' panel');
        btn.addEventListener('click', function () {
          S.tab = def.key;
          render();
        });
        var count = el('span', 'sonar-tab-count');
        count.textContent = '0';
        btn.appendChild(count);
        tabs.appendChild(btn);
        tabEls[def.key] = { btn: btn, count: count };
      })(tabDefs[i]);
    }
    shell.appendChild(tabs);

    var body = el('div', 'sonar-body');
    shell.appendChild(body);

    var panels = {
      draft: el('section', 'sonar-panel sonar-panel-draft'),
      playbook: el('section', 'sonar-panel sonar-panel-playbook'),
      activity: el('section', 'sonar-panel sonar-panel-activity'),
    };
    panels.draft.setAttribute('role', 'tabpanel');
    panels.playbook.setAttribute('role', 'tabpanel');
    panels.activity.setAttribute('role', 'tabpanel');
    for (var key in panels) body.appendChild(panels[key]);

    var footer = el('footer', 'sonar-footer');
    footer.append(svg('lock'), el('span', null, 'propose-only · human sends'));
    shell.appendChild(footer);

    closeBtn.addEventListener('click', close);
    collapseBtn.addEventListener('click', toggleCollapse);
    overlay.addEventListener('keydown', function (e) {
      if (e.key === 'Escape') close();
    });

    // A deferred render (see update/isBusy) lands as soon as the user is done
    // typing, so nothing is lost — it just does not happen mid-keystroke.
    overlay.addEventListener('focusout', function () {
      setTimeout(flushPending, 60);
    });

    CACHE.overlay = overlay;
    CACHE.version = version;
    CACHE.tabEls = tabEls;
    CACHE.panels = panels;
    CACHE.footer = footer;
    CACHE.body = body;
    CACHE.shell = shell;
    CACHE.collapseBtn = collapseBtn;
    CACHE.status = status;

    S.host = host;
    S.root = root;
    host.__sonarOverlay = SonarOverlay;
    host.dataset.sonarMounted = '1';

    render();
    return SonarOverlay;
  }

  /* ── public update / showDraft / clear / open / close ────────────────── */

  /* The host pushes state on a tight loop.  Re-rendering on every push tears
     the DOM out from under the user: scroll position resets, a focused editor
     loses focus mid-keystroke, an expanded section collapses.  So: skip the
     render when nothing changed, and defer it entirely while the user is
     typing or has scrolled away from the top. */
  function isBusy() {
    var a = S.root && S.root.activeElement;
    if (a && /^(input|textarea|select)$/i.test(a.tagName)) return true;
    if (a && a.isContentEditable) return true;
    return false;
  }

  function update(state, force) {
    if (!S.root) return;
    var sig = '';
    try { sig = JSON.stringify(state); } catch (e) { sig = String(Date.now()); }
    if (!force && sig === S.lastSig) return;      // identical push — ignore

    if (isBusy()) { S.pending = state; return; } // user is typing — defer
    S.lastSig = sig;
    S.pending = null;

    if (state) {
      if (state.playbook != null) S.playbook = state.playbook;
      if (state.activity != null) S.activity = state.activity;
      if (state.draft !== undefined) S.draft = state.draft;
      if (state.badge != null) S.badge = state.badge;
      if (state.note != null) S.note = state.note;
      if (state.demo != null) S.demo = !!state.demo;
    }
    if (!S.openedOnce && S.draft) {
      S.openedOnce = true;
      open();
    }
    render();
  }

  /* Flush whatever arrived while the user was busy, once they are done. */
  function flushPending() {
    if (S.pending && !isBusy()) {
      var p = S.pending;
      S.pending = null;
      update(p, true);
    }
  }

  function showDraft(draft) {
    if (!S.root) return;
    S.draft = draft || null;
    S.tab = 'draft';
    open();
    render();
  }

  function clear() {
    if (!S.root) return;
    S.draft = null;
    S.playbook = null;
    S.activity = [];
    close();
    render();
  }

  function open() {
    if (!S.root) return;
    CACHE.overlay.style.display = 'flex';
    S.openedOnce = true;
  }

  function close() {
    if (!S.root) return;
    CACHE.overlay.style.display = 'none';
  }

  function toggle() {
    var on = CACHE.overlay && CACHE.overlay.style.display !== 'none';
    if (on) close(); else open();
  }

  /* Collapse to a slim rail rather than closing outright: the badge, the
     version and the draft count stay visible so you can see Sonar is alive
     while you read the feed at full width. */
  function toggleCollapse() {
    S.collapsed = !S.collapsed;
    if (!CACHE.overlay) return;
    CACHE.overlay.classList.toggle('sonar-collapsed', S.collapsed);
    CACHE.collapseBtn.textContent = S.collapsed ? '«' : '»';
    CACHE.collapseBtn.title = S.collapsed ? 'Expand panel' : 'Collapse panel';
    CACHE.collapseBtn.setAttribute(
      'aria-label', S.collapsed ? 'Expand Sonar panel' : 'Collapse Sonar panel');
    if (S.collapsed) open();   // collapsed still means visible
  }

  /* ── render ──────────────────────────────────────────────────────────── */

  function render() {
    if (!S.root) return;
    var tabs = CACHE.tabEls;
    var panels = CACHE.panels;

    // Rebuilding the panels resets scrollTop; capture and restore it so a
    // background refresh cannot yank the list back to the top mid-read.
    var scroller = CACHE.body;
    var keepScroll = scroller ? scroller.scrollTop : 0;

    var draftCount = S.draft ? 1 : 0;
    var playbookCount = S.playbook ? countPlaybook(S.playbook) : 0;
    var activityCount = (S.activity && S.activity.length) || 0;

    tabs.draft.count.textContent = draftCount;
    tabs.playbook.count.textContent = playbookCount;
    tabs.activity.count.textContent = activityCount;

    for (var key in tabs) {
      var active = S.tab === key;
      tabs[key].btn.classList.toggle('sonar-tab-active', active);
      tabs[key].btn.setAttribute('aria-selected', String(active));
    }

    panels.draft.hidden = S.tab !== 'draft';
    panels.playbook.hidden = S.tab !== 'playbook';
    panels.activity.hidden = S.tab !== 'activity';

    renderVersion();
    renderDraftPanel(panels.draft);
    renderPlaybookPanel(panels.playbook);
    renderActivityPanel(panels.activity);

    if (scroller && keepScroll) scroller.scrollTop = keepScroll;
  }

  function renderVersion() {
    var v = S.playbook && S.playbook.version ? 'v' + S.playbook.version : '—';
    CACHE.version.textContent = v + ' · ' + (S.badge === 'live' ? 'live' : 'demo');
    if (!CACHE.status) return;
    // A one-line answer to "is this thing doing anything right now?"
    var msg;
    if (S.draft) {
      msg = 'Draft staged — press Enter on LinkedIn to send';
    } else {
      var n = (S.activity || []).filter(function (i) {
        return i.kind === 'sent';
      }).length;
      msg = n ? n + (n === 1 ? ' reply sent this session' : ' replies sent this session')
              : 'Watching the feed — click SONAR on a post';
    }
    CACHE.status.textContent = msg;
    CACHE.status.classList.toggle('sonar-status-live', !!S.draft);
  }

  function countPlaybook(pb) {
    var n = 0;
    if (pb.segments) n += pb.segments.length;
    if (pb.timing) n += pb.timing.length;
    if (pb.tactics) n += pb.tactics.length;
    if (pb.formats) n += pb.formats.length;
    if (pb.next_actions) n += pb.next_actions.length;
    if (pb.style_rules) n += pb.style_rules.length;
    return n;
  }

  /* ── draft panel ─────────────────────────────────────────────────────── */

  function renderDraftPanel(panel) {
    panel.replaceChildren();
    var d = S.draft;
    if (!d || !d.text) {
      var empty = el('div', 'brain-empty');
      empty.append(svg('book'), el('span', null, 'No draft yet — Sonar will stage a reply here when a post scores.'));
      panel.appendChild(empty);
      return;
    }

    var card = el('div', 'sonar-draft-card');

    var head = el('header', 'sheet-head');
    // Lead with the human being replied to, not the machine. `target` is
    // "Name \u2014 Headline"; the urn is an identifier, not information, so it
    // moves into the tooltip.
    var target = d.target || '';
    var parts = target.split(' \u2014 ');
    var who = parts[0] || 'this post';
    var role = parts.length > 1 ? parts.slice(1).join(' \u2014 ') : '';
    var initials = who.split(/\s+/).map(function (w) { return w.charAt(0); })
                      .join('').slice(0, 2).toUpperCase() || 'S';

    head.append(el('div', 'sonar-draft-avatar', initials));
    var title = el('div', 'sheet-head-title');
    var row = el('div', 'sheet-head-row');
    var strong = el('strong', null, 'Reply to ' + who);
    var badge = el('span', 'sheet-source ' + (S.badge === 'live' ? 'sheet-source-live' : 'sheet-source-demo'), S.badge === 'live' ? '\u25cf live' : '\u25cf demo');
    badge.title = S.badge === 'live' ? 'Generated live by gemma' : 'Demo data';
    row.append(strong, badge);
    var sub = el('div', 'sheet-head-sub',
      role || ('playbook v' + (d.playbook_version != null ? d.playbook_version : '\u2014')));
    sub.title = 'post ' + (d.post_id || '\u2014')
              + ' \u00b7 playbook v' + (d.playbook_version != null ? d.playbook_version : '\u2014');
    title.append(row, sub);
    var closeBtn = el('button', 'sheet-close', '\u2715');
    closeBtn.type = 'button';
    closeBtn.setAttribute('aria-label', 'Close Sonar');
    closeBtn.addEventListener('click', close);
    head.append(title, closeBtn);
    card.appendChild(head);

    var draft = el('div', 'sheet-draft');
    var textP = el('p', 'sheet-draft-text', d.text);
    var editor = document.createElement('textarea');
    editor.className = 'sheet-editor';
    editor.rows = 5;
    editor.hidden = true;
    editor.setAttribute('aria-label', 'Edit the AI draft');
    draft.append(textP, editor);
    card.appendChild(draft);

    // Objective is editable: the model's read of "what this reply should
    // cause" is a guess, and the human usually knows better. Changing it
    // re-drafts against the new intent rather than only relabelling the card.
    var obj = el('div', 'sonar-objective');
    var objHead = el('div', 'sonar-objective-head');
    objHead.append(el('span', 'sonar-objective-label', 'Objective'),
                   el('span', 'sonar-objective-hint', 'click to change'));
    obj.appendChild(objHead);

    var objText = el('button', 'sonar-objective-text sonar-objective-btn',
                     d.objective || 'No objective set — click to choose one');
    objText.type = 'button';
    objText.setAttribute('aria-haspopup', 'listbox');
    obj.appendChild(objText);

    var picker = el('div', 'sonar-objective-picker');
    picker.hidden = true;
    OBJECTIVES.forEach(function (o) {
      var b = el('button', 'sonar-objective-option', o);
      b.type = 'button';
      if (o === d.objective) b.classList.add('sonar-objective-option-on');
      b.addEventListener('click', function () { chooseObjective(o); });
      picker.appendChild(b);
    });
    var customForm = document.createElement('form');
    customForm.className = 'sonar-objective-custom';
    var customInput = document.createElement('input');
    customInput.type = 'text';
    customInput.className = 'input sonar-objective-input';
    customInput.placeholder = 'Type your own objective for this draft\u2026';
    customInput.setAttribute('aria-label', 'Custom objective');
    var customGo = el('button', 'btn sonar-objective-go', 'Set');
    customGo.type = 'submit';
    customForm.append(customInput, customGo);
    customForm.addEventListener('submit', function (e) {
      e.preventDefault();
      var v = customInput.value.trim();
      if (v) chooseObjective(v);
    });
    picker.appendChild(customForm);
    obj.appendChild(picker);

    objText.addEventListener('click', function () {
      picker.hidden = !picker.hidden;
      objText.classList.toggle('sonar-objective-open', !picker.hidden);
      if (!picker.hidden) customInput.focus();
    });

    function chooseObjective(value) {
      picker.hidden = true;
      objText.classList.remove('sonar-objective-open');
      objText.textContent = value;
      S.draft.objective = value;
      emit({ type: 'set_objective', post_id: d.post_id, objective: value });
      flashNote('Objective set \u2014 redrafting for: ' + value);
    }

    card.appendChild(obj);

    var whyToggle = el('button', 'sheet-why-toggle');
    whyToggle.type = 'button';
    whyToggle.setAttribute('aria-expanded', 'false');
    whyToggle.setAttribute('aria-controls', 'sonar-why');
    whyToggle.textContent = 'Why I chose this';
    var sparkle = svg('sparkle');
    sparkle.style.width = '15px';
    sparkle.style.height = '15px';
    sparkle.style.flex = 'none';
    sparkle.style.color = 'var(--color-accent-green)';
    whyToggle.appendChild(sparkle);
    var caretWrap = el('span', 'sheet-caret');
    caretWrap.appendChild(svg('caret'));
    whyToggle.appendChild(caretWrap);
    card.appendChild(whyToggle);

    var whyBody = el('div', 'sheet-why-body');
    whyBody.id = 'sonar-why';
    whyBody.hidden = true;
    var whyRows = {
      target: appendWhyRow(whyBody, 'Target'),
      segment: appendWhyRow(whyBody, 'Segment'),
      timing: appendWhyRow(whyBody, 'Timing'),
      tactic: appendWhyRow(whyBody, 'Tactic'),
      rules: appendWhyRow(whyBody, 'Rules Applied'),
      effect: appendWhyRow(whyBody, 'Expected Effect'),
    };
    card.appendChild(whyBody);

    whyToggle.addEventListener('click', function () {
      var openNow = whyBody.hidden;
      whyBody.hidden = !openNow;
      whyToggle.setAttribute('aria-expanded', String(openNow));
      whyToggle.classList.toggle('sheet-why-open', openNow);
    });

    var axes = d.axes_used || {};
    var segmentDecode = resolveAxisLabel(S.playbook, 'segments', axes.segment) || human(axes.segment) || '';
    whyRows.target.textContent = d.target || segmentDecode || '—';
    whyRows.segment.textContent = segmentDecode || '—';
    whyRows.timing.textContent = resolveAxisLabel(S.playbook, 'timing', axes.timing) || human(axes.timing) || '—';
    whyRows.tactic.textContent = d.tactic || human(axes.tactic) || '—';
    whyRows.rules.textContent = resolveRuleLabels(S.playbook, (d.rules_applied && d.rules_applied.length ? d.rules_applied : axes.style_rules)) || '—';
    whyRows.effect.textContent = d.rationale || '—';

    if (d.why_lines && d.why_lines.length) {
      for (var li = 0; li < d.why_lines.length; li++) {
        var evRow = appendWhyRow(whyBody, 'Evidence');
        evRow.classList.add('sheet-why-evidence');
        evRow.textContent = d.why_lines[li];
      }
    }

    var actions = el('div', 'sheet-actions');
    var copyBtn = el('button', 'btn btn-ghost', 'Copy');
    copyBtn.type = 'button';
    var editBtn = el('button', 'btn btn-ghost', '\u270e Edit Text');
    editBtn.type = 'button';
    var discardBtn = el('button', 'btn btn-ghost sonar-discard', 'Discard');
    discardBtn.type = 'button';
    var sendBtn = el('button', 'btn sheet-send', 'Send');
    sendBtn.type = 'button';
    actions.append(copyBtn, editBtn, discardBtn, sendBtn);
    card.appendChild(actions);

    var form = document.createElement('form');
    form.className = 'sheet-instruct';
    var input = document.createElement('input');
    input.type = 'text';
    input.className = 'input sheet-instruct-input';
    input.placeholder = '\u270d\u270f\u2728 Instruct AI\u2026';
    input.autocomplete = 'off';
    input.setAttribute('aria-label', 'Teach the AI how to improve');
    var learnBtn = el('button', 'btn sheet-learn-btn', 'Learn & redraft');
    learnBtn.type = 'submit';
    form.append(input, learnBtn);
    card.appendChild(form);

    var note = el('p', 'sheet-learn-note', '');
    note.setAttribute('role', 'status');
    // A note pushed by the host (e.g. "Learned: … — redrafted.") outlives the
    // re-render that delivers the new draft, so show it straight away.
    if (S.note) {
      note.textContent = S.note;
      note.hidden = false;
    } else {
      note.hidden = true;
    }
    card.appendChild(note);

    function currentText() {
      return editor.hidden ? textP.textContent : editor.value;
    }

    copyBtn.addEventListener('click', function () {
      copyText(currentText()).then(function (ok) {
        flashNote(ok ? 'Draft copied to clipboard.' : "Couldn't copy — select the text and copy manually.");
      });
    });

    editBtn.addEventListener('click', function () {
      if (editor.hidden) {
        editor.value = textP.textContent;
        textP.hidden = true;
        editor.hidden = false;
        editBtn.textContent = '\u2713 Done editing';
        editor.focus();
      } else {
        var before = textP.textContent;
        var after = editor.value;
        textP.textContent = after;
        editor.hidden = true;
        textP.hidden = false;
        editBtn.textContent = '\u270e Edit Text';
        if (after !== before) {
          emit({ type: 'edit', post_id: d.post_id, text: after });
          S.draft = { ...d, text: after };
          flashNote('Edit queued for the learning loop.');
        }
      }
    });

    sendBtn.addEventListener('click', function () {
      emit({ type: 'send', post_id: d.post_id, text: currentText() });
      flashNote('Proposed — you press send. Nothing auto-sends.');
    });

    discardBtn.addEventListener('click', function () {
      emit({ type: 'discard', post_id: d.post_id });
      S.draft = null;
      flashNote('Discarded — counted as negative evidence.');
      render();
    });

    form.addEventListener('submit', function (e) {
      e.preventDefault();
      var feedback = input.value.trim();
      if (!feedback) return;
      emit({ type: 'instruct', post_id: d.post_id, feedback: feedback });
      input.value = '';
      // The host induces a rule and then redrafts this same post; both legs
      // take an LLM round trip, so say what is happening rather than claiming
      // it is already done. S.note replaces this once the host reports back.
      learnBtn.disabled = true;
      learnBtn.textContent = 'Learning…';
      note.textContent = 'Inducing a rule, then redrafting this reply…';
      note.hidden = false;
    });

    function flashNote(msg) {
      note.textContent = msg;
      note.hidden = false;
      clearTimeout(note._t);
      note._t = setTimeout(function () { note.hidden = true; }, 3200);
    }

    panel.appendChild(card);
  }

  function appendWhyRow(container, label) {
    var row = el('div', 'sheet-why-row');
    row.append(el('span', 'sheet-why-label', label), el('span', 'sheet-why-value', '—'));
    container.appendChild(row);
    return row.querySelector('.sheet-why-value');
  }

  function human(id) {
    if (!id) return '';
    return String(id).split(':').pop().replace(/_/g, ' ');
  }

  function resolveAxisLabel(pb, list, id) {
    if (!pb || !id) return null;
    var listData = pb[list];
    if (!listData) return null;
    for (var i = 0; i < listData.length; i++) {
      if (listData[i].id === id) return formatMatch(listData[i].match);
    }
    return null;
  }

  function resolveRuleLabels(pb, ids) {
    if (!pb || !ids || !pb.style_rules) return '';
    var texts = [];
    for (var i = 0; i < ids.length; i++) {
      var id = ids[i];
      var found = null;
      for (var j = 0; j < pb.style_rules.length; j++) {
        if (pb.style_rules[j].id === id) { found = pb.style_rules[j]; break; }
      }
      texts.push(found ? (found.text || id) : id);
    }
    return texts.join('; ');
  }

  function formatMatch(match) {
    if (!match) return '';
    var keys = Object.keys(match);
    if (keys.length === 0) return '';
    if (keys.length === 1) return keys[0] + ' = ' + match[keys[0]];
    return keys.map(function (k) { return String(match[k]).replace(/_/g, ' '); }).join(' \u00b7 ');
  }

  function evidenceStr(entry) {
    var ev = (entry && entry.evidence) || {};
    var trials = ev.trials || 0;
    var successes = ev.successes || 0;
    var rate = pct(ev.rate != null ? ev.rate : (trials ? successes / trials : 0));
    var conf;
    if (entry.state === 'avoided') {
      conf = '\u2264' + pct(ev.wilson_high) + '%';
    } else {
      conf = '\u2265' + pct(ev.wilson_low) + '%';
    }
    return successes + '/' + trials + ' \u2014 ' + rate + '% (' + conf + ' at 90%)';
  }

  /* ── playbook panel ──────────────────────────────────────────────────── */

  function renderPlaybookPanel(panel) {
    panel.replaceChildren();
    var pb = S.playbook;
    if (!pb) {
      var empty = el('div', 'brain-empty');
      empty.append(svg('book'), el('span', null, 'No playbook loaded yet.'));
      panel.appendChild(empty);
      return;
    }

    var wrap = el('div', 'brain-wrap');

    var personaCard = el('section', 'brain-persona');
    var personaHead = el('div', 'brain-persona-head');
    var label = el('span', 'brain-label', 'Persona');
    var immutable = el('span', 'brain-immutable');
    immutable.append(svg('lock'), document.createTextNode(' immutable'));
    personaHead.append(label, immutable);
    var personaText = el('p', 'brain-persona-text', pb.persona || '');
    personaCard.append(personaHead, personaText);
    wrap.appendChild(personaCard);

    wrap.appendChild(el('p', 'brain-hint', 'Edits are user-owned — learning never overwrites a pinned rule, a disabled rule, the persona, or the guardrails.'));

    var sections = [
      { list: 'style_rules', label: 'Style Rules', sub: 'message', renderEntry: renderStyleRule },
      { list: 'segments', label: 'Targeting', sub: 'segments', renderEntry: renderAxisEntry },
      { list: 'timing', label: 'Timing', sub: 'timing', renderEntry: renderAxisEntry },
      { list: 'tactics', label: 'Tactics', sub: 'tactics', renderEntry: renderAxisEntry },
      { list: 'formats', label: 'Formats', sub: 'formats', renderEntry: renderAxisEntry },
      { list: 'next_actions', label: 'Next Actions', sub: 'next_actions', renderEntry: renderAxisEntry },
    ];

    for (var s = 0; s < sections.length; s++) {
      var sec = sections[s];
      var data = pb[sec.list];
      if (!data || !data.length) continue;
      var section = el('section', 'sonar-section');
      var listHead = el('div', 'brain-list-head');
      var headLabel = el('span', 'brain-label', sec.label);
      var headCount = el('span', 'brain-count', data.length + ' \u00b7 ' + sec.sub);
      listHead.append(headLabel, headCount);
      var list = el('div', 'brain-list');
      for (var i = 0; i < data.length; i++) list.appendChild(sec.renderEntry(data[i], sec.list));
      section.append(listHead, list);
      wrap.appendChild(section);
    }

    if (S.undo) wrap.appendChild(renderUndoBar());

    panel.appendChild(wrap);
  }

  function renderStyleRule(rule, listName) {
    var row = el('div', 'brain-rule' + (rule.enabled === false ? ' brain-rule-off' : ''));

    var toggle = document.createElement('button');
    toggle.type = 'button';
    toggle.className = 'brain-switch';
    toggle.setAttribute('role', 'switch');
    toggle.setAttribute('aria-checked', String(rule.enabled !== false));
    toggle.setAttribute('aria-label', 'Toggle rule: ' + (rule.text || rule.id));
    toggle.addEventListener('click', function () {
      var enabled = rule.enabled !== false;
      emit({ type: 'toggle_rule', rule_id: rule.id, enabled: !enabled });
      rule.enabled = !enabled;
      render();
    });

    var body = el('div', 'brain-rule-body');
    var text = el('span', 'brain-rule-text', rule.text || rule.id);
    body.appendChild(text);
    if (rule.source) {
      body.appendChild(el('span', 'brain-rule-source', 'Learned from: "' + rule.source + '"'));
    }
    row.append(toggle, body);

    if (rule.applied > 0) {
      row.appendChild(el('span', 'brain-rule-used', rule.applied === 1 ? 'Used once' : 'Used ' + rule.applied + '\u00d7'));
    }

    var pin = document.createElement('button');
    pin.type = 'button';
    pin.className = 'sonar-pin' + (rule.pinned ? ' sonar-pin-on' : '');
    pin.setAttribute('aria-label', rule.pinned ? 'Unpin rule (learning may remove it)' : 'Pin rule (learning never removes it)');
    pin.setAttribute('aria-pressed', String(!!rule.pinned));
    pin.appendChild(svg('pin'));
    pin.addEventListener('click', function () {
      rule.pinned = !rule.pinned;
      emit({ type: 'playbook_edit', field: 'style_rules', rule_id: rule.id, patch: { pinned: rule.pinned } });
      render();
    });
    row.appendChild(pin);

    var edit = document.createElement('button');
    edit.type = 'button';
    edit.className = 'sonar-edit';
    edit.setAttribute('aria-label', 'Edit rule text');
    edit.appendChild(svg('pencil'));
    edit.addEventListener('click', function () {
      var input = document.createElement('input');
      input.type = 'text';
      input.className = 'sonar-rule-editor';
      input.value = rule.text || '';
      input.setAttribute('aria-label', 'Rule text');
      body.replaceChildren(input);
      row.querySelector('.sonar-pin').hidden = true;
      edit.hidden = true;
      var del = row.querySelector('.brain-rule-delete');
      if (del) del.hidden = true;
      input.focus();
      input.addEventListener('keydown', function (e) {
        if (e.key === 'Enter') { e.preventDefault(); commit(); }
        if (e.key === 'Escape') { body.replaceChildren(text); restore(); }
      });
      input.addEventListener('blur', function () {
        if (body.querySelector('.sonar-rule-editor')) commit();
      });
      function commit() {
        var next = input.value.trim();
        if (next && next !== (rule.text || '')) {
          rule.text = next;
          emit({ type: 'playbook_edit', field: 'style_rules', rule_id: rule.id, patch: { text: next } });
        }
        text.textContent = rule.text;
        body.replaceChildren(text);
        if (rule.source) body.appendChild(el('span', 'brain-rule-source', 'Learned from: "' + rule.source + '"'));
        restore();
      }
      function restore() {
        row.querySelector('.sonar-pin').hidden = false;
        edit.hidden = false;
        if (del) del.hidden = false;
      }
    });
    row.appendChild(edit);

    var del = document.createElement('button');
    del.type = 'button';
    del.className = 'brain-rule-delete';
    del.setAttribute('aria-label', 'Delete rule: ' + (rule.text || rule.id));
    del.appendChild(svg('trash'));
    del.addEventListener('click', function () {
      if (S.undo && S.undo.timer) clearTimeout(S.undo.timer);
      S.undo = {
        rule: rule,
        listName: listName,
        id: 'undo-' + (++S.undoSeq),
        timer: setTimeout(function () { S.undo = null; render(); }, 5000),
      };
      emit({ type: 'playbook_edit', field: 'style_rules', rule_id: rule.id, patch: { deleted: true } });
      removeRule(pb, rule.id);
      render();
    });
    row.appendChild(del);

    return row;
  }

  function renderAxisEntry(entry, listName) {
    var row = el('div', 'sonar-axis');

    var top = el('div', 'sonar-axis-top');
    var match = el('span', 'sonar-axis-match', formatMatch(entry.match) || entry.id);
    top.appendChild(match);

    var stateChip = el('span', 'sonar-state sonar-state-' + (entry.state || 'exploring'), entry.state || 'exploring');
    top.appendChild(stateChip);
    row.appendChild(top);

    // Evidence as a bar, not only a number: the fill is the observed success
    // rate and the notch is the Wilson lower bound — the figure promotion
    // actually keys off. Seeing the gap between them is the whole point.
    var ev = entry.evidence || {};
    var trials = Number(ev.trials || 0);
    var rate = trials ? Number(ev.successes || 0) / trials : 0;
    var bar = el('div', 'sonar-bar');
    var fill = el('div', 'sonar-bar-fill');
    fill.style.width = Math.round(rate * 100) + '%';
    bar.appendChild(fill);
    if (trials > 0) {
      var notch = el('div', 'sonar-bar-notch');
      notch.style.left = Math.min(99, Math.round(pct(ev.wilson_low))) + '%';
      notch.title = 'Wilson lower bound at 90%';
      bar.appendChild(notch);
    }
    if (trials === 0) bar.classList.add('sonar-bar-empty');
    row.appendChild(bar);

    var foot = el('div', 'sonar-axis-foot');
    foot.appendChild(el('span', 'sonar-evidence', evidenceStr(entry)));

    var sel = document.createElement('select');
    sel.className = 'sonar-axis-select';
    sel.setAttribute('aria-label', 'State for ' + (entry.id || match.textContent));
    var states = ['exploring', 'preferred', 'avoided'];
    for (var i = 0; i < states.length; i++) {
      var opt = document.createElement('option');
      opt.value = states[i];
      opt.textContent = states[i];
      opt.selected = (entry.state || 'exploring') === states[i];
      sel.appendChild(opt);
    }
    sel.addEventListener('change', function () {
      var next = sel.value;
      if (next !== entry.state) {
        entry.state = next;
        emit({ type: 'playbook_edit', field: listName, axis_id: entry.id, patch: { state: next } });
        render();
      }
    });
    foot.appendChild(sel);

    var discards = (entry.evidence && entry.evidence.discards) || 0;
    if (discards > 0) foot.appendChild(el('span', 'sonar-evidence', 'discards ' + discards));

    row.appendChild(foot);
    return row;
  }

  function removeRule(pb, ruleId) {
    if (!pb || !pb.style_rules) return;
    for (var i = 0; i < pb.style_rules.length; i++) {
      if (pb.style_rules[i].id === ruleId) {
        pb.style_rules.splice(i, 1);
        return;
      }
    }
  }

  function renderUndoBar() {
    var bar = el('div', 'brain-undo');
    var text = el('span', 'brain-undo-text', 'Removed "' + (S.undo.rule.text || S.undo.rule.id) + '"');
    var undoBtn = el('button', 'brain-undo-btn', 'Undo');
    undoBtn.type = 'button';
    undoBtn.addEventListener('click', function () {
      if (!S.undo) return;
      clearTimeout(S.undo.timer);
      var u = S.undo;
      S.undo = null;
      if (u.listName === 'style_rules' && S.playbook) {
        S.playbook.style_rules = S.playbook.style_rules || [];
        S.playbook.style_rules.push(u.rule);
        emit({ type: 'playbook_edit', field: 'style_rules', rule_id: u.rule.id, patch: { deleted: false, rule: u.rule } });
      }
      render();
    });
    bar.append(text, undoBtn);
    return bar;
  }

  /* ── activity panel ──────────────────────────────────────────────────── */

  var KIND_LABEL = {
    proposed: 'draft', edited: 'edited', sent: 'sent',
    discarded: 'discarded', observed: 'result', promotion: 'learned',
    status: 'note',
  };

  var FILTERS = [
    { key: 'all', label: 'All' },
    { key: 'replies', label: 'Replies', kinds: ['proposed', 'sent', 'edited', 'discarded'] },
    { key: 'learning', label: 'Learning', kinds: ['observed', 'promotion'] },
  ];

  /* Records carry no author before this build, and follow-ups never carry one
     at all (a CommentRef has no author field). Resolve it from the `proposed`
     record for the same post — which also repairs older records. */
  function authorFor(item, all) {
    if (item.author) return item.author;
    if (!item.post_id) return '';
    for (var i = 0; i < all.length; i++) {
      if (all[i].post_id === item.post_id && all[i].author) return all[i].author;
    }
    return '';
  }

  /* A record's `text` may be a machine payload: before the fetchComment fix a
     failed body-parse landed the whole JSON blob here. Never print that. */
  function looksLikeJson(t) {
    if (!t) return false;
    var s = String(t).trim();
    if (!s) return false;
    if (s.charAt(0) === '{' || s.charAt(0) === '[') return true;
    return s.indexOf('"$type"') !== -1 || s.indexOf('urn:li:') === 0;
  }

  function quoteOf(item) {
    var t = item.draft_text || item.text || '';
    if (looksLikeJson(t)) return '';
    t = String(t).replace(/\s+/g, ' ').trim();
    if (!t) return '';
    return t.length > 110 ? t.slice(0, 110) + '…' : t;
  }

  /* One plain-English line per record. The panel is read live, on a screen,
     by someone deciding whether to trust the thing — not a log tail. */
  function article(word) {
    return /^[aeiou]/i.test(word || '') ? 'an ' : 'a ';
  }

  function summarize(item, all) {
    var who = authorFor(item, all);
    var to = who ? ' to ' + who : '';
    var forWho = who ? ' for ' + who : '';
    var tactic = item.tactic ? item.tactic + ' ' : '';
    switch (item.kind) {
      case 'proposed':
        return 'Drafted ' + (item.tactic ? article(item.tactic) : 'a ')
             + tactic + 'reply' + to;
      case 'sent':
        return 'You sent a reply' + to;
      case 'edited':
        return 'You edited the reply' + to + ' before sending';
      case 'discarded':
        return 'Discarded the draft' + forWho;
      case 'observed':
        var n = Number(item.replies || 0);
        var base = n === 0 ? 'Checked back — no replies yet'
                           : 'Checked back — ' + n + (n === 1 ? ' reply' : ' replies');
        if (item.poster_replied) base += ', including the author';
        return base + (who ? ' (' + who + ')' : '');
      case 'promotion':
        return item.text || 'Playbook updated';
      default:
        return item.text || item.kind || '';
    }
  }

  /* `status` was never written by Activity.log, so the old panel rendered
     String(status || 'pending') — i.e. "pending" on every row, forever. */
  function statusFor(item) {
    switch (item.kind) {
      case 'sent': return 'sent';
      case 'edited': return 'edited';
      case 'discarded': return 'discard';
      case 'promotion': return 'learned';
      case 'observed':
        if (Number(item.replies || 0) > 0 || item.poster_replied) return 'ok';
        return item.resolved === false ? 'pending' : 'failure';
      case 'proposed': return 'awaiting you';
      default: return 'note';
    }
  }

  function renderActivityPanel(panel) {
    panel.replaceChildren();
    var all = (S.activity || []).slice();
    all.sort(function (a, b) {
      return String(b.at || '').localeCompare(String(a.at || ''));
    });

    var active = FILTERS.filter(function (f) { return f.key === S.activityFilter; })[0]
              || FILTERS[0];
    var items = active.kinds
      ? all.filter(function (i) { return active.kinds.indexOf(i.kind) !== -1; })
      : all;

    var wrap = el('div', 'activity-wrap');

    var head = el('div', 'activity-head');
    var headText = el('div', 'activity-head-text');
    headText.appendChild(el('h2', 'activity-title', 'Activity'));
    headText.appendChild(el('div', 'activity-sub',
      all.length + (all.length === 1 ? ' event' : ' events') + ' this session'));
    var actions = el('div', 'activity-actions');
    var clearBtn = el('button', 'btn btn-ghost activity-clear', 'Archive');
    clearBtn.type = 'button';
    clearBtn.title = 'Archive the trail on disk and start a clean list';
    clearBtn.addEventListener('click', function () {
      emit({ type: 'clear_activity' });
      S.activity = [];
      render();
    });
    actions.appendChild(clearBtn);
    head.append(headText, actions);
    wrap.appendChild(head);

    var chips = el('div', 'activity-filters');
    FILTERS.forEach(function (f) {
      var n = f.kinds
        ? all.filter(function (i) { return f.kinds.indexOf(i.kind) !== -1; }).length
        : all.length;
      var b = el('button', 'activity-filter' +
        (f.key === active.key ? ' activity-filter-on' : ''), f.label);
      b.type = 'button';
      b.appendChild(el('span', 'activity-filter-count', n));
      b.addEventListener('click', function () { S.activityFilter = f.key; render(); });
      chips.appendChild(b);
    });
    wrap.appendChild(chips);

    var list = el('div', 'activity-list');
    if (items.length === 0) {
      var empty = el('div', 'activity-empty');
      empty.append(svg('clock'), el('span', null,
        all.length ? 'Nothing in this filter yet.'
                   : 'No activity yet — click SONAR on a post to draft a reply.'));
      list.appendChild(empty);
    } else {
      for (var i = 0; i < items.length; i++) {
        list.appendChild(renderActivityItem(items[i], all));
      }
    }
    wrap.appendChild(list);
    panel.appendChild(wrap);
  }

  function renderActivityItem(item, all) {
    var kind = item.kind || 'note';
    var promotion = kind === 'promotion';
    var row = el('div', 'activity-row' +
      (promotion ? ' activity-row-auto activity-row-promotion' : ''));

    var main = el('div', 'activity-main');

    var top = el('div', 'activity-top');
    var chip = el('span', 'activity-chip activity-chip-' + kind, KIND_LABEL[kind] || kind);
    if (promotion) chip.appendChild(svg('bolt'));
    top.appendChild(chip);
    // Only show the status when it adds something — "SENT / sent" twice in a
    // row is noise.
    var st = statusFor(item);
    if (st !== (KIND_LABEL[kind] || kind)) {
      top.appendChild(el('span',
        'activity-status activity-status-' + st.replace(/[^a-z]/g, ''), st));
    }
    top.appendChild(el('span', 'activity-when', formatTime(item.at)));
    main.appendChild(top);

    main.appendChild(el('p', 'activity-text' + (promotion ? ' promotion' : ''),
                        summarize(item, all)));

    var quote = quoteOf(item);
    if (quote && kind !== 'promotion') {
      main.appendChild(el('blockquote', 'activity-quote', quote));
    }

    // The full record stays available — it is the audit trail — just folded
    // away. Open/closed survives a background re-render via S.openDetails.
    var key = String(item.at || '') + ':' + kind + ':' + String(item.post_id || '');
    var det = document.createElement('details');
    det.className = 'activity-details';
    if (S.openDetails[key]) det.open = true;
    var sum = document.createElement('summary');
    sum.textContent = 'record';
    det.appendChild(sum);
    var pre = el('pre', 'activity-json');
    try { pre.textContent = JSON.stringify(item, null, 2); }
    catch (e) { pre.textContent = String(item); }
    det.appendChild(pre);
    det.addEventListener('toggle', function () {
      if (det.open) S.openDetails[key] = true; else delete S.openDetails[key];
    });
    main.appendChild(det);

    row.appendChild(main);
    return row;
  }

  function formatTime(at) {
    if (at == null) return '';
    var d = at instanceof Date ? at : new Date(at);
    if (isNaN(d.getTime())) return String(at);
    return d.toLocaleString([], { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' });
  }

  /* ── clipboard ───────────────────────────────────────────────────────── */

  function copyText(text) {
    if (navigator.clipboard && global.isSecureContext) {
      try {
        return navigator.clipboard.writeText(text).then(function () { return true; }, function () {
          return legacyCopy(text);
        });
      } catch (err) {
        return legacyCopy(text);
      }
    }
    return legacyCopy(text);
  }

  function legacyCopy(text) {
    try {
      var ta = document.createElement('textarea');
      ta.value = text;
      ta.setAttribute('readonly', '');
      ta.style.position = 'fixed';
      ta.style.top = '-9999px';
      ta.style.opacity = '0';
      document.body.appendChild(ta);
      ta.select();
      ta.setSelectionRange(0, ta.value.length);
      var ok = document.execCommand('copy');
      ta.remove();
      return Promise.resolve(ok);
    } catch (err) {
      return Promise.resolve(false);
    }
  }

  /* ── MutationObserver feed attach ────────────────────────────────────── */

  function attachFeed(containerEl, opts) {
    opts = opts || {};
    if (!containerEl) return null;
    var cardSelector = opts.cardSelector || 'article';
    var postIdOf = opts.postId || function (card) {
      return card.dataset.postId || card.dataset.post || card.id || '';
    };
    var onAffordance = opts.onAffordance;

    function attachToCard(card) {
      if (card.__sonarHooked) return;
      card.__sonarHooked = true;
      var btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'sonar-affordance';
      btn.setAttribute('data-sonar', '');
      btn.textContent = 'Sonar';
      btn.title = 'Open Sonar';
      btn.setAttribute('aria-label', 'Open Sonar for ' + (postIdOf(card) || 'this post'));
      btn.addEventListener('click', function (e) {
        e.preventDefault();
        e.stopPropagation();
        if (typeof onAffordance === 'function') {
          onAffordance(card, btn);
        } else {
          SonarOverlay.toggle();
        }
      });
      if (typeof opts.insertInto === 'function') {
        opts.insertInto(card, btn);
      } else {
        card.appendChild(btn);
      }
    }

    function process() {
      var cards = containerEl.querySelectorAll(cardSelector);
      for (var i = 0; i < cards.length; i++) attachToCard(cards[i]);
    }

    var observer = new MutationObserver(function () {
      process();
    });
    observer.observe(containerEl, { childList: true, subtree: true });
    process();

    return observer;
  }

  /* ── public surface ──────────────────────────────────────────────────── */

  var SonarOverlay = {
    mount: mount,
    attachFeed: attachFeed,
    update: update,
    showDraft: showDraft,
    clear: clear,
    open: open,
    close: close,
    toggle: toggle,
    toggleCollapse: toggleCollapse,
    emit: emit,
    version: function () {
      return (S.playbook && S.playbook.version) || null;
    },
  };

  global.SonarOverlay = SonarOverlay;
  return SonarOverlay;
})(typeof window !== 'undefined' ? window : (typeof globalThis !== 'undefined' ? globalThis : this));
