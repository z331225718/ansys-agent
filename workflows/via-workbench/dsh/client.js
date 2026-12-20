// DSH browser entry. No external dependencies beyond the host's React.
window.__ModuleLoader__.load({
  id: "@local/dsh-via-workbench",
  factory: (require) => {
    const React = require("react");
    const h = React.createElement;
    const id = "via-workbench";
    const title = "过孔优化";
    const api = "/api/hfss-via";
    const shellVersion = "2.1.17";
    const TASK_CHAT_SLOT = "via.task.conversation";
    const SPLIT_KEY = "hfss-via:split-pct";

    const hostApi = { sidebarRight: null, sessions: null, uiWorkspace: null, layout: null };
    const hostListeners = new Set();
    const inFlightSessions = new Map();
    function notifyHost() { for (const fn of hostListeners) fn(); }
    function useHostApi() {
      const [, bump] = React.useReducer(n => n + 1, 0);
      React.useEffect(() => {
        hostListeners.add(bump);
        return () => hostListeners.delete(bump);
      }, []);
      return hostApi;
    }

    function readSplitPct() {
      try {
        const v = Number(window.localStorage.getItem(SPLIT_KEY));
        if (Number.isFinite(v) && v >= 35 && v <= 78) return v;
      } catch { /* ignore */ }
      return 60;
    }
    function saveSplitPct(v) {
      try { window.localStorage.setItem(SPLIT_KEY, String(Math.round(v))); } catch { /* ignore */ }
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

    async function ensureTaskSession({ taskId, taskName, cwd }) {
      const { sessions } = hostApi;
      if (!sessions?.create) throw new Error("当前 DSH 环境不支持创建任务专属对话");
      if (typeof taskId !== "string" || !/^[0-9a-f]{14}$/.test(taskId)) {
        throw new Error("任务编号无效");
      }
      if (inFlightSessions.has(taskId)) return inFlightSessions.get(taskId);
      const work = (async () => {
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
        return sessionId;
      })();
      inFlightSessions.set(taskId, work);
      try {
        return await work;
      } finally {
        if (inFlightSessions.get(taskId) === work) inFlightSessions.delete(taskId);
      }
    }

    async function deliverPrompt(sessionId, prompt, send) {
      const { sessions } = hostApi;
      if (!sessions || typeof prompt !== "string" || !prompt.trim() || prompt.length > 8192) return false;
      const clean = prompt.trim();
      let sent = false;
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
      return sent;
    }

    async function openTaskChatExternal({ taskId, taskName, cwd, prompt, send }) {
      const { uiWorkspace, sidebarRight } = hostApi;
      if (!uiWorkspace?.openSession) {
        throw new Error("当前 DSH 环境不支持切换任务专属对话");
      }
      const sessionId = await ensureTaskSession({ taskId, taskName, cwd });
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
      const sent = await deliverPrompt(sessionId, prompt, send);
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

    const primary = "var(--dsw-alias-label-primary)";
    const secondary = "var(--dsw-alias-label-secondary)";
    const border = "1px solid var(--dsw-alias-border-l2)";
    const accent = "var(--dsw-alias-state-business-primary)";
    const surface = { background: "var(--dsw-alias-bg-base)", color: primary };
    const alertStyle = {
      padding: "6px 12px", fontSize: 12, flexShrink: 0, color: primary,
      background: "var(--dsw-alias-state-warn-tertiary)",
      borderLeft: "3px solid var(--dsw-alias-state-warn-primary)"
    };
    const actionStyle = {
      display: "inline-flex", alignItems: "center", gap: 5, background: "transparent",
      color: primary, border, borderRadius: 7, cursor: "pointer",
      padding: "4px 9px", fontSize: 12, whiteSpace: "nowrap"
    };
    const activeActionStyle = {
      ...actionStyle, borderColor: accent, background: `color-mix(in srgb, ${accent} 12%, transparent)`
    };
    function OpenInChat({ openWorkbench }) {
      return h("button", {
        type: "button", style: actionStyle, title: "在当前对话右侧打开过孔优化工作台",
        "aria-label": "打开过孔优化工作台", onClick: openWorkbench
      }, h(ViaIcon), title);
    }

    // Embedded native DSH conversation panel hosted in the right pane of the workstation.
    function FixedChatConversationView(props) {
      return props.renderSlot("conversation.session", { view: "chat" });
    }
    function TaskConversationPanel({
      sessionId, useSession, useConversation, useSessions, useWorkspaces, renderFactorySlot, openWorkspace
    }) {
      const session = useSession(value => value);
      const conversation = useConversation(value => value);
      const active = Boolean(conversation?.activeTargets?.size > 0)
        || Boolean(session && !session.blank && !session.awaitingFirstTurn)
        || Boolean(session?.running);
      const shellPhase = active ? "active" : session?.promptAttempted ? "engaging" : "blank";
      const summaryBlank = useSessions(state => state?.byId?.[sessionId]?.blank);
      const settling = shellPhase === "blank" && session?.openState === "loading" && summaryBlank !== true;
      // A cwd-only session has no sidebar workspace. The native Hero would
      // disable input and send the user to a different session on selection.
      const hasWorkspace = useWorkspaces?.(state =>
        state.items.some(item => item.sessionIds.includes(sessionId)));
      const hero = hasWorkspace !== false && shellPhase === "blank" && (session?.openState === "open" || summaryBlank === true);
      const phase = settling ? "settling" : hero ? "hero" : "active";
      return renderFactorySlot("conversation.content", {
        variant: "embedded", phase, hero, onWorkspaceSelected: openWorkspace
      }, { slots: { views: FixedChatConversationView } });
    }

    // Only a display location is restored. The chat key stays in this renderer.
    const views = new Map();
    const bootStates = new WeakMap();
    function bootStateFor(ref) {
      let state = bootStates.get(ref);
      if (!state) {
        state = { booted: false, autoRetried: false, timer: null, embedded: null, splitEl: null };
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

    function Workbench({ appendDraft, sessionKey, SessionProvider, renderSlot }) {
      const frame = React.useRef(null);
      const boot = bootStateFor(frame);
      const services = useHostApi();
      const isMain = !sessionKey;
      const canEmbedRight = isMain && Boolean(
        SessionProvider && renderSlot && services.sessions?.retain && services.sessions?.create
      );
      const canTaskChat = canEmbedRight || Boolean(services.sessions?.create && services.uiWorkspace?.openSession);
      const [boundTaskId, setBoundTaskId] = React.useState(null);
      const [activeTask, setActiveTask] = React.useState(null);
      const [chatVisible, setChatVisible] = React.useState(true);
      const [splitPct, setSplitPct] = React.useState(readSplitPct);
      const [dragging, setDragging] = React.useState(false);
      const [embedded, setEmbedded] = React.useState(null);
      const [attempt, retry] = React.useReducer(n => n + 1, 0);
      const [status, update] = React.useState(null);
      const [page, showPage] = React.useState(null);
      const [bootFailed, setBootFailed] = React.useState(false);
      const viewKey = "hfss-via:view:" + (sessionKey ? "chat:" + sessionKey : "panel");

      // Entering the dedicated plugin workstation collapses DSH's outer sidebar & rightbar automatically.
      React.useEffect(() => {
        if (!isMain || !services.layout) return;
        try { services.layout.closeRightbar?.(true); } catch { /* ignore */ }
        try {
          if (typeof document !== "undefined" && !document.querySelector("[data-sidebar-collapsed]")) {
            services.layout.toggleSidebar?.();
          }
        } catch { /* ignore */ }
      }, [isMain, services.layout]);

      // Release retained session reference when unmounting.
      React.useEffect(() => () => {
        try { boot.embedded?.ref?.release?.(); } catch { /* ignore */ }
        boot.embedded = null;
        boot.requestedTask = null;
      }, []);

      // Auto-attach the active task's dedicated DSH session to the right pane.
      async function attachTask(task) {
        if (!canEmbedRight || !task?.id || !services.sessions?.retain) return null;
        boot.requestedTask = task.id;
        const current = boot.embedded;
        if (current && current.taskId === task.id && current.ref) {
          return current.sessionId;
        }
        boot.embedded = null;
        try { current?.ref?.release?.(); } catch { /* already closed */ }
        setEmbedded({ taskId: task.id, loading: true });
        try {
          const sessionId = await ensureTaskSession({
            taskId: task.id, taskName: task.name || "", cwd: task.cwd || ""
          });
          if (boot.requestedTask !== task.id) return null;
          if (boot.embedded?.sessionId === sessionId) return sessionId;
          const nextRef = services.sessions.retain(sessionId, {
            source: "via-workbench", facets: { conversation: true }
          });
          const next = { taskId: task.id, taskName: task.name || "", sessionId, ref: nextRef, loading: false, error: "" };
          boot.embedded = next;
          setEmbedded(next);
          return sessionId;
        } catch (err) {
          if (boot.requestedTask === task.id) {
            setEmbedded({ taskId: task.id, error: err?.message || "无法加载本任务对话" });
          }
          return null;
        }
      }

      React.useEffect(() => {
        if (!canEmbedRight || !status?.running) return;
        if (!activeTask?.id) {
          boot.requestedTask = null;
          try { boot.embedded?.ref?.release?.(); } catch { /* already closed */ }
          boot.embedded = null;
          setEmbedded(null);
          return;
        }
        attachTask(activeTask);
      }, [canEmbedRight, status?.running, activeTask?.id]);

      function postChatContext(target, bound = boundTaskId) {
        if (!target) return;
        const effectiveBound = canEmbedRight ? (activeTask?.id || null) : (bound || null);
        try {
          target.postMessage({
            type: "hfss-via-chat-context",
            ready: canTaskChat,
            inChat: Boolean(sessionKey) || (canEmbedRight && chatVisible),
            embeddedRight: canEmbedRight && chatVisible,
            boundTaskId: effectiveBound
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
      }, [canTaskChat, canEmbedRight, chatVisible, sessionKey, boundTaskId, activeTask?.id, embedded?.taskId]);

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
            const { headline, detail, selection, task } = event.data;
            if (typeof headline === "string" && typeof detail === "string") {
              remember(viewKey, selection);
              showPage({ viewKey, attempt, headline, detail });
            }
            if (task && typeof task.id === "string" && /^[0-9a-f]{14}$/.test(task.id)) {
              setActiveTask(prev => prev?.id === task.id && prev?.name === task.name && prev?.cwd === task.cwd
                ? prev : { id: task.id, name: task.name || "", cwd: task.cwd || "" });
            } else if (selection === "home" || selection?.startsWith("board/")) {
              setActiveTask(null);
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
            (async () => {
              if (canEmbedRight) {
                setChatVisible(true);
                const sid = await attachTask({ id: taskId, name: taskName || "", cwd: cwd || "" });
                if (!sid) throw new Error("无法加载本任务专属对话");
                const sent = await deliverPrompt(sid, prompt, send);
                return { ok: true, sessionId: sid, sent };
              }
              return openTaskChatExternal({ taskId, taskName, cwd, prompt, send });
            })().then(res => {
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
      }, [appendDraft, viewKey, attempt, canTaskChat, canEmbedRight, chatVisible, sessionKey, boundTaskId, activeTask, embedded]);

      function startResize(e) {
        if (!boot.splitEl || e.button !== 0) return;
        e.preventDefault();
        const rect = boot.splitEl.getBoundingClientRect();
        if (!rect.width) return;
        setDragging(true);
        const onMove = (ev) => {
          const pct = Math.max(35, Math.min(78, ((ev.clientX - rect.left) / rect.width) * 100));
          setSplitPct(pct);
        };
        const onUp = (ev) => {
          window.removeEventListener("pointermove", onMove);
          window.removeEventListener("pointerup", onUp);
          window.removeEventListener("pointercancel", onUp);
          const pct = Math.max(35, Math.min(78, ((ev.clientX - rect.left) / rect.width) * 100));
          setSplitPct(pct);
          saveSplitPct(pct);
          setDragging(false);
        };
        window.addEventListener("pointermove", onMove);
        window.addEventListener("pointerup", onUp);
        window.addEventListener("pointercancel", onUp);
      }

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
        return h("div", { style: { ...surface, padding: 24, lineHeight: 1.7, overflowWrap: "anywhere" } },
          h("strong", null, title + " · v" + shellVersion),
          h("p", { role: "status" }, status?.error || "正在连接本机工作台…"),
          status?.error && h("button", { type: "button", style: actionStyle, onClick: manualRetry }, "重试"));
      }

      const showRightChat = canEmbedRight && chatVisible;
      const rightBody = !showRightChat ? null :
        embedded?.ref && embedded.taskId === activeTask?.id
          ? h("div", {
              style: { display: "flex", flexDirection: "column", flex: 1, minWidth: 0, minHeight: 0, height: "100%" },
              "data-via-task-chat": embedded.taskId
            },
            h("div", {
              style: {
                display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8,
                padding: "7px 14px", fontSize: 12, borderBottom: border,
                background: "var(--dsw-alias-bg-layer-1)", flexShrink: 0
              }
            },
            h("span", {
              style: { fontWeight: 600, color: primary, overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }
            }, "本任务智能体对话 · " + (embedded.taskName || embedded.taskId)),
            h("span", { style: { fontSize: 11, color: secondary, whiteSpace: "nowrap" } }, "已自动绑定 · 免 handoff")),
            h("div", { style: { display: "flex", flex: 1, minWidth: 0, minHeight: 0, overflow: "hidden" } },
              h(SessionProvider, { key: embedded.sessionId, session: embedded.ref },
                renderSlot(TASK_CHAT_SLOT, {}))))
          : h("div", {
              style: {
                flex: 1, display: "flex", flexDirection: "column", alignItems: "center", justifyContent: "center",
                padding: 28, textAlign: "center", gap: 10, color: secondary, fontSize: 13, lineHeight: 1.7
              }
            },
            h("strong", { style: { color: primary, fontSize: 14 } },
              embedded?.loading ? "正在打开本任务专属对话…" : embedded?.error ? "无法加载对话" : "任务专属智能体对话"),
            h("p", { style: { margin: 0, maxWidth: 300 } },
              embedded?.error || (embedded?.loading
                ? "正在自动绑定当前任务上下文，稍候即可直接对话。"
                : "在左侧打开或新建任意过孔任务，右侧会自动加载该任务的专属智能体对话，无需手动绑定。")),
            embedded?.error && activeTask && h("button", {
              type: "button", style: actionStyle, onClick: () => attachTask(activeTask)
            }, "重试"));

      const headerItems = [
        isMain && services.layout?.toggleSidebar && h("button", {
          type: "button", style: actionStyle, title: "展开或隐藏 DSH 左侧导航",
          onClick: () => services.layout.toggleSidebar()
        }, "DSH 导航"),
        isMain && services.layout?.selectPanel && h("button", {
          type: "button", style: actionStyle, title: "返回 DSH 主对话页",
          onClick: () => services.layout.selectPanel(null)
        }, "返回 DSH"),
        h("span", {
          title: dag?.detail || "",
          style: { flex: 1, minWidth: 0, whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis" }
        }, dag?.headline || "本机工作台"),
        canEmbedRight && h("button", {
          type: "button", style: chatVisible ? activeActionStyle : actionStyle,
          title: chatVisible ? "收起右侧智能体对话" : "展开右侧智能体对话",
          onClick: () => setChatVisible(v => !v)
        }, chatVisible ? "收起对话" : "展开对话"),
        h("button", { type: "button", style: actionStyle, onClick: manualRetry }, "重新连接")
      ].filter(Boolean);

      const iframeEl = h("iframe", {
        key: sessionKey || "main", ref: frame, title: "过孔优化工作台", onLoad: onFrameLoad,
        "data-via-selection": recall(viewKey),
        src: api + "/ui/?agent=dsh&shell=" + shellVersion + "&retry=" + attempt + (appendDraft ? "&draft=1" : ""),
        style: {
          border: 0, width: "100%", minHeight: 0, flex: 1, background: surface.background,
          pointerEvents: dragging ? "none" : "auto"
        }
      });

      const bodyEl = !showRightChat ? iframeEl : h("div", {
        ref: el => { boot.splitEl = el; },
        style: {
          display: "flex", flex: 1, minWidth: 0, minHeight: 0, width: "100%", overflow: "hidden"
        }
      },
      h("div", {
        style: {
          display: "flex", flexDirection: "column", minWidth: 0, minHeight: 0,
          flex: `0 1 ${splitPct}%`
        }
      }, iframeEl),
      h("div", {
        role: "separator", "aria-orientation": "vertical", "aria-label": "调整工作台与对话宽度",
        onPointerDown: startResize,
        style: {
          width: 6, flexShrink: 0, cursor: "col-resize",
          background: dragging ? accent : "transparent",
          borderLeft: border, borderRight: border,
          transition: "background 120ms ease"
        }
      }),
      h("div", {
        style: {
          display: "flex", flexDirection: "column", flex: "1 1 0%", minWidth: 320, minHeight: 0,
          overflow: "hidden", ...surface
        }
      }, rightBody));

      return h("div", {
        style: {
          display: "flex", flexDirection: "column", minWidth: 0, minHeight: 0,
          ...surface, height: "100%", width: "100%", flex: 1
        }
      },
      h("div", {
        style: {
          display: "flex", alignItems: "center", gap: 8, fontSize: 12,
          padding: "6px 12px", borderBottom: border, flexShrink: 0
        }
      }, ...headerItems),
      status.hostVersion !== shellVersion && h("div", {
        role: "alert", style: alertStyle
      }, "DSH 页面和插件版本不一致，请完全退出 DSH 后重新打开。"),
      bootFailed && h("div", {
        role: "alert", style: alertStyle
      }, "工作台页面脚本未完成加载，请点击右上角「重新连接」或重启 DSH。"),
      bodyEl);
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
      ctx.slots.inject(TASK_CHAT_SLOT, () => ctx.slots.register({
        name: TASK_CHAT_SLOT
      }, TaskConversationPanel));
    }

    function apply(ctx) {
      const chatInjected = {
        openWorkspace: (workspaceId, adopt) => hostApi.uiWorkspace?.openWorkspace?.(workspaceId, adopt)
      };
      ctx.slots.inject("main", () => ctx.slots.register({
        name: "main",
        key: id,
        children: { [TASK_CHAT_SLOT]: { kind: "single", scope: "session", inject: chatInjected } }
      }, Workbench));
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
      ctx.inject(["layout"], l => {
        hostApi.layout = l.layout;
        notifyHost();
        l.effect(() => () => {
          if (hostApi.layout === l.layout) hostApi.layout = null;
          notifyHost();
        }, "via-workbench: release layout");
      });
    }
    return { inject: ["slots"], apply };
  }
});
