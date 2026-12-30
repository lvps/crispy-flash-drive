#!/usr/bin/env python3
import os
import sys

import argparse
from PyQt6.QtDBus import QDBusConnection, QDBusMessage
from PyQt6.QtGui import QIcon, QPixmap
from json import JSONDecodeError
from multiprocessing import Lock

import json
import subprocess
# noinspection PyUnresolvedReferences
from PyQt6 import QtCore, QtGui
from PyQt6.QtCore import QSize, pyqtSlot, QThread, pyqtSignal  # QDateTime
from PyQt6.QtWidgets import QApplication, QWidget, QPushButton, QMainWindow, QGridLayout, QLabel, \
	QHBoxLayout, QVBoxLayout, QListWidget, QListWidgetItem, QFileDialog, QMessageBox, QProgressBar
from dataclasses import dataclass, field
from typing import List, BinaryIO
import sendfile


def make_button(text: str, action, icon=None, tooltip=''):
	button = QPushButton(text)
	if len(tooltip) > 0:
		button.setToolTip(tooltip)
	if icon is not None:
		button.setIcon(icon)
	button.resize(button.sizeHint())
	# Works perfectly but it's unresolved, yeah...
	# noinspection PyUnresolvedReferences
	button.clicked.connect(action)
	return button


class DriveListItem(QListWidgetItem):
	def __init__(self, parent: QWidget, devstring: str, devpath: str):
		super().__init__(parent)
		self.devstring = devstring
		self.devpath = devpath
		self.setText(devstring)
		icon = QIcon()
		self.setIcon(icon.fromTheme("drive-removable-media"))


class DriveList(QListWidget):
	def __init__(self):
		# noinspection PyArgumentList
		super().__init__()
		self.devices = dict()
		self.toasting_lock = Lock()  # TODO: this is probably useless (methods called only in main thread)
		self.toasting = dict()
		self.system_drives = set()
		# Enable to limit DriveList height (e.g. to 6 lines)
		# self.setMaximumHeight(QFontMetrics(QFont()).height() * 6)

		lsblk = self.do_lsblk()
		for device in lsblk["blockdevices"]:
			print(f"Detected /dev/{device['name']} as system drive")
			self.system_drives.add(device['name'])

	def refresh(self):
		lsblk = self.do_lsblk()
		detected_devices = set()
		for device in lsblk["blockdevices"]:
			if device['name'] not in self.system_drives:
				detected_devices.add(self.get_devstring(device))

		if detected_devices == self.devices.keys():
			print("No changes")
		else:
			print("Drives list changed")
			# Can't delete devices while iterating over list, so we need to replace it
			updated_devices_dict = dict()

			for device in self.devices:
				if device in detected_devices:
					print(f"Still there: {device}")
					updated_devices_dict[device] = self.devices[device]
				else:
					print(f"Gone: {device}")
					self.takeItem(self.row(self.devices[device]))
					self.unset_toasting(device)  # Why? To get rid of any reference to QListViewItem

			for device in detected_devices:
				path = device[device.rfind('(')+1:device.rfind(')')]
				if device not in self.devices:
					print(f"New: {device}")
					item = DriveListItem(self, device, path)
					updated_devices_dict[device] = item

			self.devices = updated_devices_dict

	def get_devstring(self, device: dict):
		vendor = device['vendor'].strip()
		model = device['model'].strip()
		size = self.pretty_size(device['size'])
		path = self.get_devpath(device)
		# serial = device['serial'].strip() + ', '
		if vendor == "ATA":
			vendor = ''
		else:
			vendor += ' '

		devstring = f'{vendor}{model}, {size} ({path})'

		while '  ' in devstring:
			devstring = devstring.replace('  ', ' ')

		return devstring

	@staticmethod
	def get_devpath(device: dict):
		return f"/dev/{device['name']}"

	def set_toasting(self, item: QListWidgetItem):
		with self.toasting_lock:
			drive = item.text()
			item.setFlags(item.flags() & ~QtCore.Qt.ItemFlag.ItemIsEnabled)  # ~QtCore.Qt.ItemFlag.ItemIsSelectable is redundant
			self.toasting[drive] = item

	def unset_toasting(self, device: str):
		with self.toasting_lock:
			try:
				item = self.toasting[device]
				del self.toasting[device]
				item.setFlags(item.flags() | QtCore.Qt.ItemFlag.ItemIsEnabled)
			except KeyError:
				pass

	@staticmethod
	def is_toasting(item: DriveListItem) -> bool:
		return not (item.flags() & QtCore.Qt.ItemFlag.ItemIsEnabled)

	@staticmethod
	def pretty_size(ugly_size: str) -> str:
		unit = ugly_size[-1:]
		size = ugly_size[:-1].replace(',', '.')
		return f"{size} {unit}iB"

	@staticmethod
	def do_lsblk():
		lsblk = subprocess.run(['lsblk', '-S', '-J', '-oNAME,VENDOR,MODEL,SIZE,SERIAL'], stdout=subprocess.PIPE)
		return json.loads(lsblk.stdout.decode('utf-8'))


@dataclass
class Distro:
	name: str
	file: str
	logo: str
	rendered_logo: QPixmap
	description: str


@dataclass
class ToastThreadParams:
	devstring: str
	dev_path: str
	distro: Distro
	started_signal: pyqtSignal
	progress_signal: pyqtSignal
	finished_signal: pyqtSignal
	progress_bar: QProgressBar  # I don't think it's a good idea to call anything on this from threads, but it's useful in main thread
	written: int = 0
	size: int = field(init=False)
	open_iso: BinaryIO = field(init=False)
	open_dev: BinaryIO = field(init=False)

	def __enter__(self):
		if self.size < 0:
			self.size = os.path.getsize(self.distro.file)  # Retry just to raise the exception here
		self.open_iso = open(self.distro.file, 'rb')
		try:
			self.open_dev = open(self.dev_path, 'wb')
		except PermissionError:
			# TODO: this is ugly but works. Is there any alternative?
			print(f"chmodding {self.dev_path}...")
			subprocess.call(['sudo', 'chmod', 'o+w', self.dev_path])
			self.open_dev = open(self.dev_path, 'wb')

	def __exit__(self, exc_type, exc_value, traceback):
		self.open_iso.close()
		self.open_dev.close()

	def __post_init__(self):
		try:
			self.size = os.path.getsize(self.distro.file)
		except FileNotFoundError:
			# Throwing an exception here makes everything more difficult...
			self.size = -1


class Toaster(QMainWindow):

	# Only works if placed HERE
	started_signal = pyqtSignal(str, 'qint64')
	progress_signal = pyqtSignal(str)
	finished_signal = pyqtSignal(str, int, str)

	def __init__(self, argv: List[str]):
		parser = argparse.ArgumentParser(description='"Toast" Linux distros or other ISO files on USB drives.')
		parser.add_argument('json', nargs='?', type=str, help="Path to JSON file with available distros")
		parser.add_argument('-k', '--kiosk', action='store_true', help="Enable kiosk mode (ignore any attempt to close)")
		parser.set_defaults(kiosk=False)
		args = parser.parse_args(argv[1:])
		self.kiosk = args.kiosk
		self.threads = dict()
		self.parameters = dict()
		filename = args.json

		if filename is None:
			# noinspection PyArgumentList
			filename = QFileDialog.getOpenFileName(None, "Select JSON data file", '', 'JSON file (*.json)')
			filename = filename[0]

		# Pressing "cancel" in the file dialog
		if filename == '':
			print("Select a file")
			exit(1)

		json_distros = None
		distros = []
		logos = dict()

		try:
			with open(filename) as file:
				json_distros = json.loads(file.read())
		except FileNotFoundError:
			print(f"Cannot open {filename} for reading")
			exit(1)
		except JSONDecodeError as e:
			print(f"JSON decode error in {filename} on line {e.lineno}, col {e.colno}: {e.msg}")
			exit(1)

		for json_distro in json_distros:
			if json_distro['logo'] in logos:
				rendered_logo = logos[json_distro['logo']]
			else:
				icon = QIcon(json_distro['logo'])
				size = self.height_for_width(icon, 100)
				rendered_logo = icon.pixmap(size)
				logos[json_distro['logo']] = rendered_logo
			distro = Distro(json_distro['name'], json_distro['file'], json_distro['logo'], rendered_logo, json_distro['description'])
			distros.append(distro)

		# noinspection PyArgumentList
		super().__init__()
		self.progress_signal.connect(self.toaster_signaled)
		self.status_bar = self.statusBar()
		# noinspection PyArgumentList
		self.progress_area = QVBoxLayout()
		self.distro_widget = DistroList(distros)
		self.drives_list = DriveList()
		self.window()

		# noinspection PyArgumentList
		dbus = QDBusConnection.systemBus()
		dbus.connect('org.freedesktop.UDisks2', '/org/freedesktop/UDisks2', 'org.freedesktop.DBus.ObjectManager', 'InterfacesAdded', self.handle_dbus_add)
		dbus.connect('org.freedesktop.UDisks2', '/org/freedesktop/UDisks2', 'org.freedesktop.DBus.ObjectManager', 'InterfacesRemoved', self.handle_dbus_remove)

	# noinspection PyMethodMayBeStatic
	def height_for_width(self, icon: QIcon, height: int) -> QSize:
		size = QSize()
		size.setWidth(height)
		size.setHeight(height)
		actual = icon.actualSize(size)
		if actual.height() != height:
			ratio = actual.width() / actual.height()
			width = int(ratio * height)
			size.setWidth(width)
			size.setHeight(height)
		return size

	def window(self):
		# noinspection PyArgumentList
		the_widget = QWidget()
		the_layout = QVBoxLayout()
		the_widget.setLayout(the_layout)
		self.central(the_layout)
		self.setCentralWidget(the_widget)

	def central(self, central: QVBoxLayout):
		self.set_status('Ready to toast')
		self.resize(300, 550)
		self.center()
		self.setWindowTitle('Crispy Flash Drives')

		toast_btn = make_button('Toast!', self.toast_clicked)
		# cancel_btn = make_button('Cancel', self.cancel_clicked)
		# refresh_btn = make_button('Refresh', self.refresh_clicked)

		# Distro selector
		central.addWidget(self.distro_widget, 1, QtCore.Qt.AlignmentFlag.AlignTop)
		central.addStretch()

		# Label and selection area
		central.addWidget(QLabel('Flash drive'), 0, QtCore.Qt.AlignmentFlag.AlignLeft)
		central.addWidget(self.drives_list, 0, QtCore.Qt.AlignmentFlag.AlignBottom)

		# Button area
		# noinspection PyArgumentList
		button_area = QWidget()
		button_grid = QHBoxLayout()
		button_area.setLayout(button_grid)
		button_grid.addStretch()  # This is done twice to center buttons horizontally
		# noinspection PyArgumentList
		button_grid.addWidget(toast_btn)
		# noinspection PyArgumentList
		# button_grid.addWidget(cancel_btn)
		# noinspection PyArgumentList
		# button_grid.addWidget(refresh_btn)
		button_grid.addStretch()

		# noinspection PyArgumentList
		progress_widget = QWidget()
		progress_widget.setLayout(self.progress_area)
		central.addWidget(progress_widget, 0, QtCore.Qt.AlignmentFlag.AlignBottom)

		# Again, valid arguments that PyCharm doesn't understand
		# noinspection PyArgumentList
		central.addWidget(button_area)  # span both columns (and one row)

		self.show()

	def closeEvent(self, event):
		if self.kiosk:
			event.ignore()

	def center(self):
		main_window = self.frameGeometry()
		screen = QApplication.primaryScreen()
		if screen is not None:
			main_window.moveCenter(screen.availableGeometry().center())
			self.move(main_window.topLeft())

	def set_status(self, status: str):
		self.status_bar.showMessage(status)

	def toast_clicked(self):
		selected: DriveListItem = self.drives_list.currentItem()
		if selected is None or self.drives_list.is_toasting(selected):
			msg_box = QMessageBox(self)
			msg_box.setIcon(QMessageBox.Icon.Warning)
			msg_box.setText('Select a flash drive to toast')
			msg_box.setStandardButtons(QMessageBox.StandardButton.Ok)
			msg_box.exec()
		else:
			self.try_start_thread(selected)

	def try_start_thread(self, selected: DriveListItem):
		# Prevent clicking on it again
		self.drives_list.set_toasting(selected)
		self.drives_list.clearSelection()

		# Create progress bar
		progress_bar = QProgressBar()
		self.progress_area.addWidget(progress_bar, 0, QtCore.Qt.AlignmentFlag.AlignTop)

		# Wrap parameters in a data class
		params = ToastThreadParams(selected.devstring, selected.devpath, self.distro_widget.get_current(),
			self.started_signal, self.progress_signal, self.finished_signal, progress_bar)

		# Start thread
		thread = ToastThread(params)
		self.threads[selected.devstring] = thread
		self.parameters[selected.devstring] = params
		self.started_signal.connect(self.toaster_started)
		self.finished_signal.connect(self.toaster_finished)
		thread.start()

	@pyqtSlot(str, 'qint64', name='toaster_signaled')
	def toaster_started(self, devstr: str, max_bytes: int):
		# print(f"Signal signaled: start {devstr}, size {max_bytes}")
		bar: QProgressBar = self.parameters[devstr].progress_bar
		bar.setMinimum(0)
		# QProgressBar's range is limited to a signed 32-bit int.
		bar.setMaximum(max(0, min(max_bytes, 2147483647)))
		bar.setValue(0)

	@pyqtSlot(str, name='toaster_signaled')
	def toaster_signaled(self, devstr: str):
		params = self.parameters[devstr]
		bar: QProgressBar = params.progress_bar
		written: int = params.written
		total = written
		# Scale byte counts for images larger than the progress bar's
		# maximum (32 bit INT_MAX), to avoid an overflow
		bar_max = bar.maximum()
		if params.size > bar_max > 0:
			total = min(bar_max, total * bar_max // params.size)
		bar.setValue(total)
		# print(f"Signal signaled: {written} bytes written on {devstr} in total")

	@pyqtSlot(str, int, str, name='toaster_finished')
	def toaster_finished(self, devstring: str, return_code_like_its_1984: int, strerror: str):
		msg_box = QMessageBox(self)
		msg_box.setStandardButtons(QMessageBox.StandardButton.Ok)

		if return_code_like_its_1984 == 0:
			msg_box.setIcon(QMessageBox.Icon.Information)
			# Probably useless, but still...
			if devstring in self.parameters:
				subprocess.call(['sudo', 'eject', self.parameters[devstring].dev_path])
			msg_box.setText("Done toasting! Remove " + devstring)
		elif return_code_like_its_1984 == 1:
			msg_box.setIcon(QMessageBox.Icon.Critical)
			msg_box.setText(f'Cannot open file: {strerror}')
		else:
			msg_box.setIcon(QMessageBox.Icon.Critical)
			msg_box.setText(f'Fatal error: {strerror}')

		# It should always be there, buuuut...
		if devstring in self.parameters:
			delete_that_bar: QProgressBar = self.parameters[devstring].progress_bar
			self.progress_area.removeWidget(delete_that_bar)
			delete_that_bar.deleteLater()
			# since someone on Stack Overflow uses it... https://stackoverflow.com/a/5942786
			# noinspection PyUnusedLocal
			delete_that_bar = None
			del self.parameters[devstring]
		self.drives_list.unset_toasting(devstring)
		del self.threads[devstring]
		self.drives_list.refresh()

		msg_box.exec()

	# Good example (the only one that exists, actually): https://stackoverflow.com/q/38142809
	@pyqtSlot(QDBusMessage, name='handle_dbus_add')
	def handle_dbus_add(self, msg: QDBusMessage):
		if 'org.freedesktop.UDisks2.Drive' in msg.arguments()[1]:
			vendor = msg.arguments()[1]['org.freedesktop.UDisks2.Drive']['Vendor']
			model = msg.arguments()[1]['org.freedesktop.UDisks2.Drive']['Model']
			# serial = msg.arguments()[1]['org.freedesktop.UDisks2.Drive']['Serial']
			print(f"Dbus detected new device: {vendor} {model}")
			self.drives_list.refresh()

	@pyqtSlot(QDBusMessage, name='handle_dbus_remove')
	def handle_dbus_remove(self, msg: QDBusMessage):
		if 'org.freedesktop.UDisks2.Drive' in msg.arguments()[1]:
			print(f"Dbus detected device removal")
			self.drives_list.refresh()


class DistroList(QWidget):
	def __init__(self, distros: List[Distro]):
		# noinspection PyArgumentList
		super().__init__()
		self.list = distros
		self.position = 0

		grid = QGridLayout()
		# Three columns: sides fixed, center can expand
		grid.setColumnStretch(0, 0)
		grid.setColumnStretch(1, 1)
		grid.setColumnStretch(2, 0)
		self.setLayout(grid)

		icon = QIcon()
		# TODO: better shortcuts than Alt+letter
		# TODO: no text, just buttons. LARGE buttons.
		# noinspection PyArgumentList
		grid.addWidget(make_button('&Previous', self.scroll_left, icon.fromTheme('arrow-left')), 2, 0)
		# noinspection PyArgumentList
		grid.addWidget(make_button('&Next', self.scroll_right, icon.fromTheme('arrow-right')), 2, 2)

		# Icon
		self.icon_widget = QLabel(self)
		self.icon_widget.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
		# noinspection PyArgumentList
		grid.addWidget(self.icon_widget, 1, 0, 1, 3)

		self.title_widget = QLabel(self)
		self.title_widget.setAlignment(QtCore.Qt.AlignmentFlag.AlignCenter)
		# noinspection PyArgumentList
		grid.addWidget(self.title_widget, 2, 1)

		self.description_widget = QLabel(self)
		# self.description_widget.setAlignment(QtCore.Qt.AlignCenter)
		self.description_widget.setWordWrap(True)
		# noinspection PyArgumentList
		grid.addWidget(self.description_widget, 3, 1)
		# Spanning all three columns: grid.addWidget(self.description_widget, 3, 0, 1, 3)

		self.set_distro(self.list[0])

	def set_distro(self, distro: Distro):
		self.title_widget.setText(f"<h2>{distro.name}</h2>")
		self.description_widget.setText(distro.description)
		self.icon_widget.setPixmap(distro.rendered_logo)

	def scroll_left(self):
		self.position -= 1
		if self.position < 0:
			self.position = len(self.list) - 1
		self.set_distro(self.list[self.position])

	def scroll_right(self):
		self.position += 1
		self.position %= len(self.list)
		self.set_distro(self.list[self.position])

	def get_current(self) -> Distro:
		return self.list[self.position]


class ToastThread(QThread):
	def __init__(self, params: ToastThreadParams):
		QThread.__init__(self)
		# self.begin_time = QDateTime()
		# self.end_time = QDateTime()
		self.params = params

	def __del__(self):
		self.wait()

	def run(self):
		try:
			with self.params:
				self.params.started_signal.emit(self.params.devstring, self.params.size)
				# self.begin_time.currentDateTime()

				self.params.written = 0
				while True:
					sent = sendfile.sendfile(self.params.open_dev.fileno(), self.params.open_iso.fileno(), self.params.written, 65536)
					os.fsync(self.params.open_dev.fileno())
					if sent == 0:
						# end of file
						break
					self.params.written += sent
					self.params.progress_signal.emit(self.params.devstring)

				# while True:
				# 	chunk = self.params.open_iso.read(65536)
				# 	if not chunk:
				# 		# end of file
				# 		break
				# 	sent = self.params.open_dev.write(chunk)
				# 	if sent < len(chunk):
				# 		raise IOError(f"Wrote {sent} bytes out of {len(chunk)} read")
				# 	self.params.written += sent
				# 	self.params.progress_signal.emit(self.params.devstring)

				# self.end_time.currentDateTime()
		except FileNotFoundError as e:
			self.params.finished_signal.emit(self.params.devstring, 1, e.strerror)
			return
		except Exception as e:
			self.params.finished_signal.emit(self.params.devstring, 2, e.__class__.__name__)
			return
		self.params.finished_signal.emit(self.params.devstring, 0, "")


if __name__ == '__main__':
	app = QApplication(sys.argv)
	ex = Toaster(app.arguments())
	sys.exit(app.exec())
