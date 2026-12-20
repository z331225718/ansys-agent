(() => {
  "use strict";
  let serial = 0;

  function el(tag, cls, text) {
    const node = document.createElement(tag);
    node.className = "vg-" + cls;
    if (text != null) node.textContent = text;
    return node;
  }

  function svg(parent, tag, attrs, text) {
    const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
    for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, value);
    if (text != null) node.textContent = text;
    parent.append(node);
    return node;
  }

  // Each pair sweeps its own circle along the P–N segment, in board coordinates.
  function capsule({ p, n, r }) {
    const dx = n[0] - p[0], dy = n[1] - p[1];
    const length = Math.hypot(dx, dy);
    return {
      x: 0 - r, y: 0 - r, width: length + 2 * r, height: 2 * r, rx: r,
      transform: `translate(${p.join(" ")}) rotate(${Math.atan2(dy, dx) * 180 / Math.PI})`
    };
  }

  function axisDim(axis) {
    const p = axis.p, n = axis.n, r = axis.r;
    const dx = n[0] - p[0], dy = n[1] - p[1];
    const length = Math.hypot(dx, dy);
    let anchor, ux, uy;
    if (length > 1e-6 && Math.abs(dx) >= Math.abs(dy)) {
      anchor = n[0] >= p[0] ? n : p;
      const sign = anchor === n ? 1 : -1;
      ux = sign * dx / length;
      uy = sign * dy / length;
    } else {
      anchor = n;
      ux = 1;
      uy = 0;
    }
    return { anchor, tip: [anchor[0] + r * ux, anchor[1] + r * uy], ux, uy };
  }

  function fmt(v) {
    return Number.isFinite(v) ? String(+Number(v).toFixed(4)) : "—";
  }

  function draw(frame, layer, bridge) {
    frame.replaceChildren();
    const { axes, voids, paths, pads, name } = layer;
    const dims = axes.map(axisDim);
    const xs = [], ys = [];
    axes.forEach((a, i) => {
      const rExt = Math.max(a.r, 8);
      for (const pt of [a.p, a.n]) {
        xs.push(pt[0] - rExt, pt[0] + rExt);
        ys.push(pt[1] - rExt, pt[1] + rExt);
      }
      xs.push(dims[i].tip[0]);
      ys.push(dims[i].tip[1]);
      for (const h of a.hits || []) {
        if (h?.hit?.length >= 2 && Math.abs(h.hit[0] - dims[i].anchor[0]) <= 60 && Math.abs(h.hit[1] - dims[i].anchor[1]) <= 60) {
          xs.push(h.hit[0]);
          ys.push(h.hit[1]);
        }
      }
    });
    const cxRef = axes.reduce((s, a) => s + a.p[0] + a.n[0], 0) / (axes.length * 2);
    const cyRef = axes.reduce((s, a) => s + a.p[1] + a.n[1], 0) / (axes.length * 2);
    for (const v of voids || []) {
      for (const pt of v.points || []) {
        if (pt?.length >= 2 && Math.abs(pt[0] - cxRef) <= 75 && Math.abs(pt[1] - cyRef) <= 75) {
          xs.push(pt[0]);
          ys.push(pt[1]);
        }
      }
    }
    const minX = Math.min(...xs), maxX = Math.max(...xs);
    const minY = Math.min(...ys), maxY = Math.max(...ys);
    const vbLeft = minX - 16;
    const leaderX = Math.max(maxX + 6.5, ...dims.map(d => d.tip[0] + 6.5));
    const labelX = leaderX + 2;
    const vbWidth = Math.max(165, (labelX + 88) - vbLeft);
    const midY = (minY + maxY) / 2;
    let vbHeight = Math.max(maxY - minY + 28, axes.length > 1 ? 78 : 96);
    const vbTop = -midY - vbHeight / 2;

    const order = axes.map((_, i) => i).sort((a, b) => (-dims[a].tip[1]) - (-dims[b].tip[1]));
    const labelYs = new Array(axes.length).fill(0);
    let prevY = null;
    for (const idx of order) {
      let y = -dims[idx].tip[1];
      if (prevY !== null && y - prevY < 11.5) y = prevY + 11.5;
      labelYs[idx] = y;
      prevY = y;
    }
    if (labelYs.length) {
      const needBot = Math.max(...labelYs) + 18;
      if (needBot > vbTop + vbHeight) vbHeight = needBot - vbTop;
    }

    const root = svg(frame, "svg", {
      viewBox: `${fmt(vbLeft)} ${fmt(vbTop)} ${fmt(vbWidth)} ${fmt(vbHeight)}`, role: "img",
      "aria-label": `${name} ${bridge ? "拟加桥" : "原避空"}反焊盘俯视图，Y 轴向上，橙色点为相切位置，黄色尺寸线标注反焊盘半径`
    });
    const key = "vg-grid-" + ++serial;
    const grid = svg(svg(root, "defs", {}), "pattern", {
      id: key, width: 10, height: 10, patternUnits: "userSpaceOnUse"
    });
    svg(grid, "path", { d: "M10 0H0V10 M5 0V10 M0 5H10", stroke: "#83b8cf",
      "stroke-opacity": 0.14, "stroke-width": 0.16, fill: "none" });
    svg(grid, "circle", { cx: 0.2, cy: 0.2, r: 0.24, fill: "#5a7484" });
    const board = svg(root, "g", { transform: "scale(1 -1)" });
    svg(board, "rect", { x: vbLeft - 40, y: -(vbTop + vbHeight) - 40, width: vbWidth + 80, height: vbHeight + 80, fill: `url(#${key})` });

    // Two passes leave only the outside contour of the union, including on transition layers.
    for (const outline of [true, false]) {
      const group = svg(board, "g", outline
        ? { stroke: "#56ebcd", "stroke-width": 1.05, "stroke-linejoin": "round" }
        : { fill: "#10525a" });
      for (const v of voids || []) svg(group, "polygon", { points: v.points.join(" ") });
      if (bridge) for (const axis of axes) svg(group, "rect", capsule(axis));
    }
    if (bridge) for (const v of voids || []) {
      svg(board, "polygon", { points: v.points.join(" "), fill: "none",
        stroke: "#87d9cd", "stroke-width": 0.3, "stroke-dasharray": "1.2 1.1" });
    }
    for (const { p, n } of axes) {
      svg(board, "line", { x1: p[0], y1: p[1], x2: n[0], y2: n[1],
        stroke: "#82e6d7", "stroke-width": 0.24, "stroke-dasharray": "2 1" });
    }
    for (const path of paths || []) {
      const trace = svg(board, "polygon", {
        points: path.points.join(" "), fill: path.net === "GND" ? "#805b32" : "#df993b"
      });
      svg(trace, "title", {}, `${path.net} · #${path.id}`);
    }
    for (const pad of pads || []) {
      const g = svg(board, "g", { transform: `translate(${pad.x} ${pad.y})` });
      svg(g, "title", {}, `${pad.net} · #${pad.id} · (${pad.x}, ${pad.y}) mil`);
      svg(g, "circle", { r: pad.r, fill: pad.sig ? "#f7bb55" : "#a57238",
        stroke: pad.sig ? "#ffe6a2" : "#d4a963", "stroke-width": 0.28 });
      svg(g, "circle", { r: pad.drillR, fill: "#071728",
        stroke: pad.sig ? "#ffe7aa" : "#efbf6a", "stroke-width": 0.32 });
    }
    axes.forEach((axis, i) => {
      const { anchor, tip, ux, uy } = dims[i];
      const tx = -uy * 0.9, ty = ux * 0.9;
      // 半径尺寸线：从孔心到反焊盘外缘，两端垂直刻线，数值在右侧同时标注。
      svg(board, "line", { x1: anchor[0], y1: anchor[1], x2: tip[0], y2: tip[1],
        stroke: "#ffe09a", "stroke-width": 0.32 });
      svg(board, "line", { x1: anchor[0] - tx, y1: anchor[1] - ty, x2: anchor[0] + tx, y2: anchor[1] + ty,
        stroke: "#ffe09a", "stroke-width": 0.32 });
      svg(board, "line", { x1: tip[0] - tx, y1: tip[1] - ty, x2: tip[0] + tx, y2: tip[1] + ty,
        stroke: "#ffe09a", "stroke-width": 0.32 });
      svg(board, "circle", { cx: tip[0], cy: tip[1], r: 0.55, fill: "#ffe09a" });
    });
    axes.forEach((axis, i) => {
      for (const [label, [x, y]] of [["P", axis.p], ["N", axis.n]]) {
        svg(root, "text", { x, y: -y, "text-anchor": "middle", dy: ".35em",
          "font-size": axis.label === "微孔" ? 3.2 : 4.2, "font-weight": 700, fill: "white" }, label);
      }
      for (const { id, hit, obstacle } of axis.hits || []) {
        if (!hit || hit.length < 2) continue;
        const marker = svg(board, "circle", { cx: hit[0], cy: hit[1], r: 1.05,
          fill: "#ff764f", stroke: "#ffe3bf", "stroke-width": 0.32 });
        svg(marker, "title", {}, `${obstacle} #${id} · R ${axis.cap} mil`);
      }
      const x = dims[i].tip[0], y = -dims[i].tip[1], ly = labelYs[i];
      const pathD = Math.abs(ly - y) > 0.2
        ? `M${fmt(x)} ${fmt(y)} L${fmt(leaderX - 2.5)} ${fmt(ly)} H${fmt(leaderX)}`
        : `M${fmt(x)} ${fmt(y)} H${fmt(leaderX)}`;
      svg(root, "path", { d: pathD, stroke: "#70c6be", "stroke-width": 0.28, fill: "none" });
      svg(root, "circle", { cx: x, cy: y, r: 0.75, fill: "#7ff2dc" });
      svg(root, "text", { x: labelX, y: ly, dy: ".35em", "font-size": 3.35, fill: "#d9fff7", "font-weight": 700 },
        `${axis.label} · R ${fmt(axis.r)} mil`);
      const baseR = axis.baseR ?? axis.r;
      const detail = axis.changed
        ? `原 ${fmt(baseR)} · 上限 ${fmt(axis.cap)} mil`
        : `原 ${fmt(axis.r)} · 上限 ${fmt(axis.cap)} mil`;
      svg(root, "text", { x: labelX, y: ly + 4.2, dy: ".35em", "font-size": 2.45, fill: "#9fc7d6" }, detail);
    });
    const scaleY = vbTop + vbHeight - 13;
    svg(root, "path", { d: `M${fmt(leaderX)} ${fmt(scaleY)} v2 h10 v-2`, stroke: "#a8bdcc",
      fill: "none", "stroke-width": 0.4 });
    svg(root, "text", { x: leaderX + 5, y: scaleY + 7, fill: "#bcd0df", "text-anchor": "middle",
      "font-size": 3.35 }, "10 mil");
  }

  window.renderViaGeometry = (host, layers, opts = {}) => {
    let layer = layers.find(l => l.name === "L4" || /^L0*4(?:[_-]|$)/i.test(l.name)) || layers[0];
    let bridge = true;
    const panel = el("div", "panel");
    const header = el("div", "header");
    const canvas = el("div", "canvas");
    const frame = el("div", "frame");
    const readout = el("div", "readout");
    readout.setAttribute("aria-live", "polite");
    function options(label, choices, onSelect) {
      const group = el("div", "options");
      group.setAttribute("role", "group");
      group.setAttribute("aria-label", label);
      choices.forEach((choice, i) => {
        const button = el("button", "button", choice);
        button.type = "button";
        button.addEventListener("click", () => { onSelect(i); refresh(); });
        group.append(button);
      });
      return group;
    }
    const tabs = options("预览层", layers.map(l => l.name), i => { layer = layers[i]; });
    const modes = options("反焊盘形状", ["原避空", "拟加桥"], i => { bridge = i === 1; });
    const noteText = opts?.note || "几何预估 · 未修改工程";
    header.append(el("h2", "title", opts?.title || "反焊盘预览"), tabs);
    canvas.append(frame, modes, el("span", "note", noteText));
    panel.append(header, canvas, readout);
    host.replaceChildren(panel);

    function refresh() {
      Array.from(tabs.children).forEach((b, i) => b.setAttribute("aria-pressed", layer === layers[i]));
      Array.from(modes.children).forEach((b, i) => b.setAttribute("aria-pressed", bridge === (i === 1)));
      draw(frame, layer, bridge);
      readout.replaceChildren();
      for (const label of ["孔型", "原半径 (mil)", "相切半径 (mil)", "限制物"]) {
        readout.append(el("span", "label", label));
      }
      for (const axis of layer.axes) {
        readout.append(el("span", "kind", axis.label), el("span", "value", fmt(axis.r)),
          el("span", "limit", fmt(axis.cap)), el("span", "obstacle", axis.obstacle || "—"));
      }
    }
    refresh();
  };

  window.renderViaGeometryStatus = (host, status, onRetry) => {
    const panel = el("div", "panel");
    const header = el("div", "header");
    header.append(el("h2", "title", "反焊盘预览"));
    const body = el("div", "status");
    const msg = el("p", "status-text", status?.message || "正在从签收模型提取反焊盘逐层几何…");
    body.append(msg);
    if (status?.state === "error" && typeof onRetry === "function") {
      const btn = el("button", "retry", "重试提取");
      btn.type = "button";
      btn.addEventListener("click", onRetry);
      body.append(btn);
    }
    panel.append(header, body);
    host.replaceChildren(panel);
  };
})();
