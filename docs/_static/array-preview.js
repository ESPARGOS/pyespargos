// Orthographic view of the same antenna cells used by the layout editor.
function createAperturePreview(editor, redraw) {
  const canvas = editor.querySelector("canvas");
  const ctx = canvas.getContext("2d");
  const control = key => editor.querySelector(`[data-action="${key}"]`);
  let yaw = 0.44, pitch = 0.31, zoom = 1;
  function orbit(dx, dy) {
    yaw -= dx;
    pitch = Math.max(-Math.PI/2, Math.min(Math.PI/2, pitch + dy));
  }
  function magnify(ratio) {
    zoom = Math.min(20, Math.max(0.1, zoom * ratio));
  }
  function reset() {
    yaw = 0.44; pitch = 0.31; zoom = 1;
    redraw();
  }
  control("reset-view").onclick = reset;
  control("zoom-in").onclick = () => { magnify(1.25); redraw(); };
  control("zoom-out").onclick = () => { magnify(0.8); redraw(); };
  control("preview-frame").onchange = reset;
  canvas.addEventListener("wheel", e => {
    e.preventDefault();
    const units = [1, 16, canvas.clientHeight][e.deltaMode] || 1;
    magnify(Math.exp(-e.deltaY * units * .0015));
    redraw();
  }, {passive: false});
  const pointers = new Map();
  canvas.onpointerdown = e => {
    if (e.button !== 0 || pointers.size >= 2) return;
    canvas.setPointerCapture(e.pointerId);
    pointers.set(e.pointerId, [e.clientX, e.clientY]);
  };
  const separation = () => {
    const [a,b] = pointers.values();
    return Math.hypot(a[0]-b[0], a[1]-b[1]);
  };
  canvas.onpointermove = e => {
    const previous = pointers.get(e.pointerId);
    if (!previous) return;
    const distance = pointers.size === 2 ? separation() : 0;
    pointers.set(e.pointerId, [e.clientX,e.clientY]);
    if (pointers.size === 1) orbit((e.clientX-previous[0])*.009, (e.clientY-previous[1])*.009);
    else if (distance && separation()) magnify(separation()/distance);
    redraw();
  };
  canvas.onlostpointercapture = e => pointers.delete(e.pointerId);
  canvas.onkeydown = e => {
    switch (e.key) {
      case "ArrowLeft": orbit(-.12,0); break;
      case "ArrowRight": orbit(.12,0); break;
      case "ArrowUp": orbit(0,.12); break;
      case "ArrowDown": orbit(0,-.12); break;
      case "+": case "=": magnify(1.25); break;
      case "-": magnify(.8); break;
      case "Home": reset(); break;
      default: return;
    }
    e.preventDefault();
    redraw();
  };
  function project([x,y,z]) {
    const horizontal = x*Math.cos(yaw) + y*Math.sin(yaw);
    const depth = -x*Math.sin(yaw) + y*Math.cos(yaw);
    return [horizontal, -z*Math.cos(pitch) - depth*Math.sin(pitch), depth*Math.cos(pitch) - z*Math.sin(pitch)];
  }
  return function draw(boards, poses, active) {
    const world = control("preview-frame").value === "world";
    const dpr = window.devicePixelRatio || 1;
    const w = canvas.clientWidth, h = canvas.clientHeight;
    canvas.width = Math.round(w * dpr);
    canvas.height = Math.round(h * dpr);
    ctx.scale(dpr, dpr);
    const local = {position: [0,0,0], column_direction: [1,0,0], row_direction: [0,0,-1]};
    const tiles = [];
    for (const board of boards) {
      if (!board.panel || (world ? !poses.has(board.panel) : board.panel !== active)) continue;
      const frame = world ? poses.get(board.panel) : local;
      const {position, column_direction: c, row_direction: r} = frame;
      const n = [r[1]*c[2]-r[2]*c[1], r[2]*c[0]-r[0]*c[2], r[0]*c[1]-r[1]*c[0]];
      const cols = board.angle % 180 ? 2 : 4, rows = 8 / cols;
      function positionAt(col, row, normal = 0) {
        return position.map((p,i) => p + .06 * ((board.col+col)*c[i] + (board.row+row)*r[i] + normal*n[i]));
      }
      const corners = [[-.48,-.48],[cols-.52,-.48],[cols-.52,rows-.52],[-.48,rows-.52]].map(([x,y]) => positionAt(x,y));
      const antennas = Array.from({length:8}, (_,i) => positionAt(i % cols, Math.floor(i / cols)));
      const center = positionAt((cols-1)/2,(rows-1)/2);
      const tip = positionAt((cols-1)/2,(rows-1)/2,1.3);
      tiles.push({corners, antennas, center, tip, angle:board.angle, name:board.name});
    }
    const caption = editor.querySelector(".ae-caption");
    caption.textContent = tiles.length ? "Drag to orbit. Scroll or pinch to zoom. The gold marker follows the board’s upper-left antenna. Arrows show boresight." :
      world ? "Set a world pose for a populated aperture to see it here." : "Place a board in this aperture to preview it.";
    if (!tiles.length || !w) return;
    const points = tiles.flatMap(t => [...t.corners,t.tip]);
    const center = [0,1,2].map(axis => {
      const values = points.map(p => p[axis]);
      return (Math.min(...values) + Math.max(...values))/2;
    });
    const radius = Math.max(...points.map(p => Math.hypot(...p.map((v,i) => v-center[i]))));
    const scale = zoom * Math.min(w-48,h-40)/(2*radius);
    const xy = p => {
      const [x,y] = project(p.map((v,i) => v-center[i]));
      return [w/2 + x*scale, h/2 + y*scale];
    };
    const line = (a,b) => {ctx.beginPath(); ctx.moveTo(...a); ctx.lineTo(...b); ctx.stroke();};
    tiles.sort((a,b) => project(b.center)[2]-project(a.center)[2]);
    for (const t of tiles) {
      ctx.beginPath();
      t.corners.forEach((p,i) => i ? ctx.lineTo(...xy(p)) : ctx.moveTo(...xy(p)));
      ctx.closePath();
      ctx.fillStyle="#235c49"; ctx.fill();
      ctx.strokeStyle="#173f32"; ctx.stroke();
      const first = [0,1,7,6][t.angle/90];
      t.antennas.forEach((p,i) => {
        ctx.fillStyle = i === first ? "#f5c559" : "#c2dcc9";
        ctx.beginPath(); ctx.arc(...xy(p), Math.max(1.3, Math.min(7,scale*.011)),0,2*Math.PI); ctx.fill();
      });
      const [x,y] = xy(t.tip), start = xy(t.center);
      const a = Math.atan2(y-start[1],x-start[0]);
      ctx.strokeStyle="#2983a5"; ctx.lineWidth=2; line(start,[x,y]);
      for (const sign of [-1,1]) line([x,y],[x-6*Math.cos(a+.48*sign),y-6*Math.sin(a+.48*sign)]);
      ctx.lineWidth=1;
      ctx.fillStyle="#142f28"; ctx.font="13px sans-serif"; ctx.fillText(t.name,x+4,y-4);
    }
  };
}
