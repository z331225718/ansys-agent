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

  function draw(frame, layer, bridge) {
    frame.replaceChildren();
    const { axes, voids, paths, pads, name } = layer;
    const middleY = axes.reduce((sum, a) => sum + a.p[1] + a.n[1], 0) / (axes.length * 2);
    const height = axes.length > 1 ? 74 : 91;
    const root = svg(frame, "svg", {
      viewBox: `-46 ${-middleY - height / 2} 190 ${height}`, role: "img",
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
    svg(board, "rect", { x: -200, y: -100, width: 400, height: 200, fill: `url(#${key})` });

    // Two passes leave only the outside contour of the union, including on L4.
    for (const outline of [true, false]) {
      const group = svg(board, "g", outline
        ? { stroke: "#56ebcd", "stroke-width": 1.05, "stroke-linejoin": "round" }
        : { fill: "#10525a" });
      for (const v of voids) svg(group, "polygon", { points: v.points.join(" ") });
      if (bridge) for (const axis of axes) svg(group, "rect", capsule(axis));
    }
    if (bridge) for (const v of voids) {
      svg(board, "polygon", { points: v.points.join(" "), fill: "none",
        stroke: "#87d9cd", "stroke-width": 0.3, "stroke-dasharray": "1.2 1.1" });
    }
    for (const { p, n } of axes) {
      svg(board, "line", { x1: p[0], y1: p[1], x2: n[0], y2: n[1],
        stroke: "#82e6d7", "stroke-width": 0.24, "stroke-dasharray": "2 1" });
    }
    for (const path of paths) {
      const trace = svg(board, "polygon", {
        points: path.points.join(" "), fill: path.net === "GND" ? "#805b32" : "#df993b"
      });
      svg(trace, "title", {}, `${path.net} · #${path.id}`);
    }
    for (const pad of pads) {
      const g = svg(board, "g", { transform: `translate(${pad.x} ${pad.y})` });
      svg(g, "title", {}, `${pad.net} · #${pad.id} · (${pad.x}, ${pad.y}) mil`);
      svg(g, "circle", { r: pad.r, fill: pad.sig ? "#f7bb55" : "#a57238",
        stroke: pad.sig ? "#ffe6a2" : "#d4a963", "stroke-width": 0.28 });
      svg(g, "circle", { r: pad.drillR, fill: "#071728",
        stroke: pad.sig ? "#ffe7aa" : "#efbf6a", "stroke-width": 0.32 });
    }
    for (const axis of axes) {
      const n = axis.n, r = axis.r;
      // 半径尺寸线：从 N 孔心到反焊盘外缘，两端刻线，数值在右侧同时标注。
      svg(board, "line", { x1: n[0], y1: n[1], x2: n[0] + r, y2: n[1],
        stroke: "#ffe09a", "stroke-width": 0.32 });
      for (const x of [n[0], n[0] + r]) svg(board, "line", { x1: x, y1: n[1] - 0.9, x2: x, y2: n[1] + 0.9,
        stroke: "#ffe09a", "stroke-width": 0.32 });
      svg(board, "circle", { cx: n[0] + r, cy: n[1], r: 0.55, fill: "#ffe09a" });
    }
    for (const axis of axes) {
      for (const [label, [x, y]] of [["P", axis.p], ["N", axis.n]]) {
        svg(root, "text", { x, y: -y, "text-anchor": "middle", dy: ".35em",
          "font-size": axis.label === "微孔" ? 3.2 : 4.2, "font-weight": 700, fill: "white" }, label);
      }
      for (const { id, hit, obstacle } of axis.hits) {
        const marker = svg(board, "circle", { cx: hit[0], cy: hit[1], r: 1.05,
          fill: "#ff764f", stroke: "#ffe3bf", "stroke-width": 0.32 });
        svg(marker, "title", {}, `${obstacle} #${id} · R ${axis.cap} mil`);
      }
      const x = axis.n[0] + axis.r, y = -axis.n[1];
      svg(root, "path", { d: `M${x} ${y} H55`, stroke: "#70c6be", "stroke-width": 0.28 });
      svg(root, "circle", { cx: x, cy: y, r: 0.75, fill: "#7ff2dc" });
      svg(root, "text", { x: 57, y, dy: ".35em", "font-size": 3.35, fill: "#d9fff7", "font-weight": 700 },
        `${axis.label} · R ${axis.r} mil`);
      svg(root, "text", { x: 57, y: y + 4.2, dy: ".35em", "font-size": 2.45, fill: "#9fc7d6" },
        `原 ${axis.r} · 上限 ${axis.cap} mil`);
    }
    svg(root, "path", { d: `M55 ${18 - middleY} v2 h10 v-2`, stroke: "#a8bdcc",
      fill: "none", "stroke-width": 0.4 });
    svg(root, "text", { x: 60, y: 25 - middleY, fill: "#bcd0df", "text-anchor": "middle",
      "font-size": 3.35 }, "10 mil");
  }

  window.renderViaGeometry = (host, layers) => {
    let layer = layers.find(l => l.name === "L4") || layers[0];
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
    header.append(el("h2", "title", "反焊盘预览"), tabs);
    canvas.append(frame, modes, el("span", "note", "几何预估 · 未修改工程"));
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
        readout.append(el("span", "kind", axis.label), el("span", "value", axis.r),
          el("span", "limit", axis.cap), el("span", "obstacle", axis.obstacle));
      }
    }
    refresh();
  };
})();
