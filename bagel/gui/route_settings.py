"""设置页的快捷配置、路线启停和路线包。"""
from __future__ import annotations

from pathlib import Path
from uuid import uuid4

from PySide6.QtCore import QSignalBlocker, Qt, Signal
from PySide6.QtWidgets import QFileDialog, QHBoxLayout, QVBoxLayout, QWidget
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CheckBox,
    ComboBox,
    MessageBox,
    MessageBoxBase,
    PushButton,
    ScrollArea,
    SimpleCardWidget,
    StrongBodyLabel,
    TransparentPushButton,
)

from ..route.route_model import BagelRouteRef
from ..route.route_pack import export_pack, import_pack, preview_pack
from ..route.route_presets import BagelPresetManager
from ..route.route_store import BagelRouteConfigError, BagelRouteStore

_ERRORS = (BagelRouteConfigError, OSError, ValueError)


class BuyConfirmation(MessageBoxBase):
    def __init__(self, message: str, parent: QWidget) -> None:
        super().__init__(parent)
        self.keep_off = False
        self.viewLayout.addWidget(StrongBodyLabel('确认自动买卡', self))
        detail = BodyLabel(message, self)
        detail.setWordWrap(True)
        self.viewLayout.addWidget(detail)
        self.yesButton.setText('开启买卡并应用')
        self.off_button = PushButton('仅应用预设但保持关闭买卡', self)
        self.off_button.clicked.connect(self._apply_without_buying)
        self.buttonLayout.insertWidget(1, self.off_button)
        self.cancelButton.setText('取消')
        self.widget.setMinimumWidth(620)
        self.cancelButton.setFocus()

    def _apply_without_buying(self) -> None:
        self.keep_off = True
        self.accept()


class RouteSettings(SimpleCardWidget):
    applied = Signal()
    routes_changed = Signal()

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.manager: BagelPresetManager | None = None
        self._ids: list[str | None] = []
        self._rows: list[dict] = []
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 10, 18, 10)
        row = QHBoxLayout()
        row.setSpacing(14)
        row.addWidget(StrongBodyLabel('快捷配置', self))
        self.description = CaptionLabel(self)
        self.description.setWordWrap(True)
        row.addWidget(self.description, 1)
        self.modified = BodyLabel('已修改', self)
        row.addWidget(self.modified)
        self.reset = PushButton('重置为预设默认', self)
        self.reset.clicked.connect(lambda: self._apply(reset=True))
        row.addWidget(self.reset)
        self.combo = ComboBox(self)
        self.combo.setMinimumWidth(240)
        self.combo.currentIndexChanged.connect(self._select)
        row.addWidget(self.combo)
        layout.addLayout(row)
        self.notice = QWidget(self)
        banner = QHBoxLayout(self.notice)
        banner.setContentsMargins(0, 0, 0, 0)
        banner.addWidget(CaptionLabel('正在使用官方预设，原自定义配置已自动保留。', self.notice))
        banner.addStretch()
        self.restore = TransparentPushButton('切回自由配置', self.notice)
        self.restore.clicked.connect(lambda: self._apply())
        banner.addWidget(self.restore)
        layout.addWidget(self.notice)

        self.summary = SimpleCardWidget(parent)
        contents = QVBoxLayout(self.summary)
        contents.setContentsMargins(18, 8, 18, 8)
        header = QHBoxLayout()
        header.setSpacing(14)
        header.addWidget(StrongBodyLabel('启用路线摘要', self.summary))
        self.count = CaptionLabel(self.summary)
        header.addWidget(self.count, 1)
        self.expand = TransparentPushButton('展开', self.summary)
        self.expand.setCheckable(True)
        self.expand.toggled.connect(self._show_rows)
        header.addWidget(self.expand)
        contents.addLayout(header)
        self.body = QWidget(self.summary)
        self.list_layout = QVBoxLayout(self.body)
        self.list_layout.setContentsMargins(0, 0, 0, 0)
        contents.addWidget(self.body)
        self.body.hide()

    def bind(self, config, store: BagelRouteStore) -> None:
        self.manager = BagelPresetManager(config, store)
        self.expand.setChecked(False)
        self._ids.clear()

    def refresh(self) -> None:
        if self.manager is None:
            return
        config = self.manager.config
        self.summary.setVisible(not config.is_rally)
        try:
            choices = self.manager.choices()
        except _ERRORS as exc:
            self.description.setText(str(exc))
            self.setEnabled(False)
            self._ids.clear()
            with QSignalBlocker(self.combo):
                self.combo.clear()
            self.notice.hide()
            self.modified.hide()
            self.reset.hide()
        else:
            self.setEnabled(True)
            self._show_presets(choices)
        try:
            self._rows = self.manager.route_summary() if not config.is_rally else []
        except _ERRORS as exc:
            self.count.setText(str(exc))
            self.expand.hide()
            self.body.hide()
            return
        self.expand.show()
        count = sum(row['active'] for row in self._rows)
        mode = '开房卡' if config.is_keycard else '跑刀'
        self.count.setText(f'{config.map_name} · {mode}    已启用 {count} / {len(self._rows)} 条路线')
        self._show_rows(self.expand.isChecked())

    def _show_presets(self, choices: dict) -> None:
        presets = choices['presets']
        active = choices['active_preset_id']
        with QSignalBlocker(self.combo):
            if not self._ids:
                self.combo.clear()
                for item in presets:
                    self.combo.addItem(item['name'])
                    self._ids.append(item['id'])
            index = self._ids.index(active) if active in self._ids else 0
            self.combo.setCurrentIndex(index)
        meta = presets[index].get('meta', {})
        self.description.setText(' · '.join([meta.get('summary', '使用当前自定义设置'), *meta.get('tags', [])]))
        self.notice.setVisible(active is not None)
        self.modified.setVisible(choices['modified'])
        self.reset.setVisible(choices['modified'])

    def _show_rows(self, expanded: bool) -> None:
        self.expand.setText('收起' if expanded else '展开')
        self.body.setVisible(expanded)
        if not expanded:
            return
        while self.list_layout.count():
            widget = self.list_layout.takeAt(0).widget()
            widget.hide()
            widget.deleteLater()
        for row in self._rows:
            check = CheckBox(f'{row["name"]} · {row["points"]} 点', self.body)
            check.setChecked(row['active'])
            ref = BagelRouteRef.from_dict(row['ref'])
            check.clicked.connect(lambda checked, ref=ref: self._toggle(ref, checked))
            self.list_layout.addWidget(check)

    def _toggle(self, ref: BagelRouteRef, enabled: bool) -> None:
        try:
            self.manager.set_enabled(ref, enabled)
        except _ERRORS as exc:
            MessageBox('无法更改启用路线', str(exc), self.window()).exec()
            self.refresh()
            return
        self.routes_changed.emit()

    def _select(self, index: int) -> None:
        if 0 <= index < len(self._ids):
            self._apply(self._ids[index])

    def _apply(self, preset_id: str | None = None, *, reset: bool = False) -> None:
        manager = self.manager
        if manager is None:
            return

        def apply(**options):
            return manager.reset(**options) if reset else manager.apply(preset_id, **options)

        try:
            options = {}
            while (result := apply(**options)).needs_confirmation:
                if result.invalid_refs:
                    box = MessageBox('恢复自由配置', result.message, self.window())
                    box.yesButton.setText('关闭失效路线并恢复')
                    box.cancelButton.setText('取消')
                else:
                    box = BuyConfirmation(result.message, self.window())
                if not box.exec() or self.manager is not manager:
                    self.refresh()
                    return
                if result.invalid_refs:
                    options['ignore_invalid'] = result.invalid_refs
                else:
                    options.update(confirm_auto_buy=not box.keep_off, keep_auto_buy_off=box.keep_off)
        except _ERRORS as exc:
            MessageBox('无法应用快捷配置', str(exc), self.window()).exec()
            self.refresh()
            return
        self.applied.emit()

    def open_pack(self) -> None:
        if not self.manager:
            return
        try:
            dialog = PackDialog(self.manager.store, self.window())
            dialog.exec()
            if dialog.imported:
                self.routes_changed.emit()
        except _ERRORS as exc:
            MessageBox('无法打开路线包', str(exc), self.window()).exec()


class PackDialog(MessageBoxBase):
    def __init__(self, store: BagelRouteStore, parent: QWidget) -> None:
        super().__init__(parent)
        self.store = store
        self.imported = False
        self.entries = []
        self.viewLayout.addWidget(StrongBodyLabel('导入 / 导出路线包', self))
        self.viewLayout.addWidget(CaptionLabel('选择要导出的路线，已启用路线默认勾选。', self))
        scroll = ScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFixedHeight(min(390, max(180, parent.height() - 270)))
        contents = QWidget()
        column = QVBoxLayout(contents)
        catalog = store.load_assets()
        try:
            active_catalog = store.load_catalog(read_only=True)
        except _ERRORS as error:
            active_catalog = None
            warning = CaptionLabel(
                f'无法读取已启用路线：{error}。已默认不勾选，仍可导出或导入路线包。',
                self,
            )
            warning.setWordWrap(True)
            self.viewLayout.addWidget(warning)
        for route in catalog.all_routes():
            check = CheckBox(f'{route.map_id} · {route.name}', contents)
            check.setChecked(
                bool(active_catalog is not None and active_catalog.is_active(route))
            )
            column.addWidget(check)
            self.entries.append((check, route.ref))
        scroll.setWidget(contents)
        self.viewLayout.addWidget(scroll)
        self.open_button = PushButton('导入文件', self)
        self.open_button.clicked.connect(self._import)
        self.buttonLayout.insertWidget(0, self.open_button)
        self.yesButton.setText('导出所选')
        self.cancelButton.setText('关闭')
        self.widget.setMinimumWidth(520)

    def validate(self) -> bool:
        refs = [ref for check, ref in self.entries if check.isChecked()]
        if not refs:
            MessageBox('请选择路线', '至少勾选一条路线。', self).exec()
            return False
        path, _ = QFileDialog.getSaveFileName(self, '导出路线包', '我的路线.bagelpack.json', '路线包 (*.bagelpack.json)')
        if not path:
            return False
        if not path.lower().endswith('.bagelpack.json'):
            path += '.bagelpack.json'
        try:
            raw = export_pack(self.store, refs, pack_id='bagel_' + uuid4().hex, name='我的路线')
            Path(path).write_text(raw, encoding='utf-8')
        except _ERRORS as exc:
            MessageBox('无法导出路线包', str(exc), self).exec()
            return False
        return True

    def _import(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, '导入路线包', '', '路线包 (*.bagelpack.json)')
        if not path:
            return
        try:
            with Path(path).open('rb') as stream:
                raw = stream.read(4 * 1024 * 1024 + 1)
            pack = preview_pack(self.store, raw)
            preview = MessageBoxBase(self)
            preview.widget.setMinimumWidth(480)
            preview.viewLayout.addWidget(StrongBodyLabel('路线包预览', preview))
            details = BodyLabel(preview)
            details.setTextFormat(Qt.TextFormat.PlainText)
            details.setWordWrap(True)
            active_affected = pack.get('affected_active') or []
            external_affected = pack.get('affected_external_routes') or []
            conflicts = pack['conflicts']
            protected_overwrite = bool(pack.get('active_error') or active_affected or external_affected) or any(
                item.get('existing_kind', item['kind']) != item['kind'] for item in conflicts
            )
            lines = [
                f'{pack["name"]} · {pack["version"]}',
                '、'.join(pack['map_ids']),
                pack['meta'].get('summary', ''),
            ]
            if pack.get('active_error'):
                lines.append(f'提示：{pack["active_error"]}')
            if active_affected:
                lines.append(
                    '覆盖会影响已启用的路线：'
                    + '、'.join(item['name'] for item in active_affected)
                )
            if external_affected:
                lines.append(
                    '覆盖会影响包外共享路线：'
                    + '、'.join(item['name'] for item in external_affected)
                )
            if protected_overwrite:
                lines.append('请改选「另存副本」或「跳过」。')
            if conflicts:
                lines.append(f'发现 {len(conflicts)} 项冲突')
                lines.extend(
                    item.get('reason') or f'{item["name"]} → {item["existing_name"]}'
                    for item in conflicts
                )
            details.setText('\n'.join(lines))
            scroll = ScrollArea(preview)
            scroll.setWidgetResizable(True)
            scroll.setFixedHeight(220 if conflicts else 100)
            scroll.setWidget(details)
            preview.viewLayout.addWidget(scroll)
            strategy = None
            options = ['rename']
            if conflicts:
                preview.viewLayout.addWidget(
                    BodyLabel(f'发现 {len(conflicts)} 项冲突', preview)
                )
                strategy = ComboBox(preview)
                if protected_overwrite:
                    options = ['rename', 'skip']
                    strategy.addItems(['另存副本', '跳过'])
                else:
                    options = ['rename', 'overwrite', 'skip']
                    strategy.addItems(['另存副本', '覆盖自定义', '跳过'])
                strategy.setCurrentIndex(-1)
                strategy.setPlaceholderText('请选择冲突处理方式')
                preview.yesButton.setEnabled(False)
                strategy.currentIndexChanged.connect(
                    lambda index: preview.yesButton.setEnabled(index >= 0)
                )
                preview.viewLayout.addWidget(strategy)
            preview.yesButton.setText('确认导入')
            if not preview.exec():
                return
            index = strategy.currentIndex() if strategy is not None else -1
            conflict = options[index] if index >= 0 else 'rename'
            import_pack(self.store, raw, conflict=conflict)
            self.imported = True
            self.accept()
        except _ERRORS as exc:
            MessageBox('无法导入路线包', str(exc), self).exec()
