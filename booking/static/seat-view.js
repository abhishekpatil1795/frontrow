/* Perspective projection of an illustrative six-row auditorium. */
function seatView(canvas, rows = 6, columns = 8, mode = "cinema") {
  const ctx = canvas.getContext("2d");
  const width = 640;
  const height = 395;
  canvas.width = width;
  canvas.height = height;
  const reduced = matchMedia("(prefers-reduced-motion: reduce)");
  let camera = [0, 3.25, 16];
  let frame = 0;
  const rowHeight = row => row * .21;
  const seatX = col => (col - (columns - 1) / 2) * 1.04 + (col < columns / 2 ? -.38 : .38);

  function paint() {
    if (!ctx) return;
    const [cx, cy, cz] = camera;
    function point([x, y, z]) {
      const depth = Math.max(.03, cz - z);
      return [width / 2 + (x - cx) * 315 / depth,
        height * .43 - (y - cy) * 315 / depth];
    }
    function surface(vertices, color, edge) {
      const points = vertices.map(point);
      ctx.beginPath();
      points.forEach(([x, y], i) => i ? ctx.lineTo(x, y) : ctx.moveTo(x, y));
      ctx.closePath();
      ctx.fillStyle = color;
      ctx.fill();
      if (edge) {
        ctx.strokeStyle = edge;
        ctx.lineWidth = 1.4;
        ctx.stroke();
      }
    }
    const dark = ctx.createLinearGradient(0, 0, 0, height);
    dark.addColorStop(0, "#17102f");
    dark.addColorStop(1, "#30235c");
    ctx.fillStyle = dark;
    ctx.fillRect(0, 0, width, height);
    if (mode === "stadium") {
      surface([[-6.3, 0, 0], [6.3, 0, 0], [6.3, 8, 0], [-6.3, 8, 0]], "#102b31");
      surface([[-5.3, .8, .1], [5.3, .8, .1], [5.3, 5.7, .1], [-5.3, 5.7, .1]], "#287b62", "#77d5a8");
      surface([[-4.7, 1.2, .14], [4.7, 1.2, .14], [4.7, 5.3, .14], [-4.7, 5.3, .14]], "#3ba171", "#b6f4d0");
      surface([[-.06, 1.2, .18], [.06, 1.2, .18], [.06, 5.3, .18], [-.06, 5.3, .18]], "#b6f4d0");
      surface([[-4.7, 3.25, .19], [4.7, 3.25, .19], [4.7, 3.35, .19], [-4.7, 3.35, .19]], "#b6f4d0");
    } else {
      surface([[-5.9, 0, 0], [5.9, 0, 0], [5.9, 7, 0], [-5.9, 7, 0]], "#1e153e");
    }
    if (mode !== "stadium") surface([[-5.5, .75, .05], [5.5, .75, .05], [5.5, 5.45, .05], [-5.5, 5.45, .05]], "#6758b6");
    const screen = ctx.createLinearGradient(0, 20, width, height);
    screen.addColorStop(0, "#bcaffb");
    screen.addColorStop(.55, "#efe6ff");
    screen.addColorStop(1, "#8e86f5");
    if (mode !== "stadium") surface([[-5.15, 1.03, .08], [5.15, 1.03, .08], [5.15, 5.17, .08], [-5.15, 5.17, .08]], screen);
    surface([[-5.6, 0, .11], [5.6, 0, .11], [5.6, 0, 2], [-5.6, 0, 2]], "#332952", "#493e77");
    surface([[-.58, .03, 2.02], [.58, .03, 2.02], [.58, 1.05, 11.2], [-.58, 1.05, 11.2]], "#3e3068");
    for (let row = 0; row < rows; row++) {
      const z = 3 + row * 1.48;
      if (cz - z < 1.05) continue;
      const y = rowHeight(row);
      surface([[-5.65, y, z-.7], [5.65, y, z-.7], [5.65, y, z+.62], [-5.65, y, z+.62]], "#211b39");
      for (let col = 0; col < columns; col++) {
        const x = seatX(col);
        surface([[x-.37,y+.19,z+.14],[x+.37,y+.19,z+.14],[x+.41,y+.94,z],[x-.41,y+.94,z]],
          row % 2 ? "#4c3280" : "#3d2d6a", "#8972c4");
        surface([[x-.37,y+.19,z+.14],[x+.37,y+.19,z+.14],[x+.37,y+.19,z+.52],[x-.37,y+.19,z+.52]],
          "#5b4195");
      }
      for (const x of [-.66, .66]) {
        const [px, py] = point([x, y+.04, z+.4]);
        ctx.fillStyle = "#ffc97d";
        ctx.fillRect(px-2, py-1, 4, 2);
      }
    }
  }
  paint();
  return id => {
    const row = Math.floor((id - 1) / columns);
    const col = (id - 1) % columns;
    const before = camera;
    const target = [seatX(col), 1.93 + rowHeight(row), 6.7 + row * 1.48];
    const start = performance.now();
    cancelAnimationFrame(frame);
    function move(now) {
      const t = reduced.matches ? 1 : Math.min((now - start) / 580, 1);
      const ease = 1 - (1 - t) ** 3;
      camera = before.map((value, i) => value + (target[i] - value) * ease);
      paint();
      if (t < 1 && canvas.isConnected) frame = requestAnimationFrame(move);
    }
    frame = requestAnimationFrame(move);
  };
}
