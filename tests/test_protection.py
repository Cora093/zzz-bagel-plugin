from pathlib import Path
from unittest.mock import Mock

import cv2
import numpy as np
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QLineEdit,
    QListWidget,
    QMessageBox,
    QPushButton,
)

from bagel.gui.protection_dialog import manage_icons
from bagel.operation.clean import BagelCleanWarehouse
from bagel.operation.settle import BagelSettleWarehouse
from bagel.vision.name_guard import (
    catalog,
    check_preview,
    filter_named,
    load_names,
    permitted,
    save_names,
)
from bagel.vision.protection import protection_dir
from bagel.vision.sale_preview import PREVIEW_CENTERS, PlannedSaleSlot
from bagel.vision.slots import WAREHOUSE_SAFE_CENTERS


def frame(name):
    path = Path(__file__).parent / 'fixtures' / 'sale' / f'{name}.png'
    screen = np.zeros((1080, 1920, 3), np.uint8)
    screen[837:957, 217:317] = cv2.imdecode(np.frombuffer(path.read_bytes(), np.uint8), 1)
    return screen


def test_manage_and_match(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    ctx = Mock()
    monkeypatch.setattr(QMessageBox, 'question', lambda *_: QMessageBox.StandardButton.Yes)

    def exercise(dialog):
        def click(text):
            next(b for b in dialog.findChildren(QPushButton) if b.text() == text).click()
            app.processEvents()
        search = dialog.findChild(QLineEdit)
        search.setText('不存在的名称')
        search.returnPressed.emit()
        assert not load_names(ctx)
        search.setText('诡异药粉')
        search.returnPressed.emit()
        assert load_names(ctx) == {'诡异药粉'}
        op = BagelCleanWarehouse(ctx, ('筛选-贵重物品', '筛选-A'))
        assert op.open_sell().is_fail and op.confirm_sale_dialog().is_fail
        dialog.findChildren(QListWidget)[1].setCurrentRow(0)
        click('移除选中项')
        assert not load_names(ctx)

    monkeypatch.setattr(QDialog, 'exec', exercise)
    manage_icons(ctx, None)


def test_protected_sale(monkeypatch):
    from bagel.operation import settle


    ctx = Mock()
    op = BagelSettleWarehouse(ctx, True)
    op.last_screenshot = cv2.cvtColor(frame('yellow_4'), cv2.COLOR_BGR2RGB)
    monkeypatch.setattr(op, '_warehouse_ready', lambda: True)
    monkeypatch.setattr(op, '_settle_notice', lambda: None)
    slot = PlannedSaleSlot(0, WAREHOUSE_SAFE_CENTERS[0], 'A', '材料')
    monkeypatch.setattr(settle, 'plan_safe_sale', lambda *_: ((0,), (slot,)))
    sale = Mock()
    monkeypatch.setattr(settle, 'BagelSellSafeItems', sale)
    folder = protection_dir(ctx)
    folder.mkdir()
    path = folder / '图标.png'
    path.write_bytes(cv2.imencode('.png', frame('yellow_2')[871:923, 241:293])[1].tobytes())
    assert op.sell_new_items().is_success
    path.write_bytes(b'')
    assert op.sell_new_items().is_fail
    assert BagelCleanWarehouse(ctx, ('筛选-贵重物品', '筛选-A')).open_sell().is_fail
    sale.assert_not_called()


def test_names_both_rows_and_preview():
    ctx = Mock()
    save_names(ctx, {'诡异药粉'})
    screen = frame('yellow_4')
    screen[170:290, 217:317] = frame('silver_2')[837:957, 217:317]
    from bagel.vision.sale_preview import SALE_CENTERS
    plan = tuple(PlannedSaleSlot(i, SALE_CENTERS[i], 'A', '材料') for i in (0, 5))
    rgb = cv2.cvtColor(screen, cv2.COLOR_BGR2RGB)
    result = filter_named(rgb, plan, load_names(ctx))
    assert [slot.index for slot in result] == [5]
    assert [s.index for s in filter_named(rgb, plan, {'辉岭石晶'})] == [0]
    assert not filter_named(rgb, plan, {'辉岭石晶', '诡异药粉'})
    x, y = PREVIEW_CENTERS[0].tuple()
    for name, expected in [('silver_preview', True), ('yellow_preview', False)]:
        path = Path(__file__).parent / 'fixtures' / 'sale' / f'{name}.png'
        preview = np.zeros_like(rgb)
        preview[y-65:y+65, x-57:x+57] = cv2.imdecode(np.frombuffer(path.read_bytes(), np.uint8), 1)[:, :, ::-1]
        assert check_preview(ctx, preview, result) == expected
    assert not filter_named(np.zeros_like(rgb), plan, load_names(ctx))
    assert not filter_named(cv2.cvtColor(frame('animated'), cv2.COLOR_BGR2RGB), plan, load_names(ctx))


def test_quest_and_shared():
    from collections import Counter
    counts = Counter(x[-1] for x in catalog())
    for _, name, category, quality, feature in catalog():
        if category == '任务道具' or '[委托]' in name or counts[feature] > 1:
            assert not permitted(feature, quality, {'辉岭石晶'})
        assert not permitted(feature, quality, {name})


def test_invalid_names():
    ctx = Mock()
    folder = protection_dir(ctx)
    folder.mkdir()
    (folder / 'names.json').write_text('["无效的名称"]', encoding='utf8')
    op = BagelCleanWarehouse(ctx, ('筛选-贵重物品', '筛选-A'))
    assert op.open_sell().is_fail
    assert op.confirm_sale_dialog().is_fail


def test_confirmation_click_guard(monkeypatch):
    from bagel.operation.sell_safe import BagelSellSafeItems

    ctx = Mock()
    save_names(ctx, {'诡异药粉'})
    slot = PlannedSaleSlot(0, WAREHOUSE_SAFE_CENTERS[0], 'A', '材料')
    plan = filter_named(frame('silver_2')[:, :, ::-1], (slot,), load_names(ctx))
    for name, expected in [('yellow_preview', False), ('silver_preview', True), ('silver_preview', False)]:
        op = BagelSellSafeItems(ctx, plan, (0,))
        click = Mock(return_value=op.round_success())
        monkeypatch.setattr(op, '_has_area', lambda _: True)
        monkeypatch.setattr(op, 'round_by_find_and_click_area', click)
        if name == 'silver_preview' and not expected:
            save_names(ctx, {'辉岭石晶'})
        screen = np.zeros((1080, 1920, 3), np.uint8)
        path = Path(__file__).parent / 'fixtures' / 'sale' / f'{name}.png'
        screen[447:577, 509:623] = cv2.imdecode(np.frombuffer(path.read_bytes(), np.uint8), 1)[:, :, ::-1]
        op.last_screenshot = screen
        op.last_screenshot_time = 1
        result = op.confirm_sale_dialog()
        assert result.is_success if expected else result.is_fail
        assert click.call_count == int(expected)
