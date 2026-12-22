import * as THREE from 'three';
import { OrbitControls } from './vendor/OrbitControls.js';
import { CSS2DObject, CSS2DRenderer } from './vendor/CSS2DRenderer.js';

const API_BASE = '/api/v1';
const BEIJING_OFFSET_MS = 8 * 60 * 60 * 1000;
const DEFAULT_EARTH_RADIUS_KM = 6378.137;
const EARTH_F = 1 / 298.257223563;
const EARTH_E2 = EARTH_F * (2 - EARTH_F);
const SATELLITE_COLORS = [
  '#38bdf8',
  '#22d3ee',
  '#818cf8',
  '#a78bfa',
  '#f472b6',
  '#facc15',
  '#34d399',
  '#fb923c',
];

const situation = {
  initialized: false,
  booting: false,
  loading: false,
  needsRefresh: false,
  dateText: '',
  visible: false,
  sceneData: null,
  satelliteMeta: [],
  stationMeta: [],
  satellites: new Map(),
  stations: new Map(),
  links: new Map(),
  satRows: new Map(),
  stationRows: new Map(),
  startMs: 0,
  endMs: 0,
  stepMs: 60_000,
  sampleCount: 0,
  simTimeMs: 0,
  playing: false,
  speed: 60,
  selectedSatelliteId: null,
  lastFrameTime: 0,
  layers: { orbits: true, stations: true, links: true },
  kpi: {},
  antennaCount: 0,
  dailyDemandSeconds: 0,
  viewMode: '3d',
  three: null,
  camera: null,
  renderer: null,
  labelRenderer: null,
  controls: null,
  scene: null,
  worldGroup: null,
  glowTexture: null,
  cameraInitialized: false,
  flatmap: {
    canvas: null,
    context: null,
    baseCanvas: null,
    baseContext: null,
    image: null,
    imageReady: false,
    width: 0,
    height: 0,
    dpr: 1,
    layout: null,
    dirty: true,
    tracks: new Map(),
    ecefTracks: new Map(),
    stations: [],
    stationById: new Map(),
  },
};

const byId = (id) => document.getElementById(id);
const Y_AXIS = new THREE.Vector3(0, 1, 0);

function escapeHtml(value) {
  return String(value ?? '').replace(/[&<>"']/g, (character) => {
    switch (character) {
      case '&':
        return '&amp;';
      case '<':
        return '&lt;';
      case '>':
        return '&gt;';
      case '"':
        return '&quot;';
      case "'":
        return '&#039;';
      default:
        return character;
    }
  });
}

function setSync(mode, text) {
  window.SatOps.setStatus('situation', mode, text);
}

function formatBeijing(dateMs, withSeconds = false) {
  const date = new Date(dateMs + BEIJING_OFFSET_MS);
  const text = date.toISOString();
  return withSeconds ? `${text.slice(0, 10)} ${text.slice(11, 19)}` : `${text.slice(0, 10)} ${text.slice(11, 16)}`;
}

function todayBeijingDate() {
  return new Date(Date.now() + BEIJING_OFFSET_MS).toISOString().slice(0, 10);
}

function dateToUtcIso(dateText) {
  const date = new Date(`${dateText}T00:00:00+08:00`);
  if (Number.isNaN(date.getTime())) {
    throw new Error('情景日期格式不正确');
  }
  return date.toISOString().replace('.000Z', 'Z');
}

function formatWindow(startMs, endMs) {
  return `${formatBeijing(startMs)} – ${formatBeijing(endMs)} 北京时间`;
}

function isSituationVisible() {
  const view = byId('view-situation');
  return Boolean(view && !view.classList.contains('hidden'));
}

async function api(path, options = {}) {
  let response;
  try {
    response = await fetch(`${API_BASE}${path}`, {
      cache: 'no-store',
      method: options.method || 'GET',
      headers: { Accept: 'application/json' },
    });
  } catch (error) {
    throw new Error('无法连接后端服务。请确认 uvicorn 已启动。');
  }
  let payload = null;
  try {
    payload = await response.json();
  } catch (error) {
    payload = null;
  }
  if (!response.ok) {
    const detail = payload && payload.detail;
    if (typeof detail === 'string') {
      throw new Error(detail);
    }
    if (Array.isArray(detail)) {
      throw new Error(detail.map((item) => item.msg || '参数不合法').join('\n'));
    }
    throw new Error(`请求失败（HTTP ${response.status}）`);
  }
  return payload;
}

function ecefToThree(pointKm, earthRadiusKm = DEFAULT_EARTH_RADIUS_KM) {
  return new THREE.Vector3(
    pointKm[0] / earthRadiusKm,
    pointKm[2] / earthRadiusKm,
    -pointKm[1] / earthRadiusKm,
  );
}

function ecefToGeodetic(pointKm, earthRadiusKm = DEFAULT_EARTH_RADIUS_KM) {
  const [x, y, z] = pointKm;
  const p = Math.hypot(x, y);
  if (p < 1e-9) {
    return [z >= 0 ? 90 : -90, 0];
  }
  let lat = Math.atan2(z, p * (1 - EARTH_E2));
  for (let index = 0; index < 4; index += 1) {
    const sinLat = Math.sin(lat);
    const radius = earthRadiusKm / Math.sqrt(1 - EARTH_E2 * sinLat * sinLat);
    const altitude = p / Math.cos(lat) - radius;
    lat = Math.atan2(z, p * (1 - (EARTH_E2 * radius) / (radius + altitude)));
  }
  const latDeg = (lat * 180) / Math.PI;
  const lonDeg = normalizeLongitude((Math.atan2(y, x) * 180) / Math.PI);
  return [latDeg, lonDeg];
}

function normalizeLongitude(lonDeg) {
  return ((((lonDeg + 180) % 360) + 360) % 360) - 180;
}

function normalizeLatitude(latDeg) {
  return Math.max(-90, Math.min(90, latDeg));
}

function gmstRadians(timeMs) {
  const jd = timeMs / 86400000 + 2440587.5;
  const t = (jd - 2451545.0) / 36525.0;
  const degrees =
    280.46061837
    + 360.98564736629 * (jd - 2451545.0)
    + 0.000387933 * t * t
    - (t * t * t) / 38710000.0;
  return THREE.MathUtils.degToRad(((degrees % 360) + 360) % 360);
}

function ecefToInertial(pointThree, timeMs) {
  return pointThree.clone().applyAxisAngle(Y_AXIS, gmstRadians(timeMs));
}

function sunDirectionInertial(timeMs) {
  // 低精度太阳方向，仅用于三维晨昏光照展示。
  const jd = timeMs / 86400000 + 2440587.5;
  const t = (jd - 2451545.0) / 36525.0;
  const meanLongitude = (280.46646 + 36000.76983 * t + 0.0003032 * t * t) % 360;
  const meanAnomaly = THREE.MathUtils.degToRad(
    (357.52911 + 35999.05029 * t - 0.0001537 * t * t) % 360,
  );
  const equationOfCenter =
    (1.914602 - 0.004817 * t - 0.000014 * t * t) * Math.sin(meanAnomaly)
    + (0.019993 - 0.000101 * t) * Math.sin(2 * meanAnomaly)
    + 0.000289 * Math.sin(3 * meanAnomaly);
  const trueLongitude = meanLongitude + equationOfCenter;
  const omega = THREE.MathUtils.degToRad(125.04 - 1934.136 * t);
  const apparentLongitude = THREE.MathUtils.degToRad(
    trueLongitude - 0.00569 - 0.00478 * Math.sin(omega),
  );
  const obliquity = THREE.MathUtils.degToRad(
    23.439291 - 0.0130042 * t - 1.64e-7 * t * t + 5.04e-7 * t * t * t,
  );
  const rightAscension = Math.atan2(
    Math.cos(obliquity) * Math.sin(apparentLongitude),
    Math.cos(apparentLongitude),
  );
  const declination = Math.asin(Math.sin(obliquity) * Math.sin(apparentLongitude));
  const x = Math.cos(declination) * Math.cos(rightAscension);
  const y = Math.cos(declination) * Math.sin(rightAscension);
  const z = Math.sin(declination);
  return new THREE.Vector3(x, z, -y).normalize();
}

function latLonToDirection(latDeg, lonDeg) {
  const lat = THREE.MathUtils.degToRad(latDeg);
  const lon = THREE.MathUtils.degToRad(lonDeg);
  const x = Math.cos(lat) * Math.cos(lon);
  const y = Math.cos(lat) * Math.sin(lon);
  const z = Math.sin(lat);
  return new THREE.Vector3(x, z, -y);
}

function createGlowTexture() {
  const canvas = document.createElement('canvas');
  canvas.width = 64;
  canvas.height = 64;
  const context = canvas.getContext('2d');
  const gradient = context.createRadialGradient(32, 32, 0, 32, 32, 32);
  gradient.addColorStop(0, 'rgba(255,255,255,0.95)');
  gradient.addColorStop(0.18, 'rgba(255,255,255,0.65)');
  gradient.addColorStop(0.52, 'rgba(255,255,255,0.16)');
  gradient.addColorStop(1, 'rgba(255,255,255,0)');
  context.fillStyle = gradient;
  context.fillRect(0, 0, 64, 64);
  return new THREE.CanvasTexture(canvas);
}

function createLabel(text, className, color = null) {
  const element = document.createElement('div');
  element.className = `globe-label ${className}`;
  if (color) {
    element.style.setProperty('--sat-color', color);
  }
  element.innerHTML = `<span class="label-dot"></span><span>${escapeHtml(text)}</span>`;
  return new CSS2DObject(element);
}

function createStationLabel(text, sub) {
  const element = document.createElement('div');
  element.className = 'globe-label station-label';
  element.innerHTML = `<span class="label-dot"></span><span>${escapeHtml(text)}</span><span class="label-sub">${escapeHtml(
    sub,
  )}</span>`;
  return new CSS2DObject(element);
}

function createOrbitLine(points, color) {
  const geometry = new THREE.BufferGeometry().setFromPoints(points);
  const material = new THREE.LineBasicMaterial({
    color: new THREE.Color('#3b82f6'),
    transparent: true,
    opacity: 0.26,
    depthWrite: false,
  });
  const line = new THREE.Line(geometry, material);
  line.userData.satellite = true;
  return line;
}

function createGlowSprite(color) {
  const material = new THREE.SpriteMaterial({
    map: situation.glowTexture,
    color,
    blending: THREE.AdditiveBlending,
    depthWrite: false,
    transparent: true,
    opacity: 0.76,
  });
  const sprite = new THREE.Sprite(material);
  sprite.scale.set(0.2, 0.2, 1);
  return sprite;
}

function createSatelliteModel() {
  const model = new THREE.Group();
  const bodyMaterial = new THREE.MeshStandardMaterial({
    color: 0xe2e8f0,
    metalness: 0.65,
    roughness: 0.35,
    emissive: 0x16324f,
    emissiveIntensity: 0.45,
  });
  const panelMaterial = new THREE.MeshStandardMaterial({
    color: 0x2563eb,
    metalness: 0.35,
    roughness: 0.4,
    emissive: 0x0b1e4a,
    emissiveIntensity: 0.55,
  });
  const body = new THREE.Mesh(new THREE.BoxGeometry(0.028, 0.028, 0.05), bodyMaterial);
  const panelGeometry = new THREE.BoxGeometry(0.14, 0.004, 0.045);
  const leftPanel = new THREE.Mesh(panelGeometry, panelMaterial);
  leftPanel.position.x = -0.084;
  const rightPanel = new THREE.Mesh(panelGeometry, panelMaterial);
  rightPanel.position.x = 0.084;
  const dish = new THREE.Mesh(
    new THREE.SphereGeometry(0.012, 10, 10),
    new THREE.MeshBasicMaterial({ color: 0x93c5fd }),
  );
  dish.position.z = 0.034;
  model.add(body, leftPanel, rightPanel, dish);
  return model;
}

function createSatelliteMarker(meta, color) {
  const group = new THREE.Group();
  const marker = createSatelliteModel();
  const glow = createGlowSprite(color);
  const label = createLabel(meta.code, 'sat-label', color);
  label.element.dataset.satelliteId = meta.id;
  label.position.set(0, 0.055, 0);
  group.add(marker);
  group.add(glow);
  group.add(label);
  group.userData = { satelliteId: meta.id, marker, glow, label, color };
  return group;
}

function createStationMarker(meta) {
  const marker = new THREE.Mesh(
    new THREE.SphereGeometry(0.028, 14, 14),
    new THREE.MeshBasicMaterial({ color: '#fbbf24' }),
  );
  const ring = new THREE.Mesh(
    new THREE.RingGeometry(0.04, 0.055, 24),
    new THREE.MeshBasicMaterial({
      color: '#fbbf24',
      transparent: true,
      opacity: 0.35,
      side: THREE.DoubleSide,
      depthWrite: false,
    }),
  );
  const label = createStationLabel(meta.name, meta.code);
  label.element.dataset.stationId = meta.id;
  label.position.set(0, 0.07, 0);
  marker.add(ring);
  marker.add(label);
  marker.userData = { stationId: meta.id, label };
  return marker;
}

function clearWorld() {
  if (!situation.worldGroup) {
    return;
  }
  const labelContainers = [situation.worldGroup, situation.three?.stationGroup].filter(Boolean);
  for (const container of labelContainers) {
    container.traverse((object) => {
      if (object.isCSS2DObject && object.element) {
        object.element.remove();
      }
    });
  }
  if (situation.three?.stationGroup) {
    situation.three.stationGroup.clear();
  }
  for (const group of [situation.satellites, situation.stations, situation.links]) {
    group.clear();
  }
  situation.three.scene.remove(situation.worldGroup);
  situation.worldGroup = null;
}

async function initThree() {
  const container = byId('globe-container');
  if (!container) {
    throw new Error('缺少三维视图容器');
  }
  const width = container.clientWidth;
  const height = container.clientHeight;
  if (!width || !height) {
    throw new Error('三维视图尚未显示');
  }

  const renderer = new THREE.WebGLRenderer({
    antialias: true,
    alpha: false,
    powerPreference: 'high-performance',
  });
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
  renderer.setSize(width, height);
  renderer.outputColorSpace = THREE.SRGBColorSpace;
  container.appendChild(renderer.domElement);

  const labelRenderer = new CSS2DRenderer();
  labelRenderer.setSize(width, height);
  labelRenderer.domElement.style.position = 'absolute';
  labelRenderer.domElement.style.inset = '0';
  labelRenderer.domElement.style.width = '100%';
  labelRenderer.domElement.style.height = '100%';
  labelRenderer.domElement.style.pointerEvents = 'none';
  labelRenderer.domElement.style.zIndex = '4';
  container.appendChild(labelRenderer.domElement);

  const scene = new THREE.Scene();
  scene.background = new THREE.Color('#030712');

  const camera = new THREE.PerspectiveCamera(48, width / height, 0.01, 200);
  const viewDirection = latLonToDirection(28, 105);
  camera.position.copy(viewDirection.multiplyScalar(9.2));

  const controls = new OrbitControls(camera, renderer.domElement);
  controls.enableDamping = true;
  controls.dampingFactor = 0.07;
  controls.rotateSpeed = 0.55;
  controls.zoomSpeed = 0.7;
  controls.minDistance = 1.6;
  controls.maxDistance = 25;
  controls.target.set(0, 0, 0);
  controls.update();

  scene.add(new THREE.AmbientLight(0x6f8fc2, 0.55));
  const sun = new THREE.DirectionalLight(0xffffff, 2.4);
  sun.position.copy(sunDirectionInertial(Date.now())).multiplyScalar(12);
  scene.add(sun);

  const texture = await new THREE.TextureLoader().loadAsync(
        '/api/v1/schedule/static/assets/earth_atmos_2048.jpg',
  );
  texture.colorSpace = THREE.SRGBColorSpace;
  texture.anisotropy = renderer.capabilities.getMaxAnisotropy();

  const earth = new THREE.Mesh(
    new THREE.SphereGeometry(1, 128, 128),
    new THREE.MeshPhongMaterial({
      map: texture,
      color: 0xffffff,
      specular: new THREE.Color(0x13243b),
      shininess: 8,
    }),
  );
  const earthGroup = new THREE.Group();
  scene.add(earthGroup);
  earthGroup.add(earth);

  const atmosphere = new THREE.Mesh(
    new THREE.SphereGeometry(1.045, 64, 64),
    new THREE.ShaderMaterial({
      vertexShader: `
        varying vec3 vNormal;
        void main() {
          vNormal = normalize(normalMatrix * normal);
          gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
        }
      `,
      fragmentShader: `
        varying vec3 vNormal;
        void main() {
          float intensity = pow(0.62 - dot(vNormal, vec3(0.0, 0.0, 1.0)), 2.6);
          gl_FragColor = vec4(0.25, 0.52, 1.0, 1.0) * intensity;
        }
      `,
      transparent: true,
      blending: THREE.AdditiveBlending,
      side: THREE.BackSide,
      depthWrite: false,
    }),
  );
  earthGroup.add(atmosphere);
  const stationGroup = new THREE.Group();
  earthGroup.add(stationGroup);

  const starsGeometry = new THREE.BufferGeometry();
  const stars = [];
  for (let index = 0; index < 1800; index += 1) {
    const radius = 28 + Math.random() * 42;
    const theta = Math.random() * Math.PI * 2;
    const phi = Math.acos(2 * Math.random() - 1);
    stars.push(
      radius * Math.sin(phi) * Math.cos(theta),
      radius * Math.cos(phi),
      radius * Math.sin(phi) * Math.sin(theta),
    );
  }
  starsGeometry.setAttribute('position', new THREE.Float32BufferAttribute(stars, 3));
  const starsMaterial = new THREE.PointsMaterial({
    color: 0x93b7e4,
    size: 1.2,
    sizeAttenuation: false,
    transparent: true,
    opacity: 0.75,
  });
  scene.add(new THREE.Points(starsGeometry, starsMaterial));

  situation.glowTexture = createGlowTexture();
  situation.three = {
    renderer,
    labelRenderer,
    scene,
    camera,
    controls,
    earthGroup,
    stationGroup,
    sunLight: sun,
  };

  const resize = () => {
    const current = byId('globe-container');
    if (!current) {
      return;
    }
    const w = current.clientWidth;
    const h = current.clientHeight;
    if (!w || !h) {
      return;
    }
    camera.aspect = w / h;
    camera.updateProjectionMatrix();
    renderer.setSize(w, h);
    labelRenderer.setSize(w, h);
  };
  window.addEventListener('resize', resize);
  if (window.ResizeObserver) {
    new ResizeObserver(resize).observe(container);
  }
}

function buildKpis() {
  const container = byId('situation-kpis');
  if (!container) {
    return;
  }
  const demandHours = Number(situation.dailyDemandSeconds || 0) / 3600;
  const kpis = [
    { key: 'satellites', label: '星座卫星', value: situation.sceneData.satellites.length, unit: '颗', icon: 'sat', color: '#38bdf8' },
    { key: 'stations', label: '地面站', value: situation.sceneData.stations.length, unit: '座', icon: 'dish', color: '#a78bfa' },
    { key: 'antennas', label: '物理天线', value: situation.antennaCount, unit: '面', icon: 'layers', color: '#fbbf24' },
    { key: 'demand', label: '每日最低建链', value: demandHours.toFixed(1), unit: '小时', icon: 'clock', color: '#34d399' },
    { key: 'links', label: '当前可见链路', value: 0, unit: '条', icon: 'pass', color: '#38bdf8' },
  ];
  container.innerHTML = kpis
    .map(
      (item) => `
        <div class="situation-kpi" data-kpi="${item.key}" style="--kpi-color:${item.color}">
          <svg class="ico" aria-hidden="true"><use href="#i-${item.icon}"/></svg>
          <div class="situation-kpi-label">${item.label}</div>
          <div class="situation-kpi-value"><span data-kpi-value>${escapeHtml(item.value)}</span><small>${item.unit}</small></div>
        </div>
      `,
    )
    .join('');
  situation.kpi = {};
  container.querySelectorAll('[data-kpi]').forEach((node) => {
    situation.kpi[node.dataset.kpi] = node.querySelector('[data-kpi-value]');
  });
}

function buildOverlayLists() {
  const satList = byId('situation-sat-list');
  const stationList = byId('situation-station-list');
  if (!satList || !stationList) {
    return;
  }
  const colors = new Map();
  situation.satellites.forEach((entry) => colors.set(entry.meta.id, entry.color));
  satList.innerHTML = situation.satelliteMeta
    .map((satellite) => {
      const color = colors.get(satellite.id) || '#38bdf8';
      return `
        <button type="button" class="overlay-item clickable" aria-pressed="false" data-satellite-id="${escapeHtml(satellite.id)}">
          <span class="sat-color-dot" style="--sat-color:${color}"></span>
          <span class="overlay-item-name">
            ${escapeHtml(satellite.code)}
            <small>${escapeHtml(satellite.name)}</small>
          </span>
          <span class="overlay-item-value" data-satellite-visible>—</span>
        </button>
      `;
    })
    .join('');
  stationList.innerHTML = situation.stationMeta
    .map(
      (station) => `
        <div class="overlay-item">
          <span class="station-color-dot"></span>
          <span class="overlay-item-name">
            ${escapeHtml(station.name)}
            <small>${escapeHtml(station.code)}</small>
          </span>
          <span class="overlay-item-value" data-station-visible>—</span>
        </div>
      `,
    )
    .join('');
  situation.satRows.clear();
  satList.querySelectorAll('[data-satellite-id]').forEach((row) => {
    situation.satRows.set(row.dataset.satelliteId, row);
  });
  situation.stationRows.clear();
  [...stationList.querySelectorAll('[data-station-visible]')].forEach((valueNode, index) => {
    const station = situation.stationMeta[index];
    if (station) {
      situation.stationRows.set(station.id, valueNode);
    }
  });
  byId('situation-sat-count').textContent = `${situation.satelliteMeta.length} 颗`;
}

function setUpScene(data) {
  const earthRadius = data.earth_radius_km || DEFAULT_EARTH_RADIUS_KM;
  situation.sceneData = data;
  situation.satelliteMeta = data.satellites;
  situation.stationMeta = data.stations;
  const sourceLabel = byId('orbit-source-label');
  if (sourceLabel) {
    sourceLabel.textContent =
      data.orbit_source === 'orekit'
        ? '卫星轨道：Orekit TLEPropagator（DeepSDP4），惯性视角'
        : `卫星轨道：${data.orbit_source_note || 'SGP4'}，按真实地心距显示`;
  }
  situation.startMs = new Date(data.start_utc).getTime();
  situation.endMs = new Date(data.end_utc).getTime();
  situation.stepMs = data.step_s * 1000;
  situation.sampleCount = data.tracks[0] ? data.tracks[0].points.length : 0;
  prepareFlatmapScene(data);
  const now = Date.now();
  if (
    situation.dateText === todayBeijingDate() &&
    now >= situation.startMs &&
    now <= situation.endMs
  ) {
    situation.simTimeMs = now;
  } else {
    situation.simTimeMs = situation.startMs;
  }
  situation.selectedSatelliteId = null;
  clearWorld();
  situation.worldGroup = new THREE.Group();
  situation.three.scene.add(situation.worldGroup);

  const trackMap = new Map(data.tracks.map((track) => [track.satellite_id, track]));
  const stationPosition = new Map();
  const visibilityMap = new Map();

  for (const item of data.visibility) {
    const key = `${item.satellite_id}::${item.station_id}`;
    visibilityMap.set(key, item.intervals);
  }

  const satIndex = new Map(
    data.satellites.map((satellite, index) => [satellite.id, index]),
  );

  data.stations.forEach((station) => {
    const position = ecefToThree(station.ecef_km, earthRadius);
    stationPosition.set(station.id, position);
    const marker = createStationMarker(station);
    marker.position.copy(position).multiplyScalar(1.008);
    situation.three.stationGroup.add(marker);
    situation.stations.set(station.id, { meta: station, marker, position, visible: 0 });
  });

  data.satellites.forEach((satellite, index) => {
    const color = SATELLITE_COLORS[index % SATELLITE_COLORS.length];
    const track = trackMap.get(satellite.id);
    if (!track) {
      return;
    }
    const ecefPoints = track.points.map((point) => ecefToThree(point, earthRadius));
    const points = ecefPoints.map((point, pointIndex) =>
      ecefToInertial(point, situation.startMs + pointIndex * situation.stepMs),
    );
    const line = createOrbitLine(points, new THREE.Color(color));
    situation.worldGroup.add(line);
    const satGroup = createSatelliteMarker({ code: satellite.code, id: satellite.id }, color);
    satGroup.position.copy(points[0]);
    situation.worldGroup.add(satGroup);
    situation.satellites.set(satellite.id, {
      meta: satellite,
      color,
      line,
      object: satGroup,
      marker: satGroup.userData.marker,
      label: satGroup.userData.label,
      points,
      ecefPoints,
      visibleStations: new Set(),
    });
  });

  for (const item of data.visibility) {
    const station = situation.stations.get(item.station_id);
    const satellite = situation.satellites.get(item.satellite_id);
    if (!station || !satellite) {
      continue;
    }
    const key = `${item.satellite_id}::${item.station_id}`;
    const geometry = new THREE.BufferGeometry();
    const positions = new Float32Array(25 * 3);
    geometry.setAttribute('position', new THREE.BufferAttribute(positions, 3));
    const material = new THREE.LineDashedMaterial({
      color: new THREE.Color('#94a3b8'),
      transparent: true,
      opacity: 0.4,
      dashSize: 0.08,
      gapSize: 0.06,
      depthWrite: false,
    });
    const line = new THREE.Line(geometry, material);
    line.frustumCulled = false;
    line.visible = false;
    situation.worldGroup.add(line);
    situation.links.set(key, {
      satelliteId: item.satellite_id,
      stationId: item.station_id,
      intervals: item.intervals,
      antennas: item.antennas || [],
      line,
      positions,
      geometry,
    });
  }

  buildKpis();
  buildOverlayLists();
  setupTimeline();
  situation.three.earthGroup.rotation.y = gmstRadians(situation.simTimeMs);
  if (!situation.cameraInitialized) {
    const direction = latLonToDirection(28, 105).applyAxisAngle(
      Y_AXIS,
      gmstRadians(situation.simTimeMs),
    );
    situation.three.camera.position.copy(direction.multiplyScalar(9.2));
    situation.three.controls.update();
    situation.cameraInitialized = true;
  }
  updateScene(true);
}

function setupTimeline() {
  const slider = byId('situation-slider');
  if (!slider) {
    return;
  }
  slider.min = '0';
  slider.max = String(Math.max(0, situation.sampleCount - 1));
  slider.step = '1';
  const windowLabel = byId('situation-window-label');
  if (windowLabel) {
    windowLabel.textContent = formatWindow(situation.startMs, situation.endMs);
  }
  const ticks = byId('situation-ticks');
  if (ticks) {
    const labels = [0, 0.25, 0.5, 0.75, 1].map((fraction) =>
      formatBeijing(
        situation.startMs + (situation.endMs - situation.startMs) * fraction,
      ).slice(11),
    );
    ticks.innerHTML = labels
      .map((label) => `<span>${escapeHtml(label)}</span>`)
      .join('');
  }
}

function prepareFlatmapScene(data) {
  const flat = situation.flatmap;
  if (!flat) {
    return;
  }
  flat.tracks.clear();
  flat.ecefTracks.clear();
  for (const track of data.tracks || []) {
    const points = Array.isArray(track.points) ? track.points : [];
    flat.ecefTracks.set(track.satellite_id, points);
    flat.tracks.set(
      track.satellite_id,
      points.map((point) => ecefToGeodetic(point)),
    );
  }
  flat.stations = (data.stations || []).map((station) => ({
    id: station.id,
    code: station.code,
    name: station.name,
    enabled: station.enabled !== false,
    lat: Number(station.lat_deg),
    lon: Number(station.lon_deg),
  }));
  flat.stationById = new Map(flat.stations.map((station) => [station.id, station]));
  flat.dirty = true;
}

function initFlatmap() {
  const canvas = byId('situation-flatmap-canvas');
  const container = byId('situation-flatmap');
  if (!canvas || !container) {
    return;
  }
  const flat = situation.flatmap;
  if (flat.canvas === canvas) {
    resizeFlatmap();
    return;
  }
  const context = canvas.getContext('2d');
  if (!context) {
    return;
  }
  flat.canvas = canvas;
  flat.context = context;
  flat.baseCanvas = document.createElement('canvas');
  flat.baseContext = flat.baseCanvas.getContext('2d');
  if (!flat.baseContext) {
    return;
  }
  const image = new Image();
  image.onload = () => {
    flat.imageReady = true;
    flat.dirty = true;
  };
  image.onerror = () => {
    flat.imageReady = false;
    flat.dirty = true;
  };
    image.src = '/api/v1/schedule/static/assets/earth_atmos_2048.jpg';
  flat.image = image;
  window.addEventListener('resize', resizeFlatmap);
  if (window.ResizeObserver) {
    new ResizeObserver(resizeFlatmap).observe(container);
  }
  resizeFlatmap();
}

function resizeFlatmap() {
  const flat = situation.flatmap;
  if (!flat.canvas || !flat.baseCanvas) {
    return;
  }
  const container = byId('situation-flatmap');
  if (!container) {
    return;
  }
  const width = container.clientWidth;
  const height = container.clientHeight;
  if (!width || !height) {
    return;
  }
  const dpr = Math.min(window.devicePixelRatio || 1, 2);
  if (flat.width === width && flat.height === height && flat.dpr === dpr) {
    return;
  }
  flat.width = width;
  flat.height = height;
  flat.dpr = dpr;
  const pixelWidth = Math.max(1, Math.round(width * dpr));
  const pixelHeight = Math.max(1, Math.round(height * dpr));
  flat.canvas.width = pixelWidth;
  flat.canvas.height = pixelHeight;
  flat.baseCanvas.width = pixelWidth;
  flat.baseCanvas.height = pixelHeight;

  const sidePad = Math.min(64, Math.max(34, width * 0.035));
  const topPad = 42;
  const bottomPad = 64;
  const availableWidth = Math.max(1, width - sidePad * 2);
  const availableHeight = Math.max(1, height - topPad - bottomPad);
  let mapWidth = Math.min(availableWidth, availableHeight * 2);
  let mapHeight = mapWidth / 2;
  if (mapHeight > availableHeight) {
    mapHeight = availableHeight;
    mapWidth = mapHeight * 2;
  }
  flat.layout = {
    mapX: (width - mapWidth) / 2,
    mapY: topPad + (availableHeight - mapHeight) / 2,
    mapW: mapWidth,
    mapH: mapHeight,
  };
  flat.dirty = true;
  if (situation.viewMode === '2d' && isSituationVisible()) {
    drawFlatmap();
  }
}

function flatmapProject(layout, lat, lon) {
  return {
    x: layout.mapX + ((lon + 180) / 360) * layout.mapW,
    y: layout.mapY + ((90 - lat) / 180) * layout.mapH,
  };
}

function unwrapLongitudes(points) {
  const result = [];
  let previous = null;
  for (const [lat, lon] of points) {
    let unwrapped = lon;
    if (previous !== null) {
      let delta = lon - previous;
      while (delta > 180) delta -= 360;
      while (delta < -180) delta += 360;
      unwrapped = previous + delta;
    }
    result.push([lat, unwrapped]);
    previous = unwrapped;
  }
  return result;
}

function roundedRectPath(context, x, y, width, height, radius) {
  const r = Math.min(radius, width / 2, height / 2);
  context.beginPath();
  context.moveTo(x + r, y);
  context.arcTo(x + width, y, x + width, y + height, r);
  context.arcTo(x + width, y + height, x, y + height, r);
  context.arcTo(x, y + height, x, y, r);
  context.arcTo(x, y, x + width, y, r);
  context.closePath();
}

function drawCanvasLabel(context, text, x, y, color, options = {}) {
  context.save();
  context.font = options.font || '600 10px "Segoe UI", "Microsoft YaHei", sans-serif';
  context.textAlign = options.align || 'left';
  context.textBaseline = options.baseline || 'middle';
  context.lineJoin = 'round';
  context.lineWidth = options.haloWidth || 3;
  context.strokeStyle = 'rgba(2, 6, 23, 0.82)';
  context.strokeText(text, x, y);
  context.fillStyle = color;
  context.fillText(text, x, y);
  context.restore();
}

function drawWrappedFlatmapPath(context, flat, points, style) {
  if (!points.length) {
    return;
  }
  const { mapX, mapY, mapW, mapH } = flat.layout;
  const projected = points.map(([lat, lon]) => flatmapProject(flat.layout, lat, lon));
  let minX = Infinity;
  let maxX = -Infinity;
  for (const point of projected) {
    minX = Math.min(minX, point.x);
    maxX = Math.max(maxX, point.x);
  }
  const firstShift = Math.ceil((mapX - maxX) / mapW);
  const lastShift = Math.floor((mapX + mapW - minX) / mapW);
  if (firstShift > lastShift) {
    return;
  }
  context.save();
  context.beginPath();
  context.rect(mapX, mapY, mapW, mapH);
  context.clip();
  context.strokeStyle = style.color || '#38bdf8';
  context.globalAlpha = style.alpha ?? 0.8;
  context.lineWidth = style.lineWidth || 1;
  context.lineCap = style.lineCap || 'round';
  context.lineJoin = 'round';
  context.setLineDash(style.dash || []);
  for (let shift = firstShift; shift <= lastShift; shift += 1) {
    context.beginPath();
    projected.forEach((point, index) => {
      const x = point.x + shift * mapW;
      if (index === 0) {
        context.moveTo(x, point.y);
      } else {
        context.lineTo(x, point.y);
      }
    });
    context.stroke();
  }
  context.restore();
}

function greatCircleLatLon(lat1, lon1, lat2, lon2, segments = 32) {
  const toVector = (lat, lon) => {
    const latitude = (lat * Math.PI) / 180;
    const longitude = (lon * Math.PI) / 180;
    return [
      Math.cos(latitude) * Math.cos(longitude),
      Math.cos(latitude) * Math.sin(longitude),
      Math.sin(latitude),
    ];
  };
  const a = toVector(lat1, lon1);
  const b = toVector(lat2, lon2);
  const dot = Math.max(-1, Math.min(1, a[0] * b[0] + a[1] * b[1] + a[2] * b[2]));
  const omega = Math.acos(dot);
  if (omega < 1e-6) {
    return [
      [lat1, lon1],
      [lat2, lon2],
    ];
  }
  const sinOmega = Math.sin(omega);
  const points = [];
  for (let index = 0; index <= segments; index += 1) {
    const fraction = index / segments;
    const weightA = Math.sin((1 - fraction) * omega) / sinOmega;
    const weightB = Math.sin(fraction * omega) / sinOmega;
    const x = weightA * a[0] + weightB * b[0];
    const y = weightA * a[1] + weightB * b[1];
    const z = weightA * a[2] + weightB * b[2];
    const lat = (Math.asin(Math.max(-1, Math.min(1, z))) * 180) / Math.PI;
    const lon = (Math.atan2(y, x) * 180) / Math.PI;
    points.push([lat, lon]);
  }
  return unwrapLongitudes(points);
}

function drawFlatmapBase() {
  const flat = situation.flatmap;
  const context = flat.baseContext;
  if (!context || !flat.layout || !flat.width || !flat.height) {
    return;
  }
  const { width, height, dpr } = flat;
  const { mapX, mapY, mapW, mapH } = flat.layout;
  const lonToX = (lon) => mapX + ((lon + 180) / 360) * mapW;
  const latToY = (lat) => mapY + ((90 - lat) / 180) * mapH;

  context.setTransform(dpr, 0, 0, dpr, 0, 0);
  context.clearRect(0, 0, width, height);
  context.fillStyle = '#030712';
  context.fillRect(0, 0, width, height);
  const backdrop = context.createRadialGradient(
    width * 0.5,
    height * 0.43,
    20,
    width * 0.5,
    height * 0.43,
    Math.max(width, height) * 0.7,
  );
  backdrop.addColorStop(0, 'rgba(30, 64, 175, 0.2)');
  backdrop.addColorStop(1, 'rgba(3, 7, 18, 0)');
  context.fillStyle = backdrop;
  context.fillRect(0, 0, width, height);

  context.save();
  roundedRectPath(context, mapX, mapY, mapW, mapH, 4);
  context.clip();
  context.fillStyle = '#061424';
  context.fillRect(mapX, mapY, mapW, mapH);
  if (flat.imageReady && flat.image) {
    context.globalAlpha = 0.87;
    context.drawImage(flat.image, mapX, mapY, mapW, mapH);
    context.globalAlpha = 1;
    context.fillStyle = 'rgba(3, 10, 22, 0.28)';
    context.fillRect(mapX, mapY, mapW, mapH);
  }

  context.strokeStyle = 'rgba(148, 163, 184, 0.18)';
  context.lineWidth = 0.7;
  for (let lon = -150; lon <= 150; lon += 30) {
    context.beginPath();
    context.moveTo(lonToX(lon), mapY);
    context.lineTo(lonToX(lon), mapY + mapH);
    context.stroke();
  }
  for (let lat = -60; lat <= 60; lat += 30) {
    context.beginPath();
    context.moveTo(mapX, latToY(lat));
    context.lineTo(mapX + mapW, latToY(lat));
    context.stroke();
  }
  context.strokeStyle = 'rgba(125, 211, 252, 0.24)';
  context.lineWidth = 0.9;
  context.beginPath();
  context.moveTo(mapX, latToY(0));
  context.lineTo(mapX + mapW, latToY(0));
  context.moveTo(lonToX(0), mapY);
  context.lineTo(lonToX(0), mapY + mapH);
  context.stroke();

  if (situation.layers.orbits) {
    for (const track of flat.tracks.values()) {
      drawWrappedFlatmapPath(context, flat, unwrapLongitudes(track), {
        color: '#7dd3fc',
        alpha: 0.24,
        lineWidth: 1.05,
      });
    }
  }
  context.restore();

  context.strokeStyle = 'rgba(125, 211, 252, 0.32)';
  context.lineWidth = 1;
  context.strokeRect(mapX + 0.5, mapY + 0.5, mapW - 1, mapH - 1);

  context.font = '10px Consolas, "SFMono-Regular", ui-monospace, monospace';
  context.fillStyle = 'rgba(148, 163, 184, 0.76)';
  context.textAlign = 'right';
  context.textBaseline = 'middle';
  for (const lat of [-60, -30, 0, 30, 60]) {
    const suffix = lat > 0 ? 'N' : lat < 0 ? 'S' : '';
    context.fillText(`${Math.abs(lat)}°${suffix}`, mapX - 8, latToY(lat));
  }
  context.textBaseline = 'top';
  for (const lon of [-180, -120, -60, 0, 60, 120, 180]) {
    let label = '0°';
    if (lon !== 0) {
      label = `${Math.abs(lon)}°${lon < 0 ? 'W' : 'E'}`;
    }
    context.textAlign = lon === -180 ? 'left' : lon === 180 ? 'right' : 'center';
    const offset = lon === -180 ? 2 : lon === 180 ? -2 : 0;
    context.fillText(label, lonToX(lon) + offset, mapY + mapH + 8);
  }

  if (situation.layers.stations) {
    for (const station of flat.stations) {
      const point = flatmapProject(flat.layout, station.lat, station.lon);
      const color = station.enabled ? '#fbbf24' : 'rgba(251, 191, 36, 0.4)';
      context.save();
      context.beginPath();
      context.moveTo(point.x, point.y - 5);
      context.lineTo(point.x + 4.4, point.y + 3.2);
      context.lineTo(point.x - 4.4, point.y + 3.2);
      context.closePath();
      context.fillStyle = color;
      context.fill();
      context.strokeStyle = 'rgba(2, 6, 23, 0.9)';
      context.lineWidth = 1;
      context.stroke();
      context.restore();
      const label = station.code ? `${station.name} ${station.code}` : station.name;
      drawCanvasLabel(
        context,
        label,
        point.x + 7,
        point.y - 5,
        station.enabled ? '#fde68a' : 'rgba(253, 230, 138, 0.55)',
        { font: '600 10px "Microsoft YaHei", "Segoe UI", sans-serif' },
      );
    }
  }
  flat.dirty = false;
}

function drawFlatmap() {
  const flat = situation.flatmap;
  if (
    !flat.canvas ||
    !flat.context ||
    !flat.layout ||
    !situation.sceneData ||
    situation.sampleCount === 0
  ) {
    return;
  }
  if (flat.dirty || !flat.baseCanvas.width) {
    drawFlatmapBase();
  }
  const context = flat.context;
  const { mapX, mapY, mapW, mapH } = flat.layout;
  const { width, height, dpr } = flat;
  context.setTransform(1, 0, 0, 1, 0, 0);
  context.clearRect(0, 0, flat.canvas.width, flat.canvas.height);
  context.drawImage(flat.baseCanvas, 0, 0);
  context.setTransform(dpr, 0, 0, dpr, 0, 0);

  const clamped = Math.max(situation.startMs, Math.min(situation.endMs, situation.simTimeMs));
  const position = (clamped - situation.startMs) / situation.stepMs;
  const lower = Math.min(situation.sampleCount - 1, Math.floor(position));
  const upper = Math.min(situation.sampleCount - 1, lower + 1);
  const alpha = Math.max(0, Math.min(1, position - lower));

  const currentGeo = new Map();
  for (const satellite of situation.satelliteMeta) {
    const track = flat.ecefTracks.get(satellite.id);
    if (!track || !track[lower] || !track[upper]) {
      continue;
    }
    const a = track[lower];
    const b = track[upper];
    const point = [
      a[0] + (b[0] - a[0]) * alpha,
      a[1] + (b[1] - a[1]) * alpha,
      a[2] + (b[2] - a[2]) * alpha,
    ];
    const [lat, lon] = ecefToGeodetic(point);
    currentGeo.set(satellite.id, { lat, lon });
  }

  if (situation.layers.links) {
    context.save();
    context.beginPath();
    context.rect(mapX, mapY, mapW, mapH);
    context.clip();
    for (const link of situation.links.values()) {
      const visible = link.intervals.some(
        (interval) => lower >= interval.start_index && lower <= interval.end_index,
      );
      if (!visible) {
        continue;
      }
      const station = flat.stationById.get(link.stationId);
      const satellitePosition = currentGeo.get(link.satelliteId);
      if (!station || !satellitePosition) {
        continue;
      }
      const points = greatCircleLatLon(
        station.lat,
        station.lon,
        satellitePosition.lat,
        satellitePosition.lon,
      );
      drawWrappedFlatmapPath(context, flat, points, {
        color: '#94a3b8',
        alpha: 0.45,
        lineWidth: 0.8,
        dash: [4, 4],
      });
    }
    context.restore();
  }

  for (const satellite of situation.satelliteMeta) {
    const geo = currentGeo.get(satellite.id);
    if (!geo) {
      continue;
    }
    const point = flatmapProject(flat.layout, geo.lat, geo.lon);
    const color = situation.satellites.get(satellite.id)?.color || '#38bdf8';
    const selected = satellite.id === situation.selectedSatelliteId;
    context.save();
    context.shadowColor = color;
    context.shadowBlur = selected ? 16 : 9;
    context.beginPath();
    context.arc(point.x, point.y, selected ? 5.2 : 4.1, 0, Math.PI * 2);
    context.fillStyle = color;
    context.fill();
    context.shadowBlur = 0;
    context.lineWidth = selected ? 1.6 : 1.2;
    context.strokeStyle = selected ? '#ffffff' : 'rgba(248, 250, 252, 0.86)';
    context.stroke();
    context.restore();
    if (selected) {
      context.save();
      context.beginPath();
      context.arc(point.x, point.y, 8.5, 0, Math.PI * 2);
      context.strokeStyle = 'rgba(125, 211, 252, 0.7)';
      context.lineWidth = 1;
      context.stroke();
      context.restore();
    }
    drawCanvasLabel(context, satellite.code, point.x + 7, point.y - 7, selected ? '#ffffff' : color);
  }

  const timeText = `2D 平铺 · ${formatBeijing(clamped, true)} 北京时间`;
  context.save();
  context.font = '600 11px "Segoe UI", "Microsoft YaHei", sans-serif';
  const textWidth = context.measureText(timeText).width;
  const badgeWidth = textWidth + 20;
  const badgeHeight = 25;
  const badgeX = mapX + 10;
  const badgeY = mapY + 10;
  roundedRectPath(context, badgeX, badgeY, badgeWidth, badgeHeight, 5);
  context.fillStyle = 'rgba(5, 11, 23, 0.74)';
  context.fill();
  context.strokeStyle = 'rgba(148, 163, 184, 0.22)';
  context.lineWidth = 1;
  context.stroke();
  context.fillStyle = '#b9d9f2';
  context.textAlign = 'left';
  context.textBaseline = 'middle';
  context.fillText(timeText, badgeX + 10, badgeY + badgeHeight / 2 + 0.5);
  context.restore();
}

function setViewMode(mode) {
  const nextMode = mode === '2d' ? '2d' : '3d';
  situation.viewMode = nextMode;
  const panel = document.querySelector('.globe-panel');
  if (panel) {
    panel.classList.toggle('flatmap-mode', nextMode === '2d');
  }
  document.querySelectorAll('#situation-view-switch [data-situation-view]').forEach((button) => {
    const active = button.dataset.situationView === nextMode;
    button.classList.toggle('active', active);
    button.classList.toggle('sit-btn-ghost', !active);
    button.setAttribute('aria-pressed', String(active));
  });
  const heading = byId('situation-heading-title');
  if (heading) {
    heading.textContent = nextMode === '2d' ? '二维平铺态势' : '三维综合态势';
  }
  const subtitle = byId('situation-heading-subtitle');
  if (subtitle) {
    subtitle.textContent =
      nextMode === '2d' ? '等距圆柱投影 · 星下点轨迹与当前位置' : '星座轨迹、地面站与星地可见链路';
  }
  const projectionLabel = byId('situation-projection-label');
  if (projectionLabel) {
    projectionLabel.textContent =
      nextMode === '2d' ? '2D 平铺 · 等距圆柱投影（Plate Carrée）' : '惯性视角 · 地球按 GMST 自转';
  }
  if (nextMode === '2d') {
    resizeFlatmap();
    if (isSituationVisible()) {
      drawFlatmap();
    }
  } else {
    window.dispatchEvent(new Event('resize'));
    if (isSituationVisible()) {
      updateScene(true);
    }
  }
}

function visibilityIntervalsAt(satelliteId, stationId, index) {
  const key = `${satelliteId}::${stationId}`;
  const link = situation.links.get(key);
  if (!link) {
    return false;
  }
  return link.intervals.some(
    (interval) => index >= interval.start_index && index <= interval.end_index,
  );
}

function updateLabelVisibility(object, cameraPosition) {
  const position = object.getWorldPosition(new THREE.Vector3());
  const origin = cameraPosition;
  const toPoint = position.clone().sub(origin);
  const distance = toPoint.length();
  const direction = toPoint.clone().normalize();
  const b = origin.dot(direction);
  const c = origin.dot(origin) - 1;
  const discriminant = b * b - c;
  let occluded = false;
  if (discriminant >= 0) {
    const sqrt = Math.sqrt(discriminant);
    const near = -b - sqrt;
    occluded = near > 0 && near < distance - 0.001;
  }
  const element = object.isCSS2DObject ? object.element : null;
  if (element) {
    element.style.display = occluded ? 'none' : 'inline-flex';
  }
}

function updateLinks(currentIndex, alpha) {
  let visibleCount = 0;
  const stationVisible = new Map();
  const stationAntennas = new Map();
  for (const station of situation.stations.values()) {
    stationVisible.set(station.meta.id, new Set());
    stationAntennas.set(station.meta.id, new Set());
  }

  for (const link of situation.links.values()) {
    const station = situation.stations.get(link.stationId);
    const satellite = situation.satellites.get(link.satelliteId);
    if (!station || !satellite) {
      link.line.visible = false;
      continue;
    }
    const visible = link.intervals.some(
      (interval) => currentIndex >= interval.start_index && currentIndex <= interval.end_index,
    );
    if (!visible) {
      link.line.visible = false;
      continue;
    }
    link.line.visible = situation.layers.links;
    visibleCount += 1;
    stationVisible.get(link.stationId).add(link.satelliteId);
    for (const antenna of link.antennas) {
      const antennaVisible = antenna.bands.some((band) =>
        band.intervals.some(
          (interval) =>
            currentIndex >= interval.start_index && currentIndex <= interval.end_index,
        ),
      );
      if (antennaVisible) {
        stationAntennas.get(link.stationId).add(antenna.antenna_id);
      }
    }

    const start = station.marker.getWorldPosition(new THREE.Vector3());
    const end = satellite.object.position;
    const midpoint = start.clone().add(end).multiplyScalar(0.5).normalize();
    const distance = start.distanceTo(end);
    const control = midpoint.multiplyScalar(1.12 + distance * 0.13);
    const curve = new THREE.QuadraticBezierCurve3(
      start.clone(),
      control,
      end.clone(),
    );
    const arcPoints = curve.getPoints(24);
    const positions = link.positions;
    arcPoints.forEach((point, pointIndex) => {
      positions[pointIndex * 3] = point.x;
      positions[pointIndex * 3 + 1] = point.y;
      positions[pointIndex * 3 + 2] = point.z;
    });
    link.geometry.attributes.position.needsUpdate = true;
    link.line.computeLineDistances();
  }

  if (situation.kpi.links) {
    situation.kpi.links.textContent = String(visibleCount);
  }

  for (const [satelliteId, row] of situation.satRows) {
    const valueNode = row.querySelector('[data-satellite-visible]');
    if (!valueNode) {
      continue;
    }
    let count = 0;
    for (const station of situation.stations.values()) {
      if (stationVisible.get(station.meta.id).has(satelliteId)) {
        count += 1;
      }
    }
    valueNode.textContent = count ? `${count} 站` : '不可见';
  }

  for (const [stationId, valueNode] of situation.stationRows) {
    const visibleSatellites = stationVisible.get(stationId);
    if (!visibleSatellites) {
      valueNode.textContent = '—';
      continue;
    }
    const visibleAntennas = stationAntennas.get(stationId)?.size || 0;
    valueNode.textContent = `${visibleSatellites.size} 星 / ${visibleAntennas} 面`;
  }
}

function orientSatelliteModel(satellite, position, lower, upper) {
  const current = satellite.points[lower];
  const next = satellite.points[upper];
  if (!current || !next || !satellite.marker?.quaternion) {
    return;
  }
  const radial = position.clone().normalize();
  const velocity = next.clone().sub(current);
  const forward = velocity.clone().addScaledVector(radial, -velocity.dot(radial));
  if (forward.lengthSq() < 1e-10) {
    forward.set(1, 0, 0).addScaledVector(radial, -radial.x);
    if (forward.lengthSq() < 1e-10) {
      forward.set(0, 1, 0).addScaledVector(radial, -radial.y);
    }
  }
  forward.normalize();
  const normal = new THREE.Vector3().crossVectors(radial, forward).normalize();
  const rotation = new THREE.Matrix4().makeBasis(forward, normal, radial);
  satellite.marker.quaternion.setFromRotationMatrix(rotation);
}

function updateSelectedStyles() {
  for (const [id, satellite] of situation.satellites) {
    const selected = id === situation.selectedSatelliteId;
    satellite.line.material.opacity = selected ? 0.92 : 0.26;
    satellite.line.material.color.set(selected ? '#22d3ee' : '#3b82f6');
    satellite.line.material.needsUpdate = true;
    satellite.label.element.classList.toggle('selected', selected);
    const row = situation.satRows.get(id);
    if (row && row.classList.contains('active') !== selected) {
      row.classList.toggle('active', selected);
      row.setAttribute('aria-pressed', String(selected));
    }
  }
}

function updateScene(force = false) {
  if (!situation.sceneData || situation.sampleCount === 0) {
    return;
  }
  const clamped = Math.max(
    situation.startMs,
    Math.min(situation.endMs, situation.simTimeMs),
  );
  situation.simTimeMs = clamped;
  situation.three.earthGroup.rotation.y = gmstRadians(clamped);
  situation.three.sunLight.position
    .copy(sunDirectionInertial(clamped))
    .multiplyScalar(12);
  const position = (clamped - situation.startMs) / situation.stepMs;
  const lower = Math.min(situation.sampleCount - 1, Math.floor(position));
  const upper = Math.min(situation.sampleCount - 1, lower + 1);
  const alpha = Math.max(0, Math.min(1, position - lower));

  for (const satellite of situation.satellites.values()) {
    const a = satellite.points[lower];
    const b = satellite.points[upper];
    if (!a || !b) {
      continue;
    }
    satellite.object.position.set(
      a.x + (b.x - a.x) * alpha,
      a.y + (b.y - a.y) * alpha,
      a.z + (b.z - a.z) * alpha,
    );
    orientSatelliteModel(satellite, satellite.object.position, lower, upper);
  }

  updateLinks(lower, alpha);
  updateSelectedStyles();

  const slider = byId('situation-slider');
  if (slider && !window.document.activeElement?.matches('#situation-slider')) {
    slider.value = String(lower);
  }
  const simTime = byId('situation-sim-time');
  if (simTime) {
    simTime.textContent = formatBeijing(clamped, true);
  }
}

function updateLabelOcclusion() {
  if (!situation.three) {
    return;
  }
  for (const satellite of situation.satellites.values()) {
    updateLabelVisibility(satellite.label, situation.three.camera.position);
  }
  for (const station of situation.stations.values()) {
    if (situation.layers.stations) {
      updateLabelVisibility(station.marker.userData.label, situation.three.camera.position);
    } else {
      station.marker.userData.label.element.style.display = 'none';
    }
  }
}

function applyLayers() {
  for (const satellite of situation.satellites.values()) {
    satellite.line.visible = situation.layers.orbits;
  }
  if (situation.three?.stationGroup) {
    situation.three.stationGroup.visible = situation.layers.stations;
  }
  if (situation.flatmap) {
    situation.flatmap.dirty = true;
    if (situation.viewMode === '2d' && isSituationVisible()) {
      drawFlatmap();
    }
  }
  updateScene(true);
}

function syncLayerButtons() {
  const mapping = {
    'toggle-orbits': 'orbits',
    'toggle-stations': 'stations',
    'toggle-links': 'links',
  };
  for (const [buttonId, key] of Object.entries(mapping)) {
    const button = byId(buttonId);
    if (button) {
      button.classList.toggle('active', situation.layers[key]);
      button.setAttribute('aria-pressed', String(situation.layers[key]));
    }
  }
}

function animate(frameTime) {
  requestAnimationFrame(animate);
  if (!situation.three) {
    return;
  }
  const delta = situation.lastFrameTime ? (frameTime - situation.lastFrameTime) / 1000 : 0;
  situation.lastFrameTime = frameTime;
  if (situation.playing && situation.sampleCount > 0) {
    const next = situation.simTimeMs + delta * 1000 * situation.speed;
    if (next >= situation.endMs) {
      situation.simTimeMs = situation.endMs;
      situation.playing = false;
      const play = byId('situation-play');
      if (play) {
        play.textContent = '▶';
        play.setAttribute('aria-label', '播放');
      }
    } else {
      situation.simTimeMs = next;
    }
  }
  if (isSituationVisible()) {
    updateScene();
    if (situation.viewMode === '2d') {
      drawFlatmap();
    } else {
      updateLabelOcclusion();
      situation.three.controls.update();
      situation.three.renderer.render(situation.three.scene, situation.three.camera);
      situation.three.labelRenderer.render(situation.three.scene, situation.three.camera);
    }
  }
}

async function loadSceneForDate(dateText) {
  if (!situation.initialized || situation.loading) {
    return;
  }
  situation.loading = true;
  situation.needsRefresh = false;
  const loading = byId('situation-loading');
  if (loading) {
    loading.classList.remove('hidden');
    loading.innerHTML = '<span class="loading-spinner"></span>正在加载轨道场景…';
  }
  setSync('saving', '计算轨道');
  try {
    const startUtc = dateToUtcIso(dateText);
    const [sceneData, resourceState, planningState] = await Promise.all([
      api(
        `/orbit/scene?start=${encodeURIComponent(startUtc)}&hours=24&step_s=60`,
      ),
      api('/state'),
      api('/planning/state'),
    ]);
    situation.dateText = dateText;
    situation.antennaCount = resourceState.summary.antenna_count;
    situation.dailyDemandSeconds = planningState.summary.enabled_daily_min_link_s ?? 0;
    setUpScene(sceneData);
    if (loading) {
      loading.classList.add('hidden');
    }
    setSync('saved', '已加载');
  } catch (error) {
    if (loading) {
      loading.innerHTML = `<span class="loading-spinner"></span>${escapeHtml(error.message)}`;
    }
    setSync('error', '加载失败');
  } finally {
    situation.loading = false;
    if (situation.needsRefresh && isSituationVisible()) loadSceneForDate(situation.dateText);
  }
}

function togglePlaying() {
  if (situation.playing) {
    situation.playing = false;
  } else {
    if (situation.simTimeMs >= situation.endMs) {
      situation.simTimeMs = situation.startMs;
    }
    situation.playing = true;
  }
  const button = byId('situation-play');
  if (button) {
    button.textContent = situation.playing ? '❚❚' : '▶';
    button.setAttribute('aria-label', situation.playing ? '暂停' : '播放');
  }
}

function selectSatellite(satelliteId) {
  situation.selectedSatelliteId =
    situation.selectedSatelliteId === satelliteId ? null : satelliteId;
  for (const [id, satellite] of situation.satellites) {
    satellite.label.element.classList.toggle(
      'selected',
      id === situation.selectedSatelliteId,
    );
  }
  updateScene(true);
}

function wireControls() {
  const dateInput = byId('situation-date');
  dateInput.value = situation.dateText;
  const viewSwitch = byId('situation-view-switch');
  if (viewSwitch) {
    viewSwitch.addEventListener('click', (event) => {
      const button = event.target.closest('button[data-situation-view]');
      if (button) {
        setViewMode(button.dataset.situationView);
      }
    });
  }
  byId('situation-load').addEventListener('click', () => {
    if (!dateInput.value) {
      return;
    }
    loadSceneForDate(dateInput.value);
  });
  byId('situation-today').addEventListener('click', () => {
    situation.dateText = todayBeijingDate();
    dateInput.value = situation.dateText;
    loadSceneForDate(situation.dateText);
  });
  byId('situation-now').addEventListener('click', () => {
    const now = Date.now();
    if (
      situation.dateText === todayBeijingDate() &&
      now >= situation.startMs &&
      now <= situation.endMs
    ) {
      situation.simTimeMs = now;
      updateScene(true);
      return;
    }
    situation.dateText = todayBeijingDate();
    dateInput.value = situation.dateText;
    loadSceneForDate(situation.dateText);
  });
  byId('situation-fullscreen').addEventListener('click', async () => {
    const view = byId('view-situation');
    try {
      if (document.fullscreenElement) {
        await document.exitFullscreen();
      } else if (view?.requestFullscreen) {
        await view.requestFullscreen();
      }
    } catch (error) {
      console.warn('全屏切换失败', error);
    }
  });
  document.addEventListener('fullscreenchange', () => {
    const button = byId('situation-fullscreen');
    if (button) {
      button.textContent = document.fullscreenElement ? '退出全屏' : '全屏';
    }
  });
  byId('situation-play').addEventListener('click', togglePlaying);
  byId('situation-speed').addEventListener('click', (event) => {
    const button = event.target.closest('button[data-speed]');
    if (!button) {
      return;
    }
    situation.speed = Number(button.dataset.speed);
    byId('situation-speed')
      .querySelectorAll('button')
      .forEach((item) => item.classList.toggle('active', item === button));
  });
  byId('situation-slider').addEventListener('input', (event) => {
    const index = Number(event.target.value);
    situation.simTimeMs = situation.startMs + index * situation.stepMs;
    updateScene(true);
  });
  byId('situation-sat-list').addEventListener('click', (event) => {
    const row = event.target.closest('[data-satellite-id]');
    if (row) {
      selectSatellite(row.dataset.satelliteId);
    }
  });
  for (const [buttonId, key] of Object.entries({
    'toggle-orbits': 'orbits',
    'toggle-stations': 'stations',
    'toggle-links': 'links',
  })) {
    byId(buttonId).addEventListener('click', () => {
      situation.layers[key] = !situation.layers[key];
      syncLayerButtons();
      applyLayers();
    });
  }
  syncLayerButtons();
}

async function tryBoot() {
  if (situation.initialized || situation.booting || !isSituationVisible()) {
    return;
  }
  situation.booting = true;
  try {
    situation.dateText = todayBeijingDate();
    await initThree();
    initFlatmap();
    situation.initialized = true;
    byId('situation-date').value = situation.dateText;
    wireControls();
    const requestedView = new URLSearchParams(window.location.search).get('view');
    if (requestedView === '2d') {
      setViewMode('2d');
    }
    requestAnimationFrame(animate);
    await loadSceneForDate(situation.dateText);
  } catch (error) {
    const loading = byId('situation-loading');
    if (loading) {
      loading.innerHTML = `<span class="loading-spinner"></span>${escapeHtml(error.message)}`;
    }
    setSync('error', '三维视图初始化失败');
  } finally {
    situation.booting = false;
  }
}

function initSituation() {
  if (!byId('view-situation')) {
    return;
  }
  document.addEventListener('satops:changed', () => {
    situation.needsRefresh = true;
    if (isSituationVisible() && situation.initialized) loadSceneForDate(situation.dateText);
  });
  document.addEventListener('satops:open', ({ detail }) => {
    if (detail !== 'situation') return;
    if (!situation.initialized) tryBoot();
    else if (situation.needsRefresh) loadSceneForDate(situation.dateText);
  });
  document.addEventListener('satops:refresh', ({ detail }) => {
    if (detail !== 'situation') return;
    if (situation.initialized) loadSceneForDate(situation.dateText || todayBeijingDate());
    else tryBoot();
  });
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', initSituation);
} else {
  initSituation();
}
