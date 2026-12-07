(() => {
  "use strict";
  const editor = document.querySelector("#array-editor");
  if (!editor) return;
  const grid = editor.querySelector(".ae-grid");
  const viewport = editor.querySelector(".ae-viewport");
  const baseCell = parseFloat(getComputedStyle(editor).getPropertyValue("--cell"));
  let cell = baseCell;
  const fields = Object.fromEntries([...editor.querySelectorAll("[data-field]")].map(el => [el.dataset.field, el]));
  const action = name => editor.querySelector(`[data-action="${name}"]`);
  const boards = [];
  const panels = ["panel"];
  const poses = new Map();
  let active = panels[0];
  const axes = [...editor.querySelectorAll("[data-axis]")];
  const defaultPose = {position: "0, 0, 0", column_direction: "1, 0, 0", row_direction: "0, 0, -1"};
  const masters = new Map();
  let selected, nextBoard = 1, nextGroup = 2;

  function footprint(board) {
    return board.angle % 180 ? [2, 4] : [4, 2];
  }

  function fits(board, row, col, angle = board.angle) {
    const [w, h] = footprint({angle});
    return row >= 0 && col >= 0 && boards.every(other => {
      if (other === board || other.panel !== board.panel) return true;
      const [ow, oh] = footprint(other);
      return col + w <= other.col || other.col + ow <= col || row + h <= other.row || other.row + oh <= row;
    });
  }

  function place(board, row, col) {
    const [w, h] = footprint(board);
    Object.assign(board.tile.style, {
      left: col * cell + "px", top: row * cell + "px", width: w * cell + "px", height: h * cell + "px"
    });
    board.tile.style.setProperty("--angle", board.angle + "deg");
  }

  function groupIds() {
    return [...new Set(boards.map(b => b.group))].sort((a, b) => a - b);
  }

  function normalizedPose(pose) {
    const result = {};
    for (const [axis, text] of Object.entries(pose)) {
      let v = text.trim().split(/[ ,]+/).map(x => x ? Number(x) : NaN);
      if (v.length !== 3 || !v.every(Number.isFinite)) throw new Error("Enter three coordinates per vector.");
      if (axis !== "position") {
        const scale = Math.max(...v.map(Math.abs));
        if (!scale) throw new Error("Directions must have nonzero length.");
        v = v.map(x => x / scale);
        const length = Math.hypot(...v);
        v = v.map(x => x / length);
      }
      result[axis] = v;
    }
    const dot = result.column_direction.reduce((sum, x, i) => sum + x * result.row_direction[i], 0);
    if (Math.abs(dot) > 1e-6) throw new Error("Row and column directions must be perpendicular.");
    return result;
  }

  function poseError() {
    for (const [name, pose] of poses) {
      try { normalizedPose(pose); }
      catch (error) { return name + ": " + error.message; }
    }
    return "";
  }

  function yaml() {
    const quote = JSON.stringify;
    const decimal = value => String(value).replace(/^(-?\d+)e/, "$1.0e");
    const lines = ["boards:"];
    for (const b of boards) lines.push(`  ${quote(b.name)}: {host: ${quote(b.host)}}`);
    lines.push("clock_groups:");
    for (const id of groupIds()) {
      const members = boards.filter(b => b.group === id);
      lines.push(`  - boards: [${members.map(b => quote(b.name)).join(", ")}]`);
      if (masters.has(id)) lines.push(`    master: ${quote(masters.get(id).name)}`);
      const cables = members.filter(b => b.length || b.factor !== 1);
      if (cables.length) lines.push("    reference_cables:");
      for (const b of cables) lines.push(`      ${quote(b.name)}: {length_m: ${decimal(b.length)}, velocity_factor: ${decimal(b.factor)}}`);
    }
    if (boards.some(b => b.panel)) lines.push("apertures:");
    for (const panel of panels) {
      const members = boards.filter(b => b.panel === panel);
      if (!members.length) continue;
      lines.push(`  ${quote(panel)}:`, "    boards:");
      for (const b of members) lines.push(`      ${quote(b.name)}: {top_left: [${b.row}, ${b.col}], rotation_deg: ${b.angle}}`);
      if (poses.has(panel)) {
        lines.push("    pose:");
        for (const [axis, v] of Object.entries(normalizedPose(poses.get(panel)))) lines.push(`      ${axis}: [${v.map(decimal).join(", ")}]`);
      }
    }
    return lines.join("\n") + "\n";
  }

  function refreshTree() {
    const tree = editor.querySelector(".ae-tree > ul");
    const hadFocus = tree.contains(document.activeElement);
    tree.replaceChildren();
    for (const id of groupIds()) {
      const branch = document.createElement("li");
      branch.textContent = "Group " + id;
      const members = document.createElement("ul");
      branch.append(members);
      tree.append(branch);
      const master = masters.get(id);
      for (const board of boards.filter(b => b.group === id)) {
        const item = document.createElement("li");
        const button = document.createElement("button");
        button.type = "button";
        button.textContent = board.name + (board === master ? " (master)" : "");
        button.title = board.host;
        button.setAttribute("aria-pressed", String(board === selected));
        button.onclick = () => {
          selected = board;
          if (board.panel) active = board.panel;
          refresh();
          reveal(board);
        };
        item.append(button);
        members.append(item);
      }
    }
    if (hadFocus) tree.querySelector('[aria-pressed="true"]').focus({preventScroll: true});
  }

  function refresh(message = "") {
    let width = 12, height = 8;
    for (const b of boards) {
      b.tile.hidden = !active || b.panel !== active;
      if (b.tile.hidden) continue;
      const [w, h] = footprint(b);
      width = Math.max(width, b.col + w + 4);
      height = Math.max(height, b.row + h + 3);
      place(b, b.row, b.col);
      b.tile.firstChild.textContent = b.name + " · G" + b.group;
      b.tile.title = `${b.name}, group ${b.group}, row ${b.row}, column ${b.col}, ${b.angle}°`;
      b.tile.setAttribute("aria-label", b.tile.title);
      b.tile.setAttribute("aria-pressed", String(b === selected));
    }
    grid.style.width = width * cell + "px";
    grid.style.height = height * cell + "px";
    refreshTree();
    const b = selected;
    action("board").replaceChildren(...boards.map(board => new Option(board.name, board.id)));
    action("board").value = b.id;
    action("clock-board").textContent = b.name;
    editor.querySelector(".ae-axes").hidden = !poses.has(active);
    for (const key of ["name", "host", "row", "col", "length", "factor"]) fields[key].value = b[key];
    fields.group.replaceChildren(...groupIds().map(id => new Option("Group " + id, id)), new Option("New group…", "new"));
    fields.group.value = b.group;
    const members = boards.filter(other => other.group === b.group);
    fields.master.replaceChildren(new Option("Auto-detect", "auto"), ...members.map(m => new Option(m.name, m.id)));
    const master = masters.get(b.group);
    fields.master.value = master ? master.id : "auto";
    const options = () => panels.map(name => new Option(name, name));
    fields.panel.replaceChildren(new Option("Unplaced", ""), ...options());
    fields.panel.value = b.panel || "";
    action("panel").replaceChildren(...options());
    action("panel").value = active || "";
    action("panel-name").value = active || "";
    action("pose").checked = poses.has(active);
    for (const el of axes) {
      el.disabled = !poses.has(active);
      el.value = poses.get(active)?.[el.dataset.axis] ?? "";
    }
    for (const key of ["panel-name", "pose", "remove-panel"]) action(key).disabled = !active;
    fields.row.disabled = fields.col.disabled = action("rotate").disabled = !b.panel || b.panel !== active;
    const error = poseError();
    preview();
    action("download").disabled = !!error;
    action("remove").disabled = boards.length === 1;
    editor.querySelector(".ae-output pre").textContent = error || yaml();
    editor.querySelector(".ae-status").textContent = message || error || "";
  }

  function move(b, row, col) {
    if (!fits(b, row, col)) {
      refresh("Boards must stay on the grid and cannot overlap.");
      return;
    }
    b.row = row;
    b.col = col;
    refresh();
    reveal(b);
  }

  function reveal(b) {
    if (!b.panel || b.panel !== active) return;
    const [w, h] = footprint(b);
    const x = b.col * cell, y = b.row * cell;
    viewport.scrollLeft = Math.min(x, Math.max(viewport.scrollLeft, x + w * cell - viewport.clientWidth));
    viewport.scrollTop = Math.min(y, Math.max(viewport.scrollTop, y + h * cell - viewport.clientHeight));
  }

  function add(row, col, angle = 0, settings = {}) {
    let id, name, host;
    do {
      id = nextBoard++;
      name = "board" + id;
      host = id <= 252 ? "192.168.1." + (id + 2) : "board" + id + ".local";
    } while (boards.some(b => b.name === name || b.host === host));
    const tile = document.createElement("button");
    tile.type = "button";
    tile.className = "ae-board";
    tile.append(document.createElement("span"));
    const b = {id, name, host, panel: active, angle, row, col, group: selected?.group ?? 1, length: 0, factor: 1, tile, ...settings};
    boards.push(b);
    selected = b;
    grid.append(tile);
    tile.addEventListener("click", () => {
      if (selected !== b) { selected = b; refresh(); }
    });
    tile.addEventListener("keydown", event => {
      const delta = {ArrowLeft: [0,-1], ArrowRight: [0,1], ArrowUp: [-1,0], ArrowDown: [1,0]}[event.key];
      if (!delta) return;
      event.preventDefault();
      selected = b;
      move(b, b.row + delta[0], b.col + delta[1]);
    });
    tile.addEventListener("pointerdown", event => {
      if (!event.isPrimary || event.button !== 0) return;
      selected = b;
      refresh();
      const bounds = tile.getBoundingClientRect();
      const offsetX = event.clientX - bounds.left, offsetY = event.clientY - bounds.top;
      let row = b.row, col = b.col;
      tile.setPointerCapture(event.pointerId);
      const drag = e => {
        if (e.pointerId !== event.pointerId) return;
        const bounds = grid.getBoundingClientRect();
        row = Math.max(0, Math.round((e.clientY - bounds.top - offsetY) / cell));
        col = Math.max(0, Math.round((e.clientX - bounds.left - offsetX) / cell));
        place(b, row, col);
        tile.classList.toggle("ae-invalid", !fits(b, row, col));
      };
      const finish = e => {
        if (e.pointerId !== event.pointerId) return;
        tile.removeEventListener("pointermove", drag);
        for (const type of ["pointerup", "lostpointercapture"]) tile.removeEventListener(type, finish);
        tile.classList.remove("ae-invalid");
        if (e.type === "pointerup") move(b, row, col);
        else refresh();
      };
      tile.addEventListener("pointermove", drag);
      tile.addEventListener("pointerup", finish);
      tile.addEventListener("lostpointercapture", finish);
    });
    refresh();
    return b;
  }

  editor.querySelector(".ae-zoom select").addEventListener("change", event => {
    const col = viewport.scrollLeft / cell, row = viewport.scrollTop / cell;
    cell = baseCell * Number(event.target.value);
    grid.style.setProperty("--cell", cell + "px");
    refresh();
    viewport.scrollTo(col * cell, row * cell);
  });

  const presets = JSON.parse(document.querySelector("#array-presets").textContent);
  action("preset").onchange = event => {
    const preset = presets[event.target.value];
    if (!preset) return;
    grid.replaceChildren();
    boards.length = 0;
    masters.clear();
    selected = null;
    nextBoard = 1;
    nextGroup = 2;
    panels.splice(0, panels.length, ...Object.keys(preset.apertures ?? {}));
    poses.clear();
    active = panels[0] ?? null;
    const placements = new Map();
    for (const [panel, spec] of Object.entries(preset.apertures ?? {})) {
      for (const [name, tile] of Object.entries(spec.boards)) placements.set(name, {panel, ...tile});
      if (spec.pose) poses.set(panel, Object.fromEntries(Object.entries(spec.pose).map(([k,v]) => [k, v.join(", ")])));
    }
    for (const [name, board] of Object.entries(preset.boards)) {
      const tile = placements.get(name);
      const [row, col] = tile?.top_left ?? [0,0];
      add(row, col, tile?.rotation_deg ?? 0, {name, host: board.host, panel: tile?.panel ?? null});
    }
    for (const [index, group] of (preset.clock_groups ?? []).entries()) {
      const id = index + 1;
      for (const b of boards.filter(b => group.boards.includes(b.name))) {
        b.group = id;
        const cable = group.reference_cables?.[b.name];
        b.length = cable?.length_m ?? 0;
        b.factor = cable?.velocity_factor ?? 1;
        if (b.name === group.master) masters.set(id, b);
      }
      nextGroup = id + 1;
    }
    selected = boards[0];
    refresh();
    reveal(selected);
    event.target.value = "";
  };

  action("panel").onchange = e => {
    active = e.target.value;
    selected = boards.find(b => b.panel === active) ?? selected;
    refresh();
  };
  action("new-panel").onclick = () => {
    let n = 1;
    while (panels.includes("panel" + n)) n++;
    active = "panel" + n;
    panels.push(active);
    refresh("Add a board or assign the selected board to this aperture.");
  };
  action("remove-panel").onclick = () => {
    for (const b of boards) if (b.panel === active) b.panel = null;
    poses.delete(active);
    panels.splice(panels.indexOf(active), 1);
    active = panels[0] ?? null;
    refresh();
  };
  action("panel-name").onchange = e => {
    const name = e.target.value.trim();
    if (!name || (name !== active && panels.includes(name))) return refresh("Enter a unique aperture name.");
    for (const b of boards) if (b.panel === active) b.panel = name;
    if (poses.has(active)) {
      const pose = poses.get(active);
      poses.delete(active);
      poses.set(name, pose);
    }
    panels[panels.indexOf(active)] = name;
    active = name;
    refresh();
  };
  action("pose").onchange = e => {
    if (e.target.checked) poses.set(active, {...defaultPose});
    else poses.delete(active);
    refresh();
  };
  for (const el of axes) el.onchange = () => {
    poses.get(active)[el.dataset.axis] = el.value;
    refresh();
  };
  function freeCell(board) {
    let col = 0, row = 0;
    const columns = Math.max(4, Math.floor(viewport.clientWidth / cell));
    while (board.panel && !fits(board, row, col)) {
      if (++col + 4 > columns) { col = 0; row++; }
    }
    return [row, col];
  }
  action("add").onclick = () => {
    const b = add(...freeCell({angle: 0, panel: active}));
    reveal(b);
    b.tile.focus({preventScroll: true});
  };
  action("rotate").onclick = () => {
    const b = selected, angle = (b.angle + 90) % 360;
    if (!fits(b, b.row, b.col, angle)) return refresh("Move the board to make room for a quarter turn.");
    b.angle = angle;
    refresh();
    reveal(b);
  };
  function leaveGroup(b) {
    if (masters.get(b.group) === b || boards.filter(other => other.group === b.group).length === 1) masters.delete(b.group);
  }
  action("remove").onclick = () => {
    leaveGroup(selected);
    boards.splice(boards.indexOf(selected), 1);
    selected.tile.remove();
    selected = boards[0];
    refresh();
    reveal(selected);
  };
  for (const [key, field] of Object.entries(fields)) {
    field.addEventListener("change", () => {
      const b = selected, value = field.value.trim();
      if (key === "group") {
        leaveGroup(b);
        b.group = value === "new" ? nextGroup++ : Number(value);
      } else if (key === "master") {
        if (value === "auto") masters.delete(b.group);
        else masters.set(b.group, boards.find(other => other.id === Number(value)));
      } else if (key === "panel") {
        b.panel = value || null;
        if (b.panel) {
          active = b.panel;
          if (!fits(b, b.row, b.col)) [b.row, b.col] = freeCell(b);
        }
      } else if (key === "name" || key === "host") {
        if (!value || boards.some(other => other !== b && other[key] === value)) return refresh("Each board needs a unique, nonempty name and address.");
        b[key] = value;
      } else {
        const number = field.valueAsNumber;
        if (!field.validity.valid || !Number.isFinite(number) || (key === "factor" && number === 0)) return refresh("Enter a value within the allowed range.");
        if (key === "row" || key === "col") return move(b, key === "row" ? number : b.row, key === "col" ? number : b.col);
        b[key] = number;
      }
      refresh();

    });
  }
  action("download").onclick = () => {
    const url = URL.createObjectURL(new Blob([yaml()], {type: "application/yaml"}));
    const link = document.createElement("a");
    link.href = url;
    link.download = "layout.yml";
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  };
  action("board").onchange = e => {
    selected = boards.find(b => b.id === Number(e.target.value));
    if (selected.panel) active = selected.panel;
    refresh();
    reveal(selected);
  };
  const tabs = [...editor.querySelectorAll("[data-tab]")];
  function showTab(tab) {
    for (const other of tabs) {
      const current = other === tab;
      other.setAttribute("aria-selected", String(current));
      other.tabIndex = current ? 0 : -1;
      editor.querySelector(`[data-pane="${other.dataset.tab}"]`).hidden = !current;
    }
    preview();
  }
  tabs.forEach((tab, i) => {
    const name = tab.dataset.tab;
    const pane = editor.querySelector(`[data-pane="${name}"]`);
    tab.id = "ae-tab-" + name;
    pane.id = "ae-pane-" + name;
    tab.setAttribute("aria-controls", pane.id);
    pane.setAttribute("aria-labelledby", tab.id);
    tab.onclick = () => showTab(tab);
    tab.onkeydown = e => {
      const next = {ArrowLeft: (i+tabs.length-1)%tabs.length, ArrowRight: (i+1)%tabs.length,
                    Home: 0, End: tabs.length-1}[e.key];
      if (next === undefined) return;
      e.preventDefault();
      tabs[next].focus();
      showTab(tabs[next]);
    };
  });
  showTab(tabs[0]);
  function preview() {
    if (editor.querySelector(".ae-preview").hidden) return;
    if (poseError() && action("preview-frame").value === "world") {
      const canvas = editor.querySelector("canvas");
      canvas.getContext("2d").clearRect(0,0,canvas.width,canvas.height);
      editor.querySelector(".ae-caption").textContent = poseError();
    } else {
      const frames = new Map();
      if (action("preview-frame").value === "world") {
        for (const [name, pose] of poses) frames.set(name, normalizedPose(pose));
      }
      drawPreview(boards, frames, active);
    }
  }
  const drawPreview = createAperturePreview(editor, preview);
  new ResizeObserver(preview).observe(editor.querySelector(".ae-preview"));
  editor.hidden = false;
  const first = add(0, 0);
  add(0, 5, 180);
  selected = first;
  refresh();
})();
