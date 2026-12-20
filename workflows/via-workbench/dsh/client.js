// DSH browser entry. No external dependencies beyond the host's React.
window.__ModuleLoader__.load({
  id: "@local/dsh-via-workbench",
  factory: (require) => {
    const React = require("react");
    const h = React.createElement;
    const id = "via-workbench";
    const title = "过孔优化";
    const api = "/api/hfss-via";
    const shellVersion = "2.1.15";

    const hostApi = { sidebarRight: null, sessions: null, uiWorkspace: null };
    const hostListeners = new Set();
    function notifyHost() { for (const fn of hostListeners) fn(); }
    function useHostApi() {
      const [, bump] = React.useReducer(n => n + 1, 0);
      React.useEffect(() => {
        hostListeners.add(bump);
        return () => hostListeners.delete(bump);
      }, []);
      return hostApi;
    }

    async function fetchTaskSession(query) {
      const res = await fetch(api + "/task-session?" + query, {
        method: "GET", cache: "no-store", headers: { "x-via-workbench": "1" }
      });
      if (!res.ok) return null;
      return res.json();
    }

    async function saveTaskSession(taskId, sessionId, taskName) {
      const res = await fetch(api + "/task-session", {
        method: "POST", cache: "no-store",
        headers: { "content-type": "application/json", "x-via-workbench": "1" },
        body: JSON.stringify({ taskId, sessionId, title: taskName || "" })
      });
      if (!res.ok) throw new Error("无法保存任务与对话的绑定");
      return res.json();
    }

    async function openTaskChat({ taskId, taskName, cwd, prompt, send }) {
      const { sessions, uiWorkspace, sidebarRight } = hostApi;
      if (!sessions?.create || !uiWorkspace?.openSession) {
        throw new Error("当前 DSH 环境不支持直接打开任务专属对话");
      }
      if (typeof taskId !== "string" || !/^[0-9a-f]{14}$/.test(taskId)) {
        throw new Error("任务编号无效");
      }
      let sessionId = null;
      try {
        const saved = await fetchTaskSession("taskId=" + encodeURIComponent(taskId));
        if (saved?.sessionId) {
          let byId = sessions.list?.getSnapshot?.()?.byId;
          if (!byId || !(saved.sessionId in byId)) {
            await sessions.refresh?.().catch(() => {});
            byId = sessions.list?.getSnapshot?.()?.byId;
          }
          if (!byId || saved.sessionId in byId) sessionId = saved.sessionId;
        }
      } catch { /* fall through and create a fresh session */ }

      const label = taskName ? "过孔 · " + taskName : "过孔任务 " + taskId;
      if (!sessionId) {
        try {
          sessionId = await sessions.create(cwd ? { cwd } : {});
        } catch {
          sessionId = await sessions.create({});
        }
        await saveTaskSession(taskId, sessionId, taskName);
        if (typeof sessions.using === "function") {
          sessions.using(sessionId, { source: "via-workbench", connection: false }, async ref => {
            await ref.binding?.session?.rename?.(label);
          }).catch(() => {});
        }
      }

      remember("hfss-via:view:chat:" + sessionId, "task/" + taskId);
      uiWorkspace.openSession(sessionId);
      const dock = () => {
        try { sidebarRight?.openTabIn?.(sessionId, id); } catch { /* ignore while mounting */ }
      };
      dock();
      if (typeof setTimeout === "function") {
        setTimeout(dock, 120);
        setTimeout(dock, 380);
      }

      let sent = false;
      if (typeof prompt === "string" && prompt.trim() && prompt.length <= 8192) {
        const clean = prompt.trim();
        if (send && typeof sessions.using === "function") {
          await sessions.using(sessionId, { source: "via-workbench", facets: { conversation: true } }, async ref => {
            const conv = ref.binding?.ctx?.get?.("conversation");
            if (typeof conv?.send === "function") {
              await conv.send(clean);
              sent = true;
            } else if (typeof ref.binding?.session?.prompt === "function") {
              const r = await ref.binding.session.prompt([{ type: "text", text: clean }], "queue");
              if (r?.ok === false) throw new Error(r.error?.message || "发送消息失败");
              sent = true;
            } else if (conv?.input?.requestDraftInitialization) {
              conv.input.requestDraftInitialization(ref.binding, { prompt: clean, whenDraftExists: "append" });
            }
          });
        } else {
          const tryDraft = () => {
            const b = sessions.binding?.(sessionId);
            return b?.ctx?.get?.("conversation")?.input?.requestDraftInitialization?.(
              b, { prompt: clean, whenDraftExists: "append" }
            );
          };
          if (tryDraft() !== "applied" && typeof sessions.using === "function") {
            await sessions.using(sessionId, { source: "via-workbench", connection: false }, async ref => {
              ref.binding?.ctx?.get?.("conversation")?.input?.requestDraftInitialization?.(
                ref.binding, { prompt: clean, whenDraftExists: "append" }
              );
            }).catch(() => {});
          }
        }
      }
      return { ok: true, sessionId, sent };
    }

    function ViaIcon() {
      return h("svg", {
        width: 18, height: 18, viewBox: "0 0 24 24", fill: "none", stroke: "currentColor",
        strokeWidth: 1.7, strokeLinecap: "round", "aria-hidden": true
      },
      h("rect", { x: 2, y: 6, width: 20, height: 12, rx: 6 }),
      h("circle", { cx: 8, cy: 12, r: 2.3 }),
      h("circle", { cx: 16, cy: 12, r: 2.3 }),
      h("path", { d: "M8 2v4m8 12v4" }));
    }

    const actionStyle = {
      display: "inline-flex", alignItems: "center", gap: 5, background: "transparent",
      color: "inherit", border: "1px solid #81949d52", borderRadius: 7, cursor: "pointer",
      padding: "4px 9px", fontSize: 12, whiteSpace: "nowrap"
    };
    function OpenInChat({ openWorkbench }) {
      return h("button", {
        type: "button", style: actionStyle, title: "在当前对话右侧打开过孔优化工作台",
        "aria-label": "打开过孔优化工作台", onClick: openWorkbench
      }, h(ViaIcon), title);
    }

    // Only a display location is restored. The chat key stays in this renderer.
    const views = new Map();
    const bootStates = new WeakMap();
    function bootStateFor(ref) {
      let state = bootStates.get(ref);
      if (!state) {
        state = { booted: false, autoRetried: false, timer: null };
        bootStates.set(ref, state);
      }
      return state;
    }
    function recall(key) {
      try { return window.sessionStorage.getItem(key) || ""; }
      catch { return views.get(key) || ""; }
    }
    function remember(key, selection) {
      if (typeof selection !== "string" || !/^(?:home|(?:board|task)\/[A-Za-z0-9_-]{1,80})$/.test(selection)) return;
      try { window.sessionStorage.setItem(key, selection); }
      catch { views.set(key, selection); }
    }

    function Workbench({ appendDraft, sessionKey }) {
      const frame = React.useRef(null);
      const boot = bootStateFor(frame);
      const services = useHostApi();
      const canTaskChat = Boolean(services.sessions?.create && services.uiWorkspace?.openSession);
      const [boundTaskId, setBoundTaskId] = React.useState(null);
      const [attempt, retry] = React.useReducer(n => n + 1, 0);
      const [status, update] = React.useState(null);
      const [page, showPage] = React.useState(null);
      const [bootFailed, setBootFailed] = React.useState(false);
      const viewKey = "hfss-via:view:" + (sessionKey ? "chat:" + sessionKey : "panel");
      function postChatContext(target, bound = boundTaskId) {
        if (!target) return;
        try {
          target.postMessage({
            type: "hfss-via-chat-context",
            ready: canTaskChat,
            inChat: Boolean(sessionKey),
            boundTaskId: bound || null
          }, location.origin);
        } catch { /* ignore disposed iframe */ }
      }
      React.useEffect(() => {
        let alive = true;
        if (!sessionKey) { setBoundTaskId(null); return; }
        fetchTaskSession("sessionId=" + encodeURIComponent(sessionKey)).then(info => {
          if (!alive) return;
          const tid = info?.taskId || null;
          setBoundTaskId(tid);
          postChatContext(frame.current?.contentWindow, tid);
        }).catch(() => {});
        return () => { alive = false; };
      }, [sessionKey, status?.running]);
      React.useEffect(() => {
        postChatContext(frame.current?.contentWindow, boundTaskId);
      }, [canTaskChat, sessionKey, boundTaskId]);
      function stopBootWatch() {
        if (boot.timer != null && typeof clearTimeout === "function") clearTimeout(boot.timer);
        boot.timer = null;
      }
      function manualRetry() {
        boot.autoRetried = false;
        setBootFailed(false);
        retry();
      }
      React.useEffect(() => {
        boot.autoRetried = false;
      }, [sessionKey]);
      React.useEffect(() => {
        boot.booted = false;
        setBootFailed(false);
        stopBootWatch();
        return stopBootWatch;
      }, [attempt, sessionKey]);
      React.useEffect(() => {
        const controller = new AbortController();
        let next;
        update(null);
        async function check(start) {
          const signal = controller.signal;
          try {
            const response = await fetch(api + (start ? "/start" : "/status"), {
              method: start ? "POST" : "GET", cache: "no-store", signal,
              headers: { "x-via-workbench": "1" }
            });
            const body = await response.json();
            if (signal.aborted) return;
            if (!response.ok || !body.running) throw new Error(body.error || "工作台服务未运行");
            update(body);
            next = setTimeout(() => check(false), 8000);
          } catch (error) {
            if (!signal.aborted) update({ error: error.message || "无法连接工作台" });
          }
        }
        check(true);
        return () => { controller.abort(); clearTimeout(next); };
      }, [attempt]);

      React.useEffect(() => {
        function onMessage(event) {
          const target = frame.current?.contentWindow;
          if (!target || event.origin !== location.origin || event.source !== target) return;
          if (event.data?.type === "hfss-via-location") {
            boot.booted = true;
            stopBootWatch();
            setBootFailed(false);
            const { headline, detail, selection } = event.data;
            if (typeof headline === "string" && typeof detail === "string") {
              remember(viewKey, selection);
              showPage({ viewKey, attempt, headline, detail });
            }
            postChatContext(target, boundTaskId);
            return;
          }
          if (event.data?.type === "hfss-via-chat-ready") {
            postChatContext(target, boundTaskId);
            return;
          }
          if (event.data?.type === "hfss-via-bind-session") {
            const { taskId, taskName, requestId } = event.data;
            (async () => {
              if (!sessionKey) throw new Error("请先在 DSH 对话右侧打开工作台");
              await saveTaskSession(taskId, sessionKey, taskName);
              setBoundTaskId(taskId);
              postChatContext(target, taskId);
              target.postMessage({ type: "hfss-via-task-chat-result", requestId, ok: true, bound: true, sessionId: sessionKey }, location.origin);
            })().catch(err => {
              target.postMessage({ type: "hfss-via-task-chat-result", requestId, ok: false, error: err?.message || "绑定失败" }, location.origin);
            });
            return;
          }
          if (event.data?.type === "hfss-via-task-chat") {
            const { taskId, taskName, cwd, prompt, send, requestId } = event.data;
            if (document.visibilityState !== "visible") {
              target.postMessage({ type: "hfss-via-task-chat-result", requestId, ok: false, error: "当前窗口未在前台" }, location.origin);
              return;
            }
            openTaskChat({ taskId, taskName, cwd, prompt, send }).then(res => {
              target.postMessage({ type: "hfss-via-task-chat-result", requestId, ...res }, location.origin);
            }).catch(err => {
              target.postMessage({ type: "hfss-via-task-chat-result", requestId, ok: false, error: err?.message || "无法打开任务对话" }, location.origin);
            });
            return;
          }
          if (!appendDraft || event.data?.type !== "hfss-via-draft") return;
          const text = event.data.text;
          let ok = false;
          try {
            if (document.visibilityState === "visible" && typeof text === "string" &&
                text.trim() && text.length <= 8192) {
              ok = appendDraft(text) === "applied";
            }
          } catch {
            // DSH can dispose the binding while switching conversations.
            ok = false;
          }
          target.postMessage({ type: "hfss-via-draft-result", ok }, location.origin);
        }
        window.addEventListener("message", onMessage);
        return () => window.removeEventListener("message", onMessage);
      }, [appendDraft, viewKey, attempt, canTaskChat, sessionKey, boundTaskId]);

      function checkBooted() {
        if (boot.booted) return true;
        try {
          if (frame.current?.contentWindow?.__viaBooted) {
            boot.booted = true;
            return true;
          }
        } catch { /* ignore cross-origin or disposed frame */ }
        return false;
      }

      function onFrameLoad() {
        stopBootWatch();
        if (checkBooted()) {
          setBootFailed(false);
          return;
        }
        if (typeof setTimeout !== "function") return;
        // All deferred scripts run before iframe load; if app.js never booted, retry once.
        boot.timer = setTimeout(() => {
          if (checkBooted()) return;
          if (!boot.autoRetried) {
            boot.autoRetried = true;
            retry();
          } else {
            setBootFailed(true);
          }
        }, 1500);
      }

      // /status describes the shared service. Only this iframe knows its task.
      const dag = page?.viewKey === viewKey && page.attempt === attempt ? page : null;
      if (!status?.running) {
        return h("div", { style: { padding: 24, lineHeight: 1.7, overflowWrap: "anywhere" } },
          h("strong", null, title + " · v" + shellVersion),
          h("p", { role: "status" }, status?.error || "正在连接本机工作台…"),
          status?.error && h("button", { type: "button", style: actionStyle, onClick: manualRetry }, "重试"));
      }
      return h("div", {
        style: { display: "flex", flexDirection: "column", minWidth: 0, minHeight: 0,
          height: "100%", width: "100%", flex: 1 }
      },
      h("div", {
        style: { display: "flex", alignItems: "center", gap: 10, fontSize: 12,
          padding: "6px 12px", borderBottom: "1px solid #81949d44" }
      },
      h("span", {
        title: dag?.detail || "", style: { flex: 1, whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis" }
      }, dag?.headline || "本机工作台"),
      h("button", { type: "button", style: actionStyle, onClick: manualRetry }, "重新连接")),
      status.hostVersion!==shellVersion&&h("div", {
        role: "alert", style: { padding: "6px 12px", fontSize: 12, color: "#805200", background: "#fff5dd" }
      }, "DSH 页面和插件版本不一致，请完全退出 DSH 后重新打开。"),
      bootFailed&&h("div", {
        role: "alert", style: { padding: "6px 12px", fontSize: 12, color: "#805200", background: "#fff5dd" }
      }, "工作台页面脚本未完成加载，请点击右上角「重新连接」或重启 DSH。"),
      h("iframe", {
        key: sessionKey, ref: frame, title: "过孔优化工作台", onLoad: onFrameLoad,
        "data-via-selection": recall(viewKey),
        src: api + "/ui/?agent=dsh&shell=" + shellVersion + "&retry=" + attempt + (appendDraft ? "&draft=1" : ""),
        style: { border: 0, width: "100%", minHeight: 0, flex: 1, background: "#f3f6f8" }
      }));
    }

    function registerChat(ctx) {
      const sidebar = ctx.sidebarRight;
      hostApi.sidebarRight = sidebar;
      hostApi.sessions = ctx.sessions;
      notifyHost();
      ctx.effect(() => () => {
        if (hostApi.sidebarRight === sidebar) hostApi.sidebarRight = null;
        if (hostApi.sessions === ctx.sessions) hostApi.sessions = null;
        notifyHost();
      }, "via-workbench: release chat services");
      ctx.effect(() => ctx.sidebarRightTabs.register({
        id, kind: id, priority: "extension", title: () => title,
        guide: [{ id, order: 52, title: () => title, description: () => "查看过孔任务和当前 DAG 节点", icon: ViaIcon }]
      }), "via-workbench: conversation tab");
      ctx.slots.inject("sidebar.right.pane.tab", () => ctx.slots.register({
        name: "sidebar.right.pane.tab", key: id,
        inject: sessionId => ({
          sessionKey: sessionId,
          appendDraft(text) {
            if (!sessionId || sidebar.mounted.getSnapshot() !== sessionId) return "blocked";
            const binding = ctx.sessions.binding(sessionId);
            return binding?.ctx.get("conversation")?.input.requestDraftInitialization(
              binding, { prompt: text, whenDraftExists: "append" }
            );
          }
        })
      }, Workbench));
      ctx.slots.inject("conversation.session.header.utilities", () => ctx.slots.register({
        name: "conversation.session.header.utilities", id, order: 32,
        inject: sessionId => ({ openWorkbench: () => sidebar.openTabIn(sessionId, id) })
      }, OpenInChat));
    }

    function apply(ctx) {
      ctx.slots.inject("main", () => ctx.slots.register({ name: "main", key: id }, Workbench));
      ctx.slots.inject("sidebar.panellist", () => ctx.slots.register({
        name: "sidebar.panellist", id, order: 34, label: () => title
      }, ViaIcon));
      // Keep the top-level page available on profiles without the conversation UI.
      ctx.inject(["sidebarRight", "sidebarRightTabs", "sessions"], registerChat);
      ctx.inject(["uiWorkspace"], w => {
        hostApi.uiWorkspace = w.uiWorkspace;
        notifyHost();
        w.effect(() => () => {
          if (hostApi.uiWorkspace === w.uiWorkspace) hostApi.uiWorkspace = null;
          notifyHost();
        }, "via-workbench: release uiWorkspace");
      });
    }
    return { inject: ["slots"], apply };
  }
});
