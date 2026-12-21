"""배포 화면: ① 고르기 -> ② 확인 -> ③ 완료. 단계마다 화면 전체를 쓴다.

맨 위의 시작 전 점검 줄은 패키지를 만들기 전에 로컬 저장소·빌드·토큰 문제를 알려준다.
"""
from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from PySide6.QtCore import QSize, Qt, Signal
from PySide6.QtGui import QColor, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView, QButtonGroup, QCheckBox, QComboBox, QFrame, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
    QListWidget, QListWidgetItem, QMenu, QProgressBar, QPushButton, QScrollArea, QStackedWidget, QTableWidget,
    QTableWidgetItem, QTabWidget, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

from shipkit import build, history, packager, preflight, report, workflow
from shipkit.config import ProjectConfig
from shipkit.gui import theme
from shipkit.gui.context import AppContext
from shipkit.gui.build_dialog import BuildDialog
from shipkit.gui.remote_panel import RemotePanel
from shipkit.gui.report_view import show_report
from shipkit.gui.widgets import (
    Chip, CommandRow, DropFileList, ElidedLabel, LiveLineEdit, Section, StatusDelegate, Stepper, button, label, open_path,
)
from shipkit.models import FileChange, SourceInfo, Status
from shipkit.sources import git_local, providers

STEP_PICK, STEP_REVIEW, STEP_DONE = range(3)
STEP_NAMES = ("고르기", "확인", "완료")
TAB_REQUESTS, TAB_GIT, TAB_FILES, TAB_BUILD = range(4)
STATES = [("머지됨", "merged"), ("열림", "opened"), ("닫힘", "closed"), ("전체", "all")]
STATUS_TEXT = {Status.OK: "성공", Status.WARN: "경고", Status.ERROR: "실패", Status.SKIPPED: "제외"}
STATUS_TONE = {Status.OK: "success", Status.WARN: "warning", Status.ERROR: "danger", Status.SKIPPED: "neutral"}
FILTERS = [("all", "전체", None), ("error", "실패", Status.ERROR), ("warn", "경고", Status.WARN),
           ("ok", "성공", Status.OK), ("skipped", "제외", Status.SKIPPED)]
SERVICE_LABEL = {"gitlab": "GitLab MR", "github": "GitHub PR"}
EXPAND_LIMIT = 300  # 줄 수가 이보다 많으면 처음에 접어 둔다


def _table(headers: List[str]) -> QTableWidget:
    t = QTableWidget(0, len(headers))
    t.setObjectName("boxed")   # 카드 없이 표 자체에 테두리
    t.setHorizontalHeaderLabels(headers)
    t.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    t.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
    t.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    t.setShowGrid(False)
    t.verticalHeader().setVisible(False)
    t.verticalHeader().setDefaultSectionSize(38)
    t.setWordWrap(False)
    t.horizontalHeader().setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
    t.horizontalHeader().setHighlightSections(False)
    return t


def _bar() -> QHBoxLayout:
    row = QHBoxLayout()
    row.setSpacing(12)
    return row


class DeployPage(QWidget):
    add_project_requested = Signal()   # 빈 화면의 [프로젝트 추가]
    def __init__(self, ctx: AppContext):
        super().__init__()
        self.ctx = ctx
        # (프로젝트, 변경 목록, 출처 정보, 미리보기 결과, 배포 계획)
        self.prepared: Optional[Tuple[ProjectConfig, List[FileChange], SourceInfo, packager.PackageResult, list]] = None
        self.last_result: Optional[packager.PackageResult] = None
        self.done_commands: List[str] = []
        self.last_checks: List[preflight.Check] = []
        self._check_token = 0
        self._expanded = True
        self._build_ui()
        ctx.project_listeners.append(self._on_project_changed)
        ctx.connection_listeners.append(lambda: self.project is not None and self.run_preflight())
        theme.on_change(self._repaint_preview)
        ctx.runner.busy_changed.connect(self._set_busy)

    def _repaint_preview(self) -> None:
        """테마가 바뀌면 미리 칠해 둔 미리보기 글자색을 새 색으로 다시 칠한다."""
        if self.prepared is not None and self.last_result is None:
            project, changes, source, result, entries = self.prepared
            self._show_preview((project, changes, source, entries, result))

    @property
    def project(self) -> Optional[ProjectConfig]:
        return self.ctx.project

    # ------------------------------------------------------------------ 화면 구성
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(12)

        head = QHBoxLayout()
        titles = QVBoxLayout()
        titles.setSpacing(2)
        titles.addWidget(label("배포", "pageTitle"))
        self.mode_label = ElidedLabel("pageSubtitle")   # 길어도 화면 최소 폭을 밀어 올리지 않게 가운데를 줄인다
        titles.addWidget(self.mode_label)
        head.addLayout(titles, 1)
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.setTextVisible(False)
        self.progress.setFixedWidth(120)
        self.progress.setVisible(False)
        head.addWidget(self.progress, 0, Qt.AlignmentFlag.AlignVCenter)
        head.addSpacing(12)
        self.stepper = Stepper(STEP_NAMES)
        self.stepper.clicked.connect(self.go_step)
        head.addWidget(self.stepper, 0, Qt.AlignmentFlag.AlignVCenter)
        root.addLayout(head)

        root.addWidget(self._preflight_bar())

        self.steps = QStackedWidget()
        self.steps.addWidget(self._pick_step())
        self.steps.addWidget(self._review_step())
        self.steps.addWidget(self._done_step())
        root.addWidget(self.steps, 1)
        # 프로젝트가 없을 때: 안내 글과 바로 갈 수 있는 버튼
        self.empty_box = QWidget()
        empty = QVBoxLayout(self.empty_box)
        empty.setSpacing(12)
        empty.addStretch(1)
        self.empty_label = label("", "emptyText")
        self.empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        empty.addWidget(self.empty_label)
        self.add_project_btn = button("프로젝트 추가", "primary")
        self.add_project_btn.clicked.connect(self.add_project_requested.emit)
        empty.addWidget(self.add_project_btn, 0, Qt.AlignmentFlag.AlignHCenter)
        empty.addStretch(1)
        root.addWidget(self.empty_box, 1)

        # 단축키: Ctrl+Enter 다음 단계(미리보기 → 만들기), Esc 이전 단계 (② 확인에서만)
        QShortcut(QKeySequence("Ctrl+Return"), self, activated=self.shortcut_next)
        QShortcut(QKeySequence("Ctrl+Enter"), self, activated=self.shortcut_next)
        QShortcut(QKeySequence("Escape"), self, activated=self.shortcut_back)

    def _preflight_bar(self) -> QWidget:
        self.preflight = QFrame()
        self.preflight.setObjectName("preflight")
        row = QHBoxLayout(self.preflight)
        row.setContentsMargins(2, 0, 2, 0)   # 테두리 없는 한 줄 (제목 아래 점검 결과 배지들)
        row.setSpacing(6)
        row.addWidget(label("시작 전 점검", "fieldLabel", wrap=False))
        row.addSpacing(6)
        self.check_row = QHBoxLayout()
        self.check_row.setSpacing(6)
        row.addLayout(self.check_row)
        row.addStretch(1)
        # '원격보다 N커밋 뒤처짐' 배지 바로 옆에 붙는 작은 버튼 (_show_checks 에서 자리를 잡는다)
        self.pull_btn = button("pull 받기", "chipAction")
        theme.bind_icon(self.pull_btn, "download.svg", "warning", 14)
        self.pull_btn.setToolTip("원격의 최신 커밋을 받습니다 (git pull --ff-only). 합치기(merge)는 하지 않습니다.")
        self.pull_btn.clicked.connect(self.pull)
        self.pull_btn.hide()
        # '브랜치 develop' 배지 옆에 붙는 작은 메뉴 단추: 다른 브랜치로 checkout
        self.branch_btn = button("바꾸기", "chipMenu")
        theme.bind_icon(self.branch_btn, "chevron-down.svg", "MUTED", 14)
        self.branch_btn.setToolTip("다른 브랜치로 바꿉니다 (git checkout). 합치기(merge)·stash 는 하지 않습니다.")
        self.branch_btn.clicked.connect(self.show_branch_menu)
        self.branch_btn.hide()
        self.build_btn = button("빌드", "ghost")     # 빌드만 하려고 IDE 를 켜지 않게: 설정의 빌드 명령을 여기서 돌린다
        theme.bind_icon(self.build_btn, "hammer.svg", "PRIMARY", 16)
        self.build_btn.setToolTip("프로젝트를 빌드합니다 (프로젝트 설정의 빌드 명령, 비우면 프리셋 기본값)")
        self.build_btn.clicked.connect(self.build)
        self.build_dialog: Optional[BuildDialog] = None
        row.addWidget(self.build_btn)
        self.recheck_btn = button("다시 점검", "ghost")
        theme.bind_icon(self.recheck_btn, "refresh.svg", "PRIMARY", 16)
        self.recheck_btn.clicked.connect(self.run_preflight)
        row.addWidget(self.recheck_btn)
        self.check_chips: List[Chip] = []
        return self.preflight

    # ---- ① 고르기
    def _pick_step(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        # 카드로 감싸지 않는다: 탭 줄 아래에 표·입력 칸이 바로 (상자 안에 상자가 겹치지 않게). 탭이 하나뿐이면 탭 줄은 숨긴다
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.tabs.addTab(self._requests_tab(), "MR / PR")
        self.tabs.addTab(self._git_tab(), "git 범위")
        self.tabs.addTab(self._files_tab(), "파일 목록")
        self.tabs.addTab(self._build_tab(), "빌드 결과 전체")
        self.tabs.currentChanged.connect(self._invalidate)
        self.tabs.currentChanged.connect(lambda i: i == TAB_GIT and self.load_staged())  # IDE 에서 git add 한 뒤 돌아왔을 때
        self.tabs.currentChanged.connect(lambda i: self.req_hint.setVisible(i == TAB_REQUESTS))
        self.tabs.setCornerWidget(self.req_hint, Qt.Corner.TopRightCorner)
        layout.addWidget(self.tabs, 1)

        bar = _bar()
        self.pick_summary = label("", "muted", wrap=False)
        self.preview_btn = button("다음: 미리보기", "primary")
        self.preview_btn.setIcon(theme.svg_icon("arrow-right.svg", "#FFFFFF", 16))
        self.preview_btn.setLayoutDirection(Qt.LayoutDirection.RightToLeft)  # 화살표를 글자 뒤에
        self.preview_btn.setMinimumWidth(150)
        self.preview_btn.clicked.connect(self.preview)
        bar.addWidget(self.pick_summary, 1)
        bar.addWidget(self.preview_btn)
        layout.addLayout(bar)
        return page

    def _requests_tab(self) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(0, 4, 0, 0)
        layout.setSpacing(10)
        bar = QHBoxLayout()
        bar.setSpacing(8)
        self.service_combo = QComboBox()
        self.service_combo.currentIndexChanged.connect(self._invalidate)
        self.state_combo = QComboBox()
        for text, value in STATES:
            self.state_combo.addItem(text, value)
        self.state_combo.setFixedWidth(110)
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("제목으로 검색")
        self.search_edit.returnPressed.connect(self.load_requests)
        self.load_btn = button("목록 불러오기")
        self.load_btn.clicked.connect(self.load_requests)
        self.extra_edit = QLineEdit()
        self.extra_edit.setPlaceholderText("목록에 없는 번호 (예: 612 615)")
        self.extra_edit.setFixedWidth(230)
        self.extra_edit.textChanged.connect(self._invalidate)
        bar.addWidget(self.service_combo)
        bar.addWidget(self.state_combo)
        bar.addWidget(self.search_edit, 1)
        bar.addWidget(self.load_btn)
        bar.addSpacing(8)
        bar.addWidget(self.extra_edit)
        layout.addLayout(bar)
        self.req_table = _table(["", "번호", "제목", "작성자", "머지 / 수정 시각", "배포 기록"])
        self.req_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        for col, width in ((0, 44), (1, 76), (3, 96), (4, 150), (5, 150)):  # 목록을 불러오기 전에도 제목이 잘리지 않게
            self.req_table.setColumnWidth(col, width)
        self.req_table.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.req_table.cellClicked.connect(self._toggle_row)
        self.req_table.itemChanged.connect(self._invalidate)
        layout.addWidget(self.req_table, 1)
        self.req_hint = label("", "muted", wrap=False)  # 탭 줄 오른쪽에 붙는다
        self.req_hint.setContentsMargins(0, 0, 4, 0)
        return w

    def _git_tab(self) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(0, 4, 0, 0)
        layout.setSpacing(8)
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addWidget(label("범위", "fieldLabel", wrap=False))
        self.range_edit = QLineEdit()
        self.range_edit.setPlaceholderText("예: v1.2..HEAD, abc123..def456")
        self.range_edit.textChanged.connect(self._invalidate)
        self.since_btn = button("지난 배포 이후")
        self.since_btn.setToolTip("지난 패키지를 만들 때의 커밋부터 지금(HEAD)까지를 범위에 넣습니다.")
        self.since_btn.clicked.connect(self.use_since_last)
        row.addWidget(self.range_edit, 1)
        row.addWidget(self.since_btn)
        layout.addLayout(row)
        self.since_label = label("", "muted")
        layout.addWidget(self.since_label)
        self.last_package: Optional[workflow.LastPackage] = None
        self.staged_count = 0

        mid = QHBoxLayout()
        mid.addWidget(label("또는 커밋을 골라 담기", "fieldLabel", wrap=False))
        mid.addStretch(1)
        # 스테이징(git add)한, 아직 커밋 전 파일: 혼자 담아도 되고 고른 커밋과 함께 담아도 된다
        self.staged_check = QCheckBox("스테이징된 파일 담기")
        self.staged_check.setEnabled(False)
        self.staged_check.toggled.connect(self._on_commits_changed)
        mid.addWidget(self.staged_check)
        mid.addSpacing(8)
        self.commits_btn = button("새로 고침", "ghost")
        self.commits_btn.clicked.connect(self.load_commits)
        mid.addWidget(self.commits_btn)
        layout.addLayout(mid)
        self.commit_table = _table(["", "커밋", "제목", "작성자", "시각"])
        self.commit_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        for col, width in ((0, 44), (1, 90), (3, 96), (4, 130)):
            self.commit_table.setColumnWidth(col, width)
        self.commit_table.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.commit_table.cellClicked.connect(self._toggle_commit)
        self.commit_table.itemChanged.connect(self._on_commits_changed)
        layout.addWidget(self.commit_table, 1)
        return w

    def _files_tab(self) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(0, 4, 0, 0)
        self.files_edit = DropFileList(lambda: self.project.root if self.project else None)
        self.files_edit.setPlaceholderText(
            "한 줄에 경로 하나씩 붙여넣거나, 탐색기에서 파일·폴더를 여기에 끌어다 놓으세요.\n"
            "src/main/webapp/WEB-INF/jsp/a.jsp\n"
            "git diff --name-status 결과도 됩니다 (D<TAB>경로 = 삭제)")
        self.files_edit.textChanged.connect(self._invalidate)
        self.files_edit.added.connect(self._files_dropped)
        layout.addWidget(self.files_edit, 1)
        return w

    def _build_tab(self) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(0, 4, 0, 0)
        self.build_hint = label("", "muted")
        layout.addWidget(self.build_hint)
        layout.addStretch(1)
        return w

    # ---- ② 확인
    def _review_step(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        self.summary_label = label("", "muted")
        layout.addWidget(self.summary_label)
        self.messages = QListWidget()
        self.messages.setObjectName("messages")
        # 알림은 읽기만 하는 목록: 고르면 글자색이 선택색으로 바뀌어 안 보이므로 선택을 막는다
        self.messages.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.messages.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.messages.setWordWrap(True)
        self.messages.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        layout.addWidget(self.messages)

        filters = QHBoxLayout()
        filters.setSpacing(6)
        self.filter_group = QButtonGroup(self)
        self.filter_buttons: Dict[str, QPushButton] = {}
        for key, text, _status in FILTERS:
            b = QPushButton(text)
            b.setObjectName("seg")
            b.setCheckable(True)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            self.filter_group.addButton(b)
            self.filter_buttons[key] = b
            filters.addWidget(b)
            b.clicked.connect(self._apply_filter)
        self.filter_buttons["all"].setChecked(True)
        filters.addStretch(1)
        self.expand_btn = button("모두 접기", "ghost")
        self.expand_btn.clicked.connect(lambda: self._set_expanded(not self._expanded))
        filters.addWidget(self.expand_btn)
        layout.addLayout(filters)

        self.result_tree = QTreeWidget()
        self.result_tree.setObjectName("boxed")   # 카드 대신 표 자체에 테두리
        self.result_tree.setColumnCount(3)
        self.result_tree.setHeaderLabels(["상태", "구분", "소스 파일  →  서버에 반영될 파일"])
        self.result_tree.setItemDelegateForColumn(0, StatusDelegate(self.result_tree))
        self.result_tree.setUniformRowHeights(True)
        self.result_tree.setIndentation(16)
        self.result_tree.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.result_tree.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.result_tree.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        header = self.result_tree.header()
        header.setStretchLastSection(True)
        header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        header.setSectionsMovable(False)
        self.result_tree.setColumnWidth(0, 100)
        self.result_tree.setColumnWidth(1, 60)
        layout.addWidget(self.result_tree, 1)

        bar = _bar()
        self.back_btn = button("이전")
        self.back_btn.clicked.connect(lambda: self.go_step(STEP_PICK))
        self.archive_check = QCheckBox("압축 파일도 만들기")
        self.strict_check = QCheckBox("경고도 실패로 처리")
        bar.addWidget(self.back_btn)
        bar.addSpacing(8)
        bar.addWidget(self.archive_check)
        bar.addWidget(self.strict_check)
        bar.addStretch(1)
        layout.addLayout(bar)
        # 패키지 이름(선택): 옵션 줄 아래 한 줄을 통째로 써서 [패키지 만들기] 바로 왼쪽에 넓게 (창이 좁아도 겹치지 않는다)
        make_row = _bar()
        self.label_edit = LiveLineEdit()
        self.label_edit.setPlaceholderText("패키지 이름 (선택)   예: 에디터 호환성 추가  → 폴더 이름 뒤에 붙습니다")
        self.label_edit.setClearButtonEnabled(True)
        self.label_edit.setMaxLength(80)
        self.label_edit.setMinimumWidth(240)
        self.label_edit.setToolTip("비우면 날짜 폴더 이름만 씁니다. 공백은 _ 로 바뀌고 폴더에 못 쓰는 문자는 빠집니다.\n"
                                   "날짜 부분의 형식은 앱 설정 → 날짜 폴더 이름에서 바꿉니다.")
        self.label_edit.live_changed.connect(self._preview_name)
        self.make_btn = button("패키지 만들기", "primary")
        self.make_btn.setMinimumWidth(150)
        self.make_btn.setEnabled(False)
        self.make_btn.clicked.connect(self.make_package)
        make_row.addWidget(self.label_edit, 1)
        make_row.addWidget(self.make_btn)
        layout.addLayout(make_row)
        self.name_preview = ElidedLabel("muted")   # 적은 이름으로 만들어질 폴더 이름 (이름이 있을 때만 보인다)
        self.name_preview.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.name_preview.setVisible(False)
        layout.addWidget(self.name_preview)
        return page

    # ---- ③ 완료
    def _done_step(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        # 결과는 한 줄짜리 머리로 짧게 (제목·개수 배지 한 줄, 경로 한 줄). 화면의 중심은 아래 '서버에 바로 반영' 구역
        card = Section()
        top = QHBoxLayout()
        top.setSpacing(12)
        icon = QLabel()
        icon.setPixmap(theme.svg_icon("success.svg", "", 32).pixmap(32, 32))
        theme.on_change(lambda: icon.setPixmap(theme.svg_icon("success.svg", "", 32).pixmap(32, 32)))
        top.addWidget(icon, 0, Qt.AlignmentFlag.AlignVCenter)
        texts = QVBoxLayout()
        texts.setSpacing(4)
        head = QHBoxLayout()
        head.setSpacing(10)
        head.addWidget(label("패키지를 만들었습니다", "doneTitle"))
        self.done_chips = QHBoxLayout()
        self.done_chips.setSpacing(6)
        head.addLayout(self.done_chips)
        head.addStretch(1)
        texts.addLayout(head)
        self.done_label = ElidedLabel("code")  # 경로가 길면 가운데를 줄이고, 전체는 말풍선과 [폴더 열기]로
        texts.addWidget(self.done_label)
        top.addLayout(texts, 1)
        card.body.addLayout(top)

        # 서버에 바로 올리고 반영 (서버 연결을 등록한 프로젝트)
        self.remote_panel = RemotePanel(self.ctx)

        # 서버 연결을 등록했으면 이 구역은 접어 두고, 없으면 바로 반영 구역을 접어 둔다 (한 화면에 들어오게)
        manual = Section("직접 반영할 때 (서버에서 실행할 명령)", collapsible=True, rule=True)
        self.manual_card = manual
        self.upload_label = label("", "muted")
        manual.body.addWidget(self.upload_label)
        self.command_box = QVBoxLayout()
        self.command_box.setSpacing(6)
        manual.body.addLayout(self.command_box)
        self.hooks_label = label("", "muted")
        manual.body.addWidget(self.hooks_label)

        content = QWidget()
        stack = QVBoxLayout(content)
        stack.setContentsMargins(0, 2, 6, 4)
        stack.setSpacing(18)
        stack.addWidget(card)            # 결과
        stack.addWidget(self.remote_panel)  # 바로 반영
        stack.addWidget(manual)          # 직접 반영
        stack.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(content)
        scroll.viewport().setAutoFillBackground(False)
        content.setAutoFillBackground(False)
        layout.addWidget(scroll, 1)

        bar = _bar()
        self.open_folder_btn = button("폴더 열기")
        self.open_report_btn = button("보고서 열기")
        self.open_folder_btn.clicked.connect(lambda: self.last_result and open_path(self.last_result.out_dir))
        self.open_report_btn.clicked.connect(
            lambda: self.last_result and show_report(self, self.last_result.out_dir / "report.md"))
        self.new_btn = button("새 배포", "primary")
        self.new_btn.setMinimumWidth(120)
        self.new_btn.clicked.connect(self.start_over)
        bar.addWidget(self.open_folder_btn)
        bar.addWidget(self.open_report_btn)
        bar.addStretch(1)
        bar.addWidget(self.new_btn)
        layout.addLayout(bar)
        return page

    # ------------------------------------------------------------------ 단계 이동
    @property
    def step(self) -> int:
        return self.steps.currentIndex()

    def _files_dropped(self, count: int, outside: list) -> None:
        """끌어다 놓은 결과를 토스트로: 넣은 수와, 저장소 밖이라 뺀 파일."""
        if outside:
            shown = ", ".join(Path(p).name for p in outside[:3]) + (f" 외 {len(outside) - 3}개" if len(outside) > 3 else "")
            self.ctx.dialogs.toast(f"파일 {count}개를 넣었습니다. 저장소 밖 파일 {len(outside)}개는 뺐습니다: {shown}", "warning")
        elif count:
            self.ctx.dialogs.toast(f"파일 {count}개를 넣었습니다.")
        else:
            self.ctx.dialogs.toast("이미 목록에 있는 파일입니다.", "info")

    def shortcut_next(self) -> None:
        """Ctrl+Enter: ① 에서는 미리보기, ② 에서는 패키지 만들기 (만들 수 있을 때만)."""
        if self.project is None or self.progress.isVisible():
            return
        if self.step == STEP_PICK:
            self.preview()
        elif self.step == STEP_REVIEW and self.make_btn.isEnabled():
            self.make_package()

    def shortcut_back(self) -> None:
        """Esc: ② 확인에서 ① 고르기로."""
        if self.project is not None and self.step == STEP_REVIEW and not self.progress.isVisible():
            self.go_step(STEP_PICK)

    def _reachable(self) -> int:
        if self.last_result is not None:
            return STEP_DONE
        return STEP_REVIEW if self.prepared is not None else STEP_PICK

    def go_step(self, step: int) -> None:
        self.steps.setCurrentIndex(step)
        self.preflight.setVisible(step != STEP_DONE and self.project is not None)
        self.stepper.set_state(step, self._reachable())

    def start_over(self) -> None:
        """완료 화면의 [새 배포]: 고른 MR·입력은 비우고 처음 단계로."""
        self.req_table.blockSignals(True)
        for row in range(self.req_table.rowCount()):
            self.req_table.item(row, 0).setCheckState(Qt.CheckState.Unchecked)
        self.req_table.blockSignals(False)
        self.extra_edit.clear()
        self.files_edit.clear()
        self.label_edit.clear()
        self._uncheck_commits()
        self.last_result = None
        self._invalidate()
        self.go_step(STEP_PICK)
        self.run_preflight()
        self._refresh_since()

    def prefill(self, record) -> None:
        """기록에서 [같은 내용으로 다시 만들기]: 같은 MR/PR 번호나 같은 파일 목록을 ① 고르기에 채운다.
        파일은 지금 로컬 저장소에서 다시 가져오므로, 그 사이 바뀐 내용이 있으면 새 내용이 들어간다."""
        self.start_over()
        kind = record.request_kind
        if record.requests and kind and self.tabs.isTabVisible(TAB_REQUESTS):
            self.service_combo.setCurrentIndex(max(0, self.service_combo.findData(kind)))
            self.tabs.setCurrentIndex(TAB_REQUESTS)
            self.extra_edit.setText(" ".join(str(r["iid"]) for r in record.requests))
        elif record.source_kind == "build" and self.tabs.isTabVisible(TAB_BUILD):
            self.tabs.setCurrentIndex(TAB_BUILD)
        else:
            self.tabs.setCurrentIndex(TAB_FILES)
            self.files_edit.setPlainText("\n".join(record.changes))
        self._update_pick_summary()

    # ------------------------------------------------------------------ 프로젝트
    def _on_project_changed(self) -> None:
        cfg, p = self.ctx.cfg, self.project
        self.prepared, self.last_result = None, None
        self.req_table.setRowCount(0)
        has = p is not None
        self.steps.setVisible(has)
        self.stepper.setVisible(has)
        self.empty_box.setVisible(not has)
        if not has:
            self.mode_label.setText("")
            self.empty_label.setText(f"설정 파일을 읽지 못했습니다.\n{self.ctx.load_error}" if self.ctx.load_error else
                                     "아직 프로젝트가 없습니다. 배포할 프로젝트를 먼저 등록하세요.")
            self.add_project_btn.setVisible(not self.ctx.load_error)
            self.go_step(STEP_PICK)
            return
        self.mode_label.setText(f"{p.describe_mode}  ·  서버 경로 {p.server_path}")
        self.archive_check.setText("압축 파일도 만들기 (.zip)" if p.server_os == "windows" else "압축 파일도 만들기 (.tar.gz)")

        kinds = providers.available(cfg, p)
        self.service_combo.blockSignals(True)
        self.service_combo.clear()
        for kind in kinds:
            self.service_combo.addItem(SERVICE_LABEL[kind], kind)
        self.service_combo.blockSignals(False)
        self.service_combo.setVisible(len(kinds) > 1)
        is_git = p.root.is_dir() and git_local.is_git_repo(p.root)
        self.tabs.setTabVisible(TAB_REQUESTS, bool(kinds))
        if kinds:
            self.tabs.setTabText(TAB_REQUESTS, " / ".join(SERVICE_LABEL[k] for k in kinds))
            self.req_hint.setText("")
        self.tabs.setTabVisible(TAB_GIT, is_git)
        self.tabs.setTabVisible(TAB_BUILD, p.mode == "sync")
        self.tabs.tabBar().setVisible(sum(self.tabs.isTabVisible(i) for i in range(self.tabs.count())) > 1)
        self.build_hint.setText(f"빌드 결과 폴더: {p.build_dir}" if p.mode == "sync" else "")
        self.range_edit.setText(workflow.latest_tag_range(p) if is_git else "")
        self.load_commits()
        self._refresh_since()
        default = TAB_BUILD if p.mode == "sync" else (TAB_REQUESTS if kinds else TAB_FILES)
        self.tabs.setCurrentIndex(default)
        self.req_hint.setVisible(default == TAB_REQUESTS)
        self._invalidate()
        self.go_step(STEP_PICK)
        self.run_preflight()

    def run_preflight(self) -> None:
        cfg, p = self.ctx.cfg, self.project
        if p is None:
            return
        self._check_token += 1
        token = self._check_token
        self._show_checks([preflight.Check("neutral", "점검 중…")])

        def done(checks):
            if token == self._check_token:  # 그 사이 프로젝트를 바꿨으면 버린다
                self._show_checks(checks)

        def failed(msg):
            if token == self._check_token:
                self._show_checks([preflight.Check("warning", "점검 실패", msg)])

        self.ctx.runner.run(lambda: preflight.run(cfg, p), done, failed, quiet=True)

    def _show_checks(self, checks: List[preflight.Check]) -> None:
        for b in (self.pull_btn, self.branch_btn):
            self.check_row.removeWidget(b)
            b.hide()
        for chip in self.check_chips:
            self.check_row.removeWidget(chip)
            chip.hide()  # 지우기는 다음 이벤트 때 일어나므로 그 전에 가린다
            chip.deleteLater()
        self.check_chips = []
        for c in checks:
            chip = Chip(c.text, c.tone)
            chip.setToolTip(c.hint)
            self.check_row.addWidget(chip, 0, Qt.AlignmentFlag.AlignVCenter)
            self.check_chips.append(chip)
            if c.action == preflight.ACTION_PULL:
                self.check_row.addWidget(self.pull_btn, 0, Qt.AlignmentFlag.AlignVCenter)
                self.pull_btn.show()
            elif c.action == preflight.ACTION_BRANCH:
                self.check_row.addWidget(self.branch_btn, 0, Qt.AlignmentFlag.AlignVCenter)
                self.branch_btn.show()
        self.last_checks = checks

    def build(self) -> None:
        """점검 띠의 [빌드]: 빌드 창을 열어 프로젝트의 빌드 명령을 돌린다. 끝나면 점검을 다시 한다."""
        p = self.project
        if p is None:
            return
        if self.build_dialog is not None and self.build_dialog.running:
            self.build_dialog.show()
            self.build_dialog.raise_()
            return
        if build.uses_command(p) and not build.command_for(p):
            self.ctx.dialogs.error("빌드", f"프리셋 '{p.preset or '-'}' 은 기본 빌드 명령이 없습니다. "
                                        "프로젝트 설정의 [빌드 명령]에 실행할 명령을 적으세요 (예: npm run build).")
            return
        dialog = BuildDialog(self.ctx, p, self.window())
        dialog.finished_build.connect(lambda _result: self.run_preflight())
        self.build_dialog = dialog
        dialog.show()
        dialog.start()

    def pull(self) -> None:
        """점검 띠의 [pull 받기]: 원격 최신 커밋을 fast-forward 로만 받는다."""
        p = self.project
        if p is None:
            return
        dirty = next((c for c in self.last_checks if c.text.startswith("커밋 안 된 수정")), None)
        if dirty and not self.ctx.dialogs.ask(
                "pull 받기", f"{dirty.text}가 있습니다.\n받을 파일과 겹치지 않으면 그대로 두고 받고, "
                             "겹치면 아무것도 바꾸지 않고 멈춥니다.\n\n받을까요?"):
            return
        self.pull_btn.setEnabled(False)
        self.pull_btn.setText("받는 중…")

        def finish() -> None:
            self.pull_btn.setEnabled(True)
            self.pull_btn.setText("pull 받기")
            self.run_preflight()

        def done(count: int) -> None:
            finish()
            if not count:
                self.ctx.dialogs.toast("이미 최신입니다.", "info")
                return
            self._repo_changed("pull 받기", f"원격에서 커밋 {count}개를 받았습니다.", "받기")

        def failed(msg: str) -> None:
            finish()
            self.ctx.dialogs.error("pull 받지 못했습니다", msg)

        self.ctx.runner.run(lambda: git_local.pull_ff(p.root), done, failed)

    def show_branch_menu(self) -> None:
        """점검 띠의 [바꾸기]: 로컬 브랜치와 원격에만 있는 브랜치를 보여 주고, 고르면 그 브랜치로 바꾼다."""
        p = self.project
        if p is None:
            return
        try:
            branches = git_local.list_branches(p.root)
        except git_local.GitError as e:
            self.ctx.dialogs.error("브랜치 목록을 읽지 못했습니다", str(e))
            return
        others = [n for n in branches.local if n != branches.current] + branches.remote_only
        if not others:
            self.ctx.dialogs.toast("바꿀 다른 브랜치가 없습니다.", "info")
            return
        menu = QMenu(self)
        for name in branches.local:
            act = menu.addAction(name)
            if name == branches.current:
                act.setCheckable(True)
                act.setChecked(True)
                act.setEnabled(False)
            else:
                act.triggered.connect(lambda _=False, n=name: self.switch_branch(n))
        if branches.remote_only:
            menu.addSeparator()
            menu.addAction("원격에만 있음 (고르면 같은 이름의 로컬 브랜치를 만듭니다)").setEnabled(False)
            for name in branches.remote_only:
                menu.addAction(name).triggered.connect(lambda _=False, n=name: self.switch_branch(n))
        menu.exec(self.branch_btn.mapToGlobal(self.branch_btn.rect().bottomLeft()))

    def switch_branch(self, name: str) -> None:
        """다른 브랜치로 바꾼다 (git checkout). merge·stash 는 하지 않는다."""
        p = self.project
        if p is None:
            return
        dirty = next((c for c in self.last_checks if c.text.startswith("커밋 안 된 수정")), None)
        if dirty and not self.ctx.dialogs.ask(
                "브랜치 바꾸기", f"{dirty.text}가 있습니다.\n바꿀 브랜치와 겹치지 않으면 수정을 그대로 가지고 가고, "
                                f"겹치면 아무것도 바꾸지 않고 멈춥니다.\n\n{name} 로 바꿀까요?"):
            return
        self.branch_btn.setEnabled(False)
        self.branch_btn.setText("바꾸는 중…")

        def finish() -> None:
            self.branch_btn.setEnabled(True)
            self.branch_btn.setText("바꾸기")
            self.run_preflight()

        def done(branch: str) -> None:
            finish()
            self._repo_changed("브랜치 바꾸기", f"브랜치를 {branch} 로 바꿨습니다.", "바꾸기")

        def failed(msg: str) -> None:
            finish()
            self.ctx.dialogs.error("브랜치를 바꾸지 못했습니다", msg)

        self.ctx.runner.run(lambda: git_local.switch_branch(p.root, name), done, failed)

    def _repo_changed(self, title: str, text: str, verb: str) -> None:
        """pull·브랜치 바꾸기로 작업 폴더가 바뀐 뒤: 커밋 목록을 다시 읽고, 빌드 안내와 옛 미리보기 정리를 알린다."""
        p = self.project
        had_preview = self.prepared is not None   # 목록을 다시 읽으면 표 신호로 미리보기가 먼저 지워지므로 미리 본다
        self.load_commits()
        self._refresh_since()
        if p is not None and (p.mode == "sync" or any(r.build_dir for r in p.rules)):
            text += "\n빌드가 필요한 프로젝트입니다. 다시 빌드(컴파일)한 뒤 미리보기를 하세요."
        if had_preview:  # 바꾸기 전에 만든 미리보기는 옛 내용이므로 고르기 단계로 돌려 다시 하게 한다
            self._invalidate()
            self.go_step(STEP_PICK)
            text += f"\n{verb} 전에 만든 미리보기는 지웠습니다."
        self.ctx.dialogs.info(title, text)

    # ------------------------------------------------------------------ 상태
    def _invalidate(self, *_args) -> None:
        self.prepared = None
        self.make_btn.setEnabled(False)
        self._update_pick_summary()
        self.stepper.set_state(self.step, self._reachable())

    def _update_pick_summary(self) -> None:
        tab = self.tabs.currentIndex()
        if tab == TAB_REQUESTS:
            prefix = "#" if self.service_combo.currentData() == "github" else "!"
            numbers = self.selected_numbers()
            text = (f"{len(numbers)}개 선택됨  ·  " + ", ".join(f"{prefix}{n}" for n in numbers)) if numbers else \
                "배포할 MR/PR 을 고르세요."
        elif tab == TAB_GIT:
            shas, staged = self.selected_commits(), self.staged_check.isChecked()
            if shas or staged:
                parts = [f"커밋 {len(shas)}개 선택됨  ·  " + ", ".join(s[:7] for s in shas[:6]) + (" …" if len(shas) > 6 else "")] \
                    if shas else []
                if staged:
                    parts.append(f"스테이징된 파일 {self.staged_count}개 (커밋 전)")
                text = "  +  ".join(parts)
            else:
                text = f"{self.range_edit.text().strip() or '-'}  사이에 바뀐 파일"
        elif tab == TAB_FILES:
            count = sum(1 for line in self.files_edit.toPlainText().splitlines() if line.strip())
            text = f"파일 {count}개" if count else "배포할 파일 경로를 붙여넣으세요."
        else:
            text = "빌드 결과 전체를 담습니다."
        self.pick_summary.setText(text)

    def _set_busy(self, busy: bool) -> None:
        self.progress.setVisible(busy)
        for w in (self.preview_btn, self.load_btn, self.back_btn, self.new_btn):
            w.setEnabled(not busy)
        if busy:
            self.make_btn.setEnabled(False)
            for b in self.stepper.buttons:
                b.setEnabled(False)
        else:
            self.make_btn.setEnabled(self.prepared is not None and self._has_output())
            self.stepper.set_state(self.step, self._reachable())

    def _has_output(self) -> bool:
        result = self.prepared[3] if self.prepared else None
        return bool(result and (result.manifest or result.deletes))

    # ------------------------------------------------------------------ git: 커밋 목록, 지난 배포 이후
    def load_commits(self) -> None:
        p = self.project
        if p is None or not self.tabs.isTabVisible(TAB_GIT):
            self.commit_table.setRowCount(0)
            return
        root = p.root

        def failed(msg: str) -> None:
            self.commit_table.setRowCount(0)
            self.since_label.setText(f"커밋 목록을 읽지 못했습니다: {msg}")

        self.ctx.runner.run(lambda: git_local.recent_commits(root, 50), self._show_commits, failed, quiet=True)
        self.load_staged()

    def load_staged(self) -> None:
        """[스테이징된 파일 담기] 옆에 지금 스테이징된 파일 수를 보여 준다 (없으면 끈다)."""
        p = self.project
        if p is None or not self.tabs.isTabVisible(TAB_GIT):
            self._show_staged([])
            return
        root = p.root
        self.ctx.runner.run(lambda: git_local.staged_changes(root), self._show_staged,
                            lambda _msg: self._show_staged([]), quiet=True)

    def _show_staged(self, changes) -> None:
        self.staged_count = len(changes)
        box = self.staged_check
        box.blockSignals(True)
        if not changes:
            box.setChecked(False)
        box.setEnabled(bool(changes))
        box.blockSignals(False)
        box.setText(f"스테이징된 파일 {len(changes)}개 담기 (커밋 전)" if changes else "스테이징된 파일 없음")
        mark = {"A": "추가", "D": "삭제"}
        shown = [f"{mark.get(c.change.value, '수정')}  {c.path}" for c in changes[:20]]
        if len(changes) > 20:
            shown.append(f"… 외 {len(changes) - 20}개")
        box.setToolTip("지금 브랜치에서 git add 한, 아직 커밋하지 않은 파일입니다. 고른 커밋과 함께 담을 수도 있습니다.\n\n"
                       + "\n".join(shown) if changes else
                       "git add 로 스테이징한 파일이 없습니다. 스테이징한 뒤 [새로 고침]을 누르세요.")
        self._on_commits_changed()

    def _show_commits(self, commits) -> None:
        t = self.commit_table
        t.blockSignals(True)
        t.setRowCount(0)
        for c in commits:
            row = t.rowCount()
            t.insertRow(row)
            check = QTableWidgetItem()
            check.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
            check.setCheckState(Qt.CheckState.Unchecked)
            check.setData(Qt.ItemDataRole.UserRole, c.sha)
            t.setItem(row, 0, check)
            values = [c.short, c.subject + ("  (merge)" if c.merge else ""), c.author, c.date]
            for col, value in enumerate(values, 1):
                item = QTableWidgetItem(value)
                item.setToolTip(c.sha if col == 1 else value)
                if col == 1:
                    item.setForeground(QColor(theme.PRIMARY))
                t.setItem(row, col, item)
        t.blockSignals(False)
        header = t.horizontalHeader()
        for col in (1, 3, 4):
            t.resizeColumnToContents(col)
            t.setColumnWidth(col, max(t.columnWidth(col), header.sectionSizeHint(col)))
        t.setColumnWidth(0, 44)
        self._on_commits_changed()

    def _toggle_commit(self, row: int, col: int) -> None:
        if col == 0:
            return
        item = self.commit_table.item(row, 0)
        checked = item.checkState() == Qt.CheckState.Checked
        item.setCheckState(Qt.CheckState.Unchecked if checked else Qt.CheckState.Checked)

    def _uncheck_commits(self) -> None:
        self.commit_table.blockSignals(True)
        for row in range(self.commit_table.rowCount()):
            self.commit_table.item(row, 0).setCheckState(Qt.CheckState.Unchecked)
        self.commit_table.blockSignals(False)
        self.staged_check.blockSignals(True)
        self.staged_check.setChecked(False)
        self.staged_check.blockSignals(False)
        self.range_edit.setEnabled(True)

    def selected_commits(self) -> List[str]:
        shas = []
        for row in range(self.commit_table.rowCount()):
            item = self.commit_table.item(row, 0)
            if item and item.checkState() == Qt.CheckState.Checked:
                shas.append(str(item.data(Qt.ItemDataRole.UserRole)))
        return shas

    def _on_commits_changed(self, *_args) -> None:
        """커밋(또는 스테이징된 파일)을 하나라도 고르면 범위 칸은 쓰지 않는다 (둘 중 하나만)."""
        self.range_edit.setEnabled(not self.selected_commits() and not self.staged_check.isChecked())
        self._invalidate()

    def _refresh_since(self) -> None:
        """'지난 배포 이후' 안내: 기록에 커밋이 남은 가장 최근 패키지 기준으로 그 뒤 커밋 수를 보여 준다."""
        p = self.project
        self.last_package = None
        if p is None or not self.tabs.isTabVisible(TAB_GIT):
            self.since_label.setText("")
            self.since_btn.setEnabled(False)
            return
        try:
            self.last_package = workflow.since_last_package(p)
        except Exception as e:  # noqa: BLE001  (기록 폴더나 git 문제는 안내만)
            self.since_label.setText(f"지난 패키지를 확인하지 못했습니다: {e}")
            self.since_btn.setEnabled(False)
            return
        self.since_btn.setEnabled(self.last_package is not None)
        self.since_label.setText(self.last_package.text if self.last_package else
                                 "지난 패키지 기록에 커밋 정보가 없습니다 (이번 버전부터 기록합니다).")

    def use_since_last(self) -> None:
        """[지난 배포 이후]: 지난 패키지 때의 HEAD..HEAD 를 범위에 넣는다."""
        last = self.last_package
        if last is None:
            self.ctx.dialogs.toast("지난 패키지 기록에 커밋 정보가 없습니다.", "warning")
            return
        self._uncheck_commits()
        self.range_edit.setText(last.rev_range)
        if last.ahead == 0:
            self.ctx.dialogs.toast(f"{last.name} 을 만든 뒤 새 커밋이 없습니다.", "info")
        self._invalidate()

    # ------------------------------------------------------------------ MR/PR 목록
    def load_requests(self) -> None:
        if not self.project or self.service_combo.count() == 0:
            return
        kind = self.service_combo.currentData()
        state = self.state_combo.currentData()
        search = self.search_edit.text().strip() or None
        cfg, project = self.ctx.cfg, self.project

        def fetch():
            provider = providers.make_provider(cfg, project, kind)
            items = provider.list(state=state, limit=50, search=search)
            return provider, items, history.request_history(project, kind)  # 이미 배포한 MR 표시용 (이 PC 기록)

        self.ctx.runner.run(fetch, self._show_requests, lambda msg: self.ctx.dialogs.error("목록 불러오기 실패", msg))

    @staticmethod
    def _deployed_text(entry: Optional[dict]) -> Tuple[str, str]:
        """배포 기록 칸: (글, 말풍선). 서버에 반영했으면 '✓ 운영 11-02', 패키지만 만들었으면 '패키지 11-02'."""
        if not entry:
            return "", ""
        when = entry["when"].strftime("%m-%d")
        if entry["servers"]:
            return f"✓ {', '.join(entry['servers'])} {when}", f"{entry['package']} 패키지로 {', '.join(entry['servers'])} 서버에 반영함"
        return f"패키지 {when}", f"{entry['package']} 패키지에 담았지만 이 PC 에서 서버에 반영한 기록은 없음"

    def _show_requests(self, payload) -> None:
        provider, items, deployed = payload
        self.req_table.blockSignals(True)
        self.req_table.setRowCount(0)
        for it in items:
            row = self.req_table.rowCount()
            self.req_table.insertRow(row)
            check = QTableWidgetItem()
            check.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
            check.setCheckState(Qt.CheckState.Unchecked)
            check.setData(Qt.ItemDataRole.UserRole, it["iid"])
            when = (it.get("merged_at") or it.get("updated_at") or "")[:16].replace("T", " ")
            done_text, done_tip = self._deployed_text(deployed.get(int(it["iid"])))
            values = [f"{provider.prefix}{it['iid']}", it.get("title", ""), (it.get("author") or {}).get("name", ""), when,
                      done_text]
            self.req_table.setItem(row, 0, check)
            for col, value in enumerate(values, 1):
                item = QTableWidgetItem(value)
                item.setToolTip(done_tip if col == 5 else value)
                if col == 1:
                    item.setForeground(QColor(theme.PRIMARY))
                elif col == 5 and value:
                    item.setForeground(theme.tone_color("success" if value.startswith("✓") else "warning"))
                self.req_table.setItem(row, col, item)
        self.req_table.blockSignals(False)
        header = self.req_table.horizontalHeader()
        for col in (1, 3, 4, 5):
            self.req_table.resizeColumnToContents(col)
            self.req_table.setColumnWidth(col, max(self.req_table.columnWidth(col), header.sectionSizeHint(col)))
        self.req_table.setColumnWidth(0, 44)
        self.req_hint.setText("조회된 항목이 없습니다. 상태(머지됨/열림)나 검색어를 바꿔 보세요." if not items else
                              f"{len(items)}개")
        self._invalidate()

    def _toggle_row(self, row: int, col: int) -> None:
        if col == 0:  # 체크 칸은 Qt 가 직접 토글한다
            return
        item = self.req_table.item(row, 0)
        checked = item.checkState() == Qt.CheckState.Checked
        item.setCheckState(Qt.CheckState.Unchecked if checked else Qt.CheckState.Checked)

    def selected_numbers(self) -> List[int]:
        numbers = []
        for row in range(self.req_table.rowCount()):
            item = self.req_table.item(row, 0)
            if item and item.checkState() == Qt.CheckState.Checked:
                numbers.append(int(item.data(Qt.ItemDataRole.UserRole)))
        numbers += [int(n) for n in re.findall(r"\d+", self.extra_edit.text())]
        return list(dict.fromkeys(numbers))

    # ------------------------------------------------------------------ 미리보기 / 만들기
    def _collector(self) -> Optional[Callable[[], Tuple[List[FileChange], SourceInfo]]]:
        """현재 탭의 입력으로 변경 수집 함수를 만든다. 입력이 부족하면 안내하고 None."""
        cfg, project, tab = self.ctx.cfg, self.project, self.tabs.currentIndex()
        if tab == TAB_REQUESTS:
            numbers = self.selected_numbers()
            if not numbers:
                self.ctx.dialogs.error("입력 확인", "배포할 MR/PR 을 하나 이상 고르세요.")
                return None
            kind = self.service_combo.currentData()
            return lambda: workflow.collect_requests(providers.make_provider(cfg, project, kind), project, numbers)
        if tab == TAB_GIT:
            shas, staged = self.selected_commits(), self.staged_check.isChecked()
            if shas or staged:
                return lambda: workflow.collect_commits(project, shas, staged=staged)
            rng = self.range_edit.text().strip()
            if not rng:
                self.ctx.dialogs.error("입력 확인", "git 범위를 입력하거나 아래에서 커밋(또는 스테이징된 파일)을 고르세요. "
                                                 "예: v1.2..HEAD")
                return None
            return lambda: workflow.collect_git(project, rng)
        if tab == TAB_FILES:
            lines = [line for line in self.files_edit.toPlainText().splitlines() if line.strip()]
            if not lines:
                self.ctx.dialogs.error("입력 확인", "배포할 파일 경로를 붙여넣으세요.")
                return None
            return lambda: workflow.collect_lines(lines, "직접 입력 (붙여넣기)")
        return lambda: workflow.collect_build(project)

    def preview(self) -> None:
        if not self.project:
            return
        collect = self._collector()
        if collect is None:
            return
        project = self.project

        def run():
            changes, source = collect()
            entries = workflow.plan(project, changes, source)
            result = packager.build_package(project, entries, source, dry_run=True, source_changes=changes)
            return project, changes, source, entries, result

        self.ctx.runner.run(run, self._show_preview, lambda msg: self.ctx.dialogs.error("미리보기 실패", msg))

    def _show_preview(self, payload) -> None:
        project, changes, source, entries, result = payload
        self.prepared = (project, changes, source, result, entries)
        self.last_result = None
        self.messages.clear()
        for text in source.warnings:
            self._message(f"⚠  {text}", "warning")
        for text in source.notes:
            self._message(f"ℹ  {text}", "info")
        for stage, commands in result.hooks.items():
            for cmd in commands:
                self._message(f"▶  서버에서 실행할 명령 ({stage}): {cmd}", "neutral")
        self.messages.setVisible(self.messages.count() > 0)
        self._fit_messages()

        rows = entries
        if project.mode == "sync":  # 빌드 결과는 수천 개일 수 있어 확인할 항목만 보여 준다
            rows = [e for e in entries if e.status in (Status.ERROR, Status.WARN)]
        order = {Status.ERROR: 0, Status.WARN: 1, Status.OK: 2, Status.SKIPPED: 3}
        rows = sorted(rows, key=lambda e: (order[e.status], e.change.path))  # 확인할 항목을 위로
        self._fill_tree(rows)

        counts = {s: result.count(s) for s in Status}
        head = f"{source.description}  ·  "
        if project.mode == "sync":
            head += f"빌드 결과 {len(result.manifest)}개 파일 (서버와 다른 파일만 반영)"
        else:
            head += f"서버 반영 {len(result.manifest)}개 · 서버 삭제 {len(result.deletes)}개"
        head += (f"  ·  성공 {counts[Status.OK]} / 경고 {counts[Status.WARN]} / 실패 {counts[Status.ERROR]}"
                 f" / 제외 {counts[Status.SKIPPED]}")
        if not (result.manifest or result.deletes):
            head += "  -  서버에 반영할 파일이 없습니다."
        self.summary_label.setText(head)

        shown = {s: sum(1 for e in rows if e.status == s) for s in Status}
        for key, text, status in FILTERS:
            n = len(rows) if status is None else shown[status]
            b = self.filter_buttons[key]
            b.setText(f"{text}  {n}")
            b.setVisible(status is None or n > 0)
        # 실패가 있으면 실패 항목부터 보여 준다 (고칠 것을 바로 보게)
        self.filter_buttons["error" if shown[Status.ERROR] else "all"].setChecked(True)
        self._apply_filter()
        self.go_step(STEP_REVIEW)
        self.make_btn.setEnabled(bool(result.manifest or result.deletes))

    def _fill_tree(self, rows) -> None:
        tree = self.result_tree
        tree.clear()
        muted, total = QColor(theme.MUTED), 0
        for e in rows:
            top = QTreeWidgetItem([STATUS_TEXT[e.status], e.change.change.label, e.change.path])
            top.setData(0, Qt.ItemDataRole.UserRole, STATUS_TONE[e.status])
            top.setData(2, Qt.ItemDataRole.UserRole, e.status)
            top.setToolTip(2, e.change.path)
            if e.status == Status.SKIPPED:
                top.setForeground(2, QColor(theme.SUBTLE))
            for target in [a.target for a in e.artifacts] + [f"(삭제) {d}" for d in e.deletes]:
                child = QTreeWidgetItem(["", "", f"→  {target}"])
                child.setForeground(2, muted)
                child.setToolTip(2, target)
                top.addChild(child)
            for msg in e.messages:
                tone = {Status.ERROR: "danger", Status.WARN: "warning"}.get(e.status, "neutral")
                child = QTreeWidgetItem(["", "", f"{'ℹ' if tone == 'neutral' else '⚠'}  {msg}"])
                child.setForeground(2, QColor(theme.TONES[tone][0]))
                child.setToolTip(2, msg)
                top.addChild(child)
            tree.addTopLevelItem(top)
            total += 1 + top.childCount()
        self._set_expanded(total <= EXPAND_LIMIT)

    def _set_expanded(self, on: bool) -> None:
        self._expanded = on
        if on:
            self.result_tree.expandAll()
        else:
            self.result_tree.collapseAll()
        self.expand_btn.setText("모두 접기" if on else "모두 펼치기")

    def _apply_filter(self) -> None:
        wanted = next(status for key, _text, status in FILTERS if self.filter_buttons[key].isChecked())
        for i in range(self.result_tree.topLevelItemCount()):
            item = self.result_tree.topLevelItem(i)
            item.setHidden(wanted is not None and item.data(2, Qt.ItemDataRole.UserRole) != wanted)

    def _fit_messages(self) -> None:
        """긴 안내는 줄바꿈해서 다 보이게 하고, 목록 높이는 내용만큼 (5줄 넘으면 스크롤)."""
        width = max(self.messages.viewport().width(), 400)
        metrics = self.messages.fontMetrics()
        total = 4
        for i in range(min(self.messages.count(), 5)):
            text = self.messages.item(i).text()
            rect = metrics.boundingRect(0, 0, width - 24, 10000, Qt.TextFlag.TextWordWrap, text)
            height = rect.height() + 14
            self.messages.item(i).setSizeHint(QSize(width - 4, height))
            total += height
        self.messages.setFixedHeight(total)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self.messages.count():
            self._fit_messages()

    def _message(self, text: str, tone: str) -> None:
        fg, bg = theme.TONES[tone]
        item = QListWidgetItem(text)
        item.setForeground(QColor(fg))
        item.setBackground(QColor(bg))
        item.setToolTip(text)
        self.messages.addItem(item)

    def _preview_name(self, text: Optional[str] = None) -> None:
        """패키지 이름 칸 아래에 실제로 만들어질 폴더 이름을 보여 준다 (한글 조합 중인 글자까지 바로 반영)."""
        p = self.project
        text = self.label_edit.live_text() if text is None else text
        if p is None or not text.strip():
            self.name_preview.setText("")
            self.name_preview.setVisible(False)
            return
        self.name_preview.setText("폴더 이름: " + p.render_package_name(datetime.now(), text))
        self.name_preview.setVisible(True)

    def make_package(self) -> None:
        if not self.prepared:
            return
        project, changes, source, preview, entries = self.prepared
        strict = self.strict_check.isChecked()
        if workflow.is_blocked(entries, source, strict):
            failed = preview.count(Status.ERROR)
            question = (f"실패 항목 {failed}개가 있습니다. 실패 항목을 빼고 나머지로 패키지를 만들까요?" if failed
                        else "경고가 있습니다('경고도 실패로 처리' 선택됨). 그래도 패키지를 만들까요?")
            if not self.ctx.dialogs.ask("확인", question):
                return
        archive = ("zip" if project.server_os == "windows" else "tar") if self.archive_check.isChecked() else None
        package_label = self.label_edit.text()

        def run():
            return packager.build_package(project, entries, source, archive=archive, source_changes=changes,
                                          label=package_label)

        self.ctx.runner.run(run, self._show_created, lambda msg: self.ctx.dialogs.error("패키지 만들기 실패", msg))

    def _show_created(self, result: packager.PackageResult) -> None:
        self.last_result = result
        self.remote_panel.set_package(result)
        self.manual_card.set_collapsed(bool(result.project.servers))
        self.prepared = None
        self.make_btn.setEnabled(False)
        self.done_label.setText(str(result.out_dir) + (f"\n{result.archive}" if result.archive else ""))
        _clear(self.done_chips)
        facts = [(f"서버 반영 {len(result.manifest)}개", "primary")]
        if result.deletes:
            facts.append((f"서버 삭제 {len(result.deletes)}개", "neutral"))
        if result.count(Status.ERROR):
            facts.append((f"실패 {result.count(Status.ERROR)}개는 빠짐", "danger"))
        if result.archive:
            facts.append(("압축 " + ("zip" if result.archive_kind == "zip" else "tar.gz"), "neutral"))
        for text, tone in facts:
            self.done_chips.addWidget(Chip(text, tone))
        self.done_chips.addStretch(1)

        upload, steps, (rollback, rollback_desc) = report.server_steps(result)
        self.upload_label.setText(upload)
        _clear(self.command_box)
        self.done_commands = [cmd for cmd, _ in steps] + [rollback]
        for i, (cmd, desc) in enumerate(steps, 1):
            self.command_box.addWidget(CommandRow(str(i), cmd, desc))
        self.command_box.addWidget(CommandRow("↺", rollback, rollback_desc))
        hooks = [f"{stage}: {cmd}" for stage, cmds in result.hooks.items() for cmd in cmds]
        self.hooks_label.setText("서버 스크립트가 함께 실행하는 명령  ·  " + "  /  ".join(hooks) if hooks else "")
        self.hooks_label.setVisible(bool(hooks))
        self.go_step(STEP_DONE)


def _clear(layout) -> None:
    while layout.count():
        item = layout.takeAt(0)
        if item.widget():
            item.widget().hide()
            item.widget().deleteLater()
