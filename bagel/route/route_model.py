"""贝果路线与出生点的数据定义及文件格式转换。

本模块只描述数据，不读写磁盘、不依赖 Qt 或录制器。读写与校验规则在
``route_store``，出生点匹配在 ``spawn``。

- 出生点：入场时角色所在的固定位置，独立于路线首点登记。
- 路线：一串有序点位，顺序本身就是路线；每条路线绑定一个出生点。
- 路线来源：默认路线随程序发布、内容只读；自定义路线由用户新增、录制或复制。
- 开房卡路线分两段：入口段从出生点走到房间入口，绑定出生点；房间段从房间入口
  刷卡进门搜完容器，绑定房间、不绑定出生点。执行前按「入口段 + 房间段」拼成一条。
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime
from math import hypot
from typing import Any

from .route_schema import check_anchors, check_id, coordinate, envelope, fields

ROUTE_VERSION: int = 3
"""路线文件格式版本。v2 起路线必须绑定出生点，开关状态不再写进路线文件。"""

SOURCE_DEFAULT: str = 'default'
"""默认路线：随程序发布，内容只读。"""

SOURCE_CUSTOM: str = 'custom'
"""自定义路线：用户新增、录制或复制，可编辑。"""

SOURCES: tuple[str, ...] = (SOURCE_DEFAULT, SOURCE_CUSTOM)

BEACON: str = 'beacon'
"""途径点：纯路点，路过即可，不交互。"""

ELEVATOR: str = 'elevator'
"""电梯类型标识。进门后可能出楼层选项，也可能不出。"""

ELEVATOR_EXIT_FORWARD: str = 'forward'
ELEVATOR_EXIT_BACKWARD: str = 'backward'
"""电梯出来时朝哪个方向走。"""

KEYCARD_DOOR: str = 'keycard_door'
"""房卡门：要刷门禁卡（长按 F）才开的门。

和普通门分开：只有这类点识别刷卡提示并长按刷卡；其它点遇到刷卡提示一律忽略，
免得跑刀路线零携带经过刷卡处时读到「0/1」把任务停掉。
"""

POINT_KINDS: dict[str, tuple[str, str]] = {
    '1': (BEACON, '途径点'),
    '2': ('electronic_safe', '电子保险箱'),
    '3': ('mechanical_safe', '机械保险箱'),
    '4': ('box', '普通箱柜'),
    '5': ('door', '门'),
    '6': (ELEVATOR, '电梯'),
    '7': (KEYCARD_DOOR, '房卡门'),
}
"""打点键到（类型标识, 中文名）的映射。"""

BOX_CATEGORIES: dict[str, str] = {
    'cardboard_box': '纸箱',
    'crate': '板条箱',
    'trash_can': '垃圾桶',
    'medical_station': '医疗站',
    'suitcase': '行李箱',
    'handbag': '提包',
    'cabinet': '单斗柜',
    'briefcase': '公文包',
    'weapon_box': '武备箱',
    'toolbox': '工具箱',
    'file_cabinet': '文件柜',
    'locker': '储物柜',
}
"""普通箱子的具体容器类别，在路线内容里标注这里是什么容器。

这几种容器的搜索面板、格子和「全部拾取」按钮位置都一样，执行时走法与普通箱子
相同。唯一的例外是低出货跳过：打开开关时，公文包按 `LOW_YIELD_SKIP_MAX` 判断。
"""

ELECTRONIC_SAFE_CATEGORIES: dict[str, str] = {
    'electronic_safe_optional': '电子保险箱（概率出现）',
}
"""电子保险箱的具体容器类别。

与电子保险箱使用相同的提示识别与光圈解锁流程；概率出现的点在未刷出时
减少位置重试并直接跳过，避免在空位反复尝试导致卡死。
"""

SAFE_CATEGORIES: dict[str, str] = {
    'mechanical_safe_optional': '机械保险箱（概率出现）',
    'data_chassis': '数据机箱',
}
"""机械保险箱的具体容器类别，在路线内容里标注这里是什么容器。

这些容器和机械保险箱一样长按 F 打开，执行时走法相同。打开低出货跳过
开关时，按 `LOW_YIELD_SKIP_MAX` 登记的上限判断，与机械保险箱相同。
"""

OPTIONAL_CONTAINER_KINDS: frozenset[str] = frozenset(
    {'electronic_safe_optional', 'mechanical_safe_optional'},
)
"""概率出现的容器点类型：本局可能未刷新，靠近时减少位置重试并在未出现时跳过。"""

CONTAINER_KINDS: frozenset[str] = frozenset(
    {
        'electronic_safe',
        'mechanical_safe',
        'box',
        *ELECTRONIC_SAFE_CATEGORIES,
        *BOX_CATEGORIES,
        *SAFE_CATEGORIES,
    },
)
"""会打开搜查面板的容器类点类型。"""

KIND_LABELS: dict[str, str] = dict(POINT_KINDS.values())
KIND_LABELS.update(ELECTRONIC_SAFE_CATEGORIES)
KIND_LABELS.update(BOX_CATEGORIES)
KIND_LABELS.update(SAFE_CATEGORIES)
"""类型标识到中文名，供界面与网页显示；具体容器类别也在这里。"""


def interaction_kind(kind: str) -> str:
    """路线点类型对应的交互类型：具体容器类别归到所属的电子保险箱、机械保险箱或普通箱子。

    Args:
        kind: 路线点类型标识。

    Returns:
        执行时按哪种容器交互；不是具体类别时原样返回。
    """
    if kind in ELECTRONIC_SAFE_CATEGORIES:
        return 'electronic_safe'
    if kind in BOX_CATEGORIES:
        return 'box'
    if kind in SAFE_CATEGORIES:
        return 'mechanical_safe'
    return kind


KIND_COLORS: dict[str, str] = {
    BEACON: '#2233b4',
    'electronic_safe': '#d97400',
    **dict.fromkeys(ELECTRONIC_SAFE_CATEGORIES, '#d97400'),
    'mechanical_safe': '#8b3fc4',
    **dict.fromkeys(SAFE_CATEGORIES, '#8b3fc4'),
    'box': '#1f8a4c',
    **dict.fromkeys(BOX_CATEGORIES, '#1f8a4c'),
    'door': '#238495',
    ELEVATOR: '#bc2f5e',
    KEYCARD_DOOR: '#518a10',
}
"""类型标识到标注色，与网页画点用的颜色是同一套。

电子=橙、机械=紫、普通箱=绿是语义色，其余四类按色相环拉开，
任意两类的色相至少差 41 度，肉眼可辨。房卡门取黄绿（约 88 度），
落在电子橙（约 32 度）与普通箱绿（约 145 度）之间。普通箱子的具体类别
沿用普通箱的绿色：执行上没有区别，不需要另配颜色。
"""

POINT_MIN_DISTANCE: float = 8.0
"""同类型点与上一个点的最小间距；原地重复按不产生新点。"""

COORDINATE_LIMIT: float = 4000.0
"""点坐标的绝对值上限，防止网页或损坏文件传来离谱数值把路线写坏。"""

ROUTE_NAME_LIMIT: int = 40
"""路线显示名称的最大字符数。"""

SEGMENT_ENTRY: str = 'entry'
"""开房卡入口段：出生点 → 房间入口，绑定出生点。"""

SEGMENT_ROOM: str = 'room'
"""开房卡房间段：房间入口 → 刷卡进门 → 搜完容器，绑定房间，不绑定出生点。"""

SEGMENT_LABELS: dict[str, str] = {SEGMENT_ENTRY: '入口段', SEGMENT_ROOM: '房间段'}
"""段类型到中文名。"""


def now_iso() -> str:
    """当前本地时间的 ISO 文本，精确到秒。"""
    return datetime.now().astimezone().isoformat(timespec='seconds')


def map_id_of(layer: str) -> str:
    """完整分层名中的地图标识，如 ``雅努斯幻境/Custom`` → ``雅努斯幻境``。"""
    return layer.split('/')[0]


@dataclass(frozen=True)
class BagelRoutePoint:
    """一个打点：全局坐标、所在分层与类型。

    点按打点顺序排列，顺序本身就是路线，不需要额外的连线数据。
    电梯点额外带两项进出电梯的参数。
    """

    x: float
    y: float
    layer: str
    kind: str
    elevator_option: str = ''
    """电梯要选的楼层文字，如「负二层站台」；空表示不选（直接进门）。"""
    elevator_exit: str = ELEVATOR_EXIT_FORWARD
    """出电梯往哪个方向走：forward 前进、backward 后退。"""

    note: str = ''
    extensions: dict = field(default_factory=dict)
    transfer: dict = field(default_factory=dict)

    def topology(self) -> dict:
        """沿用旧点位的统计指纹，排除备注和扩展。"""
        data = {
            'x': round(self.x),
            'y': round(self.y),
            'layer': self.layer,
            'kind': self.kind,
        }
        if self.kind == ELEVATOR:
            data.update(
                elevator_option=self.elevator_option, elevator_exit=self.elevator_exit
            )
        if self.transfer:
            data['transfer'] = self.transfer
        return data

    def to_editor(self) -> dict:
        data = self.topology()
        if self.note:
            data['note'] = self.note
        if self.extensions:
            data['extensions'] = self.extensions
        return data

    def to_dict(self) -> dict:
        kind = self.kind
        params = {}
        if kind in BOX_CATEGORIES:
            params = {'category': kind}
            kind = 'box'
        elif kind in (ELEVATOR, 'transfer'):
            kind = 'transfer'
            params = {
                'type': 'elevator',
                'target_label': self.elevator_option,
                'exit_direction': self.elevator_exit,
                'dest_layer': None,
                'dest_hint': None,
                'extra': {},
                **self.transfer,
            }
        return {
            'x': self.x,
            'y': self.y,
            'layer': self.layer,
            'kind': kind,
            'params': params,
            'note': self.note,
            'extensions': self.extensions,
        }

    @classmethod
    def from_dict(cls, item: Any, *, v3: bool = False) -> BagelRoutePoint:
        if not isinstance(item, dict):
            raise ValueError('点位不是对象')
        if v3:
            fields(item, {'x', 'y', 'kind', 'layer', 'note', 'extensions'}, {'params'})
        x, y = coordinate(item.get('x')), coordinate(item.get('y'))
        layer, kind = item.get('layer'), item.get('kind')
        if not isinstance(layer, str) or '/' not in layer or not isinstance(kind, str):
            raise ValueError('点位分层或类型无效')
        if kind == 'action':
            raise ValueError('尚不支持 action 点')
        note, extensions = item.get('note', ''), item.get('extensions', {})
        if not isinstance(note, str) or not isinstance(extensions, dict):
            raise ValueError('点位备注或扩展无效')
        params = item.get('params', {})
        option, direction, transfer = '', 'forward', {}
        if not v3 and kind == ELEVATOR:
            params = {
                'type': 'elevator',
                'target_label': item.get('elevator_option', ''),
                'exit_direction': item.get('elevator_exit', 'forward'),
                'dest_layer': None,
                'dest_hint': None,
                'extra': {},
                **item.get('transfer', {}),
            }
            kind = 'transfer'
        if kind == 'transfer':
            fields(
                params,
                {
                    'type',
                    'target_label',
                    'exit_direction',
                    'dest_layer',
                    'dest_hint',
                    'extra',
                },
            )
            option, direction = params['target_label'], params['exit_direction']
            dest, hint = params['dest_layer'], params['dest_hint']
            if (
                params['type'] not in ('elevator', 'metro')
                or not isinstance(option, str)
                or direction not in ('forward', 'backward')
            ):
                raise ValueError('传送类型、目标或出站方向无效')
            if not isinstance(params['extra'], dict) or (
                dest is not None and (not isinstance(dest, str) or '/' not in dest)
            ):
                raise ValueError('传送目标分层或扩展无效')
            if hint is not None:
                fields(hint, {'x', 'y', 'radius'})
                coordinate(hint['x'])
                coordinate(hint['y'])
                if coordinate(hint['radius']) <= 0:
                    raise ValueError('传送半径无效')
            if params['type'] == 'elevator':
                kind = ELEVATOR
            else:
                transfer['type'] = 'metro'
            if dest or hint or params['extra']:
                transfer.update(dest_layer=dest, dest_hint=hint, extra=params['extra'])
        elif kind == 'box':
            fields(params, set(), {'category'})
            category = params.get(
                'category', item.get('box_category') if not v3 else None
            )
            if category is not None:
                if not isinstance(category, str) or category not in BOX_CATEGORIES:
                    raise ValueError('容器类别无效')
                kind = category
        else:
            fields(params, set())
            if kind not in KIND_LABELS or (
                v3 and (kind == ELEVATOR or kind in BOX_CATEGORIES)
            ):
                raise ValueError(f'不支持的点的类型：{kind}')
        return cls(x, y, layer, kind, option, direction, note, extensions, transfer)


@dataclass(frozen=True)
class BagelSpawnPoint:
    """一个已登记的出生点。

    出生点独立于路线首点：移动路线首点不改变出生点位置。
    """

    spawn_id: str
    """稳定标识，路线和开启选择都用它引用出生点。"""
    name: str
    """显示名称。"""
    layer: str
    """完整分层名，如 ``雅努斯幻境/Custom``。"""
    x: float
    y: float
    """全局坐标。"""
    radius: float
    """识别半径（地图像素）：定位结果与出生点坐标的距离不超过它才算命中。"""
    initial_route: str | None = None
    """首次安装时默认开启的默认路线标识；None 表示首次安装时不开启任何路线。"""
    difficulties: tuple[str, ...] = ()
    """会出现该出生点的难度；空表示各难度都会出现。"""
    rally_only: bool = False
    """是否只在拉力调查模式出现；普通模式不参与出生点识别与统计。"""

    @property
    def map_id(self) -> str:
        """出生点所在地图。"""
        return map_id_of(self.layer)

    def distance_to(self, x: float, y: float) -> float:
        """与某个全局坐标的距离。"""
        return hypot(self.x - x, self.y - y)

    def appears_in(self, difficulty: str | None, *, rally: bool = False) -> bool:
        """该难度下是否会出现这个出生点；难度未知时一律算出现。"""
        if self.rally_only and not rally:
            return False
        return (
            difficulty is None
            or not self.difficulties
            or difficulty in self.difficulties
        )

    def to_json(self) -> dict[str, Any]:
        """网页使用的出生点数据。"""
        return {
            'spawn_id': self.spawn_id,
            'name': self.name,
            'layer': self.layer,
            'map_id': self.map_id,
            'x': round(self.x),
            'y': round(self.y),
            'radius': self.radius,
            'rally_only': self.rally_only,
        }


@dataclass(frozen=True)
class BagelKeycardRoom:
    """一个已登记的开房卡房间。

    房间入口是入口段与房间段的接缝：入口段末点、房间段首点都要落在入口附近。
    入口取在房卡门外一小段的途径点上，不取房卡门本身，让刷卡点留在房间段里。
    """

    room_id: str
    """稳定标识，路线文件与开启选择都用它引用房间。"""
    name: str
    """显示名称，与游戏刷卡提示的房间名一致，如「风蚀公路汽车旅馆二层」。"""
    layer: str
    """房间入口所在完整分层。"""
    x: float
    y: float
    """房间入口的全局坐标。"""
    radius: float
    """接缝半径（地图像素）：入口段末点、房间段首点与入口的距离不超过它才算接上。
    单独试跑房间段时，角色也要站在入口这个半径内。"""
    initial_room_route: str | None = None
    """新装或升级后尚未配置的房间自动开启的默认房间段；None 表示不开启。"""
    initial_entry_routes: dict[str, str] = field(default_factory=dict)
    """随默认房间段自动开启的入口段：出生点标识 → 路线标识。"""

    @property
    def map_id(self) -> str:
        """房间所在地图。"""
        return map_id_of(self.layer)

    def distance_to(self, x: float, y: float) -> float:
        """与某个全局坐标的距离。"""
        return hypot(self.x - x, self.y - y)

    def as_spawn(self) -> BagelSpawnPoint:
        """把房间入口当作出生点，供单独试跑和录制房间段时锚定起点。"""
        return BagelSpawnPoint(
            spawn_id=room_anchor_id(self.room_id),
            name=f'{self.name}入口',
            layer=self.layer,
            x=self.x,
            y=self.y,
            radius=self.radius,
        )

    def to_json(self) -> dict[str, Any]:
        """网页使用的房间数据。"""
        return {
            'room_id': self.room_id,
            'name': self.name,
            'layer': self.layer,
            'map_id': self.map_id,
            'x': round(self.x),
            'y': round(self.y),
            'radius': self.radius,
        }


def room_anchor_id(room_id: str) -> str:
    """房间入口当作出生点时使用的标识；与真实出生点标识不会重名。"""
    return f'keycard_room:{room_id}'


@dataclass(frozen=True)
class BagelKeycardTag:
    """开房卡路线的段标记，写在路线文件的 ``keycard`` 字段。"""

    room_id: str
    """所属房间。"""
    segment: str
    """段类型：``SEGMENT_ENTRY`` 或 ``SEGMENT_ROOM``。"""

    def to_json(self) -> dict[str, str]:
        """写入文件或推给网页的形式。"""
        return {'room': self.room_id, 'segment': self.segment}

    @classmethod
    def from_json(cls, data: Any) -> BagelKeycardTag:
        """从文件或网页还原段标记。

        Raises:
            ValueError: 字段缺失或段类型不支持。
        """
        if not isinstance(data, dict):
            raise ValueError('开房卡段标记不是对象')
        room_id = str(data.get('room', '')).strip()
        segment = str(data.get('segment', ''))
        if not room_id:
            raise ValueError('开房卡段标记缺少房间')
        if segment not in SEGMENT_LABELS:
            raise ValueError(f'不支持的开房卡段类型：{segment}')
        return cls(room_id, segment)

    @property
    def label(self) -> str:
        """段类型中文名。"""
        return SEGMENT_LABELS[self.segment]


@dataclass(frozen=True)
class BagelRouteRef:
    """对一条路线的引用：来源加路线标识。

    默认与自定义路线分开存放，同一个标识只在各自来源内唯一，所以引用必须带来源。
    """

    source: str
    route_id: str
    kind: str = 'route'

    def to_dict(self) -> dict[str, str]:
        return {'kind': self.kind, 'source': self.source, 'id': self.route_id}

    @classmethod
    def from_dict(cls, data: dict) -> BagelRouteRef:
        fields(data, {'kind', 'source', 'id'})
        if data['kind'] not in ('route', 'chain') or data['source'] not in SOURCES:
            raise ValueError('引用类型或来源无效')
        default_route = data['source'] == SOURCE_DEFAULT and data['kind'] == 'route'
        return cls(
            data['source'],
            check_id(data['id'], default_route=default_route),
            data['kind'],
        )

    def to_json(self) -> dict[str, str]:
        """写入配置或推给网页的形式。"""
        if self.kind == 'chain':
            return self.to_dict()
        return {'source': self.source, 'route_id': self.route_id}

    @classmethod
    def from_json(cls, data: Any) -> BagelRouteRef:
        """从配置或网页还原引用。

        Raises:
            ValueError: 来源不支持或标识为空。
        """
        if not isinstance(data, dict):
            raise ValueError('路线引用不是对象')
        if 'kind' in data or 'id' in data:
            return cls.from_dict(data)
        source = str(data.get('source', ''))
        route_id = str(data.get('route_id', '')).strip()
        if source not in SOURCES:
            raise ValueError(f'不支持的路线来源：{source}')
        if not route_id:
            raise ValueError('路线引用缺少标识')
        return cls(source, route_id)

    def __str__(self) -> str:
        return f'{self.source}:{self.route_id}'


@dataclass(init=False)
class BagelRoute:
    """路线只存一对锚点，旧执行器和网页从锚点取得出生点和房间。"""

    route_id: str
    name: str
    source: str
    points: list[BagelRoutePoint]
    mode: str
    role: str
    anchors: dict
    meta: dict
    extensions: dict
    requires: list[str]
    _map_id: str
    ref_kind: str = 'route'
    chain_room: BagelRoute | None = None
    """完整房卡链自带的房间段，仅供运行时解析槽位。"""

    def __init__(
        self,
        route_id: str,
        name: str,
        spawn_id: str = '',
        source: str = SOURCE_CUSTOM,
        started_at: str | None = None,
        ended_at: str | None = None,
        points: list[BagelRoutePoint] | None = None,
        keycard: BagelKeycardTag | None = None,
        *,
        map_id: str = '',
        mode: str = 'run',
        role: str = 'standalone',
        anchors: dict | None = None,
        meta: dict | None = None,
        extensions: dict | None = None,
        requires: list[str] | None = None,
    ):
        self.route_id, self.name, self.source = route_id, name, source
        self.points = points or []
        self._map_id = map_id
        self.meta = (
            meta if meta is not None else {'created_at': started_at or now_iso()}
        )
        if ended_at:
            self.ended_at = ended_at
        self.extensions = extensions or {}
        self.requires = requires or []
        self.mode, self.role = mode, role
        self.anchors = (
            anchors
            if anchors is not None
            else {'start': f'spawn:{spawn_id}', 'end': None}
        )
        if keycard:
            self.mode, self.role = 'keycard', keycard.segment
            self.anchors['start' if self.role == SEGMENT_ROOM else 'end'] = (
                room_anchor_id(keycard.room_id)
            )

    @property
    def started_at(self) -> str:
        return self.meta.get('created_at', '')

    @property
    def ended_at(self) -> str | None:
        return self.meta.get('updated_at')

    @ended_at.setter
    def ended_at(self, value: str) -> None:
        self.meta['updated_at'] = value

    @property
    def spawn_id(self) -> str:
        start = self.anchors['start'] or ''
        return start.removeprefix('spawn:') if start.startswith('spawn:') else ''

    @property
    def keycard(self) -> BagelKeycardTag | None:
        if self.mode == 'keycard' and self.role in SEGMENT_LABELS:
            anchor = self.anchors['start' if self.role == SEGMENT_ROOM else 'end'] or ''
            if anchor.startswith('keycard_room:'):
                return BagelKeycardTag(anchor.removeprefix('keycard_room:'), self.role)
        return None

    @property
    def is_room_segment(self) -> bool:
        """是否为开房卡房间段。"""
        return self.keycard is not None and self.keycard.segment == SEGMENT_ROOM

    @property
    def is_entry_segment(self) -> bool:
        """是否为开房卡入口段。"""
        return self.keycard is not None and self.keycard.segment == SEGMENT_ENTRY

    @property
    def ref(self) -> BagelRouteRef:
        """指向本路线的引用。"""
        return BagelRouteRef(self.source, self.route_id, self.ref_kind)

    @property
    def map_id(self) -> str:
        """路线首点所在地图；没有点时为空串。"""
        return self._map_id or (map_id_of(self.points[0].layer) if self.points else '')

    def append_point(self, point: BagelRoutePoint) -> bool:
        """追加一个点；同类型且与上一个点太近时忽略。

        Args:
            point: 待追加的点。

        Returns:
            真正加入时返回 True。
        """
        if self.points:
            last = self.points[-1]
            if (
                last.kind == point.kind
                and last.layer == point.layer
                and hypot(last.x - point.x, last.y - point.y) < POINT_MIN_DISTANCE
            ):
                return False
        self.points.append(point)
        return True

    def pop_point(self) -> BagelRoutePoint | None:
        """删掉最后一个点，没有点时返回 None。"""
        if not self.points:
            return None
        return self.points.pop()

    def copy(self) -> BagelRoute:
        """生成独立副本，点位列表不与原路线共享。"""
        return deepcopy(self)

    def to_dict(self) -> dict[str, Any]:
        return {
            'schema_version': ROUTE_VERSION,
            'id': self.route_id,
            'name': self.name,
            'requires': self.requires,
            'meta': self.meta,
            'extensions': self.extensions,
            'map_id': self.map_id,
            'mode': self.mode,
            'role': self.role,
            'anchors': self.anchors,
            'points': [point.to_dict() for point in self.points],
        }

    def to_json(self, active: bool) -> dict[str, Any]:
        """网页使用的路线数据。

        Args:
            active: 是否为所绑定出生点当前开启的路线。
        """
        return {
            'source': self.source,
            'route_id': self.route_id,
            'ref': self.ref.to_dict(),
            'map_id': self.map_id,
            'mode': self.mode,
            'role': self.role,
            'anchors': self.anchors,
            'name': self.name,
            'spawn_id': self.spawn_id,
            'keycard': None if self.keycard is None else self.keycard.to_json(),
            'active': active,
            'points': [point.to_editor() for point in self.points],
        }

    @classmethod
    def from_dict(cls, data: Any, source: str) -> BagelRoute:
        if not isinstance(data, dict):
            raise ValueError('路线文件不是对象')
        legacy = 'schema_version' not in data
        if legacy:
            data = migrate_v2_to_v3(data)
        envelope(
            data,
            ROUTE_VERSION,
            {'map_id', 'mode', 'role', 'anchors', 'points'},
            default_route=source == SOURCE_DEFAULT,
        )
        check_anchors(data['anchors'])
        role, mode = data['role'], data['mode']
        if role not in ('standalone', 'entry', 'room', 'segment') or mode not in (
            'run',
            'keycard',
        ):
            raise ValueError('路线角色或模式无效')
        if not isinstance(data['points'], list) or not data['points']:
            raise ValueError('路线没有点')
        route = cls(
            data['id'],
            data['name'] if legacy else validate_route_name(data['name']),
            source=source,
            points=[
                BagelRoutePoint.from_dict(point, v3=True) for point in data['points']
            ],
            map_id=check_id(data['map_id']),
            mode=mode,
            role=role,
            anchors=data['anchors'],
            meta=data.get('meta', {}),
            requires=data.get('requires'),
            extensions=data.get('extensions'),
        )
        if role in ('entry', 'standalone') and not route.spawn_id and not (
            (route.anchors['start'] or '').startswith('anchor:')
        ):
            raise ValueError('路线缺少出生点')
        if role == 'room' and not route.keycard:
            raise ValueError('房间段必须绑定开房卡房间')
        if mode == 'run' and any(
            (anchor or '').startswith('keycard_room:')
            for anchor in route.anchors.values()
        ):
            raise ValueError('跑刀路线不能绑定房卡房间')
        problem = check_run_points(route)
        if problem:
            raise ValueError(problem)
        return route


def migrate_v2_to_v3(raw_dict: dict) -> dict:
    """只转换内存副本。缺失的时间戳保持缺失，重复转换结果一致。"""
    data = deepcopy(raw_dict)
    if data.get('version') != 2 or 'schema_version' in data:
        raise ValueError('不支持的路线文件版本')
    points = data.get('points')
    if not isinstance(points, list) or not points:
        raise ValueError('路线没有点')
    tag = (
        BagelKeycardTag.from_json(data['keycard'])
        if data.get('keycard') is not None
        else None
    )
    spawn_id = data.get('spawn_id') or ''
    if tag and tag.segment == SEGMENT_ROOM:
        if spawn_id:
            raise ValueError('开房卡房间段不能绑定出生点')
    else:
        check_id(spawn_id)
    meta = data.get('meta', {})
    if not isinstance(meta, dict):
        raise ValueError('旧路线 meta 必须为对象')
    for old, new in [('started_at', 'created_at'), ('ended_at', 'updated_at')]:
        if data.get(old):
            meta[new] = data[old]
    route = BagelRoute(
        data.get('route_id'),
        data.get('name'),
        spawn_id,
        keycard=tag,
        points=[BagelRoutePoint.from_dict(point) for point in points],
        meta=meta,
        extensions=data.get('extensions'),
        requires=data.get('requires'),
    )
    return route.to_dict()


def validate_route_name(name: str) -> str:
    """校验路线显示名称并去掉首尾空白。

    Raises:
        ValueError: 名称不是字符串、为空或过长。
    """
    if not isinstance(name, str):
        raise ValueError('路线名称必须为字符串')
    name = name.strip()
    if not name:
        raise ValueError('路线名称不能为空')
    if len(name) > ROUTE_NAME_LIMIT:
        raise ValueError(f'路线名称不能超过 {ROUTE_NAME_LIMIT} 个字符')
    return name


def check_route_map(route: BagelRoute, map_id: str) -> str | None:
    """路线可以跨层，所有点都必须在绑定的地图上。读取旧路线时不做此检查，以便修正。"""
    for index, point in enumerate(route.points, start=1):
        if map_id_of(point.layer) != map_id:
            return f'第 {index} 点分层 {point.layer} 不在路线地图 {map_id} 上'
    return None


def check_route_start(route: BagelRoute, spawn: BagelSpawnPoint) -> str | None:
    """检查路线能否从出生点开始执行，且全程在同一张地图上。

    首点必须是途径点，与出生点在同一完整分层，且位于出生点识别半径内。

    Args:
        route: 待检查的路线。
        spawn: 路线绑定的出生点。

    Returns:
        不满足时返回原因；满足时返回 None。
    """
    if not route.points:
        return '路线没有点'
    first = route.points[0]
    if first.kind != BEACON:
        return f'首点必须是途径点，当前是{KIND_LABELS.get(first.kind, first.kind)}'
    if first.layer != spawn.layer:
        return f'首点分层 {first.layer} 与{spawn.name}分层 {spawn.layer} 不一致'
    distance = spawn.distance_to(first.x, first.y)
    if distance > spawn.radius:
        return f'首点距{spawn.name} {distance:.0f}px，超出识别半径 {spawn.radius:.0f}px'
    return check_route_map(route, spawn.map_id)


def check_run_points(route: BagelRoute) -> str | None:
    """检查跑刀路线的点类型：不允许房卡门点。

    房卡门点会识别刷卡提示，零携带时读到持卡计数 0 就按没带卡停止任务；
    刷卡只属于开房卡的房间段。

    Returns:
        不满足时返回原因；满足或不是跑刀路线时返回 None。
    """
    if (
        route.role != SEGMENT_ROOM
        and route.chain_room is None
        and any(point.kind == KEYCARD_DOOR for point in route.points)
    ):
        return '跑刀路线里不能有房卡门点，刷卡只放在开房卡的房间段'
    return None


def check_room_segment(route: BagelRoute, room: BagelKeycardRoom) -> str | None:
    """检查房间段能否接在房间入口之后执行。

    首点必须是途径点、与入口同层且在接缝半径内；段内必须有房卡门点，否则进不了房间。

    Returns:
        不满足时返回原因；满足时返回 None。
    """
    problem = check_route_start(route, room.as_spawn())
    if problem is not None:
        return problem
    if not any(point.kind == KEYCARD_DOOR for point in route.points):
        return '房间段里没有房卡门点'
    return None


def check_entry_segment(route: BagelRoute, room: BagelKeycardRoom) -> str | None:
    """检查入口段的末点能否接上房间入口。

    入口段不允许出现房卡门点：刷卡属于房间段，免得同一扇门刷两次。

    Returns:
        不满足时返回原因；满足时返回 None。
    """
    if not route.points:
        return '入口段没有点'
    if any(point.kind == KEYCARD_DOOR for point in route.points):
        return '入口段里不能有房卡门点，刷卡放在房间段'
    last = route.points[-1]
    if last.layer != room.layer:
        return f'入口段末点分层 {last.layer} 与房间入口分层 {room.layer} 不一致'
    distance = room.distance_to(last.x, last.y)
    if distance > room.radius:
        return (
            f'入口段末点距房间入口 {distance:.0f}px，超出接缝半径 {room.radius:.0f}px'
        )
    return None


def join_keycard_route(entry: BagelRoute, room_route: BagelRoute) -> BagelRoute:
    """把入口段和房间段拼成一条可执行路线。

    拼出的路线只在内存里使用，不写盘。标识与名称由两段组合，日志与统计据此区分组合。
    只有两段都是默认路线时，拼出的路线才算默认来源。

    Args:
        entry: 入口段，提供出生点绑定。
        room_route: 房间段。

    Returns:
        新路线，点位依次为入口段全部点、房间段全部点。入口段末点与房间段首点
        完全相同（同一个入口途径点）时只保留一个。
    """
    room_points = list(room_route.points)
    if entry.points and room_points and entry.points[-1] == room_points[0]:
        room_points = room_points[1:]
    both_default = entry.source == room_route.source == SOURCE_DEFAULT
    return BagelRoute(
        route_id=f'{entry.route_id}+{room_route.route_id}',
        name=f'{entry.name} + {room_route.name}',
        mode='keycard',
        spawn_id=entry.spawn_id,
        source=SOURCE_DEFAULT if both_default else SOURCE_CUSTOM,
        started_at=entry.started_at,
        ended_at=entry.ended_at,
        points=list(entry.points) + room_points,
    )
