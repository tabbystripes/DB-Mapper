(() => {
  "use strict";
  const get = id => document.getElementById(id);
  const history = JSON.parse(get("history-data").textContent);
  if (!history?.commits.length) {
    get("error").textContent = "Generate a repo history with repo_history.py to open the map.";
    get("error").hidden = false;
    return;
  }

  const { paths, commits } = history;
  const snapshots = commits.map(commit => new Map(commit.entries));
  const last = commits.length - 1;
  const dates = commits.map(commit => new Date(commit.date));
  const dateDisplay = new Intl.DateTimeFormat(undefined, { dateStyle: "medium" });
  const dateTimeDisplay = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" });
  const emptyTree = new Map();
  const appearance = {
    unchanged: { mark: "•", color: "#7794c6", fill: "#5275b9" },
    added: { mark: "+", color: "#74efcd", fill: "#248a7a" },
    modified: { mark: "◆", color: "#ffcd85", fill: "#ba7643" },
    removed: { mark: "−", color: "#f9a2bb", fill: "#783e5d" }
  };
  const motion = matchMedia("(prefers-reduced-motion: reduce)");
  const canvas = get("map");
  const ctx = canvas.getContext("2d");
  const scrubber = get("scrubber");
  const compare = get("compare");
  const datePicker = get("date");
  const query = get("search");
  const fileList = get("file-list");
  const label = id => id >= 0 ? dateDisplay.format(dates[id]) :
    history.limited ? "Earlier history unavailable" : "Before the first commit";
  const shortId = id => commits[id].oid.slice(0, 7);
  const dayKey = date => [
    date.getFullYear(),
    String(date.getMonth() + 1).padStart(2, "0"),
    String(date.getDate()).padStart(2, "0")
  ].join("-");
  const dayKeys = dates.map(dayKey);
  const sortedDays = [...dayKeys].sort();
  let current = last;
  let pinned = null;
  let selected = history.focus ?? null;
  let neighbors = new Map();
  let inbound = new Map();
  let outbound = new Map();
  let status = new Map();
  let visibleRows = [];
  let changedAt = 0;
  let transitionFrom = new Map();
  let frame = 0;
  let picking = [];
  let camera = { yaw: 0.32, zoom: 1 };
  let drag = null;
  let earlierChange = -1;
  let laterChange = -1;

  get("repo-name").textContent = history.title + " history";
  document.title = history.title + " history · DB-Mapper";
  get("ref").textContent = history.ref + " · first-parent history" + (history.limited ? " · partial" : "");
  scrubber.max = last;
  scrubber.disabled = last === 0;
  datePicker.min = sortedDays[0];
  datePicker.max = sortedDays[last];
  get("first-date").textContent = label(0);
  get("last-date").textContent = label(last);
  get("workspace").hidden = false;
  const bars = snapshots.map((snapshot, index) => {
    const previous = snapshots[index - 1] || (history.limited ? snapshot : emptyTree);
    let changes = 0;
    for (const [id, revision] of snapshot) if (previous.get(id) !== revision) changes++;
    for (const id of previous.keys()) if (!snapshot.has(id)) changes++;
    const bar = document.createElement("span");
    bar.style.height = Math.min(20, 2 + Math.log2(1 + changes) * 1.6) + "px";
    get("commit-bars").appendChild(bar);
    return bar;
  });

  // Give every path one position for the complete captured history.
  const groups = new Map();
  paths.forEach((path, id) => {
    const slash = path.indexOf("/");
    const name = slash < 0 ? "" : path.slice(0, slash);
    if (!groups.has(name)) groups.set(name, []);
    groups.get(name).push(id);
  });
  const districts = Array.from(groups, ([name, ids]) => ({
    name: name || "Repo root",
    ids: ids.sort((a, b) => paths[a].localeCompare(paths[b])),
    weight: Math.max(ids.length, 14)
  })).sort((a, b) => b.weight - a.weight || a.name.localeCompare(b.name));
  const locations = new Array(paths.length);
  function place(list, x, z, width, depth) {
    if (!list.length) return;
    if (list.length === 1) {
      const district = list[0];
      const margin = Math.min(0.35, width / 12, depth / 12);
      district.rect = [x + margin, z + margin, width - 2 * margin, depth - 2 * margin];
      const columns = Math.max(1, Math.ceil(Math.sqrt(district.ids.length * width / depth)));
      const rows = Math.ceil(district.ids.length / columns);
      const stepX = (width - 4 * margin) / columns;
      const stepZ = (depth - 4 * margin) / rows;
      district.ids.forEach((id, index) => {
        locations[id] = {
          x: x + 2 * margin + (index % columns + 0.5) * stepX,
          z: z + 2 * margin + (Math.floor(index / columns) + 0.5) * stepZ,
          radius: Math.min(stepX, stepZ) * 0.33
        };
      });
      return;
    }
    const total = list.reduce((sum, district) => sum + district.weight, 0);
    let split = 0;
    let first = 0;
    do {
      first += list[split++].weight;
    } while (first < total / 2 && split < list.length - 1);
    const ratio = first / total;
    if (width >= depth) {
      place(list.slice(0, split), x, z, width * ratio, depth);
      place(list.slice(split), x + width * ratio, z, width * (1 - ratio), depth);
    } else {
      place(list.slice(0, split), x, z, width, depth * ratio);
      place(list.slice(split), x, z + depth * ratio, width, depth * (1 - ratio));
    }
  }
  place(districts, -12, -8, 24, 16);

  function polygon(vertices, fill, stroke) {
    ctx.beginPath();
    vertices.forEach(([x, y], index) => index ? ctx.lineTo(x, y) : ctx.moveTo(x, y));
    ctx.closePath();
    if (fill) {
      ctx.fillStyle = fill;
      ctx.fill();
    }
    if (stroke) {
      ctx.strokeStyle = stroke;
      ctx.stroke();
    }
  }

  function drawConnections(points, width, height) {
    const origin = points.get(selected);
    if (!origin) return;
    const [x, y] = origin;
    ctx.save();
    for (const [id, direction] of neighbors) {
      const destination = points.get(id);
      if (!destination) continue;
      const [tx, ty] = destination;
      const color = direction === "outgoing" ? "#63e7ff" : "#d5a1ff";
      const lift = Math.min(Math.min(y, ty) - 36, 42 + Math.hypot(tx - x, ty - y) * 0.38);
      const midX = (x + tx) / 2;
      const midY = Math.min(y, ty) - lift;
      ctx.beginPath();
      ctx.moveTo(x, y);
      ctx.quadraticCurveTo(midX, midY, tx, ty);
      ctx.lineWidth = 1.6;
      ctx.strokeStyle = color;
      ctx.shadowBlur = 10;
      ctx.shadowColor = color;
      ctx.stroke();
      ctx.fillStyle = color;
      ctx.beginPath();
      ctx.arc(tx, ty, 3.5, 0, 2 * Math.PI);
      ctx.fill();
    }
    ctx.shadowBlur = 12;
    ctx.shadowColor = "#91ede1";
    ctx.strokeStyle = "#ffffff";
    ctx.lineWidth = 2;
    ctx.beginPath();
    ctx.arc(x, y, 8, 0, Math.PI * 2);
    ctx.stroke();
    ctx.shadowBlur = 0;
    ctx.font = "600 12px ui-monospace, monospace";
    const name = paths[selected].split("/").pop();
    const size = Math.min(ctx.measureText(name).width + 22, width - 20);
    const left = Math.max(8, Math.min(width - size - 8, x - size / 2));
    const top = y > 145 ? Math.max(40, y - 130) : Math.min(y + 35, height - 82);
    ctx.strokeStyle = "#91ede199";
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(x, y > top ? y - 9 : y + 9);
    ctx.lineTo(left + size / 2, y > top ? top + 26 : top);
    ctx.stroke();
    ctx.fillStyle = "#081420f5";
    ctx.fillRect(left, top, size, 26);
    ctx.lineWidth = 1;
    ctx.strokeStyle = "#91ede1";
    ctx.strokeRect(left, top, size, 26);
    ctx.fillStyle = "#d5fffc";
    ctx.textAlign = "center";
    ctx.fillText(name, left + size / 2, top + 17, size - 12);
    ctx.restore();
  }

  function draw(now) {
    frame = 0;
    if (!ctx) return;
    const { clientWidth: width, clientHeight: height } = canvas;
    if (!width || !height) return;
    const dpr = Math.min(devicePixelRatio, 2);
    const targetWidth = Math.round(width * dpr);
    const targetHeight = Math.round(height * dpr);
    if (canvas.width !== targetWidth || canvas.height !== targetHeight) {
      canvas.width = targetWidth;
      canvas.height = targetHeight;
    }
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    const sx = Math.sin(camera.yaw);
    const cx = Math.cos(camera.yaw);
    const unscaled = (x, z, y = 0) => {
      const depth = x * sx + z * cx;
      const perspective = 36 / (36 - depth);
      return [(x * cx - z * sx) * perspective, (depth * 0.53 - y) * perspective, depth];
    };
    const corners = [unscaled(-12, -8), unscaled(12, -8), unscaled(-12, 8), unscaled(12, 8)];
    const extentX = Math.max(...corners.map(([x]) => Math.abs(x)));
    const extentY = Math.max(...corners.map(([, y]) => Math.abs(y)));
    const scale = Math.min(width * 0.46 / extentX, height * 0.36 / extentY) * camera.zoom;
    const anchor = locations[camera.anchor];
    const [offsetX, offsetY] = anchor ? unscaled(anchor.x, anchor.z) : [0, 0];
    const pan = Math.max(0, 1 - 1 / camera.zoom);
    const project = (x, z, y = 0) => {
      const [px, py, depth] = unscaled(x, z, y);
      return [width * 0.5 + (px - offsetX * pan) * scale, height * 0.47 + (py - offsetY * pan) * scale, depth];
    };
    const rect = (x, z, w, d, y) => [
      project(x, z, y), project(x + w, z, y), project(x + w, z + d, y), project(x, z + d, y)
    ];
    const wash = ctx.createRadialGradient(width * 0.48, height * 0.46, 0, width * 0.48, height * 0.46, Math.max(width, height) * 0.65);
    wash.addColorStop(0, "#17283f");
    wash.addColorStop(0.58, "#0c1729");
    wash.addColorStop(1, "#080e1b");
    ctx.fillStyle = wash;
    ctx.fillRect(0, 0, width, height);
    ctx.lineWidth = 1;
    ctx.strokeStyle = "#26375085";
    ctx.beginPath();
    for (let x = -16; x <= 16; x += 2) {
      const [a, b] = [project(x, -12), project(x, 12)];
      ctx.moveTo(a[0], a[1]);
      ctx.lineTo(b[0], b[1]);
    }
    for (let z = -12; z <= 12; z += 2) {
      const [a, b] = [project(-16, z), project(16, z)];
      ctx.moveTo(a[0], a[1]);
      ctx.lineTo(b[0], b[1]);
    }
    ctx.stroke();

    const progress = motion.matches || !changedAt ? 1 : Math.min(1, Math.max(0, (now - changedAt) / 220));
    const groupsToDraw = districts.filter(district => district.ids.some(id => status.has(id) || (progress < 1 && transitionFrom.has(id))));
    for (const district of groupsToDraw) {
      polygon(rect(...district.rect, -0.2), "#111d30", "#516788a0");
      polygon(rect(...district.rect, 0), "#172944", "#5e779d");
    }
    const renderPaths = new Set(status.keys());
    if (progress < 1) for (const id of transitionFrom.keys()) renderPaths.add(id);
    const tiles = Array.from(renderPaths, id => {
      const tile = locations[id];
      return { id, tile, depth: tile.x * sx + tile.z * cx };
    }).sort((a, b) => a.depth - b.depth);

    picking = [];
    const points = new Map();
    for (const { id, tile } of tiles) {
      const kind = status.get(id);
      const oldKind = transitionFrom.get(id);
      const look = appearance[kind || oldKind];
      const active = id === selected;
      const radius = tile.radius * (active ? 1.24 : 1);
      const count = inbound.get(id)?.length || 0;
      const tower = 0.08 + Math.log2(1 + count) * 0.32;
      const lifted = kind === "removed" ? 0 : tower + (active ? 0.6 : 0);
      const [x, y] = project(tile.x, tile.z, lifted);
      const raised = rect(tile.x - radius, tile.z - radius, radius * 2, radius * 2, lifted);
      ctx.globalAlpha = !kind ? 1 - progress : oldKind === kind ? 1 : 0.64 + 0.36 * progress;
      if (selected != null && neighbors.size && !active && !neighbors.has(id) && kind === "unchanged") {
        ctx.globalAlpha *= 0.54;
      }
      if (lifted > 0.1) {
        const base = rect(tile.x - radius, tile.z - radius, radius * 2, radius * 2, 0);
        for (let side = 0; side < 4; side++) {
          const next = (side + 1) % 4;
          polygon([base[side], base[next], raised[next], raised[side]], "#102646", "#365582");
        }
      }
      polygon(raised, kind === "removed" ? null : look.fill, active ? "#ffffff" : look.color);
      if (kind) {
        picking.push({ id, x, y });
        if (active || neighbors.has(id)) points.set(id, [x, y]);
      }
    }
    ctx.globalAlpha = 1;
    const occupied = [];
    for (const district of groupsToDraw.slice(0, width < 550 ? 6 : 8)) {
      const [x, z, w, d] = district.rect;
      const [lx, ly] = project(x + w * 0.5, z + d * 0.82, 0.46);
      ctx.font = "600 11px ui-monospace, monospace";
      ctx.textAlign = "center";
      const size = ctx.measureText(district.name).width + 8;
      if (lx - size / 2 < 0 || lx + size / 2 > width || ly < 34 || ly > height - 58) continue;
      if (occupied.some(box => Math.abs(ly - box.y) < 14 && Math.abs(lx - box.x) < (size + box.size) / 2)) continue;
      occupied.push({ x: lx, y: ly, size });
      ctx.lineWidth = 4;
      ctx.strokeStyle = "#0c1526";
      ctx.strokeText(district.name, lx, ly);
      ctx.fillStyle = "#e2ecff";
      ctx.fillText(district.name, lx, ly);
      ctx.lineWidth = 1;
    }
    drawConnections(points, width, height);
    if (progress < 1) requestDraw();
    else transitionFrom = status;
  }

  function requestDraw() {
    if (!frame) frame = requestAnimationFrame(draw);
  }

  function showConnections(id) {
    const container = get("connections");
    container.replaceChildren();
    container.className = "";
    neighbors = new Map();
    if (id == null || !snapshots[current].has(id)) return;
    const swift = paths[id].toLowerCase().endsWith(".swift");
    for (const [label, direction, list] of [
      [swift ? "References" : "Imports", "outgoing", outbound.get(id)],
      [swift ? "Referenced by" : "Imported by", "incoming", inbound.get(id)]
    ]) {
      if (!list) continue;
      const title = document.createElement("h3");
      title.className = direction;
      title.textContent = label + " · " + list.length;
      container.appendChild(title);
      for (const other of list) {
        neighbors.set(other, direction);
        const button = document.createElement("button");
        button.textContent = paths[other];
        button.className = direction;
        button.onclick = () => {
          updateSelection(other);
          get("selected-path").focus({ preventScroll: true });
        };
        container.appendChild(button);
      }
    }
    container.scrollTop = 0;
    if (!neighbors.size) {
      container.className = "hint";
      container.textContent = commits[current].skipped.includes(id)
        ? "Link analysis skipped for this file." : "No tracked links for this file at this commit.";
    }
  }

  function updateSelection(id) {
    selected = id;
    showConnections(id);
    get("selection").hidden = id == null;
    if (id != null) {
      const kind = status.get(id);
      get("selected-path").textContent = paths[id];
      get("selected-state").textContent = kind ? kind[0].toUpperCase() + kind.slice(1) + " relative to comparison" : "Absent from both revisions";
      const pathChanged = (snapshot, index) => (index > 0 || !history.limited) && snapshot.get(id) !== snapshots[index - 1]?.get(id);
      earlierChange = snapshots.findLastIndex((snapshot, index) => index < current && pathChanged(snapshot, index));
      laterChange = snapshots.findIndex((snapshot, index) => index > current && pathChanged(snapshot, index));
      get("previous-file").disabled = earlierChange < 0;
      get("next-file").disabled = laterChange < 0;
    }
    for (const row of visibleRows) row.setAttribute("aria-pressed", String(Number(row.dataset.id) === selected));
    requestDraw();
  }

  function showFiles(limit = 180) {
    const search = query.value.trim().toLowerCase();
    const changedOnly = get("changes-only").checked;
    const ids = Array.from(status.keys()).filter(id =>
      (!changedOnly || status.get(id) !== "unchanged") && (!search || paths[id].toLowerCase().includes(search))
    ).sort((a, b) => paths[a].localeCompare(paths[b]));
    const displayed = ids.slice(0, limit);
    get("more-files").hidden = ids.length <= limit;
    get("more-files").onclick = () => {
      showFiles(limit + 180);
      visibleRows[limit]?.focus();
    };
    const fragment = document.createDocumentFragment();
    visibleRows = displayed.map(id => {
      const kind = status.get(id);
      const li = document.createElement("li");
      const button = document.createElement("button");
      button.className = "file";
      button.dataset.id = id;
      button.setAttribute("aria-label", paths[id] + ", " + kind);
      const mark = document.createElement("span");
      mark.className = "file-mark " + kind;
      mark.setAttribute("aria-hidden", "true");
      mark.textContent = appearance[kind].mark;
      const path = document.createElement("span");
      path.className = "file-path";
      path.textContent = paths[id];
      button.append(mark, path);
      button.addEventListener("click", () => updateSelection(id));
      li.appendChild(button);
      fragment.appendChild(li);
      return button;
    });
    fileList.replaceChildren(fragment);
    get("list-count").textContent = ids.length > displayed.length ?
      displayed.length + " of " + ids.length + " paths" : ids.length === 0 ? "No matching paths" : ids.length + " paths";
    updateSelection(selected);
  }

  function view(index, animate = true) {
    bars[current].classList.remove("current");
    bars[index].classList.add("current");
    current = index;
    const comparisonIndex = compare.value === "latest" ? last : compare.value === "pinned" ? pinned : index - 1;
    const snapshot = snapshots[index];
    const { links, skipped } = commits[index];
    inbound = new Map();
    outbound = new Map();
    for (const [source, target] of links) {
      if (!inbound.has(target)) inbound.set(target, []);
      if (!outbound.has(source)) outbound.set(source, []);
      inbound.get(target).push(source);
      outbound.get(source).push(target);
    }
    get("summary").textContent = links.length + " local links · Taller buildings have more incoming links." +
      (skipped.length ? " Analysis skipped for " + skipped.length + " files." : "");
    const baseline = snapshots[comparisonIndex] || (history.limited ? snapshot : emptyTree);
    transitionFrom = status;
    changedAt = animate ? performance.now() : 0;
    status = new Map();
    for (const [id, fingerprint] of snapshot) {
      status.set(id, !baseline.has(id) ? "added" : baseline.get(id) !== fingerprint ? "modified" : "unchanged");
    }
    for (const id of baseline.keys()) if (!snapshot.has(id)) status.set(id, "removed");

    scrubber.value = index;
    scrubber.setAttribute("aria-valuetext", label(index) + ", " + shortId(index));
    datePicker.value = dayKeys[index];
    get("previous").disabled = index === 0;
    get("next").disabled = index === last;
    get("present").disabled = index === last;
    get("position").textContent = (index + 1) + " / " + commits.length;
    get("commit-date").textContent = label(index);
    get("commit-id").textContent = shortId(index);
    get("commit-id").title = commits[index].oid;
    get("subject").textContent = commits[index].subject || "(No commit subject)";
    get("subject").title = dateTimeDisplay.format(dates[index]);
    get("baseline").textContent = comparisonIndex >= 0 ? "From " + label(comparisonIndex) + " · " + shortId(comparisonIndex) : label(-1);
    const removed = status.size - snapshot.size;
    get("map-count").textContent = snapshot.size + " tracked paths" + (removed ? " · " + removed + " removed" : "");
    showFiles();
  }

  scrubber.addEventListener("input", () => view(Number(scrubber.value)));
  datePicker.addEventListener("change", () => {
    if (!datePicker.value || !datePicker.validity.valid) {
      datePicker.value = dayKeys[current];
      return;
    }
    // Mainline order is authoritative when commits share a date.
    const index = dayKeys.findLastIndex(day => day <= datePicker.value);
    view(Math.max(index, 0));
  });
  get("previous").onclick = () => view(current - 1);
  get("next").onclick = () => view(current + 1);
  get("present").onclick = () => view(last);
  get("previous-file").onclick = () => { if (earlierChange >= 0) view(earlierChange); };
  get("next-file").onclick = () => { if (laterChange >= 0) view(laterChange); };
  compare.onchange = () => view(current);
  get("pin").onclick = () => {
    pinned = current;
    compare.options[2].hidden = false;
    compare.value = "pinned";
    get("clear").hidden = false;
    view(current);
  };
  get("clear").onclick = () => {
    pinned = null;
    compare.options[2].hidden = true;
    if (compare.value === "pinned") compare.value = "previous";
    get("pin").focus();
    get("clear").hidden = true;
    view(current);
  };
  get("clear-file").onclick = () => {
    updateSelection(null);
    query.focus();
  };
  query.oninput = () => showFiles();
  get("changes-only").onchange = () => showFiles();
  const orbit = delta => {
    camera.yaw += delta;
    requestDraw();
  };
  const zoom = factor => {
    if (factor > 1) camera.anchor = selected;
    camera.zoom = Math.min(5, Math.max(0.65, camera.zoom * factor));
    requestDraw();
  };
  get("rotate-left").onclick = () => orbit(-0.24);
  get("rotate-right").onclick = () => orbit(0.24);
  get("zoom-out").onclick = () => zoom(1 / 1.2);
  get("zoom-in").onclick = () => zoom(1.2);
  get("reset").onclick = () => {
    camera = { yaw: 0.32, zoom: 1 };
    requestDraw();
  };
  canvas.onpointerdown = event => {
    if (!event.isPrimary || event.button !== 0) return;
    drag = { id: event.pointerId, x: event.clientX, yaw: camera.yaw, moved: false };
    canvas.setPointerCapture(event.pointerId);
  };
  canvas.onpointermove = event => {
    if (drag?.id !== event.pointerId) return;
    const delta = event.clientX - drag.x;
    drag.moved ||= Math.abs(delta) > 4;
    if (drag.moved) {
      camera.yaw = drag.yaw + delta * 0.008;
      requestDraw();
    }
  };
  canvas.onpointerup = event => {
    if (drag?.id !== event.pointerId) return;
    if (!drag.moved) {
      const bounds = canvas.getBoundingClientRect();
      const x = event.clientX - bounds.left;
      const y = event.clientY - bounds.top;
      let nearest = null;
      let distance = 12;
      for (const hit of picking) {
        const candidate = Math.hypot(hit.x - x, hit.y - y);
        if (candidate < distance) {
          distance = candidate;
          nearest = hit.id;
        }
      }
      if (nearest != null) updateSelection(nearest);
    }
    drag = null;
  };
  canvas.onlostpointercapture = event => {
    if (drag?.id === event.pointerId) drag = null;
  };
  new ResizeObserver(requestDraw).observe(canvas);
  motion.addEventListener("change", requestDraw);
  view(last, false);
})();
