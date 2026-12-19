// Live 3D clouds behind the chat page: flying above a sea of clouds at sunset.
// The graphics chip draws them (WebGL 2) on a canvas behind everything (see .sky in app.css).
//
// How it works, in plain words:
// 1. Once, at the start: build a small 3D block of "cloud noise" (64 x 64 x 64 values) and hand
//    it to the graphics chip as a 3D texture. Read at different sizes, it gives cloud shapes:
//    big round puffs, and smaller bumps that eat into their edges.
// 2. Every frame, for every pixel: shoot a ray from the camera through that pixel. If it goes
//    down into the cloud layer, walk along it in small steps ("ray marching"). At each step, read
//    how dense the cloud is, and how much sunlight reaches that point (a few steps towards the
//    sun: the more cloud in the way, the darker). Add up the light; stop once the cloud is opaque.
// 3. Rays that miss the clouds see the sky: a sunset gradient and the sun.
// 4. Each frame starts its steps at slightly different places and is averaged with the frames
//    before it. One frame alone would show a fine pattern; the average is smooth. The clouds move
//    slowly enough that the average stays sharp.
// The noise slides slowly towards the camera, so you seem to glide forward over the clouds.
//
// To stay light, it draws at a fraction of the screen's resolution (clouds are soft, and the
// glass blurs them anyway), at most 20 times a second, never while the tab is hidden, and only
// once (a still picture) if the computer is set to reduce motion. If frames come too slowly it
// lowers the resolution further. It starts after the page has appeared (making the noise takes
// about a quarter of a second, and the chat shouldn't wait for it), then fades in. It reads
// nothing from the chat, loads nothing from the network and writes no HTML. Without WebGL 2,
// the page keeps its plain colour background.
"use strict";

requestAnimationFrame(() => setTimeout(function () {
  const FPS = 20;          // the clouds drift slowly: 20 pictures a second look smooth
  const MIN_SCALE = 0.2;   // never draw at less than a fifth of the window's size
  const KEEP = 0.88;       // how much of the previous frames each new frame keeps (the averaging)
  let scale = 0.4;         // drawing size compared with the window (CSS pixels)

  const canvas = document.createElement("canvas");
  canvas.className = "sky";
  canvas.setAttribute("aria-hidden", "true"); // screen readers skip it
  const gl = canvas.getContext("webgl2", {
    alpha: false, antialias: false, depth: false, stencil: false,
    powerPreference: "low-power", // on Macs with two graphics chips, use the one that saves battery
  });
  if (!gl) return; // no WebGL 2: keep the colour background
  // Averaging works best on precise (floating-point) pictures; most browsers can draw into them
  const precise = Boolean(gl.getExtension("EXT_color_buffer_float"));

  // ---------- 1. the cloud noise ----------

  const N = 64; // the noise block is N x N x N, and repeats seamlessly in every direction

  // A repeatable pseudo-random number in [0, 1) for a whole-number position
  function hash(x, y, z, seed) {
    let h = Math.imul(x, 374761393) ^ Math.imul(y, 668265263) ^ Math.imul(z, 1440662683) ^ Math.imul(seed, 1442695041);
    h = Math.imul(h ^ (h >>> 13), 1274126177);
    return ((h ^ (h >>> 16)) >>> 0) / 4294967296;
  }

  // "Worley" noise: scatter one random point in each cell of a P x P x P grid; the value at a
  // spot is its distance to the nearest point. Turned upside down (1 - distance) it looks like a
  // pile of round puffs, which is why cloud renderers use it.
  function worleyGrid(P, seed) {
    const points = new Float32Array(P * P * P * 3);
    for (let i = 0; i < P * P * P; i++) {
      points[i * 3] = hash(i, 0, 0, seed);
      points[i * 3 + 1] = hash(i, 1, 0, seed);
      points[i * 3 + 2] = hash(i, 2, 0, seed);
    }
    return function (u, v, w) { // u, v, w in [0, 1)
      const x = u * P, y = v * P, z = w * P;
      const cx = Math.floor(x), cy = Math.floor(y), cz = Math.floor(z);
      let best = 9;
      for (let dz = -1; dz <= 1; dz++) for (let dy = -1; dy <= 1; dy++) for (let dx = -1; dx <= 1; dx++) {
        const gx = cx + dx, gy = cy + dy, gz = cz + dz;
        // wrap the cell number round, so the pattern repeats without a seam
        const i = (((gx % P) + P) % P) + (((gy % P) + P) % P) * P + (((gz % P) + P) % P) * P * P;
        const px = gx + points[i * 3] - x, py = gy + points[i * 3 + 1] - y, pz = gz + points[i * 3 + 2] - z;
        const d = px * px + py * py + pz * pz;
        if (d < best) best = d;
      }
      return 1 - Math.min(Math.sqrt(best), 1);
    };
  }

  // Smooth "value" noise: random numbers on a grid, blended smoothly in between
  function valueGrid(P, seed) {
    const at = (x, y, z) => hash(((x % P) + P) % P, ((y % P) + P) % P, ((z % P) + P) % P, seed);
    const fade = (t) => t * t * (3 - 2 * t);
    const lerp = (a, b, t) => a + (b - a) * t;
    return function (u, v, w) {
      const x = u * P, y = v * P, z = w * P;
      const x0 = Math.floor(x), y0 = Math.floor(y), z0 = Math.floor(z);
      const fx = fade(x - x0), fy = fade(y - y0), fz = fade(z - z0);
      const a = lerp(lerp(at(x0, y0, z0), at(x0 + 1, y0, z0), fx), lerp(at(x0, y0 + 1, z0), at(x0 + 1, y0 + 1, z0), fx), fy);
      const b = lerp(lerp(at(x0, y0, z0 + 1), at(x0 + 1, y0, z0 + 1), fx), lerp(at(x0, y0 + 1, z0 + 1), at(x0 + 1, y0 + 1, z0 + 1), fx), fy);
      return lerp(a, b, fz);
    };
  }

  function buildNoise() {
    const w4 = worleyGrid(4, 1), w8 = worleyGrid(8, 2), w16 = worleyGrid(16, 3), w32 = worleyGrid(32, 4);
    const v4 = valueGrid(4, 5), v8 = valueGrid(8, 6), v16 = valueGrid(16, 7);
    const data = new Uint8Array(N * N * N * 4);
    let k = 0;
    for (let z = 0; z < N; z++) for (let y = 0; y < N; y++) for (let x = 0; x < N; x++) {
      const u = (x + 0.5) / N, v = (y + 0.5) / N, w = (z + 0.5) / N;
      const a = w4(u, v, w), b = w8(u, v, w), c = w16(u, v, w), d = w32(u, v, w);
      const puffs = a * 0.625 + b * 0.25 + c * 0.125;                              // big round shapes
      const soft = v4(u, v, w) * 0.57 + v8(u, v, w) * 0.29 + v16(u, v, w) * 0.14; // smooth variation
      // "Perlin-Worley": smooth noise squeezed into the puffs, so shapes are round but varied
      const shape = Math.max(0, Math.min(1, puffs + (soft - 0.5) * 0.9 * (1 - puffs) + (soft - 0.5) * 0.35));
      data[k++] = shape * 255; // red: the main cloud shapes
      data[k++] = b * 255;     // green, blue, alpha: finer and finer bumps for the edges
      data[k++] = c * 255;
      data[k++] = d * 255;
    }
    return data;
  }

  // ---------- 2. the programs that run on the graphics chip ----------

  // Covers the screen with one big triangle; every pixel then runs a program below
  const VERTEX = `#version 300 es
void main() {
  vec2 p = vec2((gl_VertexID << 1) & 2, gl_VertexID & 2);
  gl_Position = vec4(p * 2.0 - 1.0, 0.0, 1.0);
}`;

  // The clouds. Colours here are amounts of light, not screen colours: 1.0 is "bright", the sun
  // is far above that, and the last step (see SHOW below) squeezes it all into what a screen shows.
  const CLOUDS = `#version 300 es
precision highp float;
precision highp sampler3D;
uniform vec2 uRes;        // drawing size in pixels
uniform vec3 uFlight;     // how far we have glided (moves the clouds)
uniform float uFrame;     // frame number, to start each frame's steps somewhere new
uniform float uKeep;      // how much of the previous frames to keep
uniform sampler3D uNoise;
uniform sampler2D uPrev;  // the average so far
out vec4 outColor;

const vec3 SUN = normalize(vec3(0.55, 0.07, -1.0)); // low, ahead and to the right
// (Colours are strong here because the last step softens them: a deep orange here comes out
// as peach on screen.)
const vec3 SUN_LIGHT = vec3(1.0, 0.38, 0.13);       // low evening sunlight: golden orange
const vec3 GLOW = vec3(1.0, 0.55, 0.2);             // the glow round the sun
const vec3 SHADE_LOW = vec3(0.025, 0.035, 0.06);    // shaded undersides: dark blue-grey
const vec3 SHADE_HIGH = vec3(0.12, 0.15, 0.24);     // tops lit only by the blue sky: blue-grey
const float BOTTOM = 0.0;   // the cloud layer, in rough kilometres
const float TOP = 1.7;
const float FAR = 70.0;     // stop looking further than this
const float SCALE = 0.085;  // world size to noise size: bigger number = smaller clouds
const float DETAIL = 3.3;   // the small bumps are this many times smaller
const float TEXEL = 1.0 / (SCALE * 64.0); // one noise value covers this much world

float remap(float x, float a, float b, float c, float d) { return c + (x - a) * (d - c) / (b - a); }

// The colour of the air at the horizon: golden near the sun, a soft peach further round
vec3 haze(vec3 rd) {
  float s = max(dot(rd, SUN), 0.0);
  return mix(vec3(0.45, 0.24, 0.15), vec3(2.0, 0.6, 0.14), pow(s, 8.0));
}

// How much cloud is at point p (0 = clear air). "detail" adds the small bumps, which the
// sunlight steps leave out to save time. "pixel" is how much world one pixel covers there: the
// noise is read blurrier when one pixel covers many noise values, so far clouds don't flicker.
// (The graphics chip normally works this out itself, but not reliably inside a loop that can
// stop early: it guessed differently for neighbouring pixels and drew stripes.)
float density(vec3 p, bool detail, float pixel) {
  float h = clamp((p.y - BOTTOM) / (TOP - BOTTOM), 0.0, 1.0);
  float profile = smoothstep(0.0, 0.15, h) * smoothstep(1.0, 0.6, h); // flat-ish base, round tops
  vec3 q = (p + uFlight) * SCALE;
  float shape = textureLod(uNoise, q, max(log2(pixel / TEXEL), 0.0)).r;
  float cover = 0.56 + 0.22 * (textureLod(uNoise, q * 0.21 + 0.37, 0.0).r - 0.5); // some areas thicker
  float d = remap(shape, 1.0 - cover, 1.0, 0.0, 1.0) * profile;
  if (d <= 0.0) return 0.0;
  if (detail) {
    vec4 n = textureLod(uNoise, q * DETAIL + vec3(0.0, 0.0, uFlight.z * 0.02), max(log2(pixel * DETAIL / TEXEL), 0.0));
    float bumps = n.g * 0.625 + n.b * 0.25 + n.a * 0.125;
    bumps = mix(1.0 - bumps, bumps, clamp(h * 3.0, 0.0, 1.0)); // wispy below, billowy on top
    d = remap(d, bumps * 0.4, 1.0, 0.0, 1.0);
  }
  return max(d, 0.0) * 5.0;
}

// How much cloud lies between point p and the sun
float towardsSun(vec3 p, float pixel) {
  float sum = 0.0, step = 0.08;
  for (int i = 0; i < 5; i++) {
    p += SUN * step;
    sum += density(p, false, pixel) * step;
    step *= 1.8;
  }
  return sum;
}

// Light scatters mostly forwards in a cloud: brighter when looking towards the sun
float phase(float cosA, float g) {
  float g2 = g * g;
  return (1.0 - g2) / (12.566 * pow(1.0 + g2 - 2.0 * g * cosA, 1.5));
}

vec3 sky(vec3 rd) {
  float s = max(dot(rd, SUN), 0.0);
  vec3 c = mix(haze(rd), vec3(0.32, 0.27, 0.22), smoothstep(0.0, 0.12, rd.y)); // horizon to a pale warm band
  c = mix(c, vec3(0.1, 0.16, 0.3), smoothstep(0.06, 0.3, rd.y));             // to clear evening blue
  c = mix(c, vec3(0.03, 0.06, 0.17), smoothstep(0.25, 0.6, rd.y));           // deeper blue overhead
  c = mix(c, vec3(0.06, 0.07, 0.1), smoothstep(-0.01, -0.06, rd.y));         // a dim lower haze, far below
  c += GLOW * (pow(s, 8.0) * 0.3 + pow(s, 90.0) * 0.9 + pow(s, 1200.0) * 3.0); // glow round the sun
  c += vec3(1.0, 0.8, 0.55) * 12.0 * smoothstep(0.99985, 0.99993, s);              // the sun itself
  return c;
}

void main() {
  vec2 uv = (gl_FragCoord.xy * 2.0 - uRes) / uRes.y;
  float pixelAngle = 0.94 / uRes.y;                 // how wide one pixel is, seen from the camera
  vec3 ro = vec3(0.0, 2.5, 0.0);                    // the camera, a little above the cloud tops
  // Turn towards the sun just enough to keep it 80% of the way across, on wide and narrow
  // screens alike (on a phone it would otherwise fall off the right edge)
  float yaw = atan(SUN.x, -SUN.z) - atan(0.6 * 0.47 * uRes.x / uRes.y);
  vec3 fw = normalize(vec3(sin(yaw), -0.13, -cos(yaw))); // looking ahead, slightly down
  vec3 rt = normalize(cross(fw, vec3(0.0, 1.0, 0.0)));
  vec3 up = cross(rt, fw);
  vec3 rd = normalize(fw + (uv.x * rt + uv.y * up) * 0.47);

  vec3 color = vec3(0.0);
  float through = 1.0; // how much light from behind still gets through
  if (rd.y < -0.001) {
    float t = (TOP - ro.y) / rd.y;
    float tEnd = min((BOTTOM - ro.y) / rd.y, FAR);
    if (t < tEnd) {
      const int STEPS = 56;
      float dt = (tEnd - t) / float(STEPS);
      // where along its first step this pixel starts: different for each pixel and each frame
      t += dt * fract(52.9829189 * fract(dot(gl_FragCoord.xy + 5.588238 * uFrame, vec2(0.06711056, 0.00583715))));
      float cosA = dot(rd, SUN);
      float ph = mix(phase(cosA, 0.6), phase(cosA, -0.25), 0.3);
      for (int i = 0; i < STEPS; i++) {
        vec3 p = ro + rd * t;
        float pixel = t * pixelAngle;
        float d = density(p, true, pixel);
        if (d > 0.003) {
          float h = clamp((p.y - BOTTOM) / (TOP - BOTTOM), 0.0, 1.0);
          float od = towardsSun(p, pixel);
          // sunlight left after the cloud in the way; the second part stands in for light that
          // bounced around inside the cloud, which keeps thick clouds from going black
          float lit = max(exp(-od * 1.6), 0.3 * exp(-od * 0.3));
          float powder = 1.0 - exp(-d * 2.0); // thin edges catch less light
          vec3 light = SUN_LIGHT * lit * powder * ph * 6.0 + mix(SHADE_LOW, SHADE_HIGH, h * h);
          light = mix(light, haze(rd), 1.0 - exp(-t * 0.014)); // far clouds fade into the haze
          float keep = exp(-d * dt);
          color += through * light * (1.0 - keep);
          through *= keep;
          if (through < 0.02) break;
        }
        t += dt;
      }
    }
  }
  color += through * sky(rd);
  vec3 before = texelFetch(uPrev, ivec2(gl_FragCoord.xy), 0).rgb;
  outColor = vec4(mix(color, before, uKeep), 1.0);
}`;

  // Shows the averaged picture: squeezes very bright light into screen colours (a "filmic" curve)
  const SHOW = `#version 300 es
precision highp float;
uniform sampler2D uImage;
out vec4 outColor;
vec3 tonemap(vec3 x) { return clamp(x * (2.51 * x + 0.03) / (x * (2.43 * x + 0.59) + 0.14), 0.0, 1.0); }
void main() {
  vec3 c = texelFetch(uImage, ivec2(gl_FragCoord.xy), 0).rgb;
  outColor = vec4(pow(tonemap(c), vec3(1.0 / 2.2)), 1.0);
}`;

  function program(fragment) {
    const prog = gl.createProgram();
    for (const [type, source] of [[gl.VERTEX_SHADER, VERTEX], [gl.FRAGMENT_SHADER, fragment]]) {
      const shader = gl.createShader(type);
      gl.shaderSource(shader, source);
      gl.compileShader(shader);
      if (!gl.getShaderParameter(shader, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(shader));
      gl.attachShader(prog, shader);
    }
    gl.linkProgram(prog);
    if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(prog));
    return prog;
  }

  let clouds, show;
  try {
    clouds = program(CLOUDS);
    show = program(SHOW);
  } catch (error) {
    console.warn("Clouds are off: this browser couldn't build them.", error);
    return; // keep the colour background
  }
  gl.bindVertexArray(gl.createVertexArray());

  gl.activeTexture(gl.TEXTURE0);
  gl.bindTexture(gl.TEXTURE_3D, gl.createTexture());
  gl.texImage3D(gl.TEXTURE_3D, 0, gl.RGBA8, N, N, N, 0, gl.RGBA, gl.UNSIGNED_BYTE, buildNoise());
  gl.generateMipmap(gl.TEXTURE_3D); // smaller copies, so far-away clouds don't shimmer
  gl.texParameteri(gl.TEXTURE_3D, gl.TEXTURE_MIN_FILTER, gl.LINEAR_MIPMAP_LINEAR);
  gl.texParameteri(gl.TEXTURE_3D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
  for (const wrap of [gl.TEXTURE_WRAP_S, gl.TEXTURE_WRAP_T, gl.TEXTURE_WRAP_R]) gl.texParameteri(gl.TEXTURE_3D, wrap, gl.REPEAT);

  const at = (prog, name) => gl.getUniformLocation(prog, name);
  const u = {
    res: at(clouds, "uRes"), flight: at(clouds, "uFlight"), frame: at(clouds, "uFrame"), keep: at(clouds, "uKeep"),
    prev: at(clouds, "uPrev"), noise: at(clouds, "uNoise"), image: at(show, "uImage"),
  };

  // Two pictures to take turns: read the average from one, write the new average into the other
  let pictures = [];
  function makePictures() {
    for (const p of pictures) { gl.deleteTexture(p.texture); gl.deleteFramebuffer(p.buffer); }
    pictures = [0, 1].map(() => {
      const texture = gl.createTexture();
      gl.bindTexture(gl.TEXTURE_2D, texture);
      if (precise) gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA16F, canvas.width, canvas.height, 0, gl.RGBA, gl.HALF_FLOAT, null);
      else gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA8, canvas.width, canvas.height, 0, gl.RGBA, gl.UNSIGNED_BYTE, null);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.NEAREST);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.NEAREST);
      const buffer = gl.createFramebuffer();
      gl.bindFramebuffer(gl.FRAMEBUFFER, buffer);
      gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, texture, 0);
      return { texture, buffer };
    });
    gl.bindFramebuffer(gl.FRAMEBUFFER, null);
  }

  // ---------- 3. drawing, calmly ----------

  const still = matchMedia("(prefers-reduced-motion: reduce)");
  const started = performance.now();
  let running = false, lost = false, last = 0, frameNumber = 0, fresh = true;
  let slow = 0; // frames in a row that came late

  function resize() {
    canvas.width = Math.max(1, Math.round(innerWidth * scale));
    canvas.height = Math.max(1, Math.round(innerHeight * scale));
    gl.viewport(0, 0, canvas.width, canvas.height);
    makePictures();
    fresh = true; // nothing to average with yet
  }

  function draw(seconds) {
    const [read, write] = frameNumber % 2 ? [pictures[1], pictures[0]] : [pictures[0], pictures[1]];
    // the clouds, averaged with the picture so far, into the other picture
    gl.bindFramebuffer(gl.FRAMEBUFFER, write.buffer);
    gl.useProgram(clouds);
    gl.uniform2f(u.res, canvas.width, canvas.height);
    gl.uniform3f(u.flight, seconds * 0.02, 0, -seconds * 0.09); // glide forward, drifting a little sideways
    gl.uniform1f(u.frame, frameNumber % 64);
    gl.uniform1f(u.keep, fresh ? 0 : KEEP);
    gl.uniform1i(u.noise, 0);
    gl.activeTexture(gl.TEXTURE1);
    gl.bindTexture(gl.TEXTURE_2D, read.texture);
    gl.uniform1i(u.prev, 1);
    gl.drawArrays(gl.TRIANGLES, 0, 3);
    // then onto the screen
    gl.bindFramebuffer(gl.FRAMEBUFFER, null);
    gl.useProgram(show);
    gl.bindTexture(gl.TEXTURE_2D, write.texture);
    gl.uniform1i(u.image, 1);
    gl.drawArrays(gl.TRIANGLES, 0, 3);
    frameNumber += 1;
    fresh = false;
    if (frameNumber === 1) canvas.classList.add("ready"); // fade in (see .sky in app.css)
  }

  function frame(now) {
    if (!running || lost) return;
    requestAnimationFrame(frame); // the browser pauses this while the tab is hidden
    const gap = now - last;
    if (gap < 1000 / FPS - 2) return;
    // Frames arriving well over twice as slowly as planned: the graphics chip is struggling,
    // so draw fewer pixels. A gap of a quarter second or more is the browser pausing the page
    // on purpose (a hidden window, a sleeping laptop), not slowness, so it doesn't count.
    slow = last && gap > 2.2 * (1000 / FPS) && gap < 250 ? slow + 1 : 0;
    if (slow > 20 && scale > MIN_SCALE) { scale = Math.max(MIN_SCALE, scale * 0.8); slow = 0; resize(); }
    last = now;
    draw((now - started) / 1000);
  }

  function update() {
    if (lost) return;
    if (still.matches) { // reduce motion: average a few frames of the same moment into one still picture
      running = false;
      fresh = true;
      for (let i = 0; i < 24; i++) draw(40);
      return;
    }
    if (!running) { running = true; last = 0; requestAnimationFrame(frame); }
  }

  canvas.addEventListener("webglcontextlost", (event) => { // e.g. the graphics chip was reset
    event.preventDefault();
    lost = true;
    canvas.remove(); // back to the colour background
  });
  let pending = false;
  window.addEventListener("resize", () => {
    if (pending) return;
    pending = true;
    requestAnimationFrame(() => { pending = false; resize(); if (!running) update(); });
  });
  still.addEventListener("change", update);

  resize();
  document.body.prepend(canvas);
  update();
}, 0));
