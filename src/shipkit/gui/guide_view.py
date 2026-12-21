"""사용자 가이드 창: 화면에는 설명글을 두지 않는 대신, 패키지에 넣어 둔 docs/user-guide.md 를 앱 안에서 보여 준다."""
from __future__ import annotations

import re
from importlib import resources
from pathlib import Path
from typing import Optional

from PySide6.QtCore import QEvent, Qt, QTimer, QUrl
from PySide6.QtGui import QImage, QPixmap, QTextCursor, QTextDocument, QTextFormat
from PySide6.QtWidgets import QDialog, QHBoxLayout, QLabel, QScrollArea, QTextBrowser, QVBoxLayout, QWidget

from shipkit.gui import theme
from shipkit.gui.report_view import _decorate
from shipkit.gui.widgets import button, label

_open: Optional["GuideDialog"] = None


def guide_markdown() -> str:
    try:
        return (resources.files("shipkit") / "docs" / "user-guide.md").read_text(encoding="utf-8")
    except (OSError, TypeError) as e:
        return f"# 사용자 가이드\n\n가이드 파일을 찾지 못했습니다 ({e})."


def _slug(heading: str) -> str:
    """GitHub 식 제목 앵커: 소문자, 문장 부호 제거, 공백은 - (가이드의 목차 링크와 맞춘다)."""
    return re.sub(r"[^\w\s-]", "", heading.strip().lower()).replace(" ", "-")


def _anchor_headings(browser: QTextBrowser) -> None:
    """마크다운 제목마다 앵커 이름을 붙여, 목차의 #링크로 그 자리로 갈 수 있게 한다."""
    doc = browser.document()
    block = doc.begin()
    while block.isValid():
        if block.blockFormat().headingLevel() and block.text():
            cursor = QTextCursor(block)
            cursor.select(QTextCursor.SelectionType.BlockUnderCursor)
            fmt = cursor.charFormat()
            fmt.setAnchor(True)
            fmt.setAnchorNames([_slug(block.text())])
            cursor.mergeCharFormat(fmt)
        block = block.next()


def docs_dir() -> Path:
    return Path(str(resources.files("shipkit") / "docs"))


IMAGE_NAME = QTextFormat.Property.UserProperty + 1   # 줄인 그림에 원래 그림 이름(images/…png)을 남겨 둔다


def image_name(fmt) -> str:
    """그림 조각의 원래 이름 (docs 기준 상대 경로)."""
    return fmt.stringProperty(IMAGE_NAME) or fmt.name()


def _image_fragments(doc: QTextDocument):
    """문서 안의 그림 조각: (시작 위치, 길이, QTextImageFormat)."""
    block = doc.begin()
    while block.isValid():
        it = block.begin()
        while not it.atEnd():
            frag = it.fragment()
            if frag.isValid() and frag.charFormat().isImageFormat():
                yield frag.position(), frag.length(), frag.charFormat().toImageFormat()
            it += 1
        block = block.next()


class ImageDialog(QDialog):
    """가이드 그림을 원래 크기로 보는 창 (그림을 누르면 열린다)."""

    def __init__(self, parent: Optional[QWidget], path: Path):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowTitle("그림 크게 보기")
        pix = QPixmap(str(path))
        view = QLabel()
        view.setPixmap(pix)
        view.setCursor(Qt.CursorShape.PointingHandCursor)
        view.mousePressEvent = lambda _e: self.close()   # 그림을 다시 누르면 닫힌다
        area = QScrollArea()
        area.setWidget(view)
        area.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(area)
        screen = self.screen().availableGeometry() if self.screen() else None
        w, h = pix.width() + 24, pix.height() + 24
        if screen is not None:
            w, h = min(w, screen.width() - 40), min(h, screen.height() - 80)
        self.resize(w, h)


class GuideDialog(QDialog):
    """가이드를 읽는 창. 작업하면서 옆에 두고 볼 수 있게 모달이 아니다.

    그림(docs/images)은 창 너비에 맞춰 줄여 보이고, 누르면 원래 크기로 연다.
    """

    def __init__(self, parent: Optional[QWidget]):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.setWindowTitle("사용자 가이드")
        self.resize(1000, 820)
        self.setMinimumSize(560, 420)
        self.markdown = guide_markdown()
        self._fit_width = 0
        self._fit_timer = QTimer(self)
        self._fit_timer.setSingleShot(True)
        self._fit_timer.setInterval(120)
        self._fit_timer.timeout.connect(self._fit_images)

        self.browser = QTextBrowser()
        self.browser.setObjectName("report")
        self.browser.setOpenExternalLinks(True)  # #목차 링크는 창 안에서 이동
        self.browser.setSearchPaths([str(docs_dir())])
        self.browser.viewport().installEventFilter(self)
        self.browser.viewport().setMouseTracking(True)
        self._render()
        theme.on_change(self._render)

        bar = QHBoxLayout()
        bar.addWidget(label("", "muted"), 1)
        close = button("닫기", "primary")
        close.clicked.connect(self.close)
        bar.addWidget(close)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 14)
        layout.setSpacing(12)
        layout.addWidget(self.browser, 1)
        layout.addLayout(bar)

    def _render(self) -> None:
        self.browser.setMarkdown(self.markdown)
        _decorate(self.browser)
        _anchor_headings(self.browser)
        self._fit_width = 0
        self._fit_images()

    # ---- 그림: 창 너비에 맞추기, 누르면 크게
    def _fit_images(self) -> None:
        """그림을 창 너비에 맞춘다 (원래보다 크게 늘리지는 않음). 너비가 바뀔 때만 다시 계산한다."""
        doc = self.browser.document()
        avail = max(200, self.browser.viewport().width() - int(doc.documentMargin() * 2) - 24)
        if avail == self._fit_width:
            return
        self._fit_width = avail
        cursor = QTextCursor(doc)
        cursor.beginEditBlock()
        dpr = self.devicePixelRatioF() or 1.0
        for pos, length, fmt in list(_image_fragments(doc)):
            name = image_name(fmt)
            image = QImage(str(docs_dir() / name))
            if image.isNull():
                continue
            width = min(image.width(), avail)
            height = round(image.height() * width / image.width())
            # 문서는 그림을 매끄럽게 줄이지 않아 글씨가 깨지므로, 미리 매끄럽게 줄인 그림을 넣는다
            scaled = image.scaled(round(width * dpr), round(height * dpr), Qt.AspectRatioMode.IgnoreAspectRatio,
                                  Qt.TransformationMode.SmoothTransformation)
            scaled.setDevicePixelRatio(dpr)
            key = f"{name}#fit"   # 같은 이름으로 바꿔 넣어 창 크기를 바꿔도 그림이 쌓이지 않게
            doc.addResource(QTextDocument.ResourceType.ImageResource, QUrl(key), scaled)
            fmt.setName(key)
            fmt.setProperty(IMAGE_NAME, name)
            fmt.setWidth(width)
            fmt.setHeight(height)
            cursor.setPosition(pos)
            cursor.setPosition(pos + length, QTextCursor.MoveMode.KeepAnchor)
            cursor.setCharFormat(fmt)
        cursor.endEditBlock()

    def image_at(self, point) -> Optional[str]:
        """화면 위치의 그림 이름 (docs 기준 상대 경로). 그림이 아니면 None."""
        cursor = self.browser.cursorForPosition(point)
        for fmt in (cursor.charFormat(), self._next_format(cursor)):
            if fmt is not None and fmt.isImageFormat():
                return image_name(fmt.toImageFormat())
        return None

    @staticmethod
    def _next_format(cursor: QTextCursor):
        c = QTextCursor(cursor)
        if not c.movePosition(QTextCursor.MoveOperation.NextCharacter, QTextCursor.MoveMode.KeepAnchor):
            return None
        return c.charFormat()

    def open_image(self, name: str) -> Optional[ImageDialog]:
        path = docs_dir() / name
        if not path.is_file():
            return None
        dialog = ImageDialog(self, path)
        dialog.show()
        return dialog

    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        if obj is self.browser.viewport():
            kind = event.type()
            if kind == QEvent.Type.Resize:
                self._fit_timer.start()   # 창 크기를 끄는 동안에는 기다렸다가 한 번만
            elif kind == QEvent.Type.MouseMove:
                over = self.image_at(event.position().toPoint()) is not None
                obj.setCursor(Qt.CursorShape.PointingHandCursor if over else Qt.CursorShape.IBeamCursor)
            elif kind == QEvent.Type.MouseButtonRelease and event.button() == Qt.MouseButton.LeftButton:
                name = self.image_at(event.position().toPoint())
                if name and not self.browser.textCursor().hasSelection():
                    self.open_image(name)
                    return True
        return super().eventFilter(obj, event)


def show_guide(parent: Optional[QWidget]) -> GuideDialog:
    """가이드 창을 연다. 이미 열려 있으면 그 창을 앞으로 가져온다."""
    global _open
    if _open is not None:
        try:
            if _open.isVisible():
                _open.raise_()
                _open.activateWindow()
                return _open
        except RuntimeError:  # 이미 닫혀 지워진 창
            pass
        _open = None  # 닫혔지만 아직 지워지지 않은 창(지우기는 이벤트 루프가 돌 때)은 새로 연다
    dialog = GuideDialog(parent)
    dialog.destroyed.connect(lambda *_: globals().__setitem__("_open", None))
    _open = dialog
    dialog.show()
    return dialog
