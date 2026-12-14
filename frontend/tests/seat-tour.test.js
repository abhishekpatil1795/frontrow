import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

const source = readFileSync(new URL("../../booking/static/seat-view.js", import.meta.url), "utf8");

for (const mode of ["cinema","stadium","stage"]) {
  test(mode + " picks live grid buttons, ignores drags and resets", () => {
    let clicked, frames = 0, disconnected = false;
    const labels = new Map();
    const ctx = new Proxy({
      fillRect() { labels.clear(); frames++; },
      fillText(label,x,y) { labels.set(label,[x,y]); }
    }, {get(target,key) {
      return target[key] ?? ((...args) => {
        for (const arg of args) if (typeof arg === "number") assert.ok(Number.isFinite(arg));
        return {addColorStop() {}};
      });
    }});
    const canvas = {
      width:1200, height:740, getContext:()=>ctx, setPointerCapture() {},
      getBoundingClientRect:()=>({left:0,top:0,width:1200,height:740})
    };
    const factory = new Function("matchMedia","ResizeObserver","cancelAnimationFrame","performance",
      source + "\nreturn seatView;");
    const view = factory(()=>({matches:true}),class {
      observe() {}
      disconnect() { disconnected = true; }
    },()=>{}, {now:()=>0})(canvas,8,12,mode);
    const buttons = Array.from({length:96},(_,i)=>({
      dataset:{label:String.fromCharCode(65+Math.floor(i/12))+(i%12+1),state:"AVAILABLE"},
      getAttribute:()=>"false", click:()=>{ clicked=i; }
    }));
    view.sync({querySelectorAll:()=>buttons});
    assert.equal(labels.size,96);
    for (const [x,y] of labels.values()) assert.ok(x>0 && x<1200 && y>0 && y<740);
    const [clientX,clientY] = labels.get("D6");
    const event = {clientX,clientY,isPrimary:true,button:0};
    canvas.onpointerdown(event);
    canvas.onpointerup(event);
    assert.equal(clicked,41);
    clicked = undefined;
    canvas.onpointerdown(event);
    canvas.onpointermove({...event,clientX:clientX+30});
    canvas.onpointerup(event);
    assert.equal(clicked,undefined);
    view.move("D6");
    assert.ok(!labels.has("D6"));
    view.lights(true);
    view.lights(false);
    view.move();
    assert.ok(labels.has("D6"));
    assert.ok(frames>=5);
    view.destroy();
    assert.ok(disconnected);
  });
}
