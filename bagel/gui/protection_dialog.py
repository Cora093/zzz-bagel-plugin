"""输入物品名称即可保护，旧版图标保留到用户主动移除。"""

import cv2
from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QIcon, QImage, QPixmap
from PySide6.QtWidgets import (
    QDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
)

from ..vision.name_guard import TASK_GROUP, catalog, load_names, save_names
from ..vision.protection import load_icons


def manage_icons(ctx, parent):
    dialog = QDialog(parent)
    dialog.setWindowTitle('指定物品不卖')
    dialog.resize(600, 590)
    layout = QVBoxLayout(dialog)
    layout.addWidget(QLabel('输入名称后按回车添加完整名称，或双击下方候选。修改立即保存。\n'
                            '名单非空时禁止整仓批卖。添加名称后，任务道具、委托物品和无法确认的物品也会保留。'))
    search = QLineEdit()
    search.setPlaceholderText('搜索名称，例如 诡异药粉')
    layout.addWidget(search)
    results = QListWidget()
    layout.addWidget(results)
    add = QPushButton('添加选中物品')
    layout.addWidget(add)
    status = QLabel()
    layout.addWidget(status)
    items = QListWidget()
    items.setIconSize(QSize(44, 44))
    layout.addWidget(items)
    remove = QPushButton('移除选中项')
    layout.addWidget(remove)
    for button in (remove, add):
        button.setAutoDefault(False)
    try:
        names = set(load_names(ctx))
        legacy = load_icons(ctx)
        labels = {TASK_GROUP: '一键保护任务道具'}
        for _, name, category, grade, _ in catalog():
            labels.setdefault(name, f'{category} · {grade}')
    except (ValueError, OSError, cv2.error) as exc:
        QMessageBox.warning(parent, '名单读取失败', str(exc))
        return

    def candidates():
        query = search.text().strip().casefold()
        results.clear()
        for name, desc in labels.items():
            if name not in names and query in name.casefold():
                item = QListWidgetItem(f'{name}    {desc}')
                item.setData(Qt.ItemDataRole.UserRole, name)
                results.addItem(item)
        if results.count() == 1:
            results.setCurrentRow(0)
        add.setEnabled(results.count() > 0)
        status.setText(f'候选 {results.count()} 项    已保护 {len(names) + len(legacy)} 项')

    def refresh():
        items.clear()
        for name in sorted(names):
            items.addItem(name)
        for path, rgb in legacy.items():
            h, w = rgb.shape[:2]
            image = QImage(rgb.tobytes(), w, h, w * 3, QImage.Format.Format_RGB888)
            item = QListWidgetItem(QIcon(QPixmap.fromImage(image)), '旧版图标')
            item.setData(Qt.ItemDataRole.UserRole, str(path))
            items.addItem(item)
        candidates()

    def commit(updated):
        nonlocal names
        try:
            save_names(ctx, updated)
        except (ValueError, OSError) as exc:
            QMessageBox.warning(dialog, '保存失败', str(exc))
            return
        names = updated
        search.clear()
        refresh()

    def submit():
        text = search.text().strip()
        if text in labels:
            commit(names | {text})
        elif text and results.count() == 1:
            add_selected()
        else:
            status.setText('未添加，请检查名称或双击具体候选项')

    def add_selected():
        item = results.currentItem()
        if item is not None:
            commit(names | {item.data(Qt.ItemDataRole.UserRole)})
        else:
            status.setText('请先点击要保护的物品名称')

    def discard():
        item = items.currentItem()
        if item is None or QMessageBox.question(
            dialog, '移除保护', f'确认移除「{item.text()}」？移除最后一项后将恢复原出售规则。',
        ) != QMessageBox.StandardButton.Yes:
            return
        path = item.data(Qt.ItemDataRole.UserRole)
        if not path:
            commit(names - {item.text()})
            return
        for key in list(legacy):
            if str(key) == path:
                try:
                    key.unlink()
                except OSError as exc:
                    QMessageBox.warning(dialog, '移除失败', str(exc))
                    return
                del legacy[key]
        refresh()

    search.textChanged.connect(candidates)
    search.returnPressed.connect(submit)
    results.itemDoubleClicked.connect(add_selected)
    add.clicked.connect(add_selected)
    remove.clicked.connect(discard)
    refresh()
    dialog.exec()
