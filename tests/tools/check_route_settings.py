"""在独立事件循环中点击真实设置页和确认按钮。"""

import json
import sys
from copy import deepcopy
from pathlib import Path
from unittest.mock import Mock, patch

from one_dragon.utils import os_utils

from bagel.config import BagelConfig
from bagel.route.route_model import BagelRouteRef
from bagel.route.route_pack import export_pack, import_pack, preview_pack
from bagel.route.route_presets import PRIVATE_KEYS
from bagel.route.route_schema import digest
from bagel.route.route_store import BagelRouteStore


def check(work: Path, theme: str) -> None:
    os_utils.set_work_dir(work)
    from PySide6.QtCore import Qt, QTimer
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QFileDialog
    from qfluentwidgets import (
        BodyLabel,
        CaptionLabel,
        ComboBox,
        MessageBox,
        MessageBoxBase,
        Theme,
        setTheme,
    )

    from bagel.gui.route_settings import BuyConfirmation, PackDialog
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

        # route_settings.yml 损坏时路线包对话框仍能打开并提示，导出/预览可用。
        corrupt_store = BagelRouteStore(None, work / 'pack-corrupt')
        corrupt_store.settings_path.parent.mkdir(parents=True, exist_ok=True)
        corrupt_store.settings_path.write_text('active_routes: [', encoding='utf-8')
        exported = export_pack(
            corrupt_store,
            [BagelRouteRef('default', '录像店-默认')],
            pack_id='corrupt',
            name='损坏配置',
        )
        assert preview_pack(corrupt_store, exported)['active_error']
        pack_dialog = PackDialog(corrupt_store, page)
        assert pack_dialog.entries
        assert not any(check.isChecked() for check, _ in pack_dialog.entries)
        warnings = [label.text() for label in pack_dialog.findChildren(CaptionLabel)]
        assert any('无法读取已启用路线' in text for text in warnings)
        pack_dialog.close()
        pack_dialog.deleteLater()
        drain()

        # 覆盖已启用路线时服务端拒绝，Qt 预览不提供「覆盖自定义」选项。
        impact_store = BagelRouteStore(None, work / 'pack-impact').for_config(a)
        source = impact_store.load_route(BagelRouteRef('default', '录像店-默认'))
        custom = impact_store.copy_route(source.ref, '启用自定义路线')
        impact_store.set_active_route(custom.spawn_id, custom.ref)
        raw = export_pack(
            impact_store, [custom.ref], pack_id='impact', name='覆盖影响'
        )
        data = json.loads(raw)
        data['payload']['routes'][0]['points'][-1]['x'] = 500
        data['hash'] = digest(data['payload'])
        raw = json.dumps(data, ensure_ascii=False)
        pack_file = work / 'impact.bagelpack.json'
        pack_file.write_text(raw, encoding='utf-8')
        assert preview_pack(impact_store, raw)['affected_active']
        try:
            import_pack(impact_store, raw, conflict='overwrite')
        except ValueError as error:
            assert '启用' in str(error) and '另存副本' in str(error)
        else:
            raise AssertionError('覆盖已启用路线应被拒绝')
        impact_dialog = PackDialog(impact_store.for_config(b), page)
        seen = []
        details = []

        def fake_exec(box):
            combos = box.findChildren(ComboBox)
            if combos:
                details.append('\n'.join(label.text() for label in box.findChildren(BodyLabel)))
                seen.append(
                    [combos[0].itemText(i) for i in range(combos[0].count())]
                )
            return 0

        with (
            patch.object(
                QFileDialog,
                'getOpenFileName',
                return_value=(str(pack_file), ''),
            ),
            patch.object(MessageBoxBase, 'exec', fake_exec),
        ):
            impact_dialog._import()
            saved_settings = impact_store.settings_path.read_bytes()
            impact_store.settings_path.write_bytes(saved_settings + b'\nbad: [')
            impact_dialog._import()
            assert '损坏' in details[-1]
            impact_store.settings_path.write_bytes(saved_settings)
            for kind, existing_kind, reason in (
                ('route', 'chain', '路线名称「测试」与已有流程链重名，无法覆盖'),
                ('chain', 'route', '流程链名称「测试」与已有路线重名，无法覆盖'),
            ):
                preview = preview_pack(impact_store, raw)
                preview['affected_active'] = []
                preview['conflicts'] = [{
                    'name': '测试', 'existing_name': '测试', 'kind': kind,
                    'existing_kind': existing_kind, 'reason': reason,
                }]
                with patch('bagel.gui.route_settings.preview_pack', return_value=preview):
                    impact_dialog._import()
                assert reason in details[-1]
        assert seen == [['另存副本', '跳过']] * 4
        impact_dialog.close()
        impact_dialog.deleteLater()
        drain()
    finally:
        page.hide()
        page.close()


if __name__ == '__main__':
    check(Path(sys.argv[1]), sys.argv[2])
