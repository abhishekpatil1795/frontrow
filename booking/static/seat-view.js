// All dimensions are illustrative. Labels and availability come from the live grid.
function seatView(canvas, rows = 6, columns = 8, mode = "cinema") {
  const ctx = canvas.getContext("2d");
  if (!ctx) return null;
  const stadium = mode === "stadium";
  const reduced = matchMedia("(prefers-reduced-motion: reduce)");
  const span = columns / 2 + 1.8;
  const end = rows * 1.35 + 5;
  const rise = stadium ? .55 : .32;
  const center = [0, stadium ? -1 : 2.65, stadium ? -14 : 0];
  const overview = [0, rows * rise + columns * .81, end + columns * .49, 0, 1, 5 + rows * .7];
  let camera = overview.slice(), pan = 0, tilt = 0, dark = false;
  let frame, drag, focus, seats = [], hits = [], hover;
  const clamp = (n, limit) => Math.max(-limit, Math.min(n, limit));

  function paint() {
    const w = canvas.width, h = canvas.height;
    const [x,y,z,tx,ty,tz] = camera;
    const yaw = Math.atan2(tx-x,z-tz) + pan;
    const pitch = Math.atan2(ty-y, Math.hypot(tx-x,z-tz)) + tilt;
    const sy = Math.sin(yaw), cy = Math.cos(yaw);
    const sp = Math.sin(pitch), cp = Math.cos(pitch);
    const lens = Math.min(w * .72,h * 1.22);
    function project(a,b,c) {
      const ahead = (a-x)*sy + (z-c)*cy;
      const depth = ahead*cp + (b-y)*sp;
      if (depth < .12) return null;
      return [w/2 + lens*((a-x)*cy - (z-c)*sy)/depth,
        h/2 - lens*((b-y)*cp - ahead*sp)/depth];
    }
    function polygon(color, ...points) {
      const path = points.map(p => project(...p));
      if (path.includes(null)) return;
      ctx.beginPath();
      for (const p of path) ctx.lineTo(...p);
      ctx.closePath();
      ctx.fillStyle = color;
      ctx.fill();
    }
    function floor(color,l,r,b,f,n) {
      polygon(color,[l,b,f],[r,b,f],[r,b,n],[l,b,n]);
    }
    function panel(color,l,r,b,t,d) {
      polygon(color,[l,b,d],[r,b,d],[r,t,d],[l,t,d]);
    }
    function gradient(top,bottom,a,b) {
      const g = ctx.createLinearGradient(0,a,0,b);
      g.addColorStop(0,top);
      g.addColorStop(1,bottom);
      return g;
    }
    ctx.fillStyle = gradient(stadium ? "#102248" : "#17131e","#05060d",0,h);
    ctx.fillRect(0,0,w,h);
    if (stadium) {
      for (let tier=0;tier<16;tier++) {
        panel(tier%4 ? "#314060" : "#8295ac",-38,38,tier*.53,tier*.53+.5,-33);
      }
      for (let i=0;i<12;i++) floor(i%2 ? "#22855a" : "#299462",i*4-24,i*4-20,-1,-29,1);
      for (const a of [-23,0,23]) floor("#fff",a-.06,a+.06,-.99,-28,0);
      for (const d of [-28,0]) floor("#fff",-23,23,-.99,d,d+.12);
      for (let i=0;i<48;i++) {
        const arc = (j,r) => [r*Math.cos(j*Math.PI/24),-.98,r*Math.sin(j*Math.PI/24)-14];
        polygon("#fff",arc(i,4),arc(i+1,4),arc(i+1,4.15),arc(i,4.15));
      }
      for (const side of [-1,1]) {
        floor("#fff",side*16,side*16+.12,-.98,-22,-6);
        for (const d of [-22,-6]) floor("#fff",side*16,side*23,-.98,d,d+.12);
      }
    } else {
      const s = span*.82;
      panel("#090811",-span,span,0,8,0);
      panel(mode === "stage" ? "#972b49" : "#fff0d4",-s,s,1,1+s*.83,.05);
      if (dark && mode !== "stage") {
        const p = project(...center);
        if (p) {
          ctx.textAlign = "center";
          ctx.fillStyle = "#281732";
          ctx.font = "bold " + Math.round(lens*s/z*.22) + "px sans-serif";
          ctx.fillText("F R O N T R O W",...p);
        }
      }
      for (const side of [-span,span]) {
        for (let i=0;i<Math.ceil(z-1);i+=2) {
          const d = Math.min(i+1.95,z-.6);
          polygon("#41303a",[side,0,i],[side,8,i],[side,8,d],[side,0,d]);
          polygon("#936c54",[side,4,i+.9],[side,7,i+.2],[side,7,d]);
          polygon("#ffd89d",[side,4,i+.72],[side,4.22,i+.72],[side,4.22,i+1.12],[side,4,i+1.12]);
        }
      }
    }
    hits = [];
    for (let row=0;row<rows;row++) {
      const b = row*rise, d = 5 + row*1.35;
      if (d > z+.1) continue;
      floor("#241e2a",-span,span,b,d-.92,d+.43);
      panel("#493745",-span,span,b-rise,b,d-.92);
      for (const side of [-1,1]) floor("#fcbe70",side*(span-1.1),side*(span-.3),b,d-.9,d-.84);
      for (const seat of seats) {
        if (seat.row !== row || d >= z-.45) continue;
        const a = seat.x;
        const top = project(a,b+1.13,d+.25), base = project(a,b+.13,d+.25);
        const left = project(a-.45,b+.6,d+.25), right = project(a+.45,b+.6,d+.25);
        if (!top || !base || !left || !right) continue;
        const width = Math.abs(right[0]-left[0]), height = base[1]-top[1];
        if (height <= 0 || width < 1) continue;
        const u = top[0]-width/2, v = top[1];
        const highlight = seat.selected || hover === seat.label;
        const colors = seat.state === "BOOKED" ? ["#636375","#232332"] :
          seat.state === "HELD" ? ["#ffbe51","#955313"] :
          highlight ? ["#72ffe1","#008371"] : stadium ? ["#65a8fa","#14367d"] : ["#d36b69","#57182a"];
        const box = (l,t,bw,bh,color) => {
          ctx.fillStyle = color;
          ctx.beginPath();
          ctx.roundRect(u+l*width,v+t*height,bw*width,bh*height,width*.09);
          ctx.fill();
        };
        box(0,.42,1,.6,"#120f19");
        box(.05,0,.9,.92,gradient(...colors,v,v+height*.7));
        box(.12,.08,.76,.22,"#ffffff21");
        box(.09,.36,.82,.5,"#18092144");
        for (const offset of [0,.87]) box(offset,.48,.13,.42,"#211726");
        if (width > 19 || highlight) {
          ctx.fillStyle = "#fff";
          ctx.textAlign = "center";
          ctx.font = "600 " + Math.max(8,width*.29) + "px sans-serif";
          ctx.fillText(seat.label,top[0],v+height*.68);
        }
        hits.push({u,v,width,height,seat});
      }
    }
    if (dark) {
      const glow = ctx.createRadialGradient(w/2,h/2,0,w/2,h/2,w*.56);
      glow.addColorStop(0,"#07051a22");
      glow.addColorStop(1,"#040311ea");
      ctx.fillStyle = glow;
      ctx.fillRect(0,0,w,h);
    }
  }

  function move(label) {
    const seat = seats.find(s => s.label === label);
    focus = seat?.label;
    hover = null;
    const target = seat ? [seat.x,seat.row*rise+1.38,5+seat.row*1.35,...center] : overview;
    const from = camera, start = performance.now(), dx = pan, dy = tilt;
    cancelAnimationFrame(frame);
    function animate(now) {
      const t = reduced.matches ? 1 : Math.min(1,Math.max(0,(now-start)/950));
      const k = t*t*(3-2*t);
      camera = target.map((v,i) => from[i]+(v-from[i])*k);
      camera[1] += Math.sin(k*Math.PI)*1.5;
      pan = dx*(1-k);
      tilt = dy*(1-k);
      paint();
      if (t<1) frame = requestAnimationFrame(animate);
    }
    animate(start);
  }
  function pick(e) {
    const rect = canvas.getBoundingClientRect();
    const x = (e.clientX-rect.left)*canvas.width/rect.width;
    const y = (e.clientY-rect.top)*canvas.height/rect.height;
    return hits.findLast(h => x>=h.u && x<=h.u+h.width && y>=h.v && y<=h.v+h.height)?.seat;
  }
  canvas.onpointerdown = e => {
    if (!e.isPrimary || e.button !== 0) return;
    canvas.setPointerCapture(e.pointerId);
    drag = {x:e.clientX,y:e.clientY,pan,tilt};
  };
  canvas.onpointermove = e => {
    if (!drag) {
      const label = pick(e)?.label;
      if (hover !== label) { hover = label; paint(); }
      return;
    }
    const dx = e.clientX-drag.x, dy = e.clientY-drag.y;
    if (Math.hypot(dx,dy)<5 && !drag.moved) return;
    drag.moved = true;
    cancelAnimationFrame(frame);
    pan = clamp(drag.pan-dx*.005,focus ? 1 : .44);
    tilt = clamp(drag.tilt+dy*.004,.42);
    paint();
  };
  canvas.onpointercancel = () => { drag = null; };
  canvas.onpointerleave = () => { hover = null; paint(); };
  canvas.onpointerup = e => {
    const tap = drag && !drag.moved;
    drag = null;
    if (tap) pick(e)?.button.click();
  };
  const resize = new ResizeObserver(() => {
    const ratio = Math.min(devicePixelRatio,2);
    canvas.width = Math.round(canvas.clientWidth*ratio);
    canvas.height = Math.round(canvas.clientHeight*ratio);
    paint();
  });
  resize.observe(canvas);
  return {
    move,
    lights(off) { dark = off; paint(); },
    sync(grid) {
      seats = Array.from(grid.querySelectorAll("[data-seat]"), button => {
        const {label,state} = button.dataset;
        const col = Number(label.slice(1))-1;
        return {button,label,state,row:label.charCodeAt(0)-65,
          x:col-(columns-1)/2+(col<columns/2 ? -.32 : .32),
          selected:button.getAttribute("aria-pressed")==="true"};
      });
      paint();
    },
    destroy() { resize.disconnect(); cancelAnimationFrame(frame); }
  };
}
