"""操作节点、临时工作目录和设置页测试夹具。"""

from __future__ import annotations

import sys
from collections.abc import Iterator
from contextlib import contextmanager
from copy import deepcopy
from functools import cache
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import yaml
from one_dragon.base.operation.operation import Operation
from one_dragon.utils import os_utils


def pytest_configure(config: pytest.Config) -> None:
    entry = str(Path(__file__).resolve().parents[1])
    if entry not in sys.path:
        sys.path.insert(0, entry)
        config.add_cleanup(lambda: sys.path.remove(entry))


@pytest.fixture(autouse=True)
def _radar_lifetime() -> Iterator[None]:
    """每个用例独占管理器，离开时在主线程完成 Qt 对象销毁。"""
    try:
        yield
    finally:
        module = sys.modules.get('bagel.radar.radar_manager')
        if module is not None and module._manager is not None:
            from PySide6.QtCore import QCoreApplication, QEvent
            from shiboken6 import isValid

            manager = module._manager
            module._manager = None
            manager.shutdown()
            manager.deleteLater()
            if QCoreApplication.instance() is not None:
                QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
                assert not isValid(manager)


@pytest.fixture(autouse=True)
def _skip_operation_round_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    """屏蔽 ``Operation._after_round_wait`` 的 ``time.sleep``，保留返回值与状态机逻辑。"""
    monkeypatch.setattr(Operation, '_after_round_wait', lambda self, wait=None, wait_round_time=None: None)


@contextmanager
def _work_dir(tmp_path: Path) -> Iterator[Path]:
    """隔离账号配置与插件数据，退出时还原主程序工作目录。"""
    original = os_utils.get_work_dir()
    os_utils.set_work_dir(tmp_path)
    try:
        yield tmp_path
    finally:
        os_utils.set_work_dir(original)


@pytest.fixture
def empty_work_dir(tmp_path: Path) -> Iterator[Path]:
    with _work_dir(tmp_path):
        yield tmp_path


@pytest.fixture(scope='session')
def map_layers(tmp_path_factory: pytest.TempPathFactory):
    """在空工作目录内真实加载底图一次。图层只读，各帧另建追踪器。"""
    from bagel.vision.map_locator import load_map_locators

    with _work_dir(tmp_path_factory.mktemp('maps')):
        return tuple(load_map_locators())


@pytest.fixture(scope='session')
def default_catalog(tmp_path_factory: pytest.TempPathFactory):
    """真实读取一次插件内置路线，使用单独的空数据目录，不接触玩家配置。"""
    from bagel.route.route_store import BagelRouteStore

    return BagelRouteStore(None, data_dir=tmp_path_factory.mktemp('defaults')).load_catalog()


@pytest.fixture
def readonly_routes(default_catalog, monkeypatch: pytest.MonkeyPatch) -> None:
    """每个用例独享一份默认路线快照。改变路线或读取错误的用例不可使用。"""
    from bagel.route.route_store import BagelRouteStore

    catalog = deepcopy(default_catalog)
    monkeypatch.setattr(BagelRouteStore, 'load_catalog', lambda self: catalog)


@pytest.fixture
def route_yaml(monkeypatch: pytest.MonkeyPatch) -> None:
    """仅在路线界面测试内按原文缓存解析。文件仍逐次读写，变化后立即重解析。"""
    from bagel.route import route_store

    parse = cache(yaml.safe_load)
    monkeypatch.setattr(route_store, 'yaml', SimpleNamespace(
        safe_load=lambda text: deepcopy(parse(text)),
        safe_dump=yaml.safe_dump,
        YAMLError=yaml.YAMLError,
    ))


@pytest.fixture
def controls_only(monkeypatch: pytest.MonkeyPatch) -> None:
    """非布局用例使用真实 Qt 控件和信号，省去样式表解析及第三方主题订阅。"""
    from PySide6.QtWidgets import QWidget
    from qfluentwidgets import FluentStyleSheet

    monkeypatch.setattr(FluentStyleSheet, 'apply', lambda *args, **kwargs: None)
    monkeypatch.setattr(QWidget, 'setStyleSheet', lambda self, style: None)


@pytest.fixture
def open_settings(empty_work_dir: Path):
    """每次构造独立的设置页，在当前用例内释放页面、绑定和定时器。"""
    from PySide6.QtCore import QAbstractAnimation, QEvent, QTimer
    from PySide6.QtWidgets import QApplication
    from shiboken6 import isValid

    from bagel.gui.setting_interface import BagelSettingInterface

    app = QApplication.instance() or QApplication(['bagel-test', '-platform', 'offscreen'])
    pages = []

    def create(config):
        ctx = Mock()
        ctx.run_context.get_config.return_value = config
        ctx.get_plugin_data_dir.return_value = empty_work_dir / 'bagel'
        page = BagelSettingInterface(ctx)
        pages.append(page)
        page.on_interface_shown()
        app.processEvents()  # 适配器先读取配置，再在下一轮事件中应用到控件。
        app.processEvents()
        return app, page

    try:
        yield create
    finally:
        for page in pages:
            if isValid(page):
                page.close()
                for animation in page.findChildren(QAbstractAnimation):
                    animation.stop()
                for timer in page.findChildren(QTimer):
                    timer.stop()
        # 适配器读取与布局更新分两轮排队，在控件仍有效时处理。
        app.processEvents()
        app.processEvents()
        for page in pages:
            if isValid(page):
                page.deleteLater()
        app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        assert not any(isValid(page) for page in pages)


@pytest.fixture(scope='session')
def screen_areas() -> dict[tuple[str, str], dict]:
    """读出全部画面定义，按 (画面, 区域) 索引。各用例只读。"""
    from bagel.defs import PLUGIN_DIR

    areas = {}
    for path in (PLUGIN_DIR / 'screen_info').glob('*.yml'):
        data = yaml.safe_load(path.read_text(encoding='utf-8'))
        for area in data['area_list']:
            areas[(data['screen_name'], area['area_name'])] = area
    return areas
