"""사용자 가이드 그림 만들기: 예제 프로젝트를 만들어 실제 화면을 띄우고, 단계마다 캡처해 볼 곳에 번호를 붙인다.

    .venv\\Scripts\\python scripts\\guide_shots.py            # src/shipkit/docs/images/*.png 를 새로 만든다

화면이 바뀌면 다시 실행해 그림을 맞춘다. 내 설정·토큰·서버는 건드리지 않는다:
앱 설정(QSettings)과 설정 파일은 임시 폴더에, GitLab 목록과 서버 출력은 예제 데이터로 채운다.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Iterable, Optional, Sequence, Tuple, Union

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "src" / "shipkit" / "docs" / "images"
sys.path[:0] = [str(ROOT / "tests"), str(ROOT / "src")]

# 찍는 PC 의 화면 배율(125%·150% …)과 상관없이 늘 100% 로: 자르는 위치와 그림 크기가 달라지지 않게 (PySide6 를 부르기 전에)
os.environ["QT_ENABLE_HIGHDPI_SCALING"] = "0"
os.environ["QT_FONT_DPI"] = "96"

from PySide6.QtCore import QCoreApplication, QPoint, QRect, QRectF, QSettings, Qt  # noqa: E402
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPalette, QPen, QPixmap  # noqa: E402
from PySide6.QtWidgets import QApplication, QLabel, QWidget  # noqa: E402

WORK = Path(tempfile.mkdtemp(prefix="shipkit-guide-"))
QCoreApplication.setOrganizationName("ShipKitGuide")
QCoreApplication.setApplicationName("ShipKitGuide")
QSettings.setDefaultFormat(QSettings.Format.IniFormat)
QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, str(WORK / "qsettings"))
app = QApplication([])
app.setStyle("Fusion")

from shipkit.gui import theme  # noqa: E402

theme.apply(app, "light")

import yaml  # noqa: E402

from shipkit import history, remote, secrets  # noqa: E402
from shipkit.gui.app import PAGE_CONNECTIONS, PAGE_HISTORY, PAGE_PROJECTS, PAGE_SETTINGS, MainWindow  # noqa: E402
from shipkit.gui.deploy_page import TAB_FILES, TAB_GIT, TAB_REQUESTS  # noqa: E402
from shipkit.gui.setup_wizard import STEP_CONNECT, STEP_OUTPUT, STEP_PROJECT, SetupWizard  # noqa: E402
from shipkit.gui.tasks import SyncRunner  # noqa: E402
from shipkit.models import ChangeType, FileChange, SourceInfo, merge_changes  # noqa: E402
from shipkit.sources import providers  # noqa: E402

ACCENT = QColor("#E5484D")
SIZE = (1180, 760)
Target = Union[QWidget, QRect]


# ---------------------------------------------------------------------- 가짜 대역 (앱 밖으로 나가는 것)
class Dialogs:
    """질문은 모두 '예', 알림은 버린다."""
    def __getattr__(self, name):
        return lambda *a, **k: True

    def password(self, *a, **k):
        return "pw"

    def ask_secret(self, *a, **k):
        return "pw", False


class Keyring:
    def __init__(self):
        self.store = {}

    def get_password(self, service, key):
        return self.store.get((service, key))

    def set_password(self, service, key, value):
        self.store[(service, key)] = value

    def delete_password(self, service, key):
        self.store.pop((service, key), None)


secrets._keyring = lambda: KEYRING  # noqa: E305
KEYRING = Keyring()


# ---------------------------------------------------------------------- 예제 저장소
repo = WORK / "erp-web"
OLD = time.time() - 5000


def write(rel: str, text: str, mtime: Optional[float] = None) -> Path:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    if mtime is not None:
        os.utime(path, (mtime, mtime))
    return path


def git(*args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), "-c", "user.name=김개발", "-c", "user.email=dev@example.com", *args],
                          check=True, capture_output=True, text=True, encoding="utf-8").stdout.strip()


def built(*names: str) -> None:
    """IDE 로 빌드한 것처럼 class 파일을 새로 만든다."""
    for name in names:
        write(f"target/classes/com/acme/user/{name}.class", "bytecode", time.time() + 5)


SOURCES = {
    "src/main/java/com/acme/user/UserController.java": "package com.acme.user;\npublic class UserController {}\n",
    "src/main/java/com/acme/user/UserService.java": "package com.acme.user;\npublic class UserService {}\n",
    "src/main/resources/mapper/user.xml": "<mapper/>",
    "src/main/webapp/WEB-INF/views/user/list.jsp": "<%-- list --%>",
    "src/main/webapp/WEB-INF/views/user/detail.jsp": "<%-- detail --%>",
    "src/main/webapp/js/user.js": "// user",
    "pom.xml": "<project/>",
}
for rel, text in SOURCES.items():
    write(rel, text, OLD)
for name in ("UserController", "UserService"):
    write(f"target/classes/com/acme/user/{name}.class", "bytecode", OLD + 10)
write(".gitignore", "target/\n")
git("init", "-q", "-b", "develop")
git("remote", "add", "origin", "git@gitlab.example.com:erp/web.git")
git("add", "-A")
git("commit", "-q", "-m", "사용자 관리 화면 초기 버전")
write("src/main/webapp/js/user.js", "// user v2", OLD + 20)
git("commit", "-q", "-am", "사용자 목록 검색 스크립트 수정")
MR_SHA = git("rev-parse", "HEAD")

cfg_path = WORK / "shipkit.yaml"
PACKAGES = "D:/deploy/{project}"   # 화면에 보이는 경로 (실제로는 아래 OUTPUT 에 만든다)
OUTPUT = WORK / "deploy"


def save_config(servers: Sequence[dict] = ()) -> None:
    data = {
        "gitlab": {"url": "https://gitlab.example.com"},
        "defaults": {"output_dir": (OUTPUT / "{project}").as_posix()},
        "projects": {"erp-web": {"root": repo.as_posix(), "server_path": "/app/tomcat/webapps/ROOT", "preset": "maven",
                                 "gitlab_project": "erp/web",
                                 "hooks": {"post_apply": [{"run": "sudo systemctl restart tomcat", "when": "**/*.java"}]},
                                 **({"servers": list(servers)} if servers else {})}},
    }
    cfg_path.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")


save_config()
secrets.set_token(secrets_cfg := __import__("shipkit.config", fromlist=["GitLabConfig"]).GitLabConfig(
    url="https://gitlab.example.com"), "glpat-example")


# ---------------------------------------------------------------------- 가짜 GitLab MR
MRS = [
    {"iid": 128, "title": "사용자 목록에 부서 열 추가", "author": {"name": "김개발"}, "state": "merged",
     "merged_at": "2026-12-15T16:20:00Z", "updated_at": "2026-12-15T16:20:00Z", "web_url": "https://gitlab.example.com/erp/web/-/merge_requests/128",
     "merge_commit_sha": MR_SHA, "sha": MR_SHA},
    {"iid": 127, "title": "사용자 조회 쿼리 성능 개선", "author": {"name": "이선임"}, "state": "merged",
     "merged_at": "2026-12-14T11:05:00Z", "updated_at": "2026-12-14T11:05:00Z", "web_url": "https://gitlab.example.com/erp/web/-/merge_requests/127",
     "merge_commit_sha": MR_SHA, "sha": MR_SHA},
    {"iid": 125, "title": "로그인 실패 횟수 제한", "author": {"name": "박책임"}, "state": "merged",
     "merged_at": "2026-12-11T09:40:00Z", "updated_at": "2026-12-11T09:40:00Z", "web_url": "https://gitlab.example.com/erp/web/-/merge_requests/125",
     "merge_commit_sha": MR_SHA, "sha": MR_SHA},
]
MR_FILES = {128: ["src/main/webapp/WEB-INF/views/user/list.jsp", "src/main/java/com/acme/user/UserController.java"],
            127: ["src/main/resources/mapper/user.xml"], 125: ["src/main/webapp/js/user.js"]}


def fake_provider(cfg, project, kind):
    def list_(ref, state="merged", limit=20, search=None):
        return MRS

    def collect(client, ref, numbers):
        chosen = sorted((m for m in MRS if m["iid"] in numbers), key=lambda m: m["merged_at"])
        batches = [[FileChange(p, ChangeType.MODIFIED, f"!{m['iid']}") for p in MR_FILES[m["iid"]]] for m in chosen]
        info = [{"iid": m["iid"], "ref": f"!{m['iid']}", "title": m["title"], "author": m["author"]["name"],
                 "merged_at": m["merged_at"], "web_url": m["web_url"], "commit_sha": MR_SHA, "head_sha": MR_SHA}
                for m in chosen]
        refs = ", ".join(f"!{m['iid']}" for m in chosen)
        return merge_changes(batches), SourceInfo(kind="gitlab-mr", description=f"GitLab MR {refs}", merge_requests=info)
    return providers.Provider("gitlab", "GitLab", "MR", "!", "erp/web", None, list_, collect)


providers.make_provider = fake_provider


# ---------------------------------------------------------------------- 가짜 서버 (출력만 실제 스크립트 모양으로)
class FakeConn:
    manifest: Sequence[str] = ()

    def __init__(self, *a, **k):
        pass

    def run(self, cmd, out, **opts):
        if " check" in cmd:
            out("== 반영 대상 (manifest.txt) ==\n")
            new = [r for r in self.manifest if r.endswith(".xml")]
            for rel in self.manifest:
                out(f"  [{'신규' if rel in new else '변경'}] {rel}\n")
            out("== 삭제 대상 (delete.txt) ==\n")
            out("== post_apply 명령 (실행 전에 확인을 받습니다, -y 로 생략) ==\n  sudo systemctl restart tomcat\n")
            out(f"[정보] 신규 {len(new)} / 변경 {len(self.manifest) - len(new)} / 동일 0 / 삭제예정 0 / 이미없음 0 / 정리예정 0\n")
        elif " backup" in cmd:
            out(f"[정보] 백업 완료: 기존 파일 {len(self.manifest)}개 보관, 서버에 없던 파일 0개 기록\n")
            out("[정보] 백업 위치: ~/deploy/backup\n")
        elif " apply" in cmd:
            for rel in self.manifest:
                out(f"  ✓ {rel}\n")
            out(f"[정보] 반영 {len(self.manifest)}개, 동일(건너뜀) 0개, 삭제 0개, 정리 0개, 실패 0개\n")
            out("== post_apply 실행 ==\n$ sudo systemctl restart tomcat\n")
        return 0

    def upload_dir(self, *a, **k):
        pass

    def cancel(self):
        return False

    def close(self):
        pass


def fake_upload_and_check(conn, profile, secrets_, package_dir, output, progress=None):
    remote_dir = f"~/deploy/{package_dir.name}"
    output(f"$ 올리기: {package_dir.name} → {profile.address}:{remote_dir}\n")
    output(f"  파일 {len(FakeConn.manifest) + 6}개 올림\n")
    return remote.run_action(conn, profile, secrets_, remote_dir, "check", output)


remote.upload_and_check = fake_upload_and_check


# ---------------------------------------------------------------------- 캡처
def settle(n: int = 6) -> None:
    for _ in range(n):
        app.processEvents()


def area(window: QWidget, target: Target) -> QRect:
    if isinstance(target, QRect):
        return target
    return QRect(target.mapTo(window, QPoint(0, 0)), target.size())


def badge(p: QPainter, n: int, center: QPoint) -> None:
    r = 13
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(ACCENT)
    p.drawEllipse(center, r, r)
    font = QFont(app.font())
    font.setBold(True)
    font.setPixelSize(15)
    p.setFont(font)
    p.setPen(QColor("white"))
    p.drawText(QRect(center.x() - r, center.y() - r, 2 * r, 2 * r), Qt.AlignmentFlag.AlignCenter, str(n))


def tooltip_pixmap(text: str) -> QPixmap:
    pal = app.palette()
    tip = QLabel(text)
    tip.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
    tip.setStyleSheet(f"QLabel {{ background: {pal.color(QPalette.ColorRole.ToolTipBase).name()};"
                      f" color: {pal.color(QPalette.ColorRole.ToolTipText).name()}; padding: 10px 12px;"
                      f" border: 1px solid {theme.BORDER}; }}")
    tip.adjustSize()
    tip.show()
    settle()
    pix = tip.grab()
    tip.close()
    return pix


def mask_paths(window: QWidget) -> None:
    """임시 폴더 경로(내 PC 사용자 이름이 들어 있음)를 예시 경로로 바꿔 보여 준다."""
    from PySide6.QtWidgets import QLineEdit
    pairs = []
    for real, shown in ((OUTPUT, "D:/deploy"), (cfg_path, "C:/Users/me/AppData/Roaming/shipkit/shipkit.yaml"),
                        (repo, "D:/work/erp-web"), (WORK, "D:/work")):
        pairs += [(str(real), shown.replace("/", "\\")), (real.as_posix(), shown)]
    for widget in window.findChildren(QLabel) + window.findChildren(QLineEdit):
        text = widget.text()
        new = text
        for real, shown in pairs:
            new = new.replace(real, shown)
        if new != text:
            widget.blockSignals(True)
            widget.setText(new)
            widget.blockSignals(False)
    for widget in window.findChildren(QLineEdit):   # 흐린 안내 글(기본값: …)에도 경로가 들어간다
        new = widget.placeholderText()
        for real, shown in pairs:
            new = new.replace(real, shown)
        widget.setPlaceholderText(new)
    for widget in window.findChildren(QLabel) + window.findChildren(QLineEdit):   # 남은 것이 있으면 그림을 만들지 않는다
        texts = [widget.text()] + ([widget.placeholderText()] if isinstance(widget, QLineEdit) else [])
        for text in texts:
            if widget.isVisible() and WORK.name in text:
                raise SystemExit(f"가리지 못한 임시 경로: {text}")


def shot(name: str, window: QWidget, marks: Iterable[Tuple[int, Target]] = (), boxes: Iterable[Target] = (),
         tip: Optional[Tuple[QWidget, str]] = None, crop: Optional[Target] = None) -> None:
    """window 를 캡처해 marks 에 빨간 테두리와 번호(①②…)를 그린다. crop 을 주면 그 부분만 (여백 포함) 남긴다."""
    mask_paths(window)
    settle()
    pix = window.grab()
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    rects = []
    for n, target in marks:
        rects.append((n, area(window, target).adjusted(-5, -4, 5, 4)))
    for target in boxes:
        rects.append((0, area(window, target).adjusted(-5, -4, 5, 4)))
    for n, r in rects:
        p.setPen(QPen(ACCENT, 3))
        p.setBrush(Qt.BrushStyle.NoBrush)
        path = QPainterPath()
        path.addRoundedRect(QRectF(r), 7, 7)
        p.drawPath(path)
    if tip:
        target, text = tip
        tp = tooltip_pixmap(text)
        r = area(window, target)
        x = max(8, min(r.left(), window.width() - tp.width() - 16))
        p.drawPixmap(x, r.bottom() + 14, tp)
    for n, r in rects:   # 번호는 테두리를 다 그린 뒤 위에
        if n:
            badge(p, n, QPoint(max(15, r.left()), max(15, r.top())))
    p.end()
    if crop is not None:
        c = area(window, crop).adjusted(-24, -24, 24, 24).intersected(pix.rect())
        pix = pix.copy(c)
    OUT.mkdir(parents=True, exist_ok=True)
    pix.save(str(OUT / f"{name}.png"), "PNG")
    print("saved", name)


def show(widget: QWidget, size=SIZE) -> None:
    widget.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
    widget.resize(*size)
    widget.show()
    settle()


# ====================================================================== 1. 처음 실행 안내
win = MainWindow(config_path=cfg_path, runner=SyncRunner(), dialogs=Dialogs())
show(win)
wz = SetupWizard(win.ctx, None, None)
show(wz, (860, 640))
wz.go(STEP_CONNECT)
wz.gitlab_url.setText("https://gitlab.example.com")
wz.token_edit.setText("glpat-example-token")
shot("wizard-1-connect", wz, [(1, wz.gitlab_url), (2, wz.token_edit), (3, wz.test_btn), (4, wz.next_btn)])
wz.go(STEP_OUTPUT)
wz.output_field.setText(PACKAGES)
shot("wizard-2-output", wz, [(1, wz.output_field), (2, wz.output_example), (3, wz.next_btn)])
wz.go(STEP_PROJECT)
wz.root_field.setText(repo.as_posix())
wz.root_field.setText("D:/work/erp-web")   # 화면에 보일 경로 (자동 채움은 위에서 끝남)
wz.server_edit.setText("/app/tomcat/webapps/ROOT")
wz.root_note.setText("")
shot("wizard-3-project", wz, [(1, wz.root_field), (2, wz.name_edit), (3, wz.server_edit), (4, wz.next_btn)])
wz.close()

# ====================================================================== 2. 화면 구성
d = win.deploy_page
d.tabs.setCurrentIndex(TAB_REQUESTS)
d.load_requests()
nav_rows = QRect(win.nav.mapTo(win, QPoint(0, 0)), win.nav.size())
nav_rows.setHeight(win.nav.visualItemRect(win.nav.item(win.nav.count() - 1)).bottom() + 6)
shot("main-overview", win, [(1, win.project_box), (2, nav_rows), (3, d.stepper), (4, d.preflight), (5, win.guide_btn)])

# ====================================================================== 3. 배포 - MR
for row in (0, 1):
    d.req_table.item(row, 0).setCheckState(Qt.CheckState.Checked)
shot("deploy-mr", win, [(1, d.load_btn), (2, QRect(d.req_table.mapTo(win, QPoint(0, 0)), d.req_table.size()).adjusted(0, 0, 0, 0)),
                        (3, d.preview_btn)], crop=d)
built("UserController")
d.preview_btn.click()
shot("deploy-review", win, [(1, d.summary_label), (2, d.result_tree), (3, d.label_edit), (4, d.make_btn)])
d.label_edit.setText("부서 열 추가")
d.make_btn.click()
FakeConn.manifest = list(d.last_result.manifest)
shot("deploy-done-manual", win, [(1, d.manual_card), (2, d.new_btn)])

# ====================================================================== 3. 배포 - git 범위
d.start_over()
write("src/main/resources/mapper/user.xml", "<mapper>dept</mapper>")
git("commit", "-q", "-am", "사용자 조회 쿼리에 부서 조건 추가")
write("src/main/webapp/WEB-INF/views/user/detail.jsp", "<%-- 부서 --%>")
git("commit", "-q", "-am", "사용자 상세에 부서 표시")
d.tabs.setCurrentIndex(TAB_GIT)
d.load_commits()
d._refresh_since()
d.since_btn.click()
shot("deploy-git-since", win, [(1, d.since_btn), (2, d.since_label), (3, d.range_edit)], crop=d)
d.range_edit.clear()
d.commit_table.item(1, 0).setCheckState(Qt.CheckState.Checked)
shot("deploy-git-commits", win, [(1, d.commit_table), (2, d.pick_summary)], crop=d)

# ---- 스테이징
d.start_over()
d.tabs.setCurrentIndex(TAB_GIT)
write("src/main/webapp/WEB-INF/views/user/list.jsp", "<%-- list: 정렬 --%>")
write("src/main/java/com/acme/user/UserService.java", "package com.acme.user;\npublic class UserService { /* 정렬 */ }\n")
built("UserService")
write("src/main/webapp/js/user.js", "// 아직 작업 중")       # 스테이징 안 함
git("add", "src/main/webapp/WEB-INF/views/user/list.jsp", "src/main/java/com/acme/user/UserService.java")
d.commits_btn.click()
shot("deploy-staged-found", win, [(1, d.commits_btn), (2, d.staged_check)], tip=(d.staged_check, d.staged_check.toolTip()),
     crop=d)
d.staged_check.setChecked(True)
shot("deploy-staged-checked", win, [(1, d.staged_check), (2, d.pick_summary)], boxes=[d.range_edit], crop=d)
write("src/main/webapp/WEB-INF/views/user/list.jsp", "<%-- list: 정렬 + 임시 디버그 --%>")
d.preview_btn.click()
shot("deploy-staged-warning", win, [(1, d.summary_label), (2, d.result_tree)])
git("checkout", "--", "src/main/webapp/WEB-INF/views/user/list.jsp")
git("commit", "-q", "-m", "사용자 목록 정렬")
write("src/main/webapp/js/user.js", "// user v2", OLD + 20)

# ---- 파일 목록
d.start_over()
d.tabs.setCurrentIndex(TAB_FILES)
d.files_edit.setPlainText("src/main/webapp/WEB-INF/views/user/list.jsp\nsrc/main/webapp/js/user.js\n"
                          "D\tsrc/main/webapp/WEB-INF/views/user/old.jsp")
shot("deploy-files", win, [(1, d.files_edit), (2, d.pick_summary)], crop=d)

# ====================================================================== 4. 서버에 바로 반영
save_config([{"name": "개발", "host": "10.0.0.5", "user": "deployer", "branch": "develop",
              "log_file": "/app/tomcat/logs/catalina.out"},
             {"name": "운영", "host": "10.0.1.20", "user": "deployer", "branch": "master"}])
win.ctx.reload(select="erp-web")
settle()
d.start_over()
d.tabs.setCurrentIndex(TAB_REQUESTS)
d.load_requests()
d.req_table.item(0, 0).setCheckState(Qt.CheckState.Checked)
d.preview_btn.click()
d.label_edit.setText("사용자 목록 부서 열")
d.make_btn.click()
FakeConn.manifest = list(d.last_result.manifest)
panel = d.remote_panel
win.resize(1180, 1000)
settle()
panel.client.connection_factory = FakeConn
panel.client.host_key_checker = lambda profile: remote.HostKeyStatus("known", "ssh-ed25519", "SHA256:example")
shot("remote-ready", win, [(1, panel.server_combo), (2, panel.check_btn), (3, panel.apply_btn), (4, panel.rollback_btn)])
panel.check_btn.click()
shot("remote-checked", win, [(1, panel.check_box), (2, panel.log), (3, panel.apply_btn)])
panel.apply_btn.click()
shot("remote-applied", win, [(1, panel.state_chip), (2, panel.log), (3, panel.rollback_btn), (4, panel.log_btn)])

# ====================================================================== 6. 기록
win.resize(*SIZE)
win.go(PAGE_HISTORY)
hp = win.history_page
hp.refresh()
settle()
hp.list.setCurrentRow(1 if hp.list.count() > 1 else 0)
for i in range(hp.list.count()):
    item = hp.list.item(i)
    if item.flags() & Qt.ItemFlag.ItemIsSelectable:
        hp.list.setCurrentRow(i)
        break
for i in range(hp.tabs.count()):
    if hp.tabs.tabText(i).startswith("서버 반영"):
        hp.tabs.setCurrentIndex(i)
shot("history", win, [(1, hp.search), (2, hp.list), (3, hp.tabs), (4, hp.remake_btn), (5, hp.rollback_btn)])

# ====================================================================== 7. 프로젝트 설정
win.go(PAGE_PROJECTS)
pp = win.projects_page
pp.tabs.setCurrentIndex(0)
shot("project-basic", win, [(1, pp.tabs.tabBar()), (2, pp.server_edit), (3, pp.save_btn)])
pp.tabs.setCurrentIndex(1)
pp.test_input.setPlainText("src/main/java/com/acme/user/UserService.java\nsrc/main/webapp/WEB-INF/views/user/list.jsp")
pp.test_btn.click()
win.resize(1180, 1000)
settle()
shot("project-rules", win, [(1, pp.preset_combo), (2, pp.test_input), (3, pp.test_btn), (4, pp.test_tree)])
win.resize(*SIZE)
for i in range(pp.tabs.count()):
    if "서버 연결" in pp.tabs.tabText(i):
        pp.tabs.setCurrentIndex(i)
from shipkit.gui.servers_tab import ServersTab  # noqa: E402
servers_tab = win.findChild(ServersTab)
if servers_tab is not None:
    servers_tab.server_list.setCurrentRow(0)
    shot("project-servers", win, [(1, servers_tab.server_list), (2, servers_tab.srv_host), (3, servers_tab.srv_branch),
                                  (4, servers_tab.server_test_btn)])

# ====================================================================== 8·9. 연결, 앱 설정
win.go(PAGE_CONNECTIONS)
shot("connections", win)
win.go(PAGE_SETTINGS)
shot("settings", win)

win.close()
shutil.rmtree(WORK, ignore_errors=True)
print("done ->", OUT)
