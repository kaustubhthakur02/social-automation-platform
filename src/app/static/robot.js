// The dotted robot, the same as on kriyolabs.com: every shape is drawn very small (35 x 35), and each of its
// pixels becomes a dot. It breathes, blinks, looks at the mouse, and is happy when you click it.
// <canvas data-robot="calendar"> starts as that shape. An element with data-shape="search" turns the robot
// marked data-guide into that shape while the mouse or the keyboard is on it.
const GRID = 35, MIDDLE = GRID / 2, HAPPY_MS = 1400;

const wave = (time, speed = 1, shift = 0) => Math.sin(time * speed + shift);
const clamp = (value, low = 0, high = 1) => Math.min(high, Math.max(low, value));
const cut = (pen) => { pen.globalCompositeOperation = "destination-out"; };  // from here on, draw holes
const box = (pen, x, y, width, height, radius) => { pen.beginPath(); pen.roundRect(x, y, width, height, radius); pen.fill(); };
const circle = (pen, x, y, radius) => { pen.beginPath(); pen.arc(x, y, radius, 0, 7); pen.fill(); };
const line = (pen, width, ...points) => {
  pen.lineWidth = width; pen.beginPath();
  points.forEach(([x, y], n) => n ? pen.lineTo(x, y) : pen.moveTo(x, y));
  pen.stroke();
};
const triangle = (pen, ...points) => { pen.beginPath(); points.forEach(([x, y], n) => n ? pen.lineTo(x, y) : pen.moveTo(x, y)); pen.fill(); };
// A tick that draws itself while progress goes from 0 to 1
const tick = (pen, x, y, size, width, progress) => {
  const down = clamp(3 * progress), up = clamp(1.5 * progress - 0.5);
  if (down <= 0) return;
  const turn = [x + 0.36 * size * down, y + 0.36 * size * down];
  line(pen, width, [x, y], turn, ...(up > 0 ? [[turn[0] + 0.7 * size * up, turn[1] - 0.8 * size * up]] : []));
};
const blink = (time) => { const now = time % 4.2; return now < 0.16 ? Math.max(0.12, Math.abs(now / 0.08 - 1)) : 1; };
const eyes = (pen, time, look, y, apart, scale = 1) => {
  const height = 6.4 * scale * blink(time), width = 3.4 * scale;
  for (const side of [-1, 1]) box(pen, MIDDLE + side * apart - width / 2 + 3.4 * look.x * scale, y - height / 2 + 2.8 * look.y * scale, width, height, Math.min(width, height) / 2);
};

const shapes = {
  face(pen, time, look) {
    const y = MIDDLE + 0.5 * wave(time, 1.6);
    circle(pen, MIDDLE, y, 14); cut(pen); eyes(pen, time, look, y - 1, 5);
  },
  happy(pen, time) {
    const y = MIDDLE - 1.6 * Math.abs(wave(time, 5)) * Math.exp(-0.9 * time);
    circle(pen, MIDDLE, y, 14); cut(pen); pen.lineWidth = 2.6;
    for (const side of [-1, 1]) { pen.beginPath(); pen.arc(MIDDLE + 5.2 * side, y + 0.6, 3, Math.PI, 0); pen.stroke(); }
  },
  message(pen, time) {
    box(pen, 3, 5, 29, 20, 6); triangle(pen, [7, 22], [7, 31], [17, 23]); cut(pen);
    for (const n of [0, 1, 2]) circle(pen, 10 + 7.5 * n, 15 - 2.4 * Math.max(0, wave(time, 5, -0.8 * n)), 2.1);
  },
  search(pen, time) {
    const x = 14.5 + 2.2 * wave(time, 1.8), y = 14 + 2.2 * wave(time, 1.8, 1.57);
    pen.lineWidth = 4; pen.beginPath(); pen.arc(x, y, 9, 0, 7); pen.stroke();
    line(pen, 5, [x + 8, y + 8], [x + 14.5, y + 14.5]);
    pen.globalAlpha = 0.4; circle(pen, x, y, 3 + wave(time, 4));
  },
  reply(pen, time) {
    box(pen, 3, 5, 29, 20, 6); triangle(pen, [28, 22], [28, 31], [18, 23]); cut(pen);
    const now = (0.55 * time) % 2.4;
    [18, 18, 11].forEach((full, n) => { const width = full * clamp(3 * now - 0.8 * n); if (width > 1) box(pen, 8.5, 9.4 + 4.3 * n, width, 2.1, 1); });
  },
  calendar(pen, time) {
    line(pen, 3, [11, 3.5], [11, 8]); line(pen, 3, [24, 3.5], [24, 8]);
    box(pen, 4, 6, 27, 25, 5); cut(pen); pen.fillRect(4, 12, 27, 2); tick(pen, 10.5, 21.5, 13, 2.8, clamp(1.6 * time - 0.5));
  },
  whatsapp(pen, time) {
    circle(pen, 18, 16, 13.5); triangle(pen, [5, 19], [3, 32], [16, 28]); cut(pen);
    tick(pen, 7.5, 16.5, 10, 2.1, clamp(1.8 * time - 0.4)); tick(pen, 16, 16.5, 10, 2.1, clamp(1.8 * time - 0.9));
  },
  social(pen, time) {
    box(pen, 3.5, 3.5, 28, 28, 6); cut(pen);
    const beat = 1 + Math.max(0, wave(time, 4.4)) ** 4 * 0.2;
    pen.translate(17.5, 18.5); pen.scale(beat, beat); pen.beginPath(); pen.moveTo(0, 8);
    pen.bezierCurveTo(-13, -1, -8, -10, 0, -4.4); pen.bezierCurveTo(8, -10, 13, -1, 0, 8); pen.fill();
  },
  chatbot(pen, time, look) {
    box(pen, 3, 4, 29, 21, 7); triangle(pen, [7, 22], [7, 31], [17, 23]); cut(pen); eyes(pen, time, look, 14.5, 5, 0.95);
  },
};

const calm = matchMedia("(prefers-reduced-motion: reduce)");
let mouse = null;
addEventListener("pointermove", (event) => { mouse = event.pointerType === "mouse" ? { x: event.clientX, y: event.clientY } : null; }, { passive: true });

function start(canvas) {
  const context = canvas.getContext("2d");
  const small = document.createElement("canvas"); small.width = small.height = GRID;
  const pen = small.getContext("2d", { willReadFrequently: true });
  const lit = new Float32Array(GRID * GRID), goal = new Float32Array(GRID * GRID);
  // The dots gather from the middle outwards, each a little early or late
  const delay = lit.map((_, n) => 0.014 * Math.hypot(n % GRID - MIDDLE + 0.5, Math.floor(n / GRID) - MIDDLE + 0.5) + 0.09 * Math.random());
  const first = shapes[canvas.dataset.robot] ? canvas.dataset.robot : "face";
  const look = { x: 0, y: 0 };
  let shape = first, since = performance.now(), before = since, happyUntil = 0, size = 0, frame = 0, visible = false, colour, resting;

  function draw(now) {
    const passed = Math.min(0.05, (now - before) / 1000), seconds = now / 1000, age = (now - since) / 1000, still = calm.matches;
    before = now;
    let aim = { x: 0.6 * wave(seconds, 0.6), y: 0.3 * wave(seconds, 0.43) }, near = null;  // looks around by itself
    if (mouse && !still) {
      const place = canvas.getBoundingClientRect();
      const x = mouse.x - place.left - place.width / 2, y = mouse.y - place.top - place.height / 2;
      const far = Math.hypot(x, y) || 1, strength = Math.min(1, far / (0.6 * place.width));
      aim = { x: x / far * strength, y: y / far * strength };
      near = { x: (mouse.x - place.left) / place.width * GRID, y: (mouse.y - place.top) / place.height * GRID };
    }
    if (still) aim = { x: 0, y: 0 };
    look.x += (aim.x - look.x) * Math.min(1, 8 * passed);
    look.y += (aim.y - look.y) * Math.min(1, 8 * passed);

    pen.save(); pen.clearRect(0, 0, GRID, GRID); pen.lineCap = pen.lineJoin = "round";
    shapes[now < happyUntil ? "happy" : shape](pen, still ? 9 : age, look);
    pen.restore();
    const pixels = pen.getImageData(0, 0, GRID, GRID).data;
    const step = size / GRID, off = new Path2D(), on = new Path2D();
    for (let n = 0; n < lit.length; n++) {
      goal[n] = pixels[4 * n + 3] / 255;
      if (still) lit[n] = goal[n];
      else if (age > delay[n] || goal[n] === 0) lit[n] += (goal[n] - lit[n]) * Math.min(1, 13 * passed);
      const column = n % GRID, row = Math.floor(n / GRID), x = (column + 0.5) * step, y = (row + 0.5) * step;
      const touch = near ? Math.max(0, 1 - Math.hypot(column + 0.5 - near.x, row + 0.5 - near.y) / 5) : 0;
      const ripple = still ? 0 : 0.025 * wave(seconds, 1.8, -0.55 * Math.hypot(column - MIDDLE, row - MIDDLE));
      const rests = lit[n] < 0.06, radius = step * (rests ? 0.1 + 0.1 * touch + ripple : 0.1 + 0.33 * lit[n] + 0.05 * touch);
      const path = rests ? off : on;
      path.moveTo(x + radius, y); path.arc(x, y, radius, 0, 6.2832);
    }
    context.clearRect(0, 0, size, size);
    context.fillStyle = resting; context.fill(off);
    context.fillStyle = colour; context.fill(on);
  }

  const next = () => { if (!frame && visible && !document.hidden && !calm.matches) frame = requestAnimationFrame((now) => { frame = 0; draw(now); next(); }); };
  const refresh = () => {
    const style = getComputedStyle(canvas);
    colour = style.getPropertyValue("--agent").trim(); resting = style.getPropertyValue("--agent-rest").trim();
    if (size) draw(performance.now());
    next();
  };
  const wake = () => { before = performance.now(); next(); };

  new ResizeObserver(() => {
    const sharp = Math.min(2, devicePixelRatio || 1), width = canvas.clientWidth;
    if (!width) return;
    size = width; canvas.width = canvas.height = Math.round(size * sharp);
    context.setTransform(sharp, 0, 0, sharp, 0, 0); refresh();
  }).observe(canvas);
  new IntersectionObserver((entries) => { visible = entries.at(-1).isIntersecting; wake(); }).observe(canvas);
  new MutationObserver(refresh).observe(document.documentElement, { attributeFilter: ["data-theme"] });
  matchMedia("(prefers-color-scheme:dark)").addEventListener("change", refresh);
  calm.addEventListener("change", refresh);
  document.addEventListener("visibilitychange", wake);
  canvas.addEventListener("click", () => { since = performance.now(); happyUntil = since + HAPPY_MS; });

  return (name) => {
    name = shapes[name] ? name : first;
    if (name === shape) return;
    shape = name; since = performance.now(); happyUntil = 0;
    if (calm.matches) refresh();
  };
}

for (const canvas of document.querySelectorAll("canvas[data-robot]")) {
  const become = start(canvas);
  if (!("guide" in canvas.dataset)) continue;
  let leaving;
  for (const part of document.querySelectorAll("[data-shape]")) {
    const enter = () => { clearTimeout(leaving); become(part.dataset.shape); };
    const leave = () => { clearTimeout(leaving); leaving = setTimeout(become, 250); };  // no flicker between two parts
    part.addEventListener("pointerenter", (event) => { if (event.pointerType === "mouse") enter(); });
    part.addEventListener("pointerleave", leave);
    part.addEventListener("focus", () => { if (part.matches(":focus-visible")) enter(); });
    part.addEventListener("blur", leave);
  }
}
