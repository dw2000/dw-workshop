"""The window for DW_HipSize: what takes up the space in the open scene's file.

    import DW_HipSizeWindow
    DW_HipSizeWindow.show()          # a floating window (the shelf tool)

It is also a pane tab: python_panels/DW_HipSize.pypanel puts "DW Hip File
Size" in the pane tab menu, next to the Performance Monitor.

The numbers come from DW_HipSize, which reads the saved file. Nothing is
cooked. By default it reads the scene's file as it is on disk; "Include
unsaved changes" saves a temporary copy of the scene first and reads that.
"""

import os

import hou
from PySide6.QtCore import Qt, QRect
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMenu,
    QPushButton, QStyledItemDelegate, QTreeWidget, QTreeWidgetItem, QVBoxLayout,
    QWidget,
)

import DW_HipSize

NAME, SIZE, SHARE, OWN, TYPE, NOTE = range(6)
HEADERS = ("Name", "Size", "Of file", "Own size", "Type", "What it is")
SORT_ROLE = Qt.ItemDataRole.UserRole          # the number a column sorts by
ROW_ROLE = Qt.ItemDataRole.UserRole + 1       # the DW_HipSize.Row behind an item
LIST_LIMIT = 1000                             # rows shown in the flat list

VIEW_TREE, VIEW_LIST, VIEW_KINDS = "Networks", "Largest nodes", "Kinds of data"


class _Item(QTreeWidgetItem):
    """Sorts the size columns as numbers, and the others as text."""

    def __lt__(self, other):
        column = self.treeWidget().sortColumn()
        mine, theirs = self.data(column, SORT_ROLE), other.data(column, SORT_ROLE)
        if mine is not None and theirs is not None:
            return mine < theirs
        return self.text(column).lower() < other.text(column).lower()


class _ShareBar(QStyledItemDelegate):
    """Draws the share of the file as a bar behind the percentage."""

    def paint(self, painter, option, index):
        share = index.data(SORT_ROLE) or 0.0
        if share > 0:
            area = option.rect.adjusted(2, 3, -2, -3)
            painter.fillRect(QRect(area.left(), area.top(), max(1, int(area.width() * min(share, 1.0))), area.height()),
                             QColor(255, 140, 40, 150))
        QStyledItemDelegate.paint(self, painter, option, index)


class HipSizeWidget(QWidget):

    def __init__(self, parent=None):
        super().__init__(parent)
        self.report = None
        self._notes = ""          # what the notice line says about this measurement
        self._callback = None

        self.refresh_button = QPushButton("Refresh")
        self.refresh_button.setToolTip("Measure again.")
        self.unsaved_box = QCheckBox("Include unsaved changes")
        self.unsaved_box.setToolTip(
            "Off: reads the scene's file as it was last saved.\n"
            "On: saves a temporary copy of the scene as it is now and reads that.\n"
            "The scene itself is not saved or renamed.")
        self.view_menu = QComboBox()
        self.view_menu.addItems([VIEW_TREE, VIEW_LIST, VIEW_KINDS])
        self.view_menu.setToolTip(
            "Networks: sizes added up through each network.\n"
            "Largest nodes: every node by its own size.\n"
            "Kinds of data: the file split by what is stored.")
        self.filter_field = QLineEdit()
        self.filter_field.setPlaceholderText("Filter by path")
        self.filter_field.setClearButtonEnabled(True)

        top = QHBoxLayout()
        top.addWidget(self.refresh_button)
        top.addWidget(self.unsaved_box)
        top.addSpacing(12)
        top.addWidget(QLabel("View"))
        top.addWidget(self.view_menu)
        top.addWidget(self.filter_field, 1)

        self.summary = QLabel()
        self.summary.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.notice = QLabel()
        self.notice.setWordWrap(True)
        self.notice.hide()

        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(HEADERS)
        self.tree.setUniformRowHeights(True)
        self.tree.setAlternatingRowColors(True)
        self.tree.setSortingEnabled(True)
        self.tree.setItemDelegateForColumn(SHARE, _ShareBar(self.tree))
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        header = self.tree.header()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        header.setStretchLastSection(True)
        for column, width in ((NAME, 300), (SIZE, 80), (SHARE, 90), (OWN, 80), (TYPE, 130)):
            self.tree.setColumnWidth(column, width)

        layout = QVBoxLayout(self)
        layout.addLayout(top)
        layout.addWidget(self.summary)
        layout.addWidget(self.notice)
        layout.addWidget(self.tree, 1)

        self.refresh_button.clicked.connect(self.refresh)
        self.unsaved_box.toggled.connect(self.refresh)
        self.view_menu.currentTextChanged.connect(self.show_report)
        self.filter_field.textChanged.connect(self.show_report)
        self.tree.itemExpanded.connect(self._fill)
        self.tree.itemDoubleClicked.connect(lambda item, _column: self.go_to(item))
        self.tree.customContextMenuRequested.connect(self._menu)

        self._watch_scene()
        self.refresh()

    # ---------------------------------------------------------- measuring

    def refresh(self):
        """Measure the open scene and show the result."""
        path = hou.hipFile.path()
        saved = os.path.isfile(path)
        current = self.unsaved_box.isChecked() or not saved
        try:
            self.report = DW_HipSize.measure_open_scene(current_state=current)
        except Exception as error:
            self.report = None
            self.tree.clear()
            self.summary.setText("Could not read %s" % path)
            self._notice("%s" % error)
            return
        report = self.report
        self.summary.setText("%s   |   %s (%s bytes)   |   %s sections, read in %.0f ms   |   %s file" % (
            os.path.basename(path), DW_HipSize.format_bytes(report.size), "{:,}".format(report.size),
            "{:,}".format(len(report.sections)), report.seconds * 1000, report.layout))
        self.summary.setToolTip(path)
        notes = []
        if report.temporary:
            notes.append("Measured from a temporary copy of the scene as it is now%s." %
                         ("" if saved else ", because it has never been saved"))
        elif hou.hipFile.hasUnsavedChanges():
            notes.append("The scene has unsaved changes. This is the file as it was last saved; "
                         "turn on Include unsaved changes to measure the scene as it is now.")
        if report.nested_in_nodes:
            notes.append("%d nodes hold data that looks like another scene file, so the split "
                         "between them and their neighbours may be off." % report.nested_in_nodes)
        self._notes = "  ".join(notes)
        self.show_report()

    def _notice(self, text):
        self.notice.setText(text)
        self.notice.setVisible(bool(text))

    # ------------------------------------------------------------ showing

    def show_report(self, *_):
        tree, report = self.tree, self.report
        tree.setSortingEnabled(False)
        tree.clear()
        if report is None:
            return
        self._notice(self._notes)
        view, text = self.view_menu.currentText(), self.filter_field.text().strip().lower()
        tree.setRootIsDecorated(view == VIEW_TREE and not text)
        tree.setColumnHidden(TYPE, view == VIEW_KINDS)
        tree.setColumnHidden(OWN, view != VIEW_TREE or bool(text))
        if view == VIEW_KINDS:
            for kind, size in report.by_kind():
                label = DW_HipSize.KIND_LABELS.get(kind, "")
                if text and text not in kind.lower() and text not in label.lower():
                    continue
                item = _Item(tree, [kind, DW_HipSize.format_bytes(size), "%.1f%%" % (100.0 * size / report.size), "", "", label])
                self._numbers(item, size, size)
        elif view == VIEW_LIST or text:
            rows = report.largest() if view == VIEW_LIST else sorted(
                (row for row in report.rows.values() if row.parent is not None), key=lambda row: -row.total)
            if text:
                rows = [row for row in rows if text in row.path.lower()]
            for row in rows[:LIST_LIMIT]:
                self._item(tree, row, row.path, row.own if view == VIEW_LIST else row.total)
            if len(rows) > LIST_LIMIT:
                self._notice((self._notes + "  " if self._notes else "") +
                             "Showing the %d largest of %d rows. Filter to see others." % (LIST_LIMIT, len(rows)))
        else:
            for row in report.root.sorted_children():
                self._item(tree, row, row.name, row.total, expandable=True)
            top = tree.topLevelItem(0)
            if top is not None:
                self._fill(top)
                top.setExpanded(True)          # open the largest network
        tree.setSortingEnabled(True)
        tree.sortByColumn(SIZE, Qt.SortOrder.DescendingOrder)

    def _item(self, parent, row, name, size, expandable=False):
        report = self.report
        item = _Item(parent, [name, DW_HipSize.format_bytes(size), "%.1f%%" % (100.0 * size / report.size),
                              DW_HipSize.format_bytes(row.own) if row.own else "", self._type(row), self._what(row)])
        self._numbers(item, size, row.own)
        item.setData(NAME, ROW_ROLE, row)
        item.setToolTip(NAME, row.path)
        item.setToolTip(NOTE, self._breakdown(row))
        if expandable and row.children:
            item.setChildIndicatorPolicy(QTreeWidgetItem.ChildIndicatorPolicy.ShowIndicator)
        return item

    def _numbers(self, item, size, own):
        item.setData(SIZE, SORT_ROLE, size)
        item.setData(SHARE, SORT_ROLE, float(size) / self.report.size)
        item.setData(OWN, SORT_ROLE, own)
        for column in (SIZE, SHARE, OWN):
            item.setTextAlignment(column, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

    def _fill(self, item):
        """Add a network's children the first time it is opened."""
        row = item.data(NAME, ROW_ROLE)
        if row is None or item.childCount() or self.view_menu.currentText() != VIEW_TREE:
            return
        for child in row.sorted_children():
            self._item(item, child, child.name, child.total, expandable=True)

    def _type(self, row):
        if not row.is_node():
            return ""
        node = hou.item(row.path)
        if node is None:
            return "(not in the open scene)"
        if isinstance(node, hou.Node):
            return node.type().name()
        for kind, label in ((hou.StickyNote, "sticky note"), (hou.NetworkBox, "network box"), (hou.NetworkDot, "network dot")):
            if isinstance(node, kind):
                return label
        return type(node).__name__

    def _what(self, row):
        if not row.is_node():
            return DW_HipSize.KIND_LABELS.get(row.name, "")
        return row.note()

    def _breakdown(self, row):
        lines = ["%s  %s" % (DW_HipSize.format_bytes(size).rjust(9), DW_HipSize.KIND_LABELS.get(kind, kind))
                 for kind, size in sorted(row.kinds.items(), key=lambda pair: -pair[1])]
        return "<pre>%s\n%s</pre>" % (row.path, "\n".join(lines)) if lines else row.path

    # ------------------------------------------------------------ actions

    def go_to(self, item):
        """Show the row's node in a network editor and select it."""
        row = item.data(NAME, ROW_ROLE)
        if row is None or not row.is_node():
            return
        target = hou.item(row.path)
        if target is None:
            hou.ui.setStatusMessage("%s is not in the open scene" % row.path, hou.severityType.Warning)
            return
        editors = [tab for tab in hou.ui.paneTabs() if isinstance(tab, hou.NetworkEditor)]
        editor = next((tab for tab in editors if tab.isCurrentTab()), editors[0] if editors else None)
        if editor is not None:
            editor.cd(target.parent().path())
        target.setSelected(True, clear_all_selected=True)
        if isinstance(target, hou.Node):
            target.setCurrent(True, clear_all_selected=True)
        if editor is not None:
            editor.homeToSelection()

    def _menu(self, position):
        item = self.tree.itemAt(position)
        row = item.data(NAME, ROW_ROLE) if item is not None else None
        if row is None:
            return
        menu = QMenu(self)
        if row.is_node():
            menu.addAction("Go to node", lambda: self.go_to(item))
        menu.addAction("Copy path", lambda: hou.ui.copyTextToClipboard(row.path))
        menu.exec(self.tree.viewport().mapToGlobal(position))

    # ------------------------------------------- following the open scene

    def _watch_scene(self):
        """Measure again after the scene is saved or another one is opened."""
        def changed(event_type):
            if event_type not in (hou.hipFileEventType.AfterSave, hou.hipFileEventType.AfterLoad,
                                  hou.hipFileEventType.AfterClear):
                return
            try:
                if self.isVisible():
                    self.refresh()
            except RuntimeError:              # the window is gone
                self._unwatch_scene()
        self._callback = changed
        hou.hipFile.addEventCallback(changed)
        self.destroyed.connect(lambda *_: _remove_callback(changed))

    def _unwatch_scene(self):
        if self._callback is not None:
            _remove_callback(self._callback)
            self._callback = None

    def closeEvent(self, event):
        self._unwatch_scene()
        super().closeEvent(event)

    def showEvent(self, event):
        if self._callback is None:
            self._watch_scene()
            self.refresh()
        super().showEvent(event)


def _remove_callback(callback):
    try:
        hou.hipFile.removeEventCallback(callback)
    except hou.Error:
        pass                                   # already removed


_window = None


def show():
    """Open the floating window, or bring it to the front."""
    global _window
    if _window is not None:
        try:
            _window.show()
            _window.raise_()
            _window.activateWindow()
            return _window
        except RuntimeError:                   # it was deleted
            _window = None
    _window = HipSizeWidget(hou.qt.mainWindow())
    _window.setWindowFlags(Qt.WindowType.Window)
    _window.setWindowTitle("DW Hip File Size")
    _window.setStyleSheet(hou.qt.styleSheet())
    _window.resize(980, 620)
    _window.show()
    return _window
