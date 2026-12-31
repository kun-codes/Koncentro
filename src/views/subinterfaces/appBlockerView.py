from typing import Optional

from loguru import logger
from PySide6.QtCore import Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QAbstractItemView, QWidget
from qfluentwidgets import FluentIcon, InfoBar, InfoBarPosition, ToolTipFilter, ToolTipPosition

from app_blocker.appBlockerBackend import InstalledApp
from app_blocker.appBlockerManager import InstalledAppsWorker
from app_blocker.backendFactory import get_app_blocker_backend, get_current_platform
from models.appListModel import AppListModel
from models.dbTables import BlocklistApp
from models.workspaceLookup import WorkspaceLookup
from prefabs.appListItemDelegate import AppListItemDelegate
from ui_py.ui_app_blocker_view import Ui_AppBlockView
from views.dialogs.blockAppDialog import BlockAppDialog


class AppBlockerView(Ui_AppBlockView, QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.setupUi(self)

        self.initWidget()
        self.connectSignalsToSlots()
        self.setupShortcuts()

    def initWidget(self) -> None:
        get_app_blocker_backend().setup_icon_theme()

        self.addAppsButton.setIcon(FluentIcon.ADD)

        self.deleteAppButton.setIcon(FluentIcon.DELETE)
        self.deleteAppButton.setEnabled(False)

        self.appListModel = AppListModel(self)
        self.appListModel.load_data()

        self.blockedAppsListView.setModel(self.appListModel)
        self.blockedAppsListView.setItemDelegate(AppListItemDelegate(self.blockedAppsListView))
        self.blockedAppsListView.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.blockedAppsListView.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        self.installedApps = []
        self.installedAppsWorker: InstalledAppsWorker | None = None
        self.blockAppDialog: Optional[BlockAppDialog] = None

    def fetchInstalledApps(self) -> None:
        # only run one worker at once
        if self.installedAppsWorker is not None and self.installedAppsWorker.isRunning():
            return
        self.installedAppsWorker = InstalledAppsWorker(self)
        self.installedAppsWorker.fetchCompleted.connect(self.onFetchCompleted)
        self.installedAppsWorker.start()

    def onFetchCompleted(self, installed_apps: list[InstalledApp]) -> None:
        self.installedApps = installed_apps

    def onCurrentWorkspaceChanged(self) -> None:
        self.appListModel.load_data()
        self.onSelectionChanged()

    def setupShortcuts(self) -> None:
        self.addAppsShortcut = QShortcut(QKeySequence(Qt.KeyboardModifier.ControlModifier | Qt.Key.Key_N), self)
        self.addAppsShortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self.addAppsShortcut.activated.connect(self.addAppsButton.click)

        self.deleteShortcut = QShortcut(QKeySequence(Qt.Key.Key_Delete), self)
        self.deleteShortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        self.deleteShortcut.activated.connect(self.deleteAppButton.click)

        self.addAppsButton.setToolTip(
            f"Add App ({self.addAppsShortcut.key().toString(QKeySequence.SequenceFormat.NativeText)})"
        )
        self.deleteAppButton.setToolTip(
            f"Delete App ({self.deleteShortcut.key().toString(QKeySequence.SequenceFormat.NativeText)})"
        )

        self.addAppsButton.installEventFilter(ToolTipFilter(self.addAppsButton, 300, ToolTipPosition.BOTTOM))
        self.deleteAppButton.installEventFilter(ToolTipFilter(self.deleteAppButton, 300, ToolTipPosition.BOTTOM))

    def connectSignalsToSlots(self) -> None:
        self.addAppsButton.clicked.connect(self.addApps)
        self.deleteAppButton.clicked.connect(self.deleteApp)
        self.blockedAppsListView.selectionModel().selectionChanged.connect(self.onSelectionChanged)

    def onSelectionChanged(self) -> None:
        self.deleteAppButton.setEnabled(self.blockedAppsListView.selectionModel().hasSelection())

    def deleteApp(self) -> None:
        index = self.blockedAppsListView.currentIndex()
        if not index.isValid():
            return
        self.appListModel.delete_app(index.row())

    def addApps(self) -> None:
        current_workspace_id = WorkspaceLookup.get_current_workspace_id()
        if not current_workspace_id:
            logger.debug("No current workspace selected, not opening the app picker")
            return

        blocked_targets = {app.app_path for app in self.appListModel.apps}
        self.blockAppDialog = BlockAppDialog(blocked_targets, self.installedApps, self.window())

        if not self.blockAppDialog.exec():
            return

        for installed_app in self.blockAppDialog.selected_apps():
            blocklist_app = BlocklistApp(
                workspace_id=current_workspace_id,
                app_name=installed_app.app_name,
                app_path=installed_app.target,
                app_platform=get_current_platform(),
                app_icon=installed_app.app_icon,
            )
            self.appListModel.add_app(blocklist_app)

        added_count = len(self.blockAppDialog.selected_apps())
        if added_count:
            InfoBar.success(
                "App added" if added_count == 1 else "Apps added",
                f"{'App' if added_count == 1 else f'{added_count} apps'}"
                f" {'was' if added_count == 1 else 'were'} added to the blocklist.",
                orient=Qt.Orientation.Vertical,
                isClosable=True,
                position=InfoBarPosition.TOP_RIGHT,
                duration=4000,
                parent=self,
            )
