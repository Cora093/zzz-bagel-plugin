"""在独立事件循环中点击真实设置页和确认按钮。"""

import sys
from copy import deepcopy
from pathlib import Path
from unittest.mock import Mock

from one_dragon.utils import os_utils

from bagel.config import BagelConfig
from bagel.route.route_model import BagelRouteRef
from bagel.route.route_presets import PRIVATE_KEYS


def check(work: Path, theme: str) -> None:
    os_utils.set_work_dir(work)
    from PySide6.QtCore import Qt, QTimer
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication
    from qfluentwidgets import MessageBox, Theme, setTheme

    from bagel.gui.route_settings import BuyConfirmation
    from bagel.gui.setting_interface import BagelSettingInterface

    a = BagelConfig(0, 'alpha')
    b = BagelConfig(1, 'alpha')
    a.mode, b.mode = 'rally', 'run'
    a.buy_keycard_limit = 33
    a.keycard_reserve = 4
    a.auto_buy_keycard = b.auto_buy_keycard = False
    app = QApplication(['bagel-test', '-platform', 'offscreen'])
    ctx = Mock()
    ctx.run_context.get_config.return_value = a
    ctx.get_plugin_data_dir.return_value = work / 'data'
    page = BagelSettingInterface(ctx)
    page.on_interface_shown()
    settings = page.route_settings
    selector = page.auto_buy_keycard

    def protected():
        return {key: (key in a.data, deepcopy(a.data.get(key))) for key in PRIVATE_KEYS}

    original = protected()

    def drain():
        for _ in range(4):
            app.processEvents()
        assert len(original) == 18 and protected() == original

    def bind(config):
        page.ctx.run_context.get_config.return_value = config
        page.init_config()
        drain()

    def choose(index):
        settings.combo.setCurrentIndex(index)
        drain()
        assert settings.combo.currentIndex() == index

    def confirm(action, trigger, dialog=MessageBox):
        seen = []

        def click():
            box = next(w for w in page.findChildren(dialog) if w.isVisible())
            seen.append(a.auto_buy_keycard)
            if action == 'switch':
                bind(b)
                box.yesButton.click()
            elif action == 'escape':
                QTest.keyClick(box, Qt.Key.Key_Escape)
            elif action == 'close':
                box.close()
            else:
                getattr(box, action).click()

        QTimer.singleShot(70, click)
        trigger()
        drain()
        assert seen == [False]

    try:
        setTheme(Theme[theme], save=False)
        page.resize(1350, 860)
        page.show()
        drain()
        free = settings.manager.snapshot()
        choose(1)
        saved = settings.manager.presets.path.read_bytes()
        bind(b)
        assert settings.combo.currentIndex() == 0
        settings.restore.click()
        assert b.mode == 'run'
        bind(a)
        assert settings.combo.currentIndex() == 1
        assert settings.manager.presets.path.read_bytes() == saved
        choose(4)
        for action in ['cancelButton', 'escape', 'close']:
            confirm(action, selector.items['buy'].click)
            assert not a.auto_buy_keycard and not selector.is_buy()
        confirm('switch', selector.items['buy'].click)
        assert not a.auto_buy_keycard and not b.auto_buy_keycard
        bind(a)
        confirm('yesButton', selector.items['buy'].click)
        assert a.auto_buy_keycard and selector.is_buy()
        bind(a)
        assert selector.is_buy()
        selector.items['end'].click()
        confirm('yesButton', lambda: choose(5), BuyConfirmation)
        assert a.auto_buy_keycard and selector.is_buy()
        choose(0)
        assert settings.manager.snapshot() == free
        store = settings.manager.store
        route = store.copy_route(BagelRouteRef('default', '录像店-默认'), '自由路线')
        settings.manager.set_enabled(route.ref, True)
        choose(1)
        store._route_path(route.ref).unlink()
        confirm('cancelButton', settings.restore.click)
        assert settings.manager.presets.load()['free_mode_snapshot']
        confirm('yesButton', settings.restore.click)
        assert settings.combo.currentIndex() == 0 and a.mode == 'rally'
        assert store.load_catalog().active_ref(route.spawn_id) is None
        path = settings.manager.presets.path
        path.write_bytes(b'presets: [')
        bind(a)
        assert page._page_stack.isEnabled() and page.blueprint_priority.isEnabled()
        assert not settings.isEnabled() and '损坏' in settings.description.text()
        assert path.read_bytes() == b'presets: ['
    finally:
        page.hide()
        page.close()


if __name__ == '__main__':
    check(Path(sys.argv[1]), sys.argv[2])
