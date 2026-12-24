import { buildMapComposites, mapsReady } from './maps.js';
import { draw } from './canvas.js';

// 节点、列表和键位提示共用 CSS 色表。具体容器沿用所属类型的颜色。
const KIND_COLORS = {
  beacon: 'beacon',
  electronic_safe: 'electronic',
  electronic_safe_optional: 'electronic',
  mechanical_safe: 'mechanical',
  mechanical_safe_optional: 'mechanical',
  data_chassis: 'mechanical',
  box: 'box',
  cardboard_box: 'box',
  crate: 'box',
  trash_can: 'box',
  medical_station: 'box',
  suitcase: 'box',
  handbag: 'box',
  cabinet: 'box',
  briefcase: 'box',
  weapon_box: 'box',
  toolbox: 'box',
  file_cabinet: 'box',
  locker: 'box',
  door: 'door',
  elevator: 'elevator',
  keycard_door: 'keycard'
};

function kindColor(kind) {
  return KIND_COLORS[kind] || 'unknown';
}

// Canvas 不能直接解析 var()，只在首屏和切换主题时读取颜色。
function readCanvasColors() {
  const css = getComputedStyle(document.documentElement);
  const names = [
    'page', 'surface', 'canvas', 'path', 'marker', 'number', 'spawn', 'spawn-border', 'radius',
    'room-bg', 'room-marker', 'warning', 'warning-bg', 'warning-border', 'secondary', 'border',
    'unknown', ...new Set(Object.values(KIND_COLORS))
  ];
  return Object.fromEntries(names.map(name => [name, css.getPropertyValue('--' + name).trim()]));
}

let colors = readCanvasColors();

function applyTheme(theme) {
  const root = document.documentElement;
  if ((theme !== 'light' && theme !== 'dark') || root.dataset.theme === theme) return;
  root.dataset.theme = theme;
  colors = readCanvasColors();
  // 保留视野、表单焦点和编辑状态，仅替换底图缓存并重绘。
  if (mapsReady) buildMapComposites();
  draw();
}

export { kindColor, colors, applyTheme };
