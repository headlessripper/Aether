import { useEffect, useRef, useState } from "react";
import type { Levels } from "./audio";

/** The voice orb, from Herzian Code: a shaded sphere whose surface swells with the low end of the sound and
 *  ripples with the highs, springs between states, breathes at rest, and changes colour with what Aether is
 *  doing. WebGL through three (loaded only when voice mode opens); a soft CSS orb where WebGL is missing or
 *  motion is reduced. */

export type OrbState = "idle" | "listening" | "working" | "speaking";

type RGB = readonly [number, number, number];
type Theme = Record<OrbState, { base: RGB; edge: RGB }>;

const toward = (c: RGB, to: number, k: number): RGB => [c[0] + (to - c[0]) * k, c[1] + (to - c[1]) * k, c[2] + (to - c[2]) * k];
/** A colour as the orb wears it: a deep body and a bright rim. */
const wear = (c: RGB) => ({ base: toward(c, 0, 0.55), edge: toward(c, 1, 0.12) });
const hex = (h: string): RGB => { const n = parseInt(h.slice(1), 16); return [(n >> 16) / 255, ((n >> 8) & 255) / 255, (n & 255) / 255]; };

/** Aether's orb: quiet zinc at rest, the brand indigo while it listens, a cool teal while it thinks, and a soft
 *  violet while it speaks. Restrained, like the rest of Studio. */
export function themeColors(): Theme {
  return { idle: wear(hex("#71717a")), listening: wear(hex("#8f9bf5")), working: wear(hex("#5fc4d0")), speaking: wear(hex("#b99af2")) };
}

/** One semi-implicit Euler step of a critically damped spring. */
export function spring(value: number, velocity: number, target: number, dt: number, stiffness = 120, damping = 22): [number, number] {
  const accel = stiffness * (target - value) - damping * velocity;
  const v = velocity + accel * dt;
  return [value + v * dt, v];
}

/** What each state asks of the orb. */
export function stateTargets(state: OrbState, l: Levels) {
  switch (state) {
    case "listening":
    case "speaking":
      return { displacement: 0.25 + l.low * 0.5, ripple: l.high * 0.12, scale: l.low * 0.25, spin: 0.006, glow: 0.35 + l.low * 0.4 };
    case "working":
      return { displacement: 0.3, ripple: 0.04, scale: 0.05, spin: 0.02, glow: 0.45 };
    default:
      return { displacement: 0.25, ripple: 0, scale: 0, spin: 0.006, glow: 0.3 };
  }
}

const breathe = (t: number, active: boolean) => (active ? 1 + Math.sin(t * 1.4) * 0.05 : 0.95 + Math.sin(t * 0.5) * 0.02);

const SNOISE = `
vec3 mod289(vec3 x) { return x - floor(x * (1.0 / 289.0)) * 289.0; }
vec4 mod289(vec4 x) { return x - floor(x * (1.0 / 289.0)) * 289.0; }
vec4 permute(vec4 x) { return mod289(((x*34.0)+1.0)*x); }
float snoise(vec3 v) {
  const vec2 C = vec2(1.0/6.0, 1.0/3.0);
  const vec4 D = vec4(0.0, 0.5, 1.0, 2.0);
  vec3 i  = floor(v + dot(v, C.yyy));
  vec3 x0 = v - i + dot(i, C.xxx);
  vec3 g = step(x0.yzx, x0.xyz);
  vec3 l = 1.0 - g;
  vec3 i1 = min(g.xyz, l.zxy);
  vec3 i2 = max(g.xyz, l.zxy);
  vec3 x1 = x0 - i1 + C.xxx;
  vec3 x2 = x0 - i2 + C.yyy;
  vec3 x3 = x0 - D.yyy;
  vec4 p = permute(permute(permute(i.z + vec4(0.0, i1.z, i2.z, 1.0)) + i.y + vec4(0.0, i1.y, i2.y, 1.0)) + i.x + vec4(0.0, i1.x, i2.x, 1.0));
  float n_ = 0.142857142857;
  vec4 j = p - 49.0 * floor(p * n_);
  vec4 x = j * n_;
  vec4 y = floor(x) * n_;
  x = fract(x) * 2.0 - 1.0;
  y = fract(y) * 2.0 - 1.0;
  vec4 h = 1.0 - abs(x) - abs(y);
  vec4 b0 = vec4(x.xy, y.xy);
  vec4 b1 = vec4(x.zw, y.zw);
  vec4 s0 = floor(b0)*2.0 + 1.0;
  vec4 s1 = floor(b1)*2.0 + 1.0;
  vec4 sh = -step(h, vec4(0.0));
  vec4 a0 = b0.xzyw + s0.xzyw*sh.xxyy;
  vec4 a1 = b1.xzyw + s1.xzyw*sh.zzww;
  vec3 p0 = vec3(a0.xy, h.x);
  vec3 p1 = vec3(a0.zw, h.y);
  vec3 p2 = vec3(a1.xy, h.z);
  vec3 p3 = vec3(a1.zw, h.w);
  vec4 norm = 1.79 - 0.85 * vec4(dot(p0,p0), dot(p1,p1), dot(p2,p2), dot(p3,p3));
  return 42.0 * dot(pow(max(0.6 - vec4(dot(x0,x0), dot(x1,x1), dot(x2,x2), dot(x3,x3)), 0.0), vec4(4.0)), vec4(dot(p0,x0), dot(p1,x1), dot(p2,x2), dot(p3,x3)));
}`;

const VERTEX = `
uniform float u_time;
uniform float u_displacement;
uniform float u_ripple;
varying vec3 vNormal;
varying vec3 vPosition;
${SNOISE}
void main() {
  vNormal = normal;
  vPosition = position;
  float swell = snoise(position * 1.5 + u_time * 0.7) * u_displacement;
  float ripple = snoise(position * 6.0 + u_time * 2.3) * u_ripple;
  vec3 newPos = position + normal * (swell + ripple);
  gl_Position = projectionMatrix * modelViewMatrix * vec4(newPos, 1.0);
}`;

const FRAGMENT = `
varying vec3 vNormal;
varying vec3 vPosition;
uniform vec3 u_colorBase;
uniform vec3 u_colorEdge;
uniform float u_glow;
void main() {
  // Direct3D (WebView2's ANGLE) returns NaN for pow() of a negative number, which paints white:
  // the interpolated normal isn't unit length, so clamp before every pow.
  vec3 viewDir = normalize(cameraPosition - vPosition);
  float facing = clamp(dot(viewDir, normalize(vNormal)), 0.0, 1.0);
  float fresnel = pow(max(1.0 - facing, 0.0), 3.0);
  vec3 color = mix(u_colorBase, u_colorEdge, fresnel);
  color += u_colorEdge * pow(facing, 6.0) * u_glow * 0.35;
  color += vec3(1.0) * pow(fresnel, 6.0) * u_glow * 0.25;
  gl_FragColor = vec4(clamp(color, 0.0, 1.0), 1.0);
}`;

function canUseWebGL(): boolean {
  try { return !!document.createElement("canvas").getContext("webgl"); } catch { return false; }
}
const reducedMotion = () => typeof window.matchMedia === "function" && window.matchMedia("(prefers-reduced-motion: reduce)").matches;

export function VoiceOrb({ state, levels, size = 300 }: { state: OrbState; levels: () => Levels; size?: number }) {
  const [fallback, setFallback] = useState(() => !canUseWebGL() || reducedMotion());
  const mount = useRef<HTMLDivElement>(null);
  const live = useRef({ state, levels });
  live.current = { state, levels };

  useEffect(() => {
    if (fallback || !mount.current) return;
    let disposed = false, raf = 0, cleanup = () => {};
    import("three").catch(() => { if (!disposed) setFallback(true); return null; }).then(THREE => {
      if (!THREE || disposed || !mount.current) return;
      const scene = new THREE.Scene();
      const camera = new THREE.PerspectiveCamera(45, 1, 0.1, 100);
      camera.position.z = 5;
      const renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true });
      renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
      renderer.setSize(size, size);
      mount.current.appendChild(renderer.domElement);
      const THEMES = themeColors();
      const th = THEMES[live.current.state];
      const uniforms = {
        u_time: { value: 0 }, u_displacement: { value: 0.25 }, u_ripple: { value: 0 }, u_glow: { value: 0.3 },
        u_colorBase: { value: new THREE.Color(...th.base) }, u_colorEdge: { value: new THREE.Color(...th.edge) },
      };
      const mesh = new THREE.Mesh(new THREE.IcosahedronGeometry(1, 64), new THREE.ShaderMaterial({ uniforms, vertexShader: VERTEX, fragmentShader: FRAGMENT }));
      scene.add(mesh);
      const sp: Record<string, [number, number]> = { d: [0.25, 0], r: [0, 0], s: [0, 0], g: [0.3, 0] };
      const base = [...th.base], edge = [...th.edge];
      const t0 = performance.now();
      let last = 0;
      const frame = () => {
        raf = requestAnimationFrame(frame);
        if (document.hidden) return;
        const t = (performance.now() - t0) / 1000;
        const dt = Math.min(0.05, t - last);
        last = t;
        const { state: st, levels: read } = live.current;
        const lv = st === "listening" || st === "speaking" ? read() : { low: 0, high: 0, rms: 0 };
        const target = stateTargets(st, lv);
        sp.d = spring(sp.d[0], sp.d[1], target.displacement, dt);
        sp.r = spring(sp.r[0], sp.r[1], target.ripple, dt);
        sp.s = spring(sp.s[0], sp.s[1], target.scale, dt);
        sp.g = spring(sp.g[0], sp.g[1], target.glow, dt);
        const want = THEMES[st];
        const k = Math.min(1, dt * 4);                    // colours ease between states
        for (let i = 0; i < 3; i++) { base[i] += (want.base[i] - base[i]) * k; edge[i] += (want.edge[i] - edge[i]) * k; }
        uniforms.u_time.value = t;
        uniforms.u_displacement.value = sp.d[0];
        uniforms.u_ripple.value = sp.r[0];
        uniforms.u_glow.value = sp.g[0];
        (uniforms.u_colorBase.value as { setRGB(r: number, g: number, b: number): void }).setRGB(base[0], base[1], base[2]);
        (uniforms.u_colorEdge.value as { setRGB(r: number, g: number, b: number): void }).setRGB(edge[0], edge[1], edge[2]);
        mesh.rotation.y += target.spin;
        const s = breathe(t, st !== "idle") + sp.s[0];
        mesh.scale.set(s, s, s);
        renderer.render(scene, camera);
      };
      frame();
      cleanup = () => {
        cancelAnimationFrame(raf);
        mesh.geometry.dispose();
        mesh.material.dispose();
        renderer.dispose();
        renderer.domElement.remove();
      };
    });
    return () => { disposed = true; cleanup(); };
  }, [fallback, size]);

  if (fallback) return <div className={`vo-orb-fallback vo-orb-${state}`} style={{ width: size, height: size }} aria-hidden />;
  return <div ref={mount} className="vo-orb" style={{ width: size, height: size }} aria-hidden />;
}
