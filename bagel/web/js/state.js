const KIND_LABELS = {
  beacon: '途经点',
  electronic_safe: '电子保险箱',
  electronic_safe_optional: '电子保险箱（概率出现）',
  mechanical_safe: '机械保险箱',
  mechanical_safe_optional: '机械保险箱（概率出现）',
  data_chassis: '数据机箱',
  box: '普通箱子',
  cardboard_box: '纸箱',
  crate: '板条箱',
  trash_can: '垃圾桶',
  medical_station: '医疗站',
  suitcase: '行李箱',
  handbag: '提包',
  cabinet: '单斗柜',
  briefcase: '公文包',
  weapon_box: '武备箱',
  toolbox: '工具箱',
  file_cabinet: '文件柜',
  locker: '储物柜',
  door: '门',
  elevator: '电梯',
  keycard_door: '房卡门'
};
// 路线内容的类型下拉按组排列；具体容器类别归在所属容器分组下面。
const KIND_GROUPS = [
  { label: '', kinds: ['beacon'] },
  { label: '电子保险箱', kinds: ['electronic_safe', 'electronic_safe_optional'] },
  { label: '机械保险箱', kinds: ['mechanical_safe', 'mechanical_safe_optional', 'data_chassis'] },
  { label: '普通箱子', kinds: ['box', 'cardboard_box', 'crate', 'trash_can', 'medical_station', 'suitcase', 'handbag', 'cabinet',
    'briefcase', 'weapon_box', 'toolbox', 'file_cabinet', 'locker'] },
  { label: '', kinds: ['door', 'elevator', 'keycard_door'] }
];
// 漏进分组的类型追加在末尾：新增类型时忘了改这里，下拉框也不会丢掉当前类型。
const GROUPED_KINDS = new Set(KIND_GROUPS.flatMap(group => group.kinds));
const UNGROUPED_KINDS = Object.keys(KIND_LABELS).filter(kind => !GROUPED_KINDS.has(kind));

// 网页只负责显示和收集操作；路线文件与开启选择都由 Python 校验后写入。
const state = {
  stoppingRecord: false,
  serverClosed: false,
  layers: [],
  byName: {},
  images: {},
  maps: {},
  activeMap: null,
  spawns: [],
  rooms: [],
  // 房间入口当作特殊锚点，与出生点共用分组、地图标记和点选；标识带 keycard_room: 前缀。
  roomAnchors: [],
  routes: [],
  activeSpawnId: null,
  selectedKey: null,
  // 自定义路线的节点草稿：修改先进草稿，保存成功后才算已保存。
  draft: null,
  saving: false,
  scale: 1,
  offsetX: 0,
  offsetY: 0,
  autoFit: true,
  dragging: false,
  dragStart: null,
  recording: false,
  livePoints: [],
  livePosition: null,
  trial: false,
  dragPoint: -1,
  dragMoved: false,
  insertAfter: -1,
  mouseMap: null,
  selectedPoint: -1,
  chains: [], anchors: {}, creating: null, drawing: false, cut: null, partsTab: false,
  backKey: null, region: '',
  // 撤销与重做：只记当前草稿的点位快照，换路线或放弃修改时清空。
  history: null,
  // 拖点：按下时的鼠标位置与点原坐标；移动超过阈值才算拖动。
  dragOrigin: null,
  // 按下时命中的全部点（按距离排序），以及按下前它们里是否已有选中点。
  pressHits: [],
  pressWasSelected: false,
  // 连续微调同一个点时合并成一步撤销。
  lastNudge: null,
  // 光标所在的全局坐标，显示在状态行。
  hoverMap: null,
  // 工具栏「定位」得到的角色位置：{ layer, x, y }，工具栏显示坐标，地图上画一个标记。
  located: null,
  // 工具栏「定位」开关：打开后持续定位，直到再点一下或出错。
  tracking: false,
  // 本次打开开关后是否已经把视野移到角色位置。
  trackCentered: false,
  // 只看当前层开关。当前层是选中点所在的层；取消选中后沿用上一次的层。
  followLayer: false,
  currentLayer: null,
  // 只看一层时，把保留透明区域的分层画布盖在当前楼层的底图上。
  layerCanvases: {},
  // 当前楼层。分层没写楼层的地图只有一个楼层，名字为空串。
  activeFloor: '',
  // 上一次按选中节点切楼层时的「路线#节点#分层」，选中节点变了才再切。
  floorSyncKey: ''
};

const POINT_HIT_RADIUS = 12;
// 点选点位的命中半径（屏幕像素）。

const LINE_HIT_RADIUS = 7;
// 点选连线的命中半径（屏幕像素）。

const SPAWN_HIT_RADIUS = 14;
// 点选出生点标记的命中半径（屏幕像素）。

const MAX_SCALE = 32;
// 最大缩放：每个地图像素 32 屏幕像素。室内房间只有几十个地图像素宽，
// 相距 1px 的点要放到这个倍数才分得开。

const DRAG_THRESHOLD = 4;
// 按下节点后鼠标移动超过这么多屏幕像素才算拖动，避免点一下就把点带偏。

const HISTORY_LIMIT = 100;
// 撤销最多记这么多步。

const NUDGE_MERGE_MS = 1000;
// 连续微调同一个点、两次间隔不超过这个毫秒数时，合并成一步撤销。

const canvas = document.getElementById('map');
const ctx = canvas.getContext('2d');
const wrap = document.getElementById('canvasWrap');
const hud = document.getElementById('hud');

const escapeHtml = (text) => String(text).replace(/[&<>"']/g, (c) => (
  { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]
));
const clone = (value) => JSON.parse(JSON.stringify(value));

// ---------- 数据查询 ----------

export const $ = id => document.getElementById(id);
function routeKey(route) {
  const ref = route.ref || route;
  return [ref.kind || 'route', ref.source, ref.id || ref.route_id].join(':');
}
export function chainOf(route) {
  return route?.ref?.kind === 'chain' && state.chains.find(c => c.id === route.ref.id);
}
export function partsOf(route) {
  const chain = chainOf(route);
  const parts = chain ? chain.segments.map(ref => routeByKey(routeKey(ref))) : [route];
  if (route.role === 'entry') {
    const room = state.routes.find(r => isRoomSegment(r) && r.active && r.keycard.room === route.keycard?.room);
    if (room) parts.push(room);
  }
  let start = 0;
  return parts.map(part => {
    const end = start + part.points.length - 1;
    const range = { part, start, end };
    start = end;
    return range;
  });
}
export function viewPoints(route) {
  if (route.role !== 'entry') return route.points;
  const last = partsOf(route).at(-1).part;
  return isRoomSegment(last) ? route.points.concat(last.points.slice(1)) : route.points;
}
function routeByKey(key) { return state.routes.find(r => routeKey(r) === key) || null; }
const ROOM_PREFIX = 'keycard_room:';
// 房间入口锚点的标识前缀，与 Python 侧 room_anchor_id 一致。

function isRoomAnchor(id) { return typeof id === 'string' && id.startsWith(ROOM_PREFIX); }
function getRoom(id) { return state.rooms.find(r => r.room_id === id) || null; }
function getSpawn(id) {
  return state.spawns.find(s => s.spawn_id === id) || state.roomAnchors.find(s => s.spawn_id === id) || null;
}
// 地图上的全部锚点：出生点在前，房间入口在后。
function spawnsOnMap(mid) { return state.spawns.concat(state.roomAnchors).filter(s => s.map_id === mid); }
// 只取真实出生点，供「绑定出生点」下拉框使用。
function realSpawnsOnMap(mid) { return state.spawns.filter(s => s.map_id === mid); }
function isRoomSegment(r) { return !!r.keycard && r.keycard.segment === 'room'; }
// 路线在列表里归哪一组：房间段归房间入口，其余归绑定的出生点（入口段也在出生点下）。
function groupIdOf(r) { return isRoomSegment(r) ? ROOM_PREFIX + r.keycard.room : r.spawn_id; }
function routesForSpawn(id) { return state.routes.filter(r => r.role !== 'segment' && groupIdOf(r) === id); }
function activeRouteOf(id) { return routesForSpawn(id).find(r => r.active) || null; }
// 与 route 争同一个开启位置的路线：跑刀看出生点；房间段看房间；入口段看房间加出生点。
function slotPeers(route) {
  if (!route.keycard) return state.routes.filter(r => !r.keycard && r.spawn_id === route.spawn_id);
  return state.routes.filter(r => r.keycard && r.keycard.room === route.keycard.room
    && r.keycard.segment === route.keycard.segment && (isRoomSegment(route) || r.spawn_id === route.spawn_id));
}
// 开启位置的中文描述，用于提示文案。
function slotName(route) {
  if (!route.keycard) { const s = getSpawn(route.spawn_id); return s ? s.name : route.spawn_id; }
  const room = getRoom(route.keycard.room);
  const roomName = room ? room.name : route.keycard.room;
  if (isRoomSegment(route)) return roomName + '的房间段';
  const s = getSpawn(route.spawn_id);
  return (s ? s.name : route.spawn_id) + '去' + roomName + '的入口段';
}
function segmentBadge(r) {
  if (!r.keycard) return '';
  const room = getRoom(r.keycard.room);
  return isRoomSegment(r) ? '房间段' : '入口段 · ' + (room ? room.name : r.keycard.room);
}
function savedRoute() { return state.creating || (state.selectedKey ? routeByKey(state.selectedKey) : null); }

// 当前显示的路线：自定义路线显示草稿，默认路线显示已保存数据。
function shownRoute() {
  const saved = savedRoute();
  if (!saved) return null;
  if (state.draft && state.draft.key === routeKey(saved)) {
    return Object.assign({}, saved, { points: state.draft.points });
  }
  return saved;
}

function isCustom(route) { return !!route && route.source === 'custom'; }

function busyReason() {
  if (state.recording) return '正在录制，请先停止录制';
  if (state.trial) return '正在试跑，请等试跑结束';
  return '';
}

function canEdit() {
  return !!state.draft && !state.cut && !state.saving && !state.serverClosed && !busyReason();
}

function hasUnsavedEdits() {
  const saved = savedRoute();
  if (state.creating) return true;
  if (!saved || !state.draft || state.draft.key !== routeKey(saved)) return false;
  return JSON.stringify(state.draft.points) !== JSON.stringify(saved.points);
}

// keepHistory：保存成功后重建草稿时保留撤销记录，撤销会让草稿重新变成未保存。
function resetDraft(keepHistory) {
  const saved = savedRoute();
  state.draft = saved && !chainOf(saved) ? { key: routeKey(saved), points: clone(saved.points), revision: 0 } : null;
  if (!keepHistory || !state.draft || !state.history || state.history.key !== state.draft.key) state.history = null;
  state.lastNudge = null;
}

export { KIND_LABELS, KIND_GROUPS, UNGROUPED_KINDS, state, POINT_HIT_RADIUS, LINE_HIT_RADIUS, SPAWN_HIT_RADIUS, MAX_SCALE, DRAG_THRESHOLD, HISTORY_LIMIT, NUDGE_MERGE_MS, canvas, ctx, wrap, hud, escapeHtml, clone, routeKey, routeByKey, ROOM_PREFIX, isRoomAnchor, getRoom, getSpawn, spawnsOnMap, realSpawnsOnMap, isRoomSegment, groupIdOf, routesForSpawn, activeRouteOf, slotPeers, slotName, segmentBadge, savedRoute, shownRoute, isCustom, busyReason, canEdit, hasUnsavedEdits, resetDraft };
