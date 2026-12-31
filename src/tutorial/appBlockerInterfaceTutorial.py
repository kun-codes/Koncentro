from typing import TYPE_CHECKING, Optional

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QWidget
from qfluentwidgets import FluentIcon, TeachingTipTailPosition

from configValues import ConfigValues
from constants import InterfaceType, NavPanelButtonPosition
from models.config import app_settings
from prefabs.customFluentIcon import CustomFluentIcon
from prefabs.targetClickTeachingTip import TargetClickTeachingTip
from prefabs.transientPopupTeachingTip import TransientPopupTeachingTip
from tutorial.interfaceTutorial import InterfaceTutorial
from utils.setNavButtonEnabled import setNavButtonEnabled

if TYPE_CHECKING:
    from mainWindow import MainWindow


class AppBlockerInterfaceTutorial(InterfaceTutorial):
    def __init__(self, main_window: "MainWindow", interface_type: InterfaceType) -> None:
        super().__init__(main_window, interface_type)

        self.tutorial_steps.append(self._first_step)
        self.tutorial_steps.append(self._click_add_apps_button_step)
        self.tutorial_steps.append(self._select_app_to_block_step)
        self.tutorial_steps.append(self._show_browse_button)
        self.tutorial_steps.append(self._click_on_block_button_step)
        self.tutorial_steps.append(self._click_on_first_app_in_list_step)
        self.tutorial_steps.append(self._delete_app_step)
        self.tutorial_steps.append(self._last_step)

        self.overlay: Optional[QWidget] = None

    def _first_step(self) -> None:
        self.main_window.isSafeToShowTutorial = False
        self.main_window.disableNavigationShortcuts()

        setNavButtonEnabled(self.main_window, NavPanelButtonPosition.BACK_BUTTON, False)
        setNavButtonEnabled(self.main_window, NavPanelButtonPosition.TASK_INTERFACE, False)
        setNavButtonEnabled(self.main_window, NavPanelButtonPosition.POMODORO_INTERFACE, False)
        setNavButtonEnabled(self.main_window, NavPanelButtonPosition.WEBSITE_BLOCKER_INTERFACE, False)

        setNavButtonEnabled(self.main_window, NavPanelButtonPosition.WORKSPACE_MANAGER_DIALOG, False)
        setNavButtonEnabled(self.main_window, NavPanelButtonPosition.SETTINGS_INTERFACE, False)
        self.next_step()

    def _click_add_apps_button_step(self) -> None:
        self.main_window.app_blocker_interface.deleteAppButton.setDisabled(True)
        self._click_add_apps_button_step_tip = TargetClickTeachingTip.create(
            target=self.main_window.app_blocker_interface.addAppsButton,
            title="Click here to add an app to the block list",
            content="",
            mainWindow=self.main_window,
            interface_type=InterfaceType.APP_BLOCKER_INTERFACE,
            icon=CustomFluentIcon.CLICK,
            parent=self.main_window,
            tailPosition=TeachingTipTailPosition.TOP,
        )
        self._click_add_apps_button_step_tip.destroyed.connect(self.next_step)
        self.teaching_tips.append(self._click_add_apps_button_step_tip)

    def _select_app_to_block_step(self) -> None:
        dialog = self.main_window.app_blocker_interface.blockAppDialog
        if dialog is None:
            QTimer.singleShot(100, self._select_app_to_block_step)
            return

        dialog.cancelButton.setDisabled(True)
        dialog.browseButton.setDisabled(True)

        self._select_app_to_block_step_tip = TargetClickTeachingTip.create(
            target=dialog.appListView,
            title="Select an app to block",
            content="",
            mainWindow=self.main_window,
            interface_type=InterfaceType.APP_BLOCKER_INTERFACE,
            icon=CustomFluentIcon.CLICK,
            parent=self.main_window,
            tailPosition=TeachingTipTailPosition.LEFT,
            customSignalToDestroy=dialog.appListModel.dataChanged,  # fires when a
            # item is checked
        )
        self._select_app_to_block_step_tip.destroyed.connect(self.next_step)
        self.teaching_tips.append(self._select_app_to_block_step_tip)

    def _show_browse_button(self) -> None:
        dialog = self.main_window.app_blocker_interface.blockAppDialog

        dialog.browseButton.setEnabled(True)

        self._show_browse_button_step_tip = TransientPopupTeachingTip.create(
            target=dialog.browseButton,
            title="In case your app doesnt show up in the above list, you can click here to browse for the app",
            content="",
            mainWindow=self.main_window,
            interface_type=InterfaceType.APP_BLOCKER_INTERFACE,
            icon=FluentIcon.INFO,
            parent=self.main_window,
            isClosable=False,
            duration=-1,
        )
        self._show_browse_button_step_tip.destroyed.connect(self.next_step)
        self.teaching_tips.append(self._show_browse_button_step_tip)

    def _click_on_block_button_step(self) -> None:
        dialog = self.main_window.app_blocker_interface.blockAppDialog

        dialog.browseButton.setDisabled(True)
        dialog.cancelButton.setDisabled(True)

        self._click_on_block_button_step_tip = TargetClickTeachingTip.create(
            target=dialog.yesButton,
            title="Click here to block the selected app",
            content="",
            mainWindow=self.main_window,
            interface_type=InterfaceType.APP_BLOCKER_INTERFACE,
            icon=CustomFluentIcon.CLICK,
            parent=self.main_window,
            tailPosition=TeachingTipTailPosition.TOP,
            customSignalToDestroy=dialog.yesButton.clicked,
        )
        self._click_on_block_button_step_tip.destroyed.connect(self.next_step)
        self.teaching_tips.append(self._click_on_block_button_step_tip)

    def _click_on_first_app_in_list_step(self) -> None:
        list_view = self.main_window.app_blocker_interface.blockedAppsListView
        first_index = list_view.model().index(0, 0)

        self.main_window.app_blocker_interface.addAppsButton.setDisabled(True)
        self.main_window.app_blocker_interface.deleteAppButton.setDisabled(True)

        self.overlay = QWidget(list_view.viewport())
        self.overlay.setGeometry(list_view.visualRect(first_index))
        self.overlay.show()

        self._click_on_first_app_in_list_step_tip = TargetClickTeachingTip.create(
            target=self.overlay,
            title="Click on the app to select it",
            content="",
            mainWindow=self.main_window,
            interface_type=InterfaceType.APP_BLOCKER_INTERFACE,
            icon=CustomFluentIcon.CLICK,
            parent=self.main_window,
            tailPosition=TeachingTipTailPosition.TOP,
            customSignalToDestroy=list_view.selectionModel().selectionChanged,
        )
        self._click_on_first_app_in_list_step_tip.destroyed.connect(self.overlay.hide)
        self._click_on_first_app_in_list_step_tip.destroyed.connect(self.next_step)
        self.teaching_tips.append(self._click_on_first_app_in_list_step_tip)

    def _delete_app_step(self) -> None:
        app_blocker_interface = self.main_window.app_blocker_interface
        app_blocker_interface.onSelectionChanged()
        self._delete_app_step_tip = TargetClickTeachingTip.create(
            target=app_blocker_interface.deleteAppButton,
            title="Click here to delete the selected app from the block list",
            content="",
            mainWindow=self.main_window,
            interface_type=InterfaceType.APP_BLOCKER_INTERFACE,
            icon=CustomFluentIcon.CLICK,
            parent=self.main_window,
            customSignalToDestroy=app_blocker_interface.deleteAppButton.clicked,
        )
        self._delete_app_step_tip.destroyed.connect(self.next_step)
        self.teaching_tips.append(self._delete_app_step_tip)

    def _last_step(self) -> None:
        if self.overlay is not None:
            self.overlay.hide()

        app_blocker_interface = self.main_window.app_blocker_interface
        app_blocker_interface.addAppsButton.setEnabled(True)
        app_blocker_interface.onSelectionChanged()

        dialog = app_blocker_interface.blockAppDialog
        if dialog is not None:
            dialog.cancelButton.setEnabled(True)
            dialog.browseButton.setEnabled(True)
            dialog.onCheckedChanged()

        setNavButtonEnabled(self.main_window, NavPanelButtonPosition.BACK_BUTTON, True)
        setNavButtonEnabled(self.main_window, NavPanelButtonPosition.TASK_INTERFACE, True)
        setNavButtonEnabled(self.main_window, NavPanelButtonPosition.POMODORO_INTERFACE, True)
        setNavButtonEnabled(self.main_window, NavPanelButtonPosition.WEBSITE_BLOCKER_INTERFACE, True)
        setNavButtonEnabled(self.main_window, NavPanelButtonPosition.APP_BLOCKER_INTERFACE, True)

        setNavButtonEnabled(self.main_window, NavPanelButtonPosition.WORKSPACE_MANAGER_DIALOG, True)
        setNavButtonEnabled(self.main_window, NavPanelButtonPosition.SETTINGS_INTERFACE, True)

        self.main_window.enableNavigationShortcuts()
        self.main_window.isSafeToShowTutorial = True
        app_settings.set(app_settings.has_completed_app_blocker_view_tutorial, True)
        ConfigValues.HAS_COMPLETED_APP_BLOCKER_VIEW_TUTORIAL = True
