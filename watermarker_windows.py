"""
Simple Watermarker GUI for Windows
Requirements:
  - Python 3.8+
  - PyQt5 (or PySide6 with small edits)
  - Pillow

Features implemented (core):
  - Import images (file dialog / folder / drag & drop)
  - Thumbnail list with filenames
  - Preview with real-time watermark rendering
  - Text watermark (content, font weight/italic, size)
  - Opacity, rotation, scale
  - Position presets (9-grid) and manual drag in preview
  - Export to PNG/JPEG, output folder selection, prevent export to original folder
  - Export naming rules: keep, add prefix, add suffix
  - Batch export
  - Save/load templates (JSON) and auto-load last settings on startup

Notes:
  - This is a single-file prototype designed to be readable and extendable.
  - For production consider better error handling, threading for large batches, font selector, and more image operations.

"""

import sys
import os
import json
from pathlib import Path
from typing import List, Tuple

from PIL import Image, ImageDraw, ImageFont, ImageEnhance
from PyQt5 import QtCore, QtGui, QtWidgets

APP_DIR = Path(QtCore.QStandardPaths.writableLocation(QtCore.QStandardPaths.AppDataLocation))
APP_DIR.mkdir(parents=True, exist_ok=True)
TEMPLATES_FILE = APP_DIR / "watermarker_templates.json"
LAST_STATE_FILE = APP_DIR / "watermarker_last.json"

# ---------- Helper functions ----------

def load_font(family: str = "Arial", size: int = 40, bold: bool = False, italic: bool = False) -> ImageFont.FreeTypeFont:
    # Try to find a system TTF for the requested family (best-effort). Fallback to default PIL font.
    # On Windows, fonts are in C:\Windows\Fonts
    font_paths = []
    win_fonts = Path("C:/Windows/Fonts")
    if win_fonts.exists():
        for p in win_fonts.iterdir():
            name = p.name.lower()
            if family.lower() in name and name.endswith((".ttf", ".otf")):
                font_paths.append(str(p))
    # if not found, try DejaVu
    if not font_paths:
        common = [
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
        ]
        for p in common:
            if Path(p).exists():
                font_paths.append(p)
    try:
        if font_paths:
            return ImageFont.truetype(font_paths[0], size=size)
    except Exception:
        pass
    return ImageFont.load_default()


def pil_image_to_qpixmap(pil_image: Image.Image) -> QtGui.QPixmap:
    if pil_image.mode != "RGBA":
        pil_image = pil_image.convert("RGBA")
    data = pil_image.tobytes("raw", "RGBA")
    qimg = QtGui.QImage(data, pil_image.width, pil_image.height, QtGui.QImage.Format_RGBA8888)
    return QtGui.QPixmap.fromImage(qimg)


# ---------- Core watermark rendering ----------

def render_text_watermark_base(text: str, font: ImageFont.FreeTypeFont, fill=(255, 255, 255, 255)) -> Image.Image:
    # Create an image that tightly bounds the text
    dummy = Image.new("RGBA", (10, 10), (0, 0, 0, 0))
    draw = ImageDraw.Draw(dummy)
    # 使用 textbbox 获取文字尺寸
    bbox = draw.textbbox((0, 0), text, font=font)  # 返回 (x0, y0, x1, y1)
    w, h = bbox[2] - bbox[0], bbox[3] - bbox[1]
    im = Image.new("RGBA", (w + 4, h + 4), (0, 0, 0, 0))
    draw = ImageDraw.Draw(im)
    draw.text((2, 2), text, font=font, fill=fill)
    return im


def apply_watermark_to_image(base: Image.Image, watermark_im: Image.Image, position: Tuple[int, int], opacity: float,
                             rotation: float = 0.0, scale: float = 1.0) -> Image.Image:
    # base: RGBA or RGB
    if base.mode != "RGBA":
        base = base.convert("RGBA")
    # scale watermark
    if scale != 1.0:
        new_size = (max(1, int(watermark_im.width * scale)), max(1, int(watermark_im.height * scale)))
        watermark_im = watermark_im.resize(new_size, resample=Image.LANCZOS)
    # rotation
    if rotation != 0:
        watermark_im = watermark_im.rotate(rotation, expand=True, resample=Image.BICUBIC)
    # apply opacity
    if opacity < 1.0:
        alpha = watermark_im.split()[3]
        alpha = ImageEnhance.Brightness(alpha).enhance(opacity)
        watermark_im.putalpha(alpha)
    # paste
    out = base.copy()
    x, y = position
    out.paste(watermark_im, (int(x), int(y)), watermark_im)
    return out


# ---------- GUI Classes ----------

class DraggableWatermark(QtWidgets.QLabel):
    # A QLabel overlay that can be dragged to position the watermark on the preview
    moved = QtCore.pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setCursor(QtCore.Qt.OpenHandCursor)
        self._dragging = False
        self.offset = QtCore.QPoint(0, 0)

    def mousePressEvent(self, event):
        if event.button() == QtCore.Qt.LeftButton:
            self._dragging = True
            self.setCursor(QtCore.Qt.ClosedHandCursor)
            self.offset = event.pos()
            event.accept()
        else:
            event.ignore()

    def mouseMoveEvent(self, event):
        if self._dragging:
            newpos = self.mapToParent(event.pos() - self.offset)
            self.move(newpos)
            self.moved.emit()
            event.accept()
        else:
            event.ignore()

    def mouseReleaseEvent(self, event):
        if event.button() == QtCore.Qt.LeftButton:
            self._dragging = False
            self.setCursor(QtCore.Qt.OpenHandCursor)
            event.accept()
        else:
            event.ignore()


class ThumbnailListWidget(QtWidgets.QListWidget):
    def __init__(self, main_window, parent=None):
        super().__init__(parent)
        self.main_window = main_window  # 保存引用
        self.setIconSize(QtCore.QSize(120, 80))
        self.setSelectionMode(QtWidgets.QAbstractItemView.SingleSelection)
        self.setResizeMode(QtWidgets.QListView.Adjust)
        self.setAcceptDrops(True)

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dragMoveEvent(self, event):
        event.acceptProposedAction()

    def dropEvent(self, event):
        urls = event.mimeData().urls()
        paths = [u.toLocalFile() for u in urls]
        self.main_window.add_files_or_folders(paths)  # 使用保存的引用


class PreviewWidget(QtWidgets.QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.base_pixmap = None
        self.watermark_pixmap = None
        self.scalef = 1.0

        self.label = QtWidgets.QLabel(self)
        self.label.setAlignment(QtCore.Qt.AlignCenter)
        self.overlay = DraggableWatermark(self)
        self.overlay.setAttribute(QtCore.Qt.WA_TransparentForMouseEvents, False)
        self.overlay.setStyleSheet("background: transparent")
        self.overlay.hide()

        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.label)

    def set_base_image(self, pixmap: QtGui.QPixmap):
        self.base_pixmap = pixmap
        self.refresh()

    def set_overlay_pixmap(self, pixmap: QtGui.QPixmap):
        self.watermark_pixmap = pixmap
        if pixmap is None:
            self.overlay.hide()
        else:
            self.overlay.setPixmap(pixmap)
            self.overlay.resize(pixmap.size())
            self.overlay.show()
        self.refresh()

    def resizeEvent(self, event):
        self.refresh()

    def refresh(self):
        if not self.base_pixmap:
            self.label.clear()
            return
        # scale base to fit label area while keeping aspect
        lbl_w = max(10, self.width())
        lbl_h = max(10, self.height())
        scaled = self.base_pixmap.scaled(lbl_w, lbl_h, QtCore.Qt.KeepAspectRatio, QtCore.Qt.SmoothTransformation)
        self.label.setPixmap(scaled)
        # reposition overlay relative to label's displayed pixmap
        self.scalef = scaled.width() / self.base_pixmap.width()
        # center of label where pixmap is drawn
        left = (self.width() - scaled.width()) // 2
        top = (self.height() - scaled.height()) // 2
        if self.watermark_pixmap:
            # if overlay has a geometry set by dragging, keep it; otherwise center
            if not self.overlay.isVisible():
                self.overlay.move(left + (scaled.width() - self.overlay.width()) // 2,
                                  top + (scaled.height() - self.overlay.height()) // 2)
            else:
                # Ensure overlay stays within pixmap area
                ox = self.overlay.x()
                oy = self.overlay.y()
                # if overlay placed off-area, clamp
                minx, miny = left, top
                maxx = left + scaled.width() - self.overlay.width()
                maxy = top + scaled.height() - self.overlay.height()
                ox = max(minx, min(ox, maxx))
                oy = max(miny, min(oy, maxy))
                self.overlay.move(int(ox), int(oy))
        else:
            self.overlay.hide()

    def get_watermark_position_on_image(self) -> Tuple[int, int]:
        # Return (x, y) in original image coordinates where watermark's top-left should be placed
        if not self.base_pixmap or not self.watermark_pixmap:
            return 0, 0
        scaled = self.label.pixmap()
        left = (self.width() - scaled.width()) // 2
        top = (self.height() - scaled.height()) // 2
        ox = self.overlay.x() - left
        oy = self.overlay.y() - top
        # convert to original image coordinates
        x = int(ox / self.scalef)
        y = int(oy / self.scalef)
        return x, y


class MainWindow(QtWidgets.QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Watermarker - Windows")
        self.resize(1100, 700)

        # State
        self.image_paths: List[Path] = []
        self.current_index = -1
        self.current_image: Image.Image = None

        # Watermark settings
        self.wm_text = "Sample Watermark"
        self.wm_font_family = "Arial"
        self.wm_font_size = 48
        self.wm_bold = False
        self.wm_italic = False
        self.wm_opacity = 0.6
        self.wm_rotation = 0.0
        self.wm_scale = 1.0
        self.wm_color = (255, 255, 255, 255)
        self.output_format = "PNG"
        self.output_folder = str(APP_DIR)
        self.naming_rule = "keep"
        self.prefix = "wm_"
        self.suffix = "_watermarked"

        self.setup_ui()
        self.load_last_state()

    def setup_ui(self):
        central = QtWidgets.QWidget()
        self.setCentralWidget(central)

        # Left: thumbnails
        self.thumb_list = ThumbnailListWidget(self, self)
        self.thumb_list.itemSelectionChanged.connect(self.on_thumb_selection)

        import_btn = QtWidgets.QPushButton("Import Files/Folders")
        import_btn.clicked.connect(self.on_import)

        clear_btn = QtWidgets.QPushButton("Clear")
        clear_btn.clicked.connect(self.clear_images)

        left_v = QtWidgets.QVBoxLayout()
        left_v.addWidget(import_btn)
        left_v.addWidget(clear_btn)
        left_v.addWidget(self.thumb_list)

        # Center: preview
        self.preview = PreviewWidget(self)
        self.preview.overlay.moved.connect(self.on_overlay_moved)

        # Right: controls
        ctrl = QtWidgets.QWidget()
        ctrl_layout = QtWidgets.QFormLayout(ctrl)

        # 在 setup_ui 的 ctrl_layout 中添加
        self.color_btn = QtWidgets.QPushButton()
        self.color_btn.setText("Select Color")
        self.color_btn.setStyleSheet(f"background-color: rgba{self.wm_color};")
        self.color_btn.clicked.connect(self.select_wm_color)
        ctrl_layout.addRow("Watermark color:", self.color_btn)

        # Watermark text
        self.text_edit = QtWidgets.QLineEdit(self.wm_text)
        self.text_edit.textChanged.connect(self.on_settings_changed)
        ctrl_layout.addRow("Watermark text:", self.text_edit)

        # Font size
        self.font_spin = QtWidgets.QSpinBox()
        self.font_spin.setRange(8, 400)
        self.font_spin.setValue(self.wm_font_size)
        self.font_spin.valueChanged.connect(self.on_settings_changed)
        ctrl_layout.addRow("Font size:", self.font_spin)

        # Bold / Italic
        hfi = QtWidgets.QHBoxLayout()
        self.bold_cb = QtWidgets.QCheckBox("Bold")
        self.bold_cb.setChecked(self.wm_bold)
        self.bold_cb.stateChanged.connect(self.on_settings_changed)
        self.italic_cb = QtWidgets.QCheckBox("Italic")
        self.italic_cb.setChecked(self.wm_italic)
        self.italic_cb.stateChanged.connect(self.on_settings_changed)
        # hfi.addWidget(self.bold_cb)
        # hfi.addWidget(self.italic_cb)
        # ctrl_layout.addRow("Font style:", hfi)

        # Opacity
        self.opacity_slider = QtWidgets.QSlider(QtCore.Qt.Horizontal)
        self.opacity_slider.setRange(0, 100)
        self.opacity_slider.setValue(int(self.wm_opacity * 100))
        self.opacity_slider.valueChanged.connect(self.on_settings_changed)
        ctrl_layout.addRow("Opacity:", self.opacity_slider)

        # Rotation
        self.rotation_slider = QtWidgets.QSlider(QtCore.Qt.Horizontal)
        self.rotation_slider.setRange(-180, 180)
        self.rotation_slider.setValue(int(self.wm_rotation))
        self.rotation_slider.valueChanged.connect(self.on_settings_changed)
        ctrl_layout.addRow("Rotation:", self.rotation_slider)

        # Scale
        self.scale_spin = QtWidgets.QDoubleSpinBox()
        self.scale_spin.setRange(0.1, 10.0)
        self.scale_spin.setSingleStep(0.1)
        self.scale_spin.setValue(self.wm_scale)
        self.scale_spin.valueChanged.connect(self.on_settings_changed)
        ctrl_layout.addRow("Scale:", self.scale_spin)

        # Position presets (9-grid)
        pos_widget = QtWidgets.QWidget()
        pos_grid = QtWidgets.QGridLayout(pos_widget)

        positions = [
            (0, 0, "Top-Left"), (0, 1, "Top-Center"), (0, 2, "Top-Right"),
            (1, 0, "Center-Left"), (1, 1, "Center"), (1, 2, "Center-Right"),
            (2, 0, "Bottom-Left"), (2, 1, "Bottom-Center"), (2, 2, "Bottom-Right"),
        ]

        for r, c, label in positions:
            btn = QtWidgets.QPushButton(label)
            btn.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Expanding)
            btn.clicked.connect(lambda _, l=label: self.apply_preset_position(l))
            pos_grid.addWidget(btn, r, c)

        for i in range(3):
            pos_grid.setColumnStretch(i, 1)
            pos_grid.setRowStretch(i, 1)

        ctrl_layout.addRow("Presets:", pos_widget)

        # Rotation and Drag note
        ctrl_layout.addRow(QtWidgets.QLabel("You can also drag the watermark on the preview."))

        # Output options
        format_combo = QtWidgets.QComboBox()
        format_combo.addItems(["PNG", "JPEG"])
        format_combo.setCurrentText(self.output_format)
        format_combo.currentTextChanged.connect(self.on_output_format_changed)
        ctrl_layout.addRow("Output format:", format_combo)

        out_btn = QtWidgets.QPushButton("Select Output Folder")
        out_btn.clicked.connect(self.select_output_folder)
        ctrl_layout.addRow("Output folder:", out_btn)

        self.name_combo = QtWidgets.QComboBox()
        self.name_combo.addItems(["keep", "prefix", "suffix"])
        self.name_combo.setCurrentText(self.naming_rule)
        self.name_combo.currentTextChanged.connect(self.on_naming_changed)
        ctrl_layout.addRow("Naming rule:", self.name_combo)

        self.prefix_edit = QtWidgets.QLineEdit(self.prefix)
        self.suffix_edit = QtWidgets.QLineEdit(self.suffix)
        self.prefix_edit.textChanged.connect(self.on_naming_changed)
        self.suffix_edit.textChanged.connect(self.on_naming_changed)
        ctrl_layout.addRow("Prefix:", self.prefix_edit)
        ctrl_layout.addRow("Suffix:", self.suffix_edit)

        # Resize options (optional advanced)
        resize_group = QtWidgets.QGroupBox("Resize on export (optional)")
        rg_layout = QtWidgets.QFormLayout(resize_group)
        self.resize_mode = QtWidgets.QComboBox()
        self.resize_mode.addItems(["None", "Width", "Height", "Percent"])
        self.resize_mode.currentTextChanged.connect(lambda _: None)
        self.resize_value = QtWidgets.QSpinBox()
        self.resize_value.setRange(1, 10000)
        self.resize_value.setValue(100)
        rg_layout.addRow(self.resize_mode, self.resize_value)
        ctrl_layout.addRow(resize_group)

        # Templates
        tbox = QtWidgets.QHBoxLayout()
        self.load_template_btn = QtWidgets.QPushButton("Load Template")
        self.save_template_btn = QtWidgets.QPushButton("Save Template")
        self.manage_templates_btn = QtWidgets.QPushButton("Manage Templates")
        self.load_template_btn.clicked.connect(self.on_load_template)
        self.save_template_btn.clicked.connect(self.on_save_template)
        self.manage_templates_btn.clicked.connect(self.on_manage_templates)
        tbox.addWidget(self.load_template_btn)
        tbox.addWidget(self.save_template_btn)
        tbox.addWidget(self.manage_templates_btn)
        ctrl_layout.addRow("Templates:", tbox)

        # Export
        self.preview_btn = QtWidgets.QPushButton("Refresh Preview")
        self.preview_btn.clicked.connect(self.update_preview)
        self.export_btn = QtWidgets.QPushButton("Export All")
        self.export_btn.clicked.connect(self.export_all)
        ctrl_layout.addRow(self.preview_btn, self.export_btn)

        # Layout assembly
        main_layout = QtWidgets.QHBoxLayout(central)
        main_layout.addLayout(left_v, 2)
        main_layout.addWidget(self.preview, 5)
        main_layout.addWidget(ctrl, 3)

    # ---------- File management ----------
    def select_wm_color(self):
        color = QtWidgets.QColorDialog.getColor(QtGui.QColor(*self.wm_color[:3]), self, "Select Watermark Color")
        if color.isValid():
            # 更新颜色，保持 alpha 不变
            self.wm_color = (color.red(), color.green(), color.blue(), int(self.wm_opacity * 255))
            self.color_btn.setStyleSheet(f"background-color: rgba{self.wm_color});")
            self.update_preview()
            self.save_last_state()

    def on_import(self):
        menu = QtWidgets.QMenu()
        file_action = menu.addAction("Import Files")
        folder_action = menu.addAction("Import Folder")
        action = menu.exec_(QtGui.QCursor.pos())  # 在鼠标位置弹出

        if action == file_action:
            files, _ = QtWidgets.QFileDialog.getOpenFileNames(
                self, "Select Images", str(Path.home()), "Images (*.png *.jpg *.jpeg *.bmp *.gif)"
            )
            if files:
                self.add_files_or_folders(files)

        elif action == folder_action:
            folder = QtWidgets.QFileDialog.getExistingDirectory(
                self, "Select Folder", str(Path.home())
            )
            if folder:
                self.add_files_or_folders([folder])

    def add_files_or_folders(self, paths: List[str]):
        new_paths = []
        for p in paths:
            p = Path(p)
            if p.is_dir():
                for f in p.rglob("*"):
                    if f.suffix.lower() in [".png", ".jpg", ".jpeg", ".bmp", ".gif"]:
                        new_paths.append(f)
            elif p.is_file() and p.suffix.lower() in [".png", ".jpg", ".jpeg", ".bmp", ".gif"]:
                new_paths.append(p)
        # dedupe
        added = 0
        for np in new_paths:
            if np not in self.image_paths:
                self.image_paths.append(np)
                item = QtWidgets.QListWidgetItem(np.name)
                # create thumbnail
                try:
                    im = Image.open(np)
                    im.thumbnail((240, 160))
                    pix = pil_image_to_qpixmap(im)
                    item.setIcon(QtGui.QIcon(pix))
                except Exception:
                    pass
                self.thumb_list.addItem(item)
                added += 1
        if added > 0:
            self.thumb_list.setCurrentRow(0)

    def clear_images(self):
        self.image_paths.clear()
        self.thumb_list.clear()
        self.current_index = -1
        self.current_image = None
        self.preview.set_base_image(None)
        self.preview.set_overlay_pixmap(None)

    def on_thumb_selection(self):
        row = self.thumb_list.currentRow()
        if row < 0 or row >= len(self.image_paths):
            return
        self.current_index = row
        self.load_current_image()

    def load_current_image(self):
        if self.current_index < 0 or self.current_index >= len(self.image_paths):
            return
        p = self.image_paths[self.current_index]
        try:
            im = Image.open(p)
            self.current_image = im.convert("RGBA")
            pix = pil_image_to_qpixmap(self.current_image)
            self.preview.set_base_image(pix)
            self.update_preview()
        except Exception as e:
            QtWidgets.QMessageBox.warning(self, "Open image failed", str(e))

    # ---------- Watermark controls ----------
    def on_settings_changed(self):
        self.wm_text = self.text_edit.text()
        self.wm_font_size = self.font_spin.value()
        self.wm_bold = self.bold_cb.isChecked()
        self.wm_italic = self.italic_cb.isChecked()
        self.wm_opacity = self.opacity_slider.value() / 100.0
        self.wm_rotation = self.rotation_slider.value()
        self.wm_scale = self.scale_spin.value()
        self.prefix = self.prefix_edit.text()
        self.suffix = self.suffix_edit.text()
        self.update_preview()
        self.save_last_state()

    def on_overlay_moved(self):
        # update internal state when user drags
        pass

    def apply_preset_position(self, label: str):
        if self.current_image is None:
            return

        base_w, base_h = self.current_image.size
        overlay = self.preview.overlay
        if not overlay.pixmap():
            return
        wm_w = overlay.pixmap().width()
        wm_h = overlay.pixmap().height()

        # 九宫格坐标计算
        positions = {
            "Top-Left": (0, 0),
            "Top-Center": ((base_w - wm_w) // 2, 0),
            "Top-Right": (base_w - wm_w, 0),
            "Center-Left": (0, (base_h - wm_h) // 2),
            "Center": ((base_w - wm_w) // 2, (base_h - wm_h) // 2),
            "Center-Right": (base_w - wm_w, (base_h - wm_h) // 2),
            "Bottom-Left": (0, base_h - wm_h),
            "Bottom-Center": ((base_w - wm_w) // 2, base_h - wm_h),
            "Bottom-Right": (base_w - wm_w, base_h - wm_h),
        }

        if label not in positions:
            return

        x, y = positions[label]

        # 将原图坐标映射到预览控件坐标
        lbl_pix = self.preview.label.pixmap()
        if not lbl_pix:
            return
        scaled_w = lbl_pix.width()
        scaled_h = lbl_pix.height()
        scale_x = scaled_w / base_w
        scale_y = scaled_h / base_h
        left = (self.preview.width() - scaled_w) // 2
        top = (self.preview.height() - scaled_h) // 2

        overlay.move(int(left + x * scale_x), int(top + y * scale_y))
        self.preview.refresh()

    def update_preview(self):
        # Build watermark image using PIL then convert to QPixmap and set overlay
        if self.current_image is None:
            return
        font = load_font(self.wm_font_family, size=self.wm_font_size, bold=self.wm_bold, italic=self.wm_italic)
        base_wm = render_text_watermark_base(self.wm_text or "", font, fill=(self.wm_color[0], self.wm_color[1], self.wm_color[2], 255))
        # apply rotation and scale to watermark pix
        wm_for_q = base_wm.copy()
        if self.wm_scale != 1.0:
            newsize = (max(1, int(wm_for_q.width * self.wm_scale)), max(1, int(wm_for_q.height * self.wm_scale)))
            wm_for_q = wm_for_q.resize(newsize, Image.LANCZOS)
        if self.wm_rotation != 0:
            wm_for_q = wm_for_q.rotate(self.wm_rotation, expand=True)
        # apply opacity for preview
        alpha = wm_for_q.split()[3]
        alpha = ImageEnhance.Brightness(alpha).enhance(self.wm_opacity)
        wm_for_q.putalpha(alpha)
        pix = pil_image_to_qpixmap(wm_for_q)
        self.preview.set_overlay_pixmap(pix)
        # position overlay at center by default
        self.preview.refresh()

    # ---------- Output / Export ----------
    def on_output_format_changed(self, fmt: str):
        self.output_format = fmt

    def select_output_folder(self):
        folder = QtWidgets.QFileDialog.getExistingDirectory(self, "Select output folder", str(Path.home()))
        if folder:
            self.output_folder = folder
            self.save_last_state()

    def on_naming_changed(self):
        self.naming_rule = self.name_combo.currentText()
        self.prefix = self.prefix_edit.text()
        self.suffix = self.suffix_edit.text()
        self.save_last_state()

    def export_all(self):
        if not self.image_paths:
            QtWidgets.QMessageBox.information(self, "Nothing to export", "Please import some images first.")
            return
        out_folder = Path(self.output_folder)
        if not out_folder.exists():
            try:
                out_folder.mkdir(parents=True)
            except Exception as e:
                QtWidgets.QMessageBox.warning(self, "Cannot create folder", str(e))
                return
        # Prevent export to original folder by default
        for p in self.image_paths:
            if p.parent == out_folder:
                QtWidgets.QMessageBox.warning(self, "Export folder error", f"Output folder cannot be the same as the source folder: {p.parent}")
                return
        # iterate
        total = len(self.image_paths)
        progress = QtWidgets.QProgressDialog("Exporting...", "Cancel", 0, total, self)
        progress.setWindowModality(QtCore.Qt.WindowModal)
        for i, p in enumerate(self.image_paths):
            if progress.wasCanceled():
                break
            progress.setValue(i)
            QtWidgets.QApplication.processEvents()
            try:
                im = Image.open(p).convert("RGBA")
                wm_render = render_text_watermark_base(self.wm_text or "", load_font(self.wm_font_family, size=self.wm_font_size))
                out_im = apply_watermark_to_image(im, wm_render, self.preview.get_watermark_position_on_image(), self.wm_opacity, rotation=self.wm_rotation, scale=self.wm_scale)
                # resize if needed
                mode = self.resize_mode.currentText()
                if mode != "None":
                    v = self.resize_value.value()
                    if mode == "Width":
                        wpercent = v / out_im.width
                        newh = int(out_im.height * wpercent)
                        out_im = out_im.resize((v, newh), Image.LANCZOS)
                    elif mode == "Height":
                        hpercent = v / out_im.height
                        neww = int(out_im.width * hpercent)
                        out_im = out_im.resize((neww, v), Image.LANCZOS)
                    elif mode == "Percent":
                        neww = int(out_im.width * (v / 100.0))
                        newh = int(out_im.height * (v / 100.0))
                        out_im = out_im.resize((neww, newh), Image.LANCZOS)
                # naming
                name = p.name
                if self.naming_rule == "keep":
                    out_name = name
                elif self.naming_rule == "prefix":
                    out_name = self.prefix + name
                else:
                    out_name = p.stem + self.suffix + p.suffix
                full_out = out_folder / out_name
                if self.output_format == "PNG":
                    out_im.save(full_out.with_suffix('.png'))
                else:
                    # JPEG doesn't support alpha channel; convert to RGB with white bg
                    rgb = Image.new("RGB", out_im.size, (255, 255, 255))
                    rgb.paste(out_im, mask=out_im.split()[3])
                    rgb.save(full_out.with_suffix('.jpg'), quality=95)
            except Exception as e:
                print("Export failed for", p, e)
        progress.setValue(total)
        QtWidgets.QMessageBox.information(self, "Export finished", "Export finished.")

    # ---------- Templates and state ----------
    def on_save_template(self):
        templates = {}
        if TEMPLATES_FILE.exists():
            try:
                templates = json.loads(TEMPLATES_FILE.read_text(encoding='utf-8'))
            except Exception:
                templates = {}
        name, ok = QtWidgets.QInputDialog.getText(self, "Template name", "Enter template name:")
        if not ok or not name:
            return
        templates[name] = self._current_settings_dict()
        TEMPLATES_FILE.write_text(json.dumps(templates, indent=2), encoding='utf-8')
        QtWidgets.QMessageBox.information(self, "Saved", f"Template '{name}' saved.")

    def on_load_template(self):
        if not TEMPLATES_FILE.exists():
            QtWidgets.QMessageBox.information(self, "No templates", "No templates saved yet.")
            return
        try:
            templates = json.loads(TEMPLATES_FILE.read_text(encoding='utf-8'))
        except Exception:
            QtWidgets.QMessageBox.warning(self, "Load failed", "Failed to read templates file.")
            return
        items = list(templates.keys())
        if not items:
            QtWidgets.QMessageBox.information(self, "No templates", "No templates saved yet.")
            return
        item, ok = QtWidgets.QInputDialog.getItem(self, "Choose template", "Template:", items, 0, False)
        if not ok or not item:
            return
        self._apply_settings_dict(templates[item])
        self.update_preview()

    def on_manage_templates(self):
        # simple manager: show list and allow delete
        if not TEMPLATES_FILE.exists():
            QtWidgets.QMessageBox.information(self, "No templates", "No templates saved yet.")
            return
        templates = json.loads(TEMPLATES_FILE.read_text(encoding='utf-8'))
        dlg = QtWidgets.QDialog(self)
        dlg.setWindowTitle("Manage templates")
        layout = QtWidgets.QVBoxLayout(dlg)
        listw = QtWidgets.QListWidget()
        listw.addItems(list(templates.keys()))
        del_btn = QtWidgets.QPushButton("Delete selected")
        def do_delete():
            row = listw.currentRow()
            if row < 0: return
            key = listw.currentItem().text()
            templates.pop(key, None)
            listw.takeItem(row)
            TEMPLATES_FILE.write_text(json.dumps(templates, indent=2), encoding='utf-8')
        del_btn.clicked.connect(do_delete)
        layout.addWidget(listw)
        layout.addWidget(del_btn)
        dlg.exec_()

    def _current_settings_dict(self):
        return {
            'wm_text': self.wm_text,
            'wm_font_family': self.wm_font_family,
            'wm_font_size': self.wm_font_size,
            'wm_bold': self.wm_bold,
            'wm_italic': self.wm_italic,
            'wm_opacity': self.wm_opacity,
            'wm_rotation': self.wm_rotation,
            'wm_scale': self.wm_scale,
            'wm_color': self.wm_color,
            'output_format': self.output_format,
            'naming_rule': self.naming_rule,
            'prefix': self.prefix,
            'suffix': self.suffix,
        }

    def _apply_settings_dict(self, d: dict):
        self.wm_text = d.get('wm_text', self.wm_text)
        self.wm_font_family = d.get('wm_font_family', self.wm_font_family)
        self.wm_font_size = d.get('wm_font_size', self.wm_font_size)
        self.wm_bold = d.get('wm_bold', self.wm_bold)
        self.wm_italic = d.get('wm_italic', self.wm_italic)
        self.wm_opacity = d.get('wm_opacity', self.wm_opacity)
        self.wm_rotation = d.get('wm_rotation', self.wm_rotation)
        self.wm_scale = d.get('wm_scale', self.wm_scale)
        self.wm_color = tuple(d.get('wm_color', self.wm_color))
        self.output_format = d.get('output_format', self.output_format)
        self.naming_rule = d.get('naming_rule', self.naming_rule)
        self.prefix = d.get('prefix', self.prefix)
        self.suffix = d.get('suffix', self.suffix)
        # update UI
        self.text_edit.setText(self.wm_text)
        self.font_spin.setValue(self.wm_font_size)
        self.bold_cb.setChecked(self.wm_bold)
        self.italic_cb.setChecked(self.wm_italic)
        self.opacity_slider.setValue(int(self.wm_opacity * 100))
        self.rotation_slider.setValue(int(self.wm_rotation))
        self.scale_spin.setValue(self.wm_scale)
        self.name_combo.setCurrentText(self.naming_rule)
        self.prefix_edit.setText(self.prefix)
        self.suffix_edit.setText(self.suffix)

    def save_last_state(self):
        try:
            LAST_STATE_FILE.write_text(json.dumps(self._current_settings_dict(), indent=2), encoding='utf-8')
        except Exception:
            pass

    def load_last_state(self):
        if LAST_STATE_FILE.exists():
            try:
                d = json.loads(LAST_STATE_FILE.read_text(encoding='utf-8'))
                self._apply_settings_dict(d)
                self.update_preview()
            except Exception:
                pass


# ---------- Run ----------

def main():
    app = QtWidgets.QApplication(sys.argv)
    w = MainWindow()
    w.show()
    sys.exit(app.exec_())


if __name__ == '__main__':
    main()
