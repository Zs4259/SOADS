import { useEffect, useRef, useState } from "react";
import { Button } from "antd";
import { CHART_TOKENS, LEVEL_COLORS, severityColor } from "@/platform/charts";
import THREE from "../vendor/three";
import earthUrl from "../assets/earth.jpg";
import cloudsUrl from "../assets/clouds.png";
import lightsUrl from "../assets/lights.png";
import type { GlobeResponse, GlobeTarget } from "../api";
import { isDebrisLike } from "../utils";

const D2R = Math.PI / 180;

function temeToThree(v: { x_km: number; y_km: number; z_km: number }, earthRadiusKm: number) {
  return [v.x_km / earthRadiusKm, v.z_km / earthRadiusKm, -v.y_km / earthRadiusKm] as [number, number, number];
}

/** 近似太阳方向（ECEF 单位矢量）：赤纬 + 时角，仅用于 3D 光照观感。 */
function sunDirectionEcef(isoUtc: string | undefined): [number, number, number] {
  const date = isoUtc ? new Date(isoUtc) : new Date();
  const ms = Number.isFinite(date.getTime()) ? date.getTime() : 0;
  const d = new Date(ms);
  const start = Date.UTC(d.getUTCFullYear(), 0, 0);
  const doy = (ms - start) / 86_400_000;
  const decl = -23.44 * Math.cos((2 * Math.PI * (doy + 10)) / 365.25) * D2R;
  const hourAngle = ((d.getUTCHours() + d.getUTCMinutes() / 60) - 12) * 15 * D2R;
  const lon = -hourAngle;
  return [Math.cos(decl) * Math.cos(lon), Math.cos(decl) * Math.sin(lon), Math.sin(decl)];
}

export interface Globe3DProps {
  data: GlobeResponse;
  selectedEventId?: string | null;
  onSelectEvent?: (eventId: string) => void;
}

/**
 * 3D 空间态势：ORBITAL 地球纹理模型（earth.jpg / clouds.png / lights.png）+ 主星轨道 +
 * 接近目标/残骸在 TCA 的 TEME（准惯性系）位置与轨道（后端 SGP4 外推，前端不做轨道计算；
 * 地球网格按 earth_gmst_rad 自转以对齐惯性系）。
 * 视觉规则：主星轨道=青色，接近目标轨道=橙色；标记颜色对应告警级别，残骸用八面体、卫星用球体；
 * 标签直接标注目标名称与最近距离，避免把两条轨道误读成同一目标。
 */
export function Globe3D({ data, selectedEventId, onSelectEvent }: Globe3DProps) {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const wrapRef = useRef<HTMLDivElement | null>(null);
  const highlightRef = useRef<any>(null);
  const rendererRef = useRef<any>(null);
  const sceneRef = useRef<any>(null);
  const cameraRef = useRef<any>(null);
  const markersRef = useRef<any[]>([]);
  const stateRef = useRef({ theta: 0.85, phi: 1.12, radius: 3.6, autoRotate: false, dragging: false, lastX: 0, lastY: 0 });
  const fitRadiusRef = useRef(3.6);
  const homeViewRef = useRef({ theta: 0.85, phi: 1.12 });
  const onSelectRef = useRef(onSelectEvent);
  onSelectRef.current = onSelectEvent;
  const [unsupported, setUnsupported] = useState(false);
  const [autoRotate, setAutoRotate] = useState(false);
  const [hover, setHover] = useState<string | null>(null);

  useEffect(() => {
    stateRef.current.autoRotate = autoRotate;
  }, [autoRotate]);

  // 主渲染场景：依赖 data（仅在数据变化时重建）
  useEffect(() => {
    const canvas = canvasRef.current;
    const wrap = wrapRef.current;
    if (!canvas || !wrap) return;
    let renderer: any;
    try {
      const gl = canvas.getContext("webgl2") || canvas.getContext("webgl");
      if (!gl) {
        setUnsupported(true);
        return;
      }
      renderer = new THREE.WebGLRenderer({ canvas, context: gl, antialias: true, alpha: true });
    } catch {
      setUnsupported(true);
      return;
    }
    setUnsupported(false);
    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    rendererRef.current = renderer;

    const scene = new THREE.Scene();
    sceneRef.current = scene;
    const camera = new THREE.PerspectiveCamera(38, 1, 0.05, 220);
    cameraRef.current = camera;

    // 光照：太阳方向近似（ECEF -> 绕 z 轴转 GMST 得 TEME），提高环境光让地球纹理更清晰
    const gmst = data.earth_gmst_rad ?? 0;
    const sun = sunDirectionEcef(data.as_of_utc);
    const sunTeme = [
      sun[0] * Math.cos(gmst) - sun[1] * Math.sin(gmst),
      sun[0] * Math.sin(gmst) + sun[1] * Math.cos(gmst),
      sun[2],
    ];
    const sunThree = new THREE.Vector3(sunTeme[0], sunTeme[2], -sunTeme[1]).normalize();
    const sunLight = new THREE.DirectionalLight(CHART_TOKENS.textPrimary, 2.2);
    sunLight.position.copy(sunThree.multiplyScalar(10));
    scene.add(sunLight);
    scene.add(new THREE.AmbientLight(CHART_TOKENS.textPrimary, 0.62));

    // 星空背景（确定性伪随机，仅空间观感，不代表真实星表）
    const starCount = 600;
    let seed = 20261225;
    const rand = () => {
      seed = (seed * 1664525 + 1013904223) >>> 0;
      return seed / 4294967296;
    };
    const starPositions = new Float32Array(starCount * 3);
    for (let i = 0; i < starCount; i += 1) {
      const u = rand() * 2 - 1;
      const a = rand() * Math.PI * 2;
      const r = 55 + rand() * 45;
      const s = Math.sqrt(Math.max(0, 1 - u * u));
      starPositions[i * 3] = r * s * Math.cos(a);
      starPositions[i * 3 + 1] = r * u;
      starPositions[i * 3 + 2] = r * s * Math.sin(a);
    }
    const starGeo = new THREE.BufferGeometry();
    starGeo.setAttribute("position", new THREE.BufferAttribute(starPositions, 3));
    const stars = new THREE.Points(
      starGeo,
      new THREE.PointsMaterial({
        color: new THREE.Color(CHART_TOKENS.textSecondary),
        size: 0.38,
        sizeAttenuation: true,
        transparent: true,
        opacity: 0.75,
        depthWrite: false,
      }),
    );
    scene.add(stars);

    // 地球：ORBITAL 真实纹理（地球表面 + 城市灯光 + 淡云层）
    const earthGroup = new THREE.Group();
    const loader = new THREE.TextureLoader();
    const earthTex = loader.load(earthUrl);
    earthTex.colorSpace = THREE.SRGBColorSpace;
    const lightsTex = loader.load(lightsUrl);
    const cloudsTex = loader.load(cloudsUrl);
    cloudsTex.colorSpace = THREE.SRGBColorSpace;
    const earthMat = new THREE.MeshPhongMaterial({
      map: earthTex,
      emissiveMap: lightsTex,
      emissive: new THREE.Color(CHART_TOKENS.textPrimary),
      emissiveIntensity: 0.5,
      specular: new THREE.Color(CHART_TOKENS.textSecondary),
      shininess: 8,
    });
    const earth = new THREE.Mesh(new THREE.SphereGeometry(1, 72, 48), earthMat);
    earthGroup.add(earth);
    const clouds = new THREE.Mesh(
      new THREE.SphereGeometry(1.004, 64, 40),
      new THREE.MeshLambertMaterial({ map: cloudsTex, transparent: true, opacity: 0.16, depthWrite: false }),
    );
    earthGroup.add(clouds);
    const atmosphere = new THREE.Mesh(
      new THREE.SphereGeometry(1.035, 48, 32),
      new THREE.MeshBasicMaterial({
        color: new THREE.Color(LEVEL_COLORS.info), transparent: true, opacity: 0.1,
        side: THREE.BackSide, depthWrite: false,
      }),
    );
    earthGroup.add(atmosphere);
    earthGroup.rotation.y = gmst;
    scene.add(earthGroup);

    const R = data.earth_radius_km || 6378.137;
    const toVec = (v: { x_km: number; y_km: number; z_km: number }) => {
      const p = temeToThree(v, R);
      return new THREE.Vector3(p[0], p[1], p[2]);
    };
    // 相机适配：按主星轨道与接近目标轨道（不超过主星 1.6 倍）最大半径 + 38° 视场适配
    const normsOf = (arr: { x_km: number; y_km: number; z_km: number }[]) =>
      arr.map((v) => Math.hypot(v.x_km, v.y_km, v.z_km) / R);
    const primaryNorms = [...normsOf(data.primary.track_teme ?? []), ...normsOf([data.primary.position_teme])];
    const primaryMax = Math.max(...primaryNorms, 1.0);
    const secNorms = (data.secondaries ?? []).flatMap((t) => [
      ...normsOf(t.track_teme ?? []), ...normsOf([t.position_teme]),
    ]);
    const focusMax = Math.max(primaryMax, Math.min(Math.max(...secNorms, 0), primaryMax * 1.6));
    const fitRadius = Math.max(2.5, Math.min(60, (focusMax / Math.sin((38 * D2R) / 2)) * 1.04));
    fitRadiusRef.current = fitRadius;
    // 初始视角：尽量正对主星轨道平面，避免椭圆被“侧视”压成一条直线（保留少量倾角体现三维）
    const homeView = (() => {
      const tr = data.primary.track_teme ?? [];
      if (tr.length >= 8) {
        const a = toVec(tr[0]);
        const b = toVec(tr[Math.floor(tr.length / 4)]);
        const n = a.clone().cross(b);
        if (n.length() > 1e-6) {
          n.normalize();
          if (n.y < 0) n.multiplyScalar(-1);
          const dir = n.multiplyScalar(0.82).add(a.clone().normalize().multiplyScalar(0.4)).normalize();
          const phi = Math.acos(Math.max(-1, Math.min(1, dir.y)));
          return { theta: Math.atan2(dir.x, dir.z), phi };
        }
      }
      return { theta: 0.85, phi: 1.12 };
    })();
    homeViewRef.current = homeView;
    stateRef.current.theta = homeView.theta;
    stateRef.current.phi = homeView.phi;
    stateRef.current.radius = fitRadius;
    const markerScale = fitRadius * 0.0058;

    // 轨道用细管（比 1px 线更有立体感），首尾闭合；主星青、接近目标橙
    const orbitTube = (
      track: { x_km: number; y_km: number; z_km: number }[],
      color: string,
      radius: number,
      opacity: number,
    ) => {
      const pts = track.map(toVec);
      if (pts.length < 3) return null;
      const closed = pts[0].distanceTo(pts[pts.length - 1]) < 0.05;
      if (!closed) pts.push(pts[0].clone());
      const curve = new THREE.CatmullRomCurve3(pts, closed, "catmullrom", 0.5);
      const geo = new THREE.TubeGeometry(curve, Math.max(120, pts.length * 2), radius, 6, closed);
      const mat = new THREE.MeshBasicMaterial({
        color: new THREE.Color(color),
        transparent: opacity < 1,
        opacity,
      });
      return new THREE.Mesh(geo, mat);
    };

    // 标签层（DOM 叠加，随相机投影更新）
    const labelLayer = document.createElement("div");
    labelLayer.style.position = "absolute";
    labelLayer.style.inset = "0";
    labelLayer.style.pointerEvents = "none";
    labelLayer.style.overflow = "hidden";
    wrap.appendChild(labelLayer);
    const labels: { el: HTMLDivElement; obj: any }[] = [];
    const addLabel = (obj: any, text: string, color: string) => {
      const el = document.createElement("div");
      el.textContent = text;
      el.style.position = "absolute";
      el.style.left = "0";
      el.style.top = "0";
      el.style.padding = "1px 6px";
      el.style.borderRadius = "4px";
      el.style.border = "1px solid var(--border)";
      el.style.background = "var(--bg-elevated)";
      el.style.color = "var(--text-primary)";
      el.style.fontSize = "11px";
      el.style.whiteSpace = "nowrap";
      el.style.borderLeft = `3px solid ${color}`;
      el.style.transform = "translate(-50%, -140%)";
      el.style.display = "none";
      labelLayer.appendChild(el);
      labels.push({ el, obj });
    };

    // 主星轨道（一个完整周期，青色）与当前位置
    const primaryOrbit = orbitTube(data.primary.track_teme ?? [], CHART_TOKENS.accent, fitRadius * 0.0016, 1);
    if (primaryOrbit) scene.add(primaryOrbit);
    const pPos = toVec(data.primary.position_teme);
    const primaryMesh = new THREE.Mesh(
      new THREE.SphereGeometry(markerScale * 1.25, 20, 16),
      new THREE.MeshBasicMaterial({ color: new THREE.Color(CHART_TOKENS.accent) }),
    );
    primaryMesh.position.copy(pPos);
    primaryMesh.userData = { target: data.primary, kind: "primary" };
    scene.add(primaryMesh);
    addLabel(primaryMesh, `主星 ${data.primary.name}`, CHART_TOKENS.accent);

    // 接近目标 / 残骸：TCA 位置 + 绕 TCA 一个轨道周期轨道（橙色；标记颜色按告警级别）
    const markers: any[] = [primaryMesh];
    const drawnTracks = new Set<number>();
    for (const sec of data.secondaries ?? []) {
      if (drawnTracks.has(sec.norad_id)) continue;
      drawnTracks.add(sec.norad_id);
      const secOrbit = orbitTube(sec.track_teme ?? [], LEVEL_COLORS.warning, fitRadius * 0.00135, 0.95);
      if (secOrbit) scene.add(secOrbit);
      const markerColor = severityColor(sec.severity);
      const geo = isDebrisLike(sec.object_type)
        ? new THREE.OctahedronGeometry(markerScale)
        : new THREE.SphereGeometry(markerScale * 0.9, 16, 12);
      const mesh = new THREE.Mesh(geo, new THREE.MeshBasicMaterial({ color: new THREE.Color(markerColor) }));
      mesh.position.copy(toVec(sec.position_teme));
      mesh.userData = { target: sec, kind: "secondary" };
      scene.add(mesh);
      // 外圈光晕，便于在轨道线上找到标记
      const halo = new THREE.Mesh(
        new THREE.SphereGeometry(markerScale * 2.1, 12, 10),
        new THREE.MeshBasicMaterial({ color: new THREE.Color(markerColor), transparent: true, opacity: 0.16, depthWrite: false }),
      );
      halo.position.copy(mesh.position);
      scene.add(halo);
      markers.push(mesh);
      const kind = isDebrisLike(sec.object_type) ? "残骸" : "卫星";
      const miss = sec.miss_distance_km !== null && sec.miss_distance_km !== undefined ? ` · ${sec.miss_distance_km.toFixed(2)} km` : "";
      addLabel(mesh, `${kind} ${sec.name}${miss}`, markerColor);
    }
    markersRef.current = markers;

    // 视角交互：拖拽旋转、滚轮缩放
    const onPointerDown = (e: PointerEvent) => {
      stateRef.current.dragging = true;
      stateRef.current.lastX = e.clientX;
      stateRef.current.lastY = e.clientY;
      canvas.setPointerCapture?.(e.pointerId);
    };
    const onPointerMove = (e: PointerEvent) => {
      const st = stateRef.current;
      if (st.dragging) {
        st.theta -= (e.clientX - st.lastX) * 0.006;
        st.phi = Math.max(0.15, Math.min(Math.PI - 0.15, st.phi - (e.clientY - st.lastY) * 0.006));
        st.lastX = e.clientX;
        st.lastY = e.clientY;
        return;
      }
      const rect = canvas.getBoundingClientRect();
      if (!rect.width || !rect.height) return;
      const ndc = new THREE.Vector2(
        ((e.clientX - rect.left) / rect.width) * 2 - 1,
        -((e.clientY - rect.top) / rect.height) * 2 + 1,
      );
      const raycaster = new THREE.Raycaster();
      raycaster.setFromCamera(ndc, camera);
      const hits = raycaster.intersectObjects(markersRef.current, false);
      const target = hits.length ? hits[0].object.userData?.target : null;
      setHover(target ? target.name : null);
      canvas.style.cursor = target ? "pointer" : "grab";
    };
    const onPointerUp = (e: PointerEvent) => {
      stateRef.current.dragging = false;
      canvas.releasePointerCapture?.(e.pointerId);
    };
    const onClick = (e: MouseEvent) => {
      const rect = canvas.getBoundingClientRect();
      if (!rect.width || !rect.height) return;
      const ndc = new THREE.Vector2(
        ((e.clientX - rect.left) / rect.width) * 2 - 1,
        -((e.clientY - rect.top) / rect.height) * 2 + 1,
      );
      const raycaster = new THREE.Raycaster();
      raycaster.setFromCamera(ndc, camera);
      const hits = raycaster.intersectObjects(markersRef.current, false);
      const target: GlobeTarget | undefined = hits.length ? hits[0].object.userData?.target : undefined;
      if (target?.event_id && onSelectRef.current) onSelectRef.current(target.event_id);
    };
    const onWheel = (e: WheelEvent) => {
      e.preventDefault();
      const st = stateRef.current;
      const maxR = Math.max(fitRadiusRef.current * 2.5, 10);
      st.radius = Math.max(1.35, Math.min(maxR, st.radius * (e.deltaY > 0 ? 1.1 : 0.9)));
    };
    canvas.addEventListener("pointerdown", onPointerDown);
    canvas.addEventListener("pointermove", onPointerMove);
    canvas.addEventListener("pointerup", onPointerUp);
    canvas.addEventListener("click", onClick);
    canvas.addEventListener("wheel", onWheel, { passive: false });

    const resize = () => {
      const w = wrap.clientWidth || 640;
      const h = wrap.clientHeight || 460;
      renderer.setSize(w, h, false);
      camera.aspect = w / h;
      camera.updateProjectionMatrix();
    };
    resize();
    const observer = typeof ResizeObserver !== "undefined" ? new ResizeObserver(resize) : null;
    observer?.observe(wrap);

    const clock = new THREE.Clock();
    let raf = 0;
    const updateLabels = () => {
      const w = wrap.clientWidth || 640;
      const h = wrap.clientHeight || 460;
      for (const { el, obj } of labels) {
        const v = obj.position.clone().project(camera);
        const visible = v.z <= 1 && Math.abs(v.x) <= 1.05 && Math.abs(v.y) <= 1.05;
        if (!visible) {
          el.style.display = "none";
          continue;
        }
        el.style.display = "block";
        const x = (v.x * 0.5 + 0.5) * w;
        const y = (-v.y * 0.5 + 0.5) * h;
        el.style.left = `${x}px`;
        el.style.top = `${y}px`;
      }
    };
    const animate = () => {
      raf = requestAnimationFrame(animate);
      const st = stateRef.current;
      if (st.autoRotate && !st.dragging) st.theta += 0.0012;
      const r = st.radius;
      camera.position.set(
        r * Math.sin(st.phi) * Math.sin(st.theta),
        r * Math.cos(st.phi),
        r * Math.sin(st.phi) * Math.cos(st.theta),
      );
      camera.lookAt(0, 0, 0);
      clouds.rotation.y += clock.getDelta() * 0.004;
      renderer.render(scene, camera);
      updateLabels();
    };
    animate();

    return () => {
      cancelAnimationFrame(raf);
      observer?.disconnect();
      canvas.removeEventListener("pointerdown", onPointerDown);
      canvas.removeEventListener("pointermove", onPointerMove);
      canvas.removeEventListener("pointerup", onPointerUp);
      canvas.removeEventListener("click", onClick);
      canvas.removeEventListener("wheel", onWheel);
      labelLayer.remove();
      scene.traverse((obj: any) => {
        obj.geometry?.dispose?.();
        if (Array.isArray(obj.material)) obj.material.forEach((m: any) => m.dispose?.());
        else obj.material?.dispose?.();
      });
      earthTex.dispose?.();
      lightsTex.dispose?.();
      cloudsTex.dispose?.();
      renderer.dispose?.();
      rendererRef.current = null;
      markersRef.current = [];
      highlightRef.current = null;
    };
  }, [data]);

  // 选中事件：主/次星 TCA 连线（接近几何）
  useEffect(() => {
    const scene = sceneRef.current;
    if (!scene) return;
    if (highlightRef.current) {
      scene.remove(highlightRef.current);
      highlightRef.current.geometry?.dispose?.();
      highlightRef.current.material?.dispose?.();
      highlightRef.current = null;
    }
    if (!selectedEventId) return;
    const ev = (data.events ?? []).find((e) => e.event_id === selectedEventId);
    if (!ev) return;
    const R = data.earth_radius_km || 6378.137;
    const a = temeToThree(ev.primary_position_teme, R);
    const b = temeToThree(ev.secondary_position_teme, R);
    const geo = new THREE.BufferGeometry().setFromPoints([
      new THREE.Vector3(a[0], a[1], a[2]),
      new THREE.Vector3(b[0], b[1], b[2]),
    ]);
    const line = new THREE.Line(geo, new THREE.LineBasicMaterial({ color: new THREE.Color(LEVEL_COLORS.watch) }));
    scene.add(line);
    highlightRef.current = line;
    if (cameraRef.current) cameraRef.current.updateProjectionMatrix();
  }, [selectedEventId, data]);

  const resetView = () => {
    stateRef.current.theta = homeViewRef.current.theta;
    stateRef.current.phi = homeViewRef.current.phi;
    stateRef.current.radius = fitRadiusRef.current;
  };

  return (
    <div style={{ display: "grid", gap: 8 }}>
      <div
        ref={wrapRef}
        style={{
          position: "relative",
          width: "100%",
          height: 480,
          borderRadius: "var(--radius)",
          border: "1px solid var(--border)",
          background: "var(--bg-inset)",
          overflow: "hidden",
        }}
      >
        <canvas
          ref={canvasRef}
          style={{ width: "100%", height: "100%", display: "block", touchAction: "none", cursor: "grab" }}
          aria-label="3D 空间态势：地球、主星轨道与接近目标"
        />
        {unsupported ? (
          <div
            style={{
              position: "absolute",
              inset: 0,
              display: "grid",
              placeItems: "center",
              color: "var(--text-muted)",
              fontSize: 13,
              padding: 24,
              textAlign: "center",
            }}
          >
            当前环境不支持 WebGL，无法渲染 3D 地球模型；下方事件列表与交会预警页仍可查看完整数据。
          </div>
        ) : null}
        {hover ? (
          <div
            style={{
              position: "absolute",
              left: 12,
              bottom: 12,
              padding: "4px 10px",
              borderRadius: 6,
              border: "1px solid var(--border)",
              background: "var(--bg-elevated)",
              color: "var(--text-primary)",
              fontSize: 12,
              pointerEvents: "none",
            }}
          >
            {hover}
          </div>
        ) : null}
        <div
          style={{
            position: "absolute",
            top: 10,
            left: 12,
            display: "flex",
            gap: 10,
            flexWrap: "wrap",
            fontSize: 11,
            color: "var(--text-secondary)",
            pointerEvents: "none",
          }}
        >
          <span>
            <span style={{ color: "var(--accent)" }}>━</span> 主星轨道（青）/ 当前位置
          </span>
          <span>
            <span style={{ color: "var(--level-warning)" }}>━</span> 接近目标轨道（橙）
          </span>
          <span>
            <span style={{ color: "var(--level-critical)" }}>◆</span> 残骸/火箭体
          </span>
          <span>
            <span style={{ color: "var(--level-watch)" }}>●</span> 卫星（标记颜色按告警级别）
          </span>
        </div>
        <div style={{ position: "absolute", top: 8, right: 10, display: "flex", gap: 6 }}>
          <Button size="small" onClick={() => setAutoRotate((v) => !v)}>
            {autoRotate ? "暂停旋转" : "自动旋转"}
          </Button>
          <Button size="small" onClick={resetView}>
            复位视角
          </Button>
        </div>
      </div>
      <div style={{ fontSize: 11, color: "var(--text-muted)" }}>
        操作：拖拽旋转 · 滚轮缩放 · 悬停或看标签辨认目标 · 点击次星标记打开事件详情。场景采用 TEME 准惯性系：青色为主星、
        橙色为接近目标（各自一个完整周期的闭合轨道），地球按当前 GMST 自转对齐，标签随目标移动；位置由后端
        SGP4(WGS-72 TEME) 外推。经纬高为该时刻 ECEF 大地坐标（UT1≈UTC、忽略极移）。按比例看，10 km 级接近在
        2 万 km 轨道尺度上不可见，实际距离以右侧列表/交会预警页为准。
      </div>
    </div>
  );
}
