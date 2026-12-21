"""GUI(PySide6): 화면 없이(offscreen) 창을 띄워 실제 위젯 조작으로 흐름을 확인한다."""
import os
import subprocess

import pytest
import yaml

pytest.importorskip("PySide6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QCoreApplication, QSettings, Qt  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from shipkit import PROJECT_FILE, config_store, preflight  # noqa: E402
from shipkit.config import ConfigError  # noqa: E402
from shipkit.gui.app import (  # noqa: E402
    ADD_PROJECT, PAGE_CONNECTIONS, PAGE_DEPLOY, PAGE_HISTORY, PAGE_PROJECTS, PAGE_SERVER, MainWindow,
)
from shipkit.gui.setup_wizard import STEP_CONNECT, STEP_PROJECT, SetupWizard  # noqa: E402
from shipkit.gui.deploy_page import (  # noqa: E402
    STEP_DONE, STEP_PICK, STEP_REVIEW, TAB_BUILD, TAB_FILES, TAB_REQUESTS,
)
from shipkit.gui.report_view import ReportDialog  # noqa: E402
from shipkit.gui.tasks import SyncRunner  # noqa: E402
from shipkit.gui.widgets import META_ROLE  # noqa: E402
from shipkit.sources import providers  # noqa: E402

from conftest import write  # noqa: E402
from test_github import REPO, _client, _pr  # noqa: E402
from test_remote import sshd  # noqa: E402,F401  (테스트용 SSH 서버 fixture)
from conftest import FakeResponse  # noqa: E402

API = "https://api.github.com"


@pytest.fixture(scope="session")
def qapp(tmp_path_factory):
    QCoreApplication.setOrganizationName("ShipKitTest")
    QCoreApplication.setApplicationName("ShipKitTest")
    QSettings.setDefaultFormat(QSettings.Format.IniFormat)  # 레지스트리 대신 임시 폴더에 저장
    QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, str(tmp_path_factory.mktemp("qsettings")))
    return QApplication.instance() or QApplication([])


class FakeDialogs:
    def __init__(self, answer=True, password="tok"):
        self.messages = []
        self.answer = answer
        self.secret = password

    def info(self, title, text):
        self.messages.append(("info", title, text))

    def toast(self, text, kind="success"):  # 토스트: (kind, 글) 로 남긴다
        self.messages.append(("toast", kind, text))

    def error(self, title, text):
        self.messages.append(("error", title, text))

    def ask(self, title, text):
        self.messages.append(("ask", title, text))
        return self.answer

    def password(self, title, text):
        return self.secret

    def ask_secret(self, title, text):  # 서버 비밀번호 입력: 물어본 문구를 남기고 (값, 저장) 을 돌려준다
        self.messages.append(("secret", title, text))
        return (self.secret, True) if self.secret is not None else None

    def choose(self, title, text, options):
        self.messages.append(("choose", title, text))
        return options[0] if self.answer else None



def make_window(config_path, dialogs=None):
    return MainWindow(config_path=config_path, runner=SyncRunner(), dialogs=dialogs or FakeDialogs())


def _config(tmp_path, maven_project, **project):
    path = tmp_path / "shipkit.yaml"
    data = {"defaults": {"output_dir": (tmp_path / "out" / "{project}").as_posix()},
            "projects": {"erp": dict({"root": maven_project.as_posix(), "server_path": "/app/ROOT"}, **project)}}
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


# ---------------------------------------------------------------------- config_store
def test_config_store_save_validates_and_backs_up(tmp_path):
    path = tmp_path / "c.yaml"
    data = {"projects": {"a": {"root": "x", "output_dir": "y", "server_path": "/s", "hooks": {"post_apply": ["r"]}}}}
    config_store.save_raw(path, data)
    config_store.set_project(data, "a2", {"root": "z", "server_path": "/t", "output_dir": "o"}, old_name="a")
    assert data["projects"]["a2"]["hooks"] == {"post_apply": ["r"]}  # 화면에 없는 값은 보존
    config_store.save_raw(path, data)
    assert (tmp_path / "c.yaml.bak").is_file()
    with pytest.raises(ConfigError):
        config_store.save_raw(path, {"projects": {"bad": {"root": "x", "output_dir": "y", "server_path": "nope"}}})
    assert "a2" in config_store.load_raw(path)["projects"]            # 실패한 저장은 파일을 건드리지 않음
    with pytest.raises(ConfigError, match="이미 있습니다"):
        config_store.set_project(data, "a2", {"root": "q"})
    config_store.duplicate_project(data, "a2", "a3", {"root": "w", "output_dir": "", "server_path": "/u"})   # 복제: 화면 밖 값까지
    assert data["projects"]["a3"] == {"root": "w", "server_path": "/u", "hooks": {"post_apply": ["r"]}}
    data["projects"]["a3"]["hooks"]["post_apply"].append("x")                                                  # 깊은 복사
    assert data["projects"]["a2"]["hooks"] == {"post_apply": ["r"]}
    for source, name, msg in [("a2", "a3", "이미 있습니다"), ("nope", "a4", "복제할 프로젝트가 없습니다"), ("a2", " ", "이름")]:
        with pytest.raises(ConfigError, match=msg):
            config_store.duplicate_project(data, source, name, {})


def test_config_store_merge_legacy(tmp_path):
    from test_workflow import _legacy_db
    db = tmp_path / "database.db"
    _legacy_db(db)
    data = {"projects": {"acme_erp": {"root": "keep", "output_dir": "o", "server_path": "/k"}}}
    added, skipped = config_store.merge_legacy(data, db)
    assert added == ["win_app"] and skipped == ["acme_erp"]
    assert data["projects"]["acme_erp"]["root"] == "keep" and data["gitlab"]["url"] == "https://gitlab.acme.local"


# ---------------------------------------------------------------------- 메인 창 / 설정
class FakeKeyring:
    def __init__(self):
        self.store = {}

    def get_password(self, service, key):
        return self.store.get((service, key))

    def set_password(self, service, key, value):
        self.store[(service, key)] = value

    def delete_password(self, service, key):
        del self.store[(service, key)]


class DrivenWizard(SetupWizard):
    """exec() 대신 테스트가 정한 조작(plan)을 실행하는 처음 실행 안내."""
    plan = None

    def exec(self):
        return type(self).plan(self)


def _drive(plan):
    return type("Driven", (DrivenWizard,), {"plan": staticmethod(plan)})


def test_first_run_wizard_new_user(qapp, tmp_path, monkeypatch, maven_project):
    monkeypatch.setattr("shipkit.legacy.legacy_db_path", lambda: tmp_path / "none.db")
    keyring = FakeKeyring()
    monkeypatch.setattr("shipkit.secrets._keyring", lambda: keyring)
    path = tmp_path / "new" / "shipkit.yaml"
    w = make_window(path)
    assert w.nav.currentRow() == PAGE_CONNECTIONS                  # 설정 파일이 없으면 연결부터
    for args in (["init", "-q"], ["remote", "add", "origin", "git@gitlab.acme.local:erp/web.git"]):
        subprocess.run(["git", "-C", str(maven_project), *args], check=True, capture_output=True)

    def plan(wz):
        assert not wz.legacy_card.isVisibleTo(wz) and wz.output_field.text().endswith("{project}")
        from shipkit.gui import guide_view
        wz.guide_btn.click()                                       # 안내 창에서도 사용자 가이드를 볼 수 있다
        assert guide_view._open is not None and guide_view._open.parent() is wz
        guide_view._open.close()
        wz.next()                                                  # GitLab 주소 없음 -> 넘어가지 않음
        assert wz.step == STEP_CONNECT and "GitLab 주소" in wz.error.text()
        wz.gitlab_url.setText("https://gitlab.acme.local/")
        wz.token_edit.setText("tok-123")
        wz.next()
        wz.output_field.setText((tmp_path / "out" / "{project}").as_posix())
        assert wz.output_example.text().endswith("/out/erp/2026-10-29-1140")
        wz.next()
        assert wz.step == STEP_PROJECT and wz.next_btn.text() == "완료"
        wz.root_field.setText((maven_project / "src").as_posix())  # 하위 폴더를 골라도 저장소 최상위로
        assert wz.root_field.text() == maven_project.as_posix()
        assert wz.name_edit.text() == "erp" and wz.preset_combo.currentData() == "maven"
        assert wz.gitlab_project.text() == "erp/web"                # 원격 주소로 채움
        wz.next()                                                  # 서버 경로 없음
        assert "서버 배포 경로" in wz.error.text()
        wz.server_edit.setText("/app/ROOT")
        wz.next()
        return wz.result() == 1

    w.wizard_factory = _drive(plan)
    w.first_run()
    saved = config_store.load_raw(path)
    assert saved["gitlab"] == {"url": "https://gitlab.acme.local/"}
    assert saved["projects"]["erp"] == {"root": maven_project.as_posix(), "preset": "maven",
                                        "server_path": "/app/ROOT", "gitlab_project": "erp/web"}
    assert keyring.store[("shipkit", "https://gitlab.acme.local")] == "tok-123"   # 토큰은 키링에만
    assert "tok-123" not in path.read_text(encoding="utf-8")
    assert w.ctx.current == "erp" and w.nav.currentRow() == PAGE_DEPLOY


def test_first_run_wizard_imports_legacy_and_cancel(qapp, tmp_path, monkeypatch):
    from test_workflow import _legacy_db
    db = tmp_path / "database.db"
    _legacy_db(db)
    monkeypatch.setattr("shipkit.legacy.legacy_db_path", lambda: db)
    path = tmp_path / "new" / "shipkit.yaml"
    w = make_window(path)

    w.wizard_factory = _drive(lambda wz: False)                    # 나중에 하기
    w.first_run()
    assert not path.exists() and w.nav.currentRow() == PAGE_CONNECTIONS

    def plan(wz):
        assert wz.legacy_card.isVisibleTo(wz)
        wz.import_legacy()
        assert "acme_erp" in wz.imported
        assert wz.gitlab_url.text() == "https://gitlab.acme.local"
        wz.next()
        wz.output_field.setText((tmp_path / "out" / "{project}").as_posix())
        wz.next()
        assert wz.imported_note.isVisibleTo(wz)
        wz.next()                                                  # 프로젝트를 더 등록하지 않고 완료
        return wz.result() == 1

    w.wizard_factory = _drive(plan)
    w.settings_page.setup_requested.emit()                        # 앱 설정의 [처음 실행 안내 다시 보기]
    saved = config_store.load_raw(path)
    assert "acme_erp" in saved["projects"] and saved["defaults"]["output_dir"].endswith("/out/{project}")
    assert saved["projects"]["win_app"]["server_os"] == "windows"  # Windows 서버 경로도 저장(검증)을 통과한다
    assert w.ctx.current == "acme_erp"


def test_connections_and_app_settings_save_their_own_keys(qapp, tmp_path, maven_project):
    path = _config(tmp_path, maven_project)
    w = make_window(path)
    c = w.connections_page
    c.gitlab.enabled.setChecked(True)
    c.gitlab.url.setText("https://gitlab.acme.local/")
    c.save()
    s = w.settings_page
    assert s.file_chip.text() == "있음" and str(path) == s.path_label.full_text
    s.output_field.setText("D:/deploy/{project}")
    s.package_name.setText("%Y%m%d-%H%M")
    s.save()
    saved = config_store.load_raw(path)
    assert saved["gitlab"]["url"] == "https://gitlab.acme.local/" and "github" not in saved
    assert saved["defaults"] == {"output_dir": "D:/deploy/{project}", "package_name": "%Y%m%d-%H%M"}
    assert saved["projects"]["erp"]["server_path"] == "/app/ROOT"


# ---------------------------------------------------------------------- 프로젝트 화면
class FakeProjectDialog:
    def __init__(self, parent, name, entry, defaults, *, plan, copy_of=""):
        self._plan = list(plan)
        self.entry = entry
        self.copy_of = copy_of

    def exec(self):
        return bool(self._plan)

    def name(self):
        return self._plan[0][0]

    def values(self):
        name, values = self._plan.pop(0)
        return values


def test_projects_add_edit_delete(qapp, tmp_path, maven_project):
    path = _config(tmp_path, maven_project, hooks={"post_apply": ["restart"]}, source_encoding="cp949")
    dialogs = FakeDialogs()
    w = make_window(path, dialogs)
    page = w.projects_page
    assert page.name_edit.text() == "erp" and page.status_chip.text() == "설정 정상"
    assert page.hook_tables["post_apply"].rows() == [{"run": "restart", "when": ""}]

    root = tmp_path / "web"
    write(root / PROJECT_FILE, yaml.safe_dump({"preset": "vite", "server_path": "/var/www/web"}))
    page.dialog_factory = lambda *a: FakeProjectDialog(*a, plan=[
        ("web", {"root": "", "server_path": "/x"}),                    # 로컬 경로 없음 -> 오류 후 다시
        ("web", {"root": root.as_posix()}),                            # 나머지는 .shipkit.yml 을 따름
    ])
    page.add_project()
    assert any(m[0] == "error" and "root" in m[2] for m in dialogs.messages)
    assert w.ctx.cfg.projects["web"].preset == "vite" and w.ctx.current == "web" and page.loaded_name == "web"
    assert "팀 공유 · vite" in page.preset_combo.itemText(0) and page.mode_stack.currentIndex() == 1  # sync
    assert page.server_edit.placeholderText() == "팀 공유: /var/www/web"

    w.ctx.set_project("erp")
    page.server_edit.setText("/app/NEW")
    assert page.dirty and page.save_btn.isEnabled() and page.status_chip.text() == "저장하지 않음"
    page.server_edit.setText("relative/path")                      # 잘못된 값은 저장할 수 없다
    assert page.status_chip.text() == "설정 오류" and not page.save_btn.isEnabled()
    page.server_edit.setText("/app/NEW")
    page.name_edit.setText("erp2")                                 # 이름 바꾸기
    assert page.save()
    raw = config_store.load_raw(path)["projects"]
    assert "erp" not in raw and raw["erp2"]["server_path"] == "/app/NEW" and w.ctx.current == "erp2"
    assert raw["erp2"]["hooks"] == {"post_apply": ["restart"]} and raw["erp2"]["source_encoding"] == "cp949"
    assert not page.dirty and list(raw) == ["erp2", "web"]
    page.server_edit.setText("/app/X")
    page.server_edit.setText("/app/NEW")                           # 원래 값으로 돌리면 바뀐 것 없음
    assert not page.dirty and not page.save_btn.isEnabled()

    page.server_edit.setText("/app/OTHER")                         # 저장하지 않고 다른 프로젝트로 -> 묻는다
    dialogs.answer = False
    w.ctx.set_project("web")
    assert dialogs.messages[-1][1] == "저장하지 않은 변경" and page.loaded_name == "web" and not page.dirty
    assert config_store.load_raw(path)["projects"]["erp2"]["server_path"] == "/app/NEW"

    dialogs.answer = True
    page.delete_project()
    assert "web" not in w.ctx.cfg.projects and w.ctx.current == "erp2"

    # 복제: 저장된 설정 전부(서버 명령·인코딩…)를 가진 새 프로젝트. 대화상자에는 원본 값이 채워져 오고, 같은 이름은 거부
    copies = []
    page.dialog_factory = lambda *a, **k: copies.append(FakeProjectDialog(*a, plan=[
        ("erp2", {"root": maven_project.as_posix(), "server_path": "/app/COPY"}),        # 같은 이름 -> 오류 후 다시
        ("erp3", {"root": maven_project.as_posix(), "server_path": "/app/COPY"}),
    ], **k)) or copies[-1]
    page.server_edit.setText("/app/DIRTY")                        # 저장하지 않은 변경: 먼저 저장할지 묻고 저장한 뒤 복제
    page.duplicate_project()
    assert copies[-1].copy_of == "erp2" and copies[-1].entry["server_path"] == "/app/DIRTY"
    assert any(m[0] == "error" and "erp2" in m[2] for m in dialogs.messages)
    raw = config_store.load_raw(path)["projects"]
    assert raw["erp3"]["server_path"] == "/app/COPY" and raw["erp3"]["hooks"] == {"post_apply": ["restart"]}
    assert raw["erp3"]["source_encoding"] == "cp949" and raw["erp2"]["server_path"] == "/app/DIRTY"
    assert w.ctx.current == "erp3" and page.loaded_name == "erp3" and not page.dirty


def test_project_rules_override_and_path_test(qapp, tmp_path, maven_project):
    path = _config(tmp_path, maven_project)
    w = make_window(path)
    page = w.projects_page
    rules = page.rules_table
    assert page.rules_override.source == "프리셋 maven" and not rules.table.isEnabled()
    assert [r["dest"] for r in rules.rows()] == ["WEB-INF/classes", "WEB-INF/classes", "."]

    page.test_input.setPlainText("src/main/java/com/acme/User.java\nsrc/main/webapp/WEB-INF/views/user/list.jsp\n"
                                 "D\tsrc/main/webapp/old.jsp\nREADME.md")
    page.run_path_test()
    tree = page.test_tree
    items = {tree.topLevelItem(i).text(1).split("  ", 1)[1]: tree.topLevelItem(i) for i in range(tree.topLevelItemCount())}
    user = items["src/main/java/com/acme/User.java"]
    assert user.text(0) == "성공" and "→  /app/ROOT/WEB-INF/classes/com/acme/User$Inner.class" in [
        user.child(i).text(2) for i in range(user.childCount())]
    assert items["src/main/webapp/old.jsp"].child(0).text(2) == "(삭제)  /app/ROOT/old.jsp"
    assert items["README.md"].text(0) == "제외"

    page.rules_override.check.setChecked(True)                   # 직접 지정: 프리셋 규칙을 복사해 고친다
    assert rules.table.isEnabled() and len(rules.rows()) == 3
    rules.table.item(2, 1).setText("static")
    page.run_path_test()
    jsp = [tree.topLevelItem(i) for i in range(tree.topLevelItemCount())
           if tree.topLevelItem(i).text(1).endswith("list.jsp")][0]
    assert jsp.child(0).text(2) == "→  /app/ROOT/static/WEB-INF/views/user/list.jsp"   # 저장 전 값으로 시험
    assert page.save()
    saved = config_store.load_raw(path)["projects"]["erp"]["rules"]
    assert saved[2] == {"src": "src/main/webapp", "dest": "static"} and saved[0]["build_dir"] == "target/classes"
    assert w.ctx.project.rules[2].dest == "static"

    page.rules_override.check.setChecked(False)                  # 다시 프리셋을 따름
    assert page.save() and "rules" not in config_store.load_raw(path)["projects"]["erp"]


def test_project_shared_file_values_and_hook_override(qapp, tmp_path, maven_project):
    write(maven_project / PROJECT_FILE, yaml.safe_dump({"server_path": "/app/SHARED",
                                                        "hooks": {"post_apply": ["restart"]}}))
    path = tmp_path / "shipkit.yaml"
    path.write_text(yaml.safe_dump({"defaults": {"output_dir": (tmp_path / "out").as_posix()},
                                    "projects": {"erp": {"root": maven_project.as_posix()}}}), encoding="utf-8")
    w = make_window(path)
    page = w.projects_page
    assert page.server_edit.placeholderText() == "팀 공유: /app/SHARED" and page.basic_note.isVisibleTo(page)
    assert page.hooks_override.source == "팀 공유" and not page.hook_tables["post_apply"].table.isEnabled()
    assert page.hook_tables["post_apply"].rows() == [{"run": "restart", "when": ""}]
    assert page.hook_tables["pre_apply"].table.placeholder.startswith("예: ")

    page.hooks_override.check.setChecked(True)                    # 이 PC 에서는 서버 명령을 끈다
    page.hook_tables["post_apply"].table.selectRow(0)
    page.hook_tables["post_apply"].remove_selected()
    assert page.save() and config_store.load_raw(path)["projects"]["erp"]["hooks"] == {}
    assert w.ctx.project.hooks == {} and w.ctx.project.server_path == "/app/SHARED"


# ---------------------------------------------------------------------- 배포 화면
def test_deploy_files_preview_and_make(qapp, tmp_path, maven_project):
    dialogs = FakeDialogs()
    w = make_window(_config(tmp_path, maven_project), dialogs)
    d = w.deploy_page
    assert w.nav.currentRow() == PAGE_DEPLOY and d.project.name == "erp"
    assert not d.tabs.isTabVisible(TAB_REQUESTS) and not d.tabs.isTabVisible(TAB_BUILD)
    assert d.tabs.currentIndex() == TAB_FILES

    assert d.step == STEP_PICK and d.last_checks                 # 시작 전 점검이 돌았다
    d.files_edit.setPlainText("src/main/java/com/acme/User.java\nsrc/main/webapp/WEB-INF/views/user/list.jsp\n")
    assert d.pick_summary.text() == "파일 2개"
    d.preview()
    assert d.step == STEP_REVIEW and d.make_btn.isEnabled() and d.result_tree.topLevelItemCount() == 2
    assert "서버 반영 4개" in d.summary_label.text()
    user = d.result_tree.findItems("User.java", Qt.MatchFlag.MatchEndsWith, 2)[0]
    children = [user.child(i).text(2) for i in range(user.childCount())]  # 소스 아래에 서버 파일이 한 줄씩
    assert "→  WEB-INF/classes/com/acme/User.class" in children
    assert "→  WEB-INF/classes/com/acme/User$Inner.class" in children and user.isExpanded()

    d.go_step(STEP_PICK)                             # 이전으로 돌아가 입력을 바꾸면 다시 미리보기 해야 함
    d.files_edit.appendPlainText("pom.xml")
    assert not d.make_btn.isEnabled() and not d.stepper.buttons[STEP_REVIEW].isEnabled()
    d.preview()
    assert any("pom.xml" in d.messages.item(i).text() for i in range(d.messages.count()))  # 알림

    d.make_package()
    pkg = d.last_result.out_dir
    assert d.step == STEP_DONE and (pkg / "files/WEB-INF/classes/com/acme/User.class").is_file()
    assert str(pkg) in d.done_label.full_text and d.done_label.toolTip() == d.done_label.full_text
    assert d.done_commands == [f"cd ~/deploy/{pkg.name}", "chmod +x shipkit.sh", "./shipkit.sh check",
                               "./shipkit.sh backup", "./shipkit.sh apply", "./shipkit.sh rollback"]
    # 서버 연결이 없는 프로젝트: 바로 반영 카드는 접히고 직접 반영 명령이 펼쳐진다 (펼치면 등록 안내가 보임)
    assert d.remote_panel.collapsed and not d.manual_card.collapsed
    assert not d.remote_panel.content.isVisibleTo(d.remote_panel)
    d.remote_panel.toggle_btn.click()
    assert not d.remote_panel.collapsed and d.remote_panel.empty_row.isVisibleTo(d.remote_panel)
    d.start_over()
    assert d.step == STEP_PICK and d.files_edit.toPlainText() == ""


def test_report_dialog_and_pull_button(qapp, tmp_path, maven_project, monkeypatch):
    dialogs = FakeDialogs()
    w = make_window(_config(tmp_path, maven_project), dialogs)
    d = w.deploy_page
    d.files_edit.setPlainText("src/main/java/com/acme/User.java")
    d.preview()
    d.make_package()
    d.open_report_btn.click()                                   # 보고서는 ShipKit 안의 창으로
    dialog = [x for x in QApplication.topLevelWidgets() if isinstance(x, ReportDialog)][-1]
    assert dialog.path == d.last_result.out_dir / "report.md" and dialog.isVisible()
    assert "User.class" in dialog.browser.toPlainText() and "| " not in dialog.browser.toPlainText()  # 표로 그림
    dialog.close()

    pulled = []
    monkeypatch.setattr("shipkit.sources.git_local.pull_ff", lambda root: pulled.append(root) or 2)
    d.start_over()
    d._show_checks([preflight.Check("warning", "원격보다 2커밋 뒤처짐", "", preflight.ACTION_PULL)])
    assert d.pull_btn.isVisibleTo(d)
    d.files_edit.setPlainText("src/main/java/com/acme/User.java")
    d.preview()
    d.pull_btn.click()                                          # 받은 뒤에는 옛 미리보기를 지우고 ① 로
    assert pulled == [maven_project] and d.step == STEP_PICK and d.prepared is None
    assert "커밋 2개" in dialogs.messages[-1][2] and "다시 빌드" in dialogs.messages[-1][2]
    assert not d.pull_btn.isVisibleTo(d)                        # 다시 점검 (git 저장소 아님)


def test_deploy_failure_asks_before_making(qapp, tmp_path, maven_project):
    dialogs = FakeDialogs(answer=False)
    w = make_window(_config(tmp_path, maven_project), dialogs)
    d = w.deploy_page
    d.files_edit.setPlainText("src/main/webapp/WEB-INF/views/user/list.jsp\nsrc/main/webapp/nope.jsp")
    d.preview()
    assert "실패 1" in d.summary_label.text()
    d.filter_buttons["error"].click()                # 실패만 걸러 보기
    tree = d.result_tree
    visible = [tree.topLevelItem(i).text(2) for i in range(tree.topLevelItemCount()) if not tree.topLevelItem(i).isHidden()]
    assert visible == ["src/main/webapp/nope.jsp"]
    assert not d.filter_buttons["warn"].isVisibleTo(w)  # 해당 항목이 없는 상태 버튼은 숨김
    d.make_package()
    assert dialogs.messages[-1][0] == "ask" and d.last_result is None and d.step == STEP_REVIEW
    dialogs.answer = True
    d.make_package()
    assert (d.last_result.out_dir / "manifest.txt").read_text(encoding="utf-8") == "WEB-INF/views/user/list.jsp\n"


def test_deploy_github_pr_flow(qapp, tmp_path, maven_project, monkeypatch):
    routes = {
        f"{API}/repos/{REPO}/pulls": FakeResponse(200, [_pr(12, merged_at="2026-10-05T00:00:00Z", title="JSP")]),
        f"{API}/repos/{REPO}/pulls/12": FakeResponse(200, _pr(12, merged_at="2026-10-05T00:00:00Z")),
        f"{API}/repos/{REPO}/pulls/12/files": [FakeResponse(200, [
            {"filename": "src/main/webapp/WEB-INF/views/user/list.jsp", "status": "modified"}])],
    }
    monkeypatch.setattr(providers, "github_client", lambda cfg: _client(routes)[0])
    path = _config(tmp_path, maven_project, github_repo=REPO)
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    data["github"] = {}
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    w = make_window(path)
    d = w.deploy_page
    assert d.tabs.isTabVisible(TAB_REQUESTS) and d.tabs.currentIndex() == TAB_REQUESTS
    d.load_requests()
    assert d.req_table.rowCount() == 1 and d.req_table.item(0, 1).text() == "#12"
    d.preview()                                      # 아무것도 안 고르면 안내
    assert w.ctx.dialogs.messages[-1][2].startswith("배포할 MR/PR")
    d.req_table.item(0, 0).setCheckState(Qt.CheckState.Checked)
    d.preview()
    assert "GitHub PR #12" in d.summary_label.text()
    assert d.req_table.item(0, 5).text() == ""                                  # 아직 배포 기록 없음
    d.make_package()
    report = (d.last_result.out_dir / "report.md").read_text(encoding="utf-8")
    assert "## Pull Request" in report
    d.load_requests()                                                         # 패키지를 만든 뒤: '패키지 MM-DD'
    assert d.req_table.item(0, 5).text().startswith("패키지 ") and "반영한 기록은 없음" in d.req_table.item(0, 5).toolTip()
    from shipkit import history
    history.append_deployment(d.last_result.out_dir, "운영", "a@h", "apply", 0, "/d/p", "/app/ROOT")
    d.load_requests()                                                         # 서버에 반영한 뒤: '✓ 운영 MM-DD'
    assert d.req_table.item(0, 5).text().startswith("✓ 운영 ")


def test_deploy_sync_project_defaults_to_build_tab(qapp, tmp_path):
    root = tmp_path / "web"
    write(root / "dist/index.html", "<html/>")
    write(root / PROJECT_FILE, yaml.safe_dump({"preset": "vite", "server_path": "/var/www/web"}))
    path = tmp_path / "c.yaml"
    path.write_text(yaml.safe_dump({"defaults": {"output_dir": (tmp_path / "out").as_posix()},
                                    "projects": {"web": {"root": root.as_posix()}}}), encoding="utf-8")
    w = make_window(path)
    d = w.deploy_page
    assert d.tabs.currentIndex() == TAB_BUILD and "빌드 결과 동기화" in d.mode_label.full_text
    d.archive_check.setChecked(True)
    d.preview()
    d.make_package()
    assert d.last_result.archive.name.endswith(".tar.gz")


def test_project_switcher(qapp, tmp_path, maven_project):
    path = _config(tmp_path, maven_project)
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    data["projects"]["alpha"] = {"root": maven_project.as_posix(), "server_path": "/app/ALPHA"}
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    w = make_window(path)
    sw = w.project_switcher
    assert [sw.itemData(i) for i in range(2)] == ["alpha", "erp"] and sw.findData(ADD_PROJECT) > 0
    sw.activated.emit(sw.findData("erp"))
    assert w.ctx.current == "erp"
    sw.activated.emit(sw.findData("alpha"))
    assert w.ctx.current == "alpha" and w.deploy_page.project.server_path == "/app/ALPHA"
    assert sw.itemData(sw.currentIndex(), META_ROLE) == "maven  ·  /app/ALPHA"
    assert "서버 경로 /app/ALPHA" in w.deploy_page.mode_label.full_text

    opened = []
    w.projects_page.add_project = lambda: opened.append(True)
    sw.activated.emit(sw.findData(ADD_PROJECT))      # 동작 항목: 프로젝트 추가 창을 열고, 선택은 그대로
    assert opened and w.nav.currentRow() == PAGE_PROJECTS and sw.currentData() == "alpha"


def test_history_lists_packages_and_remakes(qapp, tmp_path, maven_project):
    w = make_window(_config(tmp_path, maven_project))
    d, h = w.deploy_page, w.history_page
    w.go(PAGE_HISTORY)
    assert h.body.currentWidget() is h.empty_box and h.deploy_btn.isVisibleTo(h)   # 아직 패키지가 없음
    h.deploy_btn.click()                                     # 빈 화면의 [배포 화면으로]
    assert w.nav.currentRow() == PAGE_DEPLOY
    w.go(PAGE_DEPLOY)
    d.files_edit.setPlainText("src/main/java/com/acme/User.java\nD\tsrc/main/webapp/old.jsp")
    d.preview()
    d.make_package()
    w.go(PAGE_HISTORY)                                       # 화면을 열면 새로 만든 패키지가 보인다
    assert h.list.count() == 2 and h.current.path == d.last_result.out_dir   # 날짜 머리글('오늘') + 패키지 한 줄
    assert h.list.itemWidget(h.list.item(0)).text() == "오늘" and not (h.list.item(0).flags() & Qt.ItemFlag.ItemIsSelectable)
    assert h.list.itemWidget(h.list.item(1)).badges == []     # 서버 연결이 없는 프로젝트는 배지 없음
    assert h.tabs.tabText(0) == "파일 4" and h.files.item(3).text() == "(삭제) old.jsp"
    h.search.setText("user$inner")                           # 파일 경로로 찾기
    assert not h.list.item(0).isHidden() and not h.list.item(1).isHidden()
    h.search.setText("nothing-like-this")
    assert h.list.item(0).isHidden() and h.list.item(1).isHidden() and h.count_label.text() == "0개 찾음 / 전체 1개"
    h.search.setText("")
    assert h.compare_with() is None and w.ctx.dialogs.messages[-1][2] == "비교할 다른 패키지가 없습니다."

    w.go(PAGE_DEPLOY)                                        # 패키지를 하나 더 만들어 비교한다
    d.start_over()
    d.files_edit.setPlainText("src/main/webapp/WEB-INF/views/user/list.jsp")
    d.preview()
    d.make_package()
    w.go(PAGE_HISTORY)
    assert h.list.count() == 3 and h.records[0].path == d.last_result.out_dir   # 고른 줄은 그대로(이전 패키지)
    h.list.setCurrentRow(h._row_of[0])
    assert h.current.path == d.last_result.out_dir
    dialog = h.compare_with(h.records[1])
    assert dialog.windowTitle() == "패키지 비교" and dialog.result.only_a == ["WEB-INF/views/user/list.jsp"]
    assert dialog.lists["only_b"].count() == 3 and dialog.lists["changed"].item(0).text() == "(없음)"
    assert "B 에서만 지움: old.jsp" in dialog.deletes_label.text()
    dialog.close()
    h.list.setCurrentRow(2)                                  # 목록 줄 -> 기록 번호 (머리글을 건너뛴다)
    assert h.current.path == h.records[1].path

    h.remake_btn.click()                                     # 같은 내용으로 다시 만들기 -> 배포 ① 에 채움
    assert w.nav.currentRow() == PAGE_DEPLOY and d.step == STEP_PICK and d.tabs.currentIndex() == TAB_FILES
    assert d.files_edit.toPlainText().splitlines() == ["M\tsrc/main/java/com/acme/User.java", "D\tsrc/main/webapp/old.jsp"]


def test_history_cleanup_dialog(qapp, tmp_path, maven_project):
    """[정리…]: 오래된 패키지를 골라 지운다. 반영된 패키지·가장 최근 패키지는 고를 수 없고, 지우면 목록이 새로 그려진다."""
    from datetime import datetime
    from shipkit import history, packager, workflow
    dialogs = FakeDialogs()
    w = make_window(_config(tmp_path, maven_project, servers=[{"name": "운영", "host": "prod", "user": "app"}]), dialogs)
    h = w.history_page
    project = w.ctx.project

    def build(now):
        changes, src = workflow.collect_lines(["src/main/webapp/WEB-INF/views/user/list.jsp"], "t")
        return packager.build_package(project, workflow.plan(project, changes, src), src, source_changes=changes, now=now)

    old = build(datetime(2025, 1, 5, 9, 0))
    deployed = build(datetime(2025, 2, 1, 9, 0))
    latest = build(datetime(2025, 3, 1, 9, 0))
    history.append_deployment(deployed.out_dir, "운영", "app@prod", "apply", 0, "/d/p", "/app/ROOT")
    w.go(PAGE_HISTORY)
    assert h.cleanup_btn.isVisibleTo(h) and h.total_size > 0
    assert h.count_label.text() == f"전체 3개  ·  {history.format_size(h.total_size)}"

    dialog = h.show_cleanup()
    assert dialog.windowTitle() == "패키지 폴더 정리" and h.show_cleanup() is dialog
    assert dialog.head.text().startswith("패키지 3개  ·  ")
    assert [(i.record.name, bool(i.protected)) for i in dialog.items] == [
        (latest.out_dir.name, True), (deployed.out_dir.name, True), (old.out_dir.name, False)]
    assert not (dialog.list.item(0).flags() & Qt.ItemFlag.ItemIsEnabled) and "지금 운영 서버에 반영돼 있음" in dialog.list.item(1).text()
    assert [i.record.name for i in dialog.checked()] == [old.out_dir.name] and dialog.delete_btn.isEnabled()
    assert dialog.all_btn.text() == "모두 해제"
    dialog.toggle_all()
    assert dialog.checked() == [] and not dialog.delete_btn.isEnabled() and dialog.summary.text() == "고른 패키지가 없습니다."
    dialog.toggle_all()
    assert dialog.summary.text() == f"1개 고름  ·  {history.format_size(dialog.items[2].size)} 비움"

    dialog.age.setCurrentIndex(len(dialog.AGES) - 2)          # 180일: 2025년 패키지는 모두 지났다
    assert len(dialog.items) == 3
    dialogs.answer = False                                      # 확인에서 [아니요]
    dialog.delete_checked()
    assert old.out_dir.exists() and dialogs.messages[-1][0] == "ask" and "1개(" in dialogs.messages[-1][2]
    dialogs.answer = True
    dialog.delete_checked()
    assert not old.out_dir.exists() and deployed.out_dir.exists() and latest.out_dir.exists()
    assert dialogs.messages[-1][:2] == ("toast", "success") and dialogs.messages[-1][2].startswith("패키지 1개를 지워 ")
    assert [r.name for r in h.records] == [latest.out_dir.name, deployed.out_dir.name] and h.count_label.text().startswith("전체 2개")
    assert len(dialog.items) == 2 and dialog.checked() == [] and not dialog.delete_btn.isEnabled()
    dialog.close()


def test_settings_export_and_import(qapp, tmp_path, maven_project):
    """앱 설정의 [내보내기…]/[가져오기…]: 설정 파일 내용과 화면 설정을 파일 하나로. 합치기는 같은 이름을 지키고, 바꾸기는 전부 교체."""
    from shipkit import settings_io
    from shipkit.gui import theme
    dialogs = FakeDialogs()
    path = _config(tmp_path, maven_project, servers=[{"name": "운영", "host": "prod", "user": "app"}])
    w = make_window(path, dialogs)
    s = w.settings_page
    QSettings().setValue("ui/font_scale", "large")
    QSettings().setValue("ui/theme", "sky")
    out = s.export_settings(tmp_path / "export.yaml")
    assert out == tmp_path / "export.yaml" and dialogs.messages[-1][:2] == ("toast", "success")
    assert "프로젝트 1개, 서버 연결 1개" in dialogs.messages[-1][2]
    bundle = settings_io.read(out)
    assert bundle["ui"] == {"font_scale": "large", "theme": "sky"} and bundle["config"]["projects"]["erp"]["servers"][0]["host"] == "prod"

    data = config_store.load_raw(path)                           # 다른 PC 흉내: 설정이 다르고 글자 크기도 보통
    data["projects"]["crm"] = {"root": maven_project.as_posix(), "server_path": "/app/CRM"}
    data["projects"]["erp"]["server_path"] = "/app/MINE"
    config_store.save_raw(path, data)
    w.ctx.reload()
    QSettings().setValue("ui/font_scale", "normal")
    QSettings().setValue("ui/theme", "dark")
    theme.set_font_scale("normal")
    s._apply("dark")

    assert s.import_settings(out, mode="merge", apply_ui=False)
    assert sorted(w.ctx.cfg.projects) == ["crm", "erp"] and w.ctx.cfg.projects["erp"].server_path == "/app/MINE"
    assert dialogs.messages[-1] == ("toast", "info", "프로젝트 0개를 더했습니다. 같은 이름 1개는 건너뛰었습니다: erp")
    assert QSettings().value("ui/font_scale") == "normal" and theme.THEME == "dark"

    assert s.import_settings(out, mode="replace", apply_ui=True)
    assert sorted(w.ctx.cfg.projects) == ["erp"] and w.ctx.cfg.projects["erp"].server_path == "/app/ROOT"
    assert dialogs.messages[-1] == ("toast", "success", "설정을 파일 내용으로 바꿨습니다 (프로젝트 1개).")
    assert QSettings().value("ui/font_scale") == "large" and theme.FONT_SCALE == 1.15 and s.font_buttons["large"].isChecked()
    assert QSettings().value("ui/theme") == "sky" and theme.THEME == "light"             # 예전 테마 이름은 밝은 쪽으로
    assert s.mode_buttons["light"].isChecked() and not s.mode_buttons["dark"].isChecked()
    assert "crm" in config_store.load_raw(path.with_name(path.name + ".bak"))["projects"]   # 이전 설정은 .bak

    bad = tmp_path / "bad.yaml"                                  # 내보낸 파일이 아니면 오류 창, 설정은 그대로
    bad.write_text("defaults: {}", encoding="utf-8")
    assert not s.import_settings(bad, mode="merge") and dialogs.messages[-1][0] == "error"
    assert "설정 내보내기 파일이 아닙니다" in dialogs.messages[-1][2] and sorted(w.ctx.cfg.projects) == ["erp"]
    s.set_font_scale("normal")
    QSettings().remove("ui/font_scale")
    QSettings().remove("ui/theme")
    s._apply("system")


def test_deploy_package_label(qapp, tmp_path, maven_project):
    """배포 ② 의 패키지 이름: 폴더 이름 미리보기, 만든 폴더 이름, 기록 제목·검색, 새 배포 때 비움."""
    from shipkit.gui.history_page import _title
    w = make_window(_config(tmp_path, maven_project))
    d, h = w.deploy_page, w.history_page
    w.go(PAGE_DEPLOY)
    d.files_edit.setPlainText("src/main/java/com/acme/User.java")
    d.preview()
    assert d.step == STEP_REVIEW and d.name_preview.text() == ""
    d.label_edit.setText("에디터 호환성 추가")
    assert d.name_preview.text().startswith("폴더 이름: ") and d.name_preview.text().endswith("_에디터_호환성_추가")
    d.make_package()
    assert d.last_result.out_dir.name.endswith("_에디터_호환성_추가") and d.last_result.label == "에디터 호환성 추가"
    w.go(PAGE_HISTORY)
    assert _title(h.records[0]) == "에디터 호환성 추가  ·  직접 입력 (붙여넣기)"
    assert h.detail_title.text().startswith("에디터 호환성 추가")
    h.search.setText("호환성")
    assert h.count_label.text() == "1개 찾음 / 전체 1개"
    h.search.setText("")
    w.go(PAGE_DEPLOY)
    d.start_over()
    assert d.label_edit.text() == "" and d.name_preview.text() == ""

    from PySide6.QtGui import QInputMethodEvent                 # 한글 조합 중인 글자도 미리보기에 바로 들어간다
    d.label_edit.setText("로고변")
    d.label_edit.inputMethodEvent(QInputMethodEvent("경", []))
    assert d.label_edit.text() == "로고변" and d.label_edit.live_text() == "로고변경"
    assert d.name_preview.text().endswith("_로고변경")
    d.label_edit.inputMethodEvent(QInputMethodEvent("", []))    # 조합이 끝나면(커밋 전) 다시 text() 기준
    assert d.name_preview.text().endswith("_로고변")


def test_min_window_nothing_clipped(qapp, tmp_path, maven_project):
    """창 최소 크기(1000x660)에 큰 글자여도 기록 화면 단추가 글자보다 좁아지거나 배포 ② 의 이름 칸이 단추와 겹치지 않는다."""
    from shipkit.gui import theme
    theme.set_font_scale("large")
    theme.apply(qapp, "ivory")
    try:
        w = make_window(_config(tmp_path, maven_project, servers=[{"name": "운영", "host": "prod", "user": "app"}]))
        d, h = w.deploy_page, w.history_page
        w.resize(1000, 660)
        w.show()
        w.go(PAGE_DEPLOY)
        d.files_edit.setPlainText("src/main/java/com/acme/User.java")
        d.preview()
        d.label_edit.setText("로고 변경")
        qapp.processEvents()
        assert d.label_edit.geometry().right() < d.make_btn.geometry().left()
        assert d.make_btn.width() >= d.make_btn.sizeHint().width() and d.label_edit.width() >= 200
        d.make_package()
        w.go(PAGE_HISTORY)
        for _ in range(5):          # 기록 화면 → 스택 → 창으로 레이아웃 요청이 단계마다 한 번씩 전달되므로 몇 바퀴 돌린다
            qapp.processEvents()
        assert h.minimumSizeHint().width() <= h.width()
        for b in (h.open_btn, h.report_btn, h.rollback_btn, h.compare_btn, h.remake_btn, h.cleanup_btn, h.open_base_btn):
            if b.isVisibleTo(h):
                assert b.width() >= b.sizeHint().width(), b.text()
        w.close()
    finally:
        theme.set_font_scale("normal")
        theme.apply(qapp, "ivory")


def test_theme_switch(qapp, tmp_path, maven_project, monkeypatch):
    from shipkit.gui import theme
    from PySide6.QtGui import QFontDatabase
    theme.apply(qapp, "system")                              # 실제 앱(main)처럼 창을 만들기 전에 테마·글꼴을 적용한다
    w = make_window(_config(tmp_path, maven_project))
    s = w.settings_page
    try:
        assert "Pretendard" in QFontDatabase.families() and qapp.font().family() == "Pretendard"   # 같이 든 글꼴을 등록해 쓴다
        assert theme.FONT_FAMILY.startswith('"Pretendard"') and theme.load_fonts() == []           # 두 번 등록하지 않는다
        assert s.mode_buttons["system"].isChecked()            # 처음에는 시스템 설정을 따른다
        assert s.theme_buttons["light"].isChecked() and s.theme_buttons["dark"].isChecked()   # 기본 테마가 밝은/어두운 쪽에 하나씩
        s.set_theme("dark")
        assert QSettings().value("ui/theme") == "dark" and theme.is_dark() and theme.THEME == "dark"
        assert theme.DARK["BG"] in qapp.styleSheet() and qapp.palette().window().color().name() == theme.DARK["BG"].lower()
        arrow = theme.asset("chevron-down.svg")                 # 스타일시트 그림도 그 테마 색 사본
        assert "shipkit-theme" in arrow and theme.DARK["MUTED"] in open(arrow, encoding="utf-8").read()
        assert s.mode_buttons["dark"].isChecked() and not s.mode_buttons["light"].isChecked()

        for key, t in theme.THEMES.items():                    # 모든 테마가 적용되고, 그림·로고 색도 바뀐다. 모드도 그쪽으로
            s.set_palette(key)
            assert theme.THEME == key and theme.is_dark() == t.dark and t.colors["BG"] in qapp.styleSheet()
            assert set(t.colors) == set(theme.LIGHT) and set(t.tones) == set(theme.LIGHT_TONES)
            assert theme.logo_colors(key)["stroke"] in theme.logo_svg()
            assert QSettings().value("ui/theme") == ("dark" if t.dark else "light")
            assert s.theme_buttons[key].isChecked() and s.mode_buttons["dark" if t.dark else "light"].isChecked()
        assert QSettings().value("ui/theme_light") == "one-light" and QSettings().value("ui/theme_dark") == "nord"
        s.set_theme("light")                                   # 밝게 모드 = 밝은 쪽에서 고른 테마
        assert theme.THEME == "one-light" and s.theme_buttons["one-light"].isChecked() and s.theme_buttons["nord"].isChecked()
        s.set_palette("light")                                 # 기본 밝은 테마는 그림 원본 그대로 (사본을 만들지 않는다)
        assert theme.THEME == "light" and "shipkit-theme" not in theme.asset("chevron-down.svg")
        assert theme.LIGHT["MUTED"] in open(theme.asset("chevron-down.svg"), encoding="utf-8").read()

        # 시스템 설정 따르기: Windows 의 밝게/어둡게에 맞춰 그 쪽에서 고른 테마를 쓴다. 따르는 중에 고른 테마는 기억만
        monkeypatch.setattr(theme, "system_mode", lambda: "dark")
        s.set_theme("system")
        assert QSettings().value("ui/theme") == "system" and theme.THEME == "nord" and s.mode_buttons["system"].isChecked()
        s.set_palette("github-light")
        assert QSettings().value("ui/theme") == "system" and theme.THEME == "nord" and s.theme_buttons["github-light"].isChecked()
        monkeypatch.setattr(theme, "system_mode", lambda: "light")
        theme.apply(qapp, "system")
        assert theme.THEME == "github-light"
        s.set_theme("oceanic")                                 # 예전 테마 이름은 밝은/어두운 모드로
        assert QSettings().value("ui/theme") == "dark" and theme.THEME == "nord"
        s.set_theme("sky")
        assert QSettings().value("ui/theme") == "light" and theme.THEME == "github-light" and s.mode_buttons["light"].isChecked()
        QSettings().setValue("ui/theme", "midnight")           # 예전 설정값이 남아 있어도 단추는 어두운 쪽
        s.refresh()
        assert s.mode_buttons["dark"].isChecked()
    finally:
        for key in ("ui/theme", "ui/theme_light", "ui/theme_dark"):
            QSettings().remove(key)
        s.set_theme("light")
    assert not theme.is_dark() and theme.LIGHT["BG"] in qapp.styleSheet()


def test_empty_deploy_page_shortcuts_and_geometry(qapp, tmp_path, maven_project):
    """프로젝트가 없을 때의 [프로젝트 추가] 버튼, Ctrl+Enter/Esc 단계 이동, 실패 자동 필터, 창 크기 기억."""
    path = tmp_path / "none" / "shipkit.yaml"
    w = make_window(path)
    d = w.deploy_page
    assert d.empty_box.isVisibleTo(d) and d.add_project_btn.isVisibleTo(d) and "프로젝트가 없습니다" in d.empty_label.text()
    w.projects_page.add_project = lambda: setattr(w, "_added", True)   # 프로젝트 화면의 추가 동작을 가짜로
    d.add_project_btn.click()
    assert w.nav.currentRow() == PAGE_PROJECTS and getattr(w, "_added", False)
    w.go(PAGE_HISTORY)
    assert w.history_page.body.currentWidget() is w.history_page.empty_box and not w.history_page.deploy_btn.isVisibleTo(w.history_page)

    w = make_window(_config(tmp_path, maven_project))
    d = w.deploy_page
    d.files_edit.setPlainText("src/main/webapp/WEB-INF/views/user/list.jsp\nsrc/main/webapp/nope.jsp")
    d.shortcut_next()                                        # Ctrl+Enter = 미리보기
    assert d.step == STEP_REVIEW
    assert d.filter_buttons["error"].isChecked() and d.filter_buttons["error"].text() == "실패  1"   # 실패가 있으면 실패부터
    assert sum(1 for i in range(d.result_tree.topLevelItemCount()) if not d.result_tree.topLevelItem(i).isHidden()) == 1
    d.shortcut_back()                                        # Esc = 이전 단계
    assert d.step == STEP_PICK
    d.files_edit.setPlainText("src/main/webapp/WEB-INF/views/user/list.jsp")
    d.shortcut_next()
    assert d.step == STEP_REVIEW and d.filter_buttons["all"].isChecked()
    d.shortcut_next()                                        # Ctrl+Enter = 패키지 만들기
    assert d.step == STEP_DONE and d.last_result is not None
    d.shortcut_back()                                        # ③ 완료에서는 Esc 로 돌아가지 않는다
    assert d.step == STEP_DONE

    w.resize(1010, 700)                                      # 창을 닫으면 크기를 기억하고 다음 창이 그 크기로 뜬다 (화면 안 크기)
    w.close()
    assert QSettings().value("ui/geometry") is not None
    again = make_window(_config(tmp_path, maven_project))
    assert again.height() == 700 and again.width() >= 1000     # 너비는 offscreen 화면(800)보다 커서 최소 너비로 눌린다
    QSettings().remove("ui/geometry")


def test_live_validation_sidebar_and_font_scale(qapp, tmp_path, maven_project):
    """입력 중 검증(잘못된 칸 빨간 테두리), 사이드바 접기 기억, 글자 크기 배율."""
    from shipkit.gui import theme
    w = make_window(_config(tmp_path, maven_project, servers=[{"name": "개발", "host": "10.0.0.5", "user": "deployer"}]))
    page = w.projects_page
    page.server_edit.setText("relative/path")                # 서버 배포 경로가 잘못되면 그 칸만 빨갛게
    assert page.server_edit.property("invalid") and "server_path" in page.server_edit.toolTip()
    assert not page.root_field.edit.property("invalid")
    page.server_edit.setText("/app/ROOT")
    assert not page.server_edit.property("invalid") and page.server_edit.toolTip() == ""

    tab = page.servers_tab
    tab.server_list.setCurrentRow(0)
    tab.srv_host.setText("")                                 # 서버 연결: 호스트를 비우면 바로 표시
    assert tab.srv_host.property("invalid") and tab.srv_error.isVisibleTo(tab) and tab.srv_error.text()
    tab.srv_host.setText("10.0.0.5")
    assert not tab.srv_host.property("invalid") and not tab.srv_error.isVisibleTo(tab)

    c = w.connections_page.gitlab
    c.url.setText("gitlab.acme.local")                       # 주소는 http(s):// 로
    assert c.url.property("invalid")
    c.url.setText("https://gitlab.acme.local")
    assert not c.url.property("invalid")

    assert not w.sidebar_collapsed and w.nav.item(0).text().strip() == "배포"
    w.set_sidebar_collapsed(True)                            # 접으면 아이콘만, 말풍선에 이름
    assert w.sidebar.width() == 72 and w.nav.item(0).text() == "" and w.nav.item(0).toolTip() == "배포"
    assert w.nav.horizontalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAlwaysOff   # 접어도 가로 스크롤 없음
    assert not w.project_box.isVisibleTo(w) and QSettings().value("ui/sidebar_collapsed") == "true"
    again = make_window(_config(tmp_path, maven_project))    # 다음 창도 접힌 채로
    assert again.sidebar_collapsed and again.sidebar.width() == 72
    again.set_sidebar_collapsed(False)
    assert again.nav.item(0).text().strip() == "배포" and QSettings().value("ui/sidebar_collapsed") == "false"
    w.set_sidebar_collapsed(False)

    s = w.settings_page
    s.set_font_scale("large")                                # 글자 크기: 스타일시트의 pt 값이 배율만큼 커진다
    assert theme.FONT_SCALE == 1.15 and "11.50pt" in qapp.styleSheet() and QSettings().value("ui/font_scale") == "large"
    assert s.font_buttons["large"].isChecked() and not s.font_buttons["normal"].isChecked()   # 고른 것만 눌림
    s.font_buttons["large"].click()                          # 이미 고른 것을 다시 눌러도 풀리지 않는다
    assert s.font_buttons["large"].isChecked() and theme.FONT_SCALE == 1.15
    s.font_buttons["small"].click()
    assert s.font_buttons["small"].isChecked() and not s.font_buttons["large"].isChecked() and theme.FONT_SCALE == 0.9
    s.refresh()
    assert s.font_buttons["small"].isChecked()
    s.set_font_scale("normal")
    assert theme.FONT_SCALE == 1.0 and "font-size: 10pt" in qapp.styleSheet()
    QSettings().remove("ui/font_scale")
    QSettings().remove("ui/sidebar_collapsed")


def test_files_tab_drag_and_drop(qapp, tmp_path, maven_project):
    """탐색기에서 끌어다 놓은 파일·폴더를 저장소 기준 경로로 넣고, 저장소 밖 파일은 빼고 알린다."""
    from PySide6.QtCore import QMimeData, QUrl
    dialogs = FakeDialogs()
    w = make_window(_config(tmp_path, maven_project), dialogs)
    d = w.deploy_page
    outside = tmp_path / "outside.txt"
    outside.write_text("x", encoding="utf-8")
    count, skipped = d.files_edit.add_paths([str(maven_project / "src/main/java/com/acme/User.java"), str(outside),
                                             str(maven_project / "src/main/webapp")])
    lines = d.files_edit.toPlainText().splitlines()
    webapp = sorted(f.relative_to(maven_project).as_posix()                     # 폴더는 안의 파일을 모두 넣는다
                    for f in (maven_project / "src/main/webapp").rglob("*") if f.is_file())
    assert count == 1 + len(webapp) and skipped == [str(outside)]
    assert lines == ["src/main/java/com/acme/User.java"] + webapp and "src/main/webapp/WEB-INF/views/user/list.jsp" in webapp
    assert dialogs.messages[-1][:2] == ("toast", "warning") and "outside.txt" in dialogs.messages[-1][2]
    assert d.pick_summary.text() == f"파일 {count}개"

    mime = QMimeData()                                       # 실제 드롭·붙여넣기는 mime 의 URL 로 들어온다
    mime.setUrls([QUrl.fromLocalFile(str(maven_project / "src/main/resources/mapper/user.xml")),
                  QUrl.fromLocalFile(str(maven_project / "src/main/java/com/acme/User.java"))])   # 이미 있는 건 건너뜀
    assert d.files_edit.canInsertFromMimeData(mime)
    d.files_edit.insertFromMimeData(mime)
    assert d.files_edit.toPlainText().splitlines()[-1] == "src/main/resources/mapper/user.xml"
    assert dialogs.messages[-1] == ("toast", "success", "파일 1개를 넣었습니다.")
    d.files_edit.insertFromMimeData(mime)
    assert dialogs.messages[-1][2] == "이미 목록에 있는 파일입니다."
    d.preview()
    assert d.step == STEP_REVIEW and d.result_tree.topLevelItemCount() == count + 1


def test_toast_shows_and_hides(qapp, tmp_path, maven_project):
    """확인이 필요 없는 소식은 창 대신 아래쪽 토스트로: 창마다 하나, 글이 바뀌며 다시 뜨고, 시간이 지나면 사라진다."""
    from shipkit.gui.widgets import Dialogs, Toast
    w = make_window(_config(tmp_path, maven_project))
    w.resize(1000, 700)
    w.show()
    dialogs = Dialogs(w.settings_page)                         # 안쪽 위젯이 부모여도 토스트는 창에 붙는다
    dialogs.toast("앱 설정을 저장했습니다.")
    toast = w.findChild(Toast)
    assert toast is not None and toast.isVisible() and toast.text.text() == "앱 설정을 저장했습니다."
    assert toast.mark.text() == "✓" and toast.timer.isActive()
    assert abs((toast.x() + toast.width() // 2) - w.width() // 2) <= 1 and toast.y() + toast.height() < w.height()
    dialogs.toast("확인 위치를 먼저 넣으세요.", "warning")
    assert w.findChild(Toast) is toast and toast.text.text() == "확인 위치를 먼저 넣으세요." and toast.mark.text() == "!"
    w.resize(1200, 800)                                        # 창 크기가 바뀌면 따라 움직인다 (최소 크기 1000 이라 키운다)
    qapp.processEvents()
    assert abs((toast.x() + toast.width() // 2) - 600) <= 1
    toast.timer.stop()
    toast.timer.timeout.emit()
    assert not toast.isVisible()
    w.close()


def test_message_dialog_layout_and_buttons(qapp):
    """확인 창: 한국어 단추, 마지막 단추가 기본, 예/아니요 가 accept/reject 로 이어진다."""
    from shipkit.gui.widgets import MessageDialog
    d = MessageDialog(None, "반영하기", "개발 서버에 반영합니다.\n\n계속할까요?", "question", [("아니요", False), ("예", True)])
    assert [b.text() for b in d.buttons] == ["아니요", "예"] and d.buttons[1].isDefault()
    assert d.buttons[1].objectName() == "primary" and d.buttons[0].objectName() == ""
    assert d.text.text().startswith("개발 서버") and d.minimumWidth() >= 440
    results = []
    d.accepted.connect(lambda: results.append("accept"))
    d.rejected.connect(lambda: results.append("reject"))
    d.buttons[0].click()
    assert results == ["reject"] and d.clicked == 0
    d.buttons[1].click()
    assert results[-1] == "accept" and d.clicked == 1
    assert MessageDialog(None, "오류", "x", "danger").buttons[0].text() == "확인"


def test_remote_panel_cancel(qapp, tmp_path, maven_project, monkeypatch):
    """[취소]는 진행 중일 때만 보이고, 끊긴 작업은 오류 창 없이 이전 상태로 돌아온다."""
    from shipkit import remote

    class FakeConn:
        def __init__(self, profile, secrets):
            self.cancelled = False

        def cancel(self):
            self.cancelled = True

        def close(self):
            pass

    panel_ref = {}

    def step(conn, output, progress):
        output("올리는 중...\n")
        panel = panel_ref["panel"]
        assert panel.cancel_btn.isVisibleTo(panel) and panel.cancel_btn.isEnabled()
        panel.cancel_btn.click()                                 # 작업 중에 [취소]
        assert conn.cancelled and panel.cancel_btn.text() == "중단 중…"
        raise remote.RemoteCancelled("취소했습니다.")

    dialogs = FakeDialogs(password="pw")
    path = _config(tmp_path, maven_project, servers=[{"name": "개발", "host": "10.0.0.5", "user": "deployer"}])
    w = make_window(path, dialogs)
    d = w.deploy_page
    d.files_edit.setPlainText("src/main/webapp/WEB-INF/views/user/list.jsp")
    d.preview()
    d.make_package()
    panel = d.remote_panel
    panel_ref["panel"] = panel
    assert not panel.collapsed and d.manual_card.collapsed      # 서버가 있으면 바로 반영이 펼쳐지고 명령은 접힘
    panel.client.connection_factory = FakeConn
    panel.client.host_key_checker = lambda profile: remote.HostKeyStatus("known", "ssh-ed25519", "SHA256:x")
    assert not panel.cancel_btn.isVisibleTo(panel)
    assert not panel.client.cancel()                             # 진행 중인 작업이 없으면 끊을 것도 없다

    panel.client.stream = _wrap_stream(panel.client, step)
    panel.upload_and_check()
    assert panel.stage == "ready" and not panel.cancel_btn.isVisibleTo(panel)
    assert "[취소] 취소했습니다." in panel.log.toPlainText()
    assert not [m for m in dialogs.messages if m[0] == "error"]  # 취소는 오류가 아니다


def _wrap_stream(client, step):
    """RemoteClient.stream 에 들어가는 단계를 테스트용 step 으로 바꾼다 (지문·비밀번호 처리는 그대로)."""
    original = client.stream

    def stream(profile, secrets, _step, *args, **kwargs):
        return original(profile, secrets, step, *args, **kwargs)
    return stream


def test_remote_panel_upload_apply_rollback(qapp, tmp_path, maven_project, monkeypatch, sshd, open_port):
    from sshd import LOGIN_PW
    from test_remote import bash_path
    keyring = FakeKeyring()
    monkeypatch.setattr("shipkit.secrets._keyring", lambda: keyring)
    monkeypatch.setattr("shipkit.remote.known_hosts_path", lambda: tmp_path / "known_hosts")
    server = tmp_path / "server"
    write(server / "WEB-INF/views/user/list.jsp", "OLD")
    path = _config(tmp_path, maven_project, server_path=bash_path(server),
                   server={"history_file": bash_path(tmp_path / "home/.shipkit/history.log")},  # 진짜 홈을 안 건드리게
                   servers=[{"name": "개발", "host": "127.0.0.1", "port": sshd.port, "user": "deployer",
                             "log_file": "/var/log/app.log",
                             "notify": {"url": "https://hooks.slack.com/services/T/B/x", "format": "slack", "detail": "files"},
                             "health": {"port": open_port}}])
    posts = []                                                  # 메신저 알림(웹훅)은 가짜 requests.post 로 받는다
    monkeypatch.setattr("requests.post", lambda url, json=None, timeout=None: (posts.append(json), FakeResponse(200, "ok"))[1])
    dialogs = FakeDialogs(password=LOGIN_PW)
    w = make_window(path, dialogs)
    d = w.deploy_page
    d.files_edit.setPlainText("src/main/webapp/WEB-INF/views/user/list.jsp")
    d.preview()
    d.make_package()
    panel = d.remote_panel
    assert panel.main.isVisibleTo(panel) and panel.server_combo.currentText().startswith("개발")
    assert not panel.prod_chip.isVisibleTo(panel) and "반영한 기록이 이 PC 에는 없습니다" in panel.current_label.text()
    assert panel.log_btn.isVisibleTo(panel) and "/var/log/app.log" in panel.log_btn.toolTip()   # 로그 파일이 있는 서버: [로그 보기]
    log_asked = []
    panel.log_requested.connect(log_asked.append)
    panel.log_btn.click()
    assert log_asked == ["개발"]

    panel.upload_and_check()                                    # 처음: 지문 확인 + 비밀번호 입력(저장)
    assert panel.stage == "checked", panel.log.toPlainText()
    text = panel.log.toPlainText()                              # 로그: "$ …" 줄이 시각 붙은 구분선으로, 단계마다 걸린 시간
    assert "$ " not in text and "──" in text and "올리기:" in text and "check  (deployer 계정)" in text, text
    assert text.count("⏱") == 2 and "초\n" in text, text         # 올리기·check 두 단계
    tree = panel.check_tree                                     # check 로그가 표로: 변경 1 (list.jsp 가 OLD -> 새 내용)
    assert panel.check_box.isVisibleTo(panel) and tree.topLevelItemCount() == 1
    assert tree.topLevelItem(0).text(0) == "변경 1" and tree.topLevelItem(0).child(0).text(1) == "WEB-INF/views/user/list.jsp"
    chips = [panel.check_chips.itemAt(i).widget().text() for i in range(panel.check_chips.count())
             if panel.check_chips.itemAt(i).widget()]
    assert chips == ["변경 1"] and panel.state_chip.text() == "확인 끝 · apply 때 바뀌는 파일 1개"  # 상태와 한 줄
    assert not panel.diff_btn.isEnabled()                        # 차이 보기: '변경' 파일을 고르면 서버(-)·패키지(+) 비교 창
    tree.topLevelItem(0).child(0).setSelected(True)
    assert panel.diff_btn.isEnabled()
    panel.show_diff()
    dlg = panel.diff_dialog
    assert dlg is not None, (dialogs.messages[-2:], panel.log.toPlainText()[-400:])
    assert dlg.isVisible() and dlg.stat_chip.text() == "+1 −1" and dlg.path == "WEB-INF/views/user/list.jsp"
    assert dlg.lines[2].startswith("@@") and "-OLD" in dlg.lines and "+<%-- jsp --%>" in dlg.lines and not dlg.note_label.isVisibleTo(dlg)
    assert "서버 파일 읽기 (차이 보기)" in panel.log.toPlainText() and panel.stage == "checked" and panel.diff_btn.isEnabled()
    dlg.close()
    assert [m[1] for m in dialogs.messages if m[0] in ("ask", "secret")] == ["새 서버 확인", "비밀번호 입력"]
    assert keyring.store[("shipkit", f"ssh:login:deployer@127.0.0.1:{sshd.port}")] == LOGIN_PW
    notes = []
    w.ctx.notify = lambda title, text: notes.append((title, text))   # 창이 뒤에 있으면(offscreen 은 늘 비활성) Windows 알림
    assert not posts                                            # 올리고 확인만으로는 메신저에 알리지 않는다
    panel.apply()
    assert panel.stage == "applied", panel.log.toPlainText()
    assert "서버 로그는 [로그 보기]." in panel.log.toPlainText()
    assert (server / "WEB-INF/views/user/list.jsp").read_text(encoding="utf-8") == "<%-- jsp --%>"
    assert notes and notes[-1][0] == "erp → 개발 반영 완료" and notes[-1][1].startswith("패키지 ")
    assert len(posts) == 1 and posts[0]["text"].startswith(f"✅ erp 개발에 {d.last_result.out_dir.name} 반영, 파일 1개")
    assert posts[0]["text"].splitlines()[-1] == "파일: WEB-INF/views/user/list.jsp"   # 알림 내용: 변경 내역이 아래 줄로
    assert "📣 Slack 알림을 보냈습니다: ✅ erp 개발에" in panel.log.toPlainText() and "(+3줄)" in panel.log.toPlainText()
    text = panel.log.toPlainText()                              # 반영 후 확인: 이 PC 에서 포트에 접속, 결과는 로그·상태·알림에
    assert f"반영 후 확인: 포트 {open_port} (최대 60초" in text and f"✓ 포트 {open_port} 응답 포트 열림" in text
    assert panel.state_chip.text() == "반영 완료 · 확인 ✓" and panel.health_result.ok and panel.stage == "applied"
    assert posts[0]["text"].splitlines()[1].startswith("확인: ✓ 포트") and not panel.cancel_btn.isVisibleTo(panel)

    import socket                                               # 확인 실패: ⚠️ 알림, 상태 '확인 실패', 되돌릴지 묻고 [예]면 바로 되돌림
    from dataclasses import replace
    from shipkit import remote
    from shipkit.config import HealthConfig
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    closed = s.getsockname()[1]
    s.close()
    rolled = []
    panel.rollback = lambda confirm=True: rolled.append(confirm)
    panel._health_check(replace(panel.profile, health=HealthConfig(port=closed, wait=0)), remote.StepResult("apply", 0, panel.remote_dir))
    del panel.rollback
    assert dialogs.messages[-1][:2] == ("ask", "반영 후 확인 실패") and "지금 바로 이번 반영 전으로 되돌릴까요?" in dialogs.messages[-1][2]
    assert rolled == [False] and panel.state_chip.text() == "반영 완료 · 확인 실패" and not panel.health_result.ok
    second = posts[-1]["text"].splitlines()[1]
    assert posts[-1]["text"].startswith("⚠️ erp 개발에") and second.startswith("확인: ✗ ") and f"포트 {closed} 확인 실패" in second
    assert notes[-1][0] == "erp → 개발 반영 후 확인 실패" and f"포트 {closed} 확인 실패 (마지막: 연결 실패" in panel.log.toPlainText()
    assert dialogs.messages[-1][1] == "반영하기" or any(m[1] == "반영하기" for m in dialogs.messages)
    assert f"지금 개발 서버에는 {d.last_result.out_dir.name} 패키지가 반영돼 있습니다" in panel.current_label.text()
    asked = len([m for m in dialogs.messages if m[0] == "secret"])
    panel.rollback()                                            # 저장한 비밀번호를 써서 다시 묻지 않음
    assert panel.stage == "rolled_back" and (server / "WEB-INF/views/user/list.jsp").read_text(encoding="utf-8") == "OLD"
    assert "반영한 기록이 이 PC 에는 없습니다" in panel.current_label.text()   # 되돌렸으니 지금 반영된 패키지가 아니다
    assert len(posts) == 3 and posts[-1]["text"].startswith(f"↩️ erp 개발 되돌리기: {d.last_result.out_dir.name} (반영 전 상태로)")
    assert "\n" not in posts[-1]["text"]                          # 되돌리기에는 변경 내역이 붙지 않는다
    text = panel.log.toPlainText()
    assert text.count("──") >= 5 and "✓ 되돌렸습니다." in text and text.count("⏱") >= 5, text   # backup·apply·rollback 까지
    assert len([m for m in dialogs.messages if m[0] == "secret"]) == asked

    # 기록 화면: 서버 반영 이력이 기록 파일에 남고, 서버 상태 조회와 서버에서 되돌리기가 된다
    w.go(PAGE_HISTORY)
    h = w.history_page
    r = h.current
    assert [d["action"] for d in r.deployments] == ["check", "apply", "rollback"] and all(d["ok"] for d in r.deployments)
    assert h.deploy_list.count() == 3 and "되돌림" in h.tabs.tabText(2) or h.tabs.tabText(2) == "서버 반영 3"
    chips = [h.chips.itemAt(i).widget().text() for i in range(h.chips.count()) if h.chips.itemAt(i).widget()]
    assert any(c.startswith("개발  되돌림") for c in chips)
    assert h.list.itemWidget(h.list.item(1)).badges == [("개발 되돌림", "warning")]   # 목록 줄의 상태 배지
    assert h.rollback_btn.isVisibleTo(h) and not h.rollback_btn.isEnabled()   # 되돌린 뒤라 반영된 서버가 없음

    w.go(PAGE_DEPLOY)                                           # 새 패키지를 만들어 반영하면 기록 화면에서 되돌릴 수 있다
    d.start_over()                                              # (같은 패키지 폴더는 backup/ 이 남아 있어 다시 backup 하지 않음)
    d.files_edit.setPlainText("src/main/webapp/WEB-INF/views/user/list.jsp")
    d.preview()
    d.make_package()
    panel.upload_and_check()
    # 그 사이 저장소의 서버 명령이 바뀐 상황: 확인 창에 지난 패키지와 다른 점이 붙는다
    write(maven_project / PROJECT_FILE, "hooks:\n  post_apply: [\"echo restarted\"]\n")
    w.ctx.reload()
    d.files_edit.setPlainText("src/main/webapp/WEB-INF/views/user/list.jsp")
    d.preview()
    assert any("서버 명령(hooks)이 지난 패키지" in d.messages.item(i).text() for i in range(d.messages.count()))
    d.make_package()
    panel.upload_and_check()
    panel.apply()
    ask = next(m for m in dialogs.messages if m[0] == "ask" and m[1] == "서버 명령")
    assert "지난 패키지" in ask[2] and "post_apply 추가: echo restarted" in ask[2]
    assert panel.stage == "applied", panel.log.toPlainText()
    w.go(PAGE_HISTORY)
    h.list.setCurrentRow(h._row_of[0])                                     # 가장 최근 패키지 (이전 선택은 유지되므로 직접 고름)
    assert h.current.path == d.last_result.out_dir
    assert h.rollback_btn.isEnabled() and (server / "WEB-INF/views/user/list.jsp").read_text(encoding="utf-8") == "<%-- jsp --%>"
    sent = len(posts)
    h.rollback_on_server()
    assert h.rollback_dialog.result is not None and h.rollback_dialog.result.ok, h.rollback_dialog.log.toPlainText()
    assert (server / "WEB-INF/views/user/list.jsp").read_text(encoding="utf-8") == "OLD"
    assert len(posts) == sent + 1 and posts[-1]["text"].startswith("↩️ erp 개발 되돌리기: ")   # 기록 화면의 되돌리기도 알린다
    assert "📣 Slack 알림을 보냈습니다" in h.rollback_dialog.log.toPlainText()
    assert h.current.deployments[-1]["action"] == "rollback" and not h.rollback_btn.isEnabled()

    assert h.status_btn.isVisibleTo(h)
    h.show_server_status()
    status = h.status_dialog
    status.fetch()
    assert status.entries and status.entries[-1]["action"] == "rollback", status.entries
    assert "되돌림" in status.summary.text() and status.table.rowCount() == len(status.entries)

    keyring.store[("shipkit", f"ssh:login:deployer@127.0.0.1:{sshd.port}")] = "wrong"
    panel.upload_and_check()                                    # 저장한 비밀번호가 틀리면 지우고 알린다
    assert dialogs.messages[-1][0] == "error" and "로그인에 실패" in dialogs.messages[-1][2]
    assert ("shipkit", f"ssh:login:deployer@127.0.0.1:{sshd.port}") not in keyring.store

    # 프로젝트 설정의 서버 연결 탭: 목록·시험
    w.go(PAGE_PROJECTS)
    page = w.projects_page
    assert page.servers_tab.server_list.count() == 1 and page.servers_tab.srv_host.text() == "127.0.0.1"
    page.servers_tab.srv_mode.setCurrentIndex(1)                            # 다른 계정으로 실행 -> 칸이 나타남
    assert page.servers_tab.server_form.isRowVisible(page.servers_tab.srv_run_as)
    page.servers_tab.srv_mode.setCurrentIndex(0)
    tab = page.servers_tab                                                  # 메신저 알림: 형식·웹훅 URL 칸과 [알림 시험]
    assert tab.srv_notify.currentData() == "slack" and tab.srv_webhook.text() == "https://hooks.slack.com/services/T/B/x"
    assert tab.server_form.isRowVisible(tab.srv_webhook) and not tab.server_form.isRowVisible(tab.srv_notify_key)
    assert tab.server_form.isRowVisible(tab.srv_notify_detail) and tab.srv_notify_detail.currentData() == "files"
    assert tab.srv_health.text() == str(open_port) and tab.server_form.isRowVisible(tab.srv_health_opts)   # 반영 후 확인 (포트)
    assert not tab.srv_health_text.isVisibleTo(tab) and tab.health_test_btn.isVisibleTo(tab)
    tab.test_health()                                                       # [확인 시험]: 지금 이 PC 에서 한 번 접속
    assert dialogs.messages[-1][0] == "info" and "접속됐습니다: 포트 열림" in dialogs.messages[-1][2]
    tab.srv_health.setText("http://127.0.0.1:1/health")
    tab.srv_health_wait.setValue(10)
    tab.srv_health_text.setText("UP")
    assert tab.servers[0]["health"] == {"url": "http://127.0.0.1:1/health", "wait": 10, "text": "UP"} and tab.srv_health_text.isVisibleTo(tab)
    tab.test_health()
    assert dialogs.messages[-1][0] == "info" and "지금 접속되지 않습니다" in dialogs.messages[-1][2]
    tab.srv_health.setText("ftp://x")
    assert tab.srv_health.property("invalid") and "health.url" in tab.srv_error.text()
    tab.srv_health.setText("")
    assert "health" not in tab.servers[0] and not tab.server_form.isRowVisible(tab.srv_health_opts) and not tab.health_test_btn.isVisibleTo(tab)
    sent = len(posts)
    tab.test_notify()
    assert len(posts) == sent + 1 and posts[-1]["text"].startswith("🔔 ShipKit 알림 시험: erp 개발 서버의")
    assert dialogs.messages[-1][:2] == ("info", "알림 시험") and "Slack 채널로 보냈습니다" in dialogs.messages[-1][2]
    tab.srv_notify.setCurrentIndex(tab.srv_notify.findData("custom"))     # 직접 입력: JSON 키 칸이 나타나고, 비어 있으면 빨갛게
    assert tab.server_form.isRowVisible(tab.srv_notify_key) and tab.srv_notify_key.property("invalid")
    assert tab.srv_error.isVisibleTo(tab) and "notify.key" in tab.srv_error.text()
    tab.srv_notify_key.setText("message")
    assert not tab.srv_error.isVisibleTo(tab)
    assert tab.servers[0]["notify"] == {"url": "https://hooks.slack.com/services/T/B/x", "format": "custom", "key": "message",
                                        "detail": "files"}
    tab.srv_notify_detail.setCurrentIndex(0)                                # 한 줄만(기본)은 설정에 적지 않는다
    assert "detail" not in tab.servers[0]["notify"]
    tab.srv_webhook.setText("")                                             # 형식을 골랐는데 URL 이 비면 그 칸이 빨갛게
    assert tab.srv_webhook.property("invalid") and "notify.url" in tab.srv_error.text()
    tab.srv_notify.setCurrentIndex(0)                                       # 알리지 않음: 설정에서 빠지고 시험 단추도 숨는다
    assert "notify" not in tab.servers[0] and not tab.srv_error.isVisibleTo(tab) and not tab.notify_test_btn.isVisibleTo(tab)
    assert not tab.server_form.isRowVisible(tab.srv_notify_detail)
    page.servers_tab.test_server()                                          # 연결 시험 = 진단: 결과 창에 항목별 ✓/△/✗
    diag = tab.last_diagnosis
    assert diag.ok and diag.summary().startswith("접속 성공") and [c.name for c in diag.checks][:2] == ["접속", "실행 계정"]
    assert tab.diagnosis_dialog.tree.topLevelItemCount() == len(diag.checks) and not tab.diagnosis_dialog.apply_btn.isVisibleTo(tab.diagnosis_dialog)
    tab.diagnosis_dialog.close()
    tab.srv_mode.setCurrentIndex(1)                                         # 다른 계정 + sudo, 비밀번호 없이: 가짜 서버의 sudo 는 비밀번호가 필요
    tab.srv_run_as.setText("app")
    tab.test_server()
    diag = tab.last_diagnosis
    fail = next(c for c in diag.checks if c.name == "실행 계정")
    assert not diag.ok and fail.state == "fail" and "비밀번호가 필요합니다" in fail.fix and diag.suggestions == {"run_password": True}
    assert tab.diagnosis_dialog.apply_btn.isVisibleTo(tab.diagnosis_dialog) and "비밀번호가 필요합니다: 켬" in tab.diagnosis_dialog.suggestion_label.text()
    tab.diagnosis_dialog.apply_btn.click()                                  # [추천 설정 적용] -> 폼의 '비밀번호 필요' 가 켜진다 (저장은 사용자가)
    assert tab.srv_run_password.isChecked() and tab.servers[0]["run_password"] is True
    assert dialogs.messages[-1][0] == "toast" and "추천 설정" in dialogs.messages[-1][2]
    tab.srv_mode.setCurrentIndex(0)
    page.servers_tab.forget_host_key()                                      # 서버 지문 잊기 (확인 후 지움)
    assert dialogs.messages[-2][:2] == ("ask", "서버 지문 잊기") and "지문을 지웠습니다" in dialogs.messages[-1][2]
    assert "127.0.0.1" not in (tmp_path / "known_hosts").read_text(encoding="utf-8")
    before = len(dialogs.messages)                                          # 잊은 뒤 다시 시험: 이 실행에서 믿은 서버였어도 다시 묻는다
    page.servers_tab.test_server()
    assert any(m[:2] == ("ask", "새 서버 확인") for m in dialogs.messages[before:])
    assert tab.last_diagnosis.ok and "127.0.0.1" in (tmp_path / "known_hosts").read_text(encoding="utf-8")
    page.servers_tab.forget_host_key()
    assert "지문을 지웠습니다" in dialogs.messages[-1][2]
    page.servers_tab.forget_host_key()
    assert "기억한 지문이 없습니다" in dialogs.messages[-1][2]
    page.servers_tab.add_server()
    page.servers_tab.srv_host.setText("10.0.0.9")
    page.servers_tab.srv_user.setText("app")
    assert page.save()
    assert [s["name"] for s in config_store.load_raw(path)["projects"]["erp"]["servers"]] == ["개발", "서버 2"]


def test_task_runner_callback_error_reported_as_failure(qapp):
    """작업은 성공했는데 화면 쪽 뒤처리에서 예외가 나면 실패 처리로 넘어간다 (단추가 '…중' 에 멈춘 채 남지 않게)."""
    import time
    from shipkit.gui.tasks import TaskRunner
    runner = TaskRunner()
    got, busy = [], []
    runner.busy_changed.connect(busy.append)

    def on_done(_result):
        raise TypeError("Key is password-protected, but password was not provided.")

    runner.run(lambda: 1, on_done, got.append)
    deadline = time.monotonic() + 10
    while not got and time.monotonic() < deadline:
        qapp.processEvents()
        time.sleep(0.01)
    assert got == ["예상하지 못한 오류: TypeError: Key is password-protected, but password was not provided."]
    assert busy == [True, False]                                            # 잠금도 풀린다


def test_server_test_passphrase_key_elapsed_and_cancel(qapp, tmp_path, maven_project, monkeypatch):
    """연결 시험: 암호 걸린 SSH 키면 키 암호를 묻고 저장하며, 진행 시간이 단추에 보이고, [취소]하면 바로 되돌아오며 늦게 온 결과는 무시한다."""
    import time
    from shipkit import remote
    from test_remote import write_ssh_key
    keyring = FakeKeyring()
    monkeypatch.setattr("shipkit.secrets._keyring", lambda: keyring)
    key = write_ssh_key(tmp_path / "id_ed25519", "secret")
    dialogs = FakeDialogs(password="secret")
    w = make_window(_config(tmp_path, maven_project, servers=[
        {"name": "개발", "host": "10.0.0.5", "port": 1979, "user": "harami", "auth": "key", "key_file": key.as_posix()}]), dialogs)
    w.go(PAGE_PROJECTS)
    tab = w.projects_page.servers_tab
    tab.client.host_key_checker = lambda profile: remote.HostKeyStatus("known", "ssh-ed25519", "SHA256:x")
    seen = {}

    class FakeConn:
        def __init__(self, profile, secrets):
            seen["secrets"] = secrets

        def home(self):
            return "/home/harami"

        def run(self, command, output, password=None, pty=False):
            output("harami\n")
            return 0

        def cancel(self):
            seen["cancelled"] = True

        def close(self):
            pass

    tab.client.connection_factory = FakeConn
    tab.test_server()
    secret = [m for m in dialogs.messages if m[0] == "secret"][-1]
    assert secret[1] == "비밀번호 입력" and secret[2].startswith("개발 서버: SSH 키 암호 (")
    assert seen["secrets"].login == "secret" and keyring.store[("shipkit", "ssh:passphrase:harami@10.0.0.5:1979")] == "secret"
    assert tab.last_diagnosis.summary().startswith("접속 성공: harami@10.0.0.5:1979") and tab.diagnosis_dialog is not None
    assert tab.server_test_btn.isEnabled() and tab.server_test_btn.text() == "연결 시험" and not tab.test_cancel_btn.isVisibleTo(tab)

    class CancellingConn(FakeConn):                                       # 접속하는 동안 사용자가 [취소]를 누른 상황
        def __init__(self, profile, secrets):
            super().__init__(profile, secrets)
            tab._test_started = time.monotonic() - 25
            tab._tick_test()
            seen["button"] = (tab.server_test_btn.text(), tab.server_test_btn.isEnabled(), tab.test_cancel_btn.isVisibleTo(tab))
            tab.cancel_test()

    tab.client.connection_factory = CancellingConn
    before = len(dialogs.messages)
    tab.test_server()                                                      # 저장한 키 암호를 써서 다시 묻지 않는다
    assert seen["button"][0].startswith("시험 중…  25초") and "10분" in seen["button"][0] and seen["button"][1:] == (False, True)
    assert dialogs.messages[before:] == [("toast", "info", "연결 시험을 취소했습니다.")]   # 늦게 온 '접속 성공'은 무시
    assert tab.server_test_btn.isEnabled() and tab.server_test_btn.text() == "연결 시험" and not tab.test_cancel_btn.isVisibleTo(tab)
    assert not tab._test_timer.isActive()


def test_terminal_view(qapp):
    """터미널 위젯: 받은 바이트를 화면으로(색·넓은 글자), 키를 바이트로, 고르기·복사·붙여넣기, 크기 맞추기, 지난 출력 보기."""
    from PySide6.QtGui import QGuiApplication, QKeyEvent, QInputMethodEvent
    from PySide6.QtTest import QTest
    from shipkit.gui.terminal import TerminalView
    t = TerminalView(40, 5)
    t.show()                                                                       # 보여야 크기 변화가 바로 반영된다
    t.resize(int(40 * t.cell_w) + 8, int(5 * t.cell_h) + 8)
    assert (t.cols, t.rows) == (40, 5)
    sent = []
    t.input_bytes.connect(sent.append)
    t.data_in.emit(b"fake$ ls\r\n\x1b[31m\xed\x95\x9c\xea\xb8\x80\x1b[0m file.txt\r\nfake$ ")
    qapp.processEvents()
    assert t.text() == "fake$ ls\n한글 file.txt\nfake$"
    assert t.screen.buffer[1][0].fg == "red" and t.screen.buffer[1][1].data == "" and t.screen.buffer[1][2].data == "글"
    assert (t.screen.cursor.x, t.screen.cursor.y) == (6, 2)

    for key, text, expect in ((Qt.Key.Key_A, "a", b"a"), (Qt.Key.Key_Return, "\r", b"\r"), (Qt.Key.Key_Backspace, "", b"\x7f"),
                              (Qt.Key.Key_Up, "", b"\x1b[A"), (Qt.Key.Key_Tab, "\t", b"\t"), (Qt.Key.Key_Escape, "", b"\x1b")):
        sent.clear()
        t.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, key, Qt.KeyboardModifier.NoModifier, text))
        assert sent == [expect], (key, sent)
    sent.clear()
    t.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier, ""))
    assert sent == [b"\x03"]                                                       # Ctrl+C 는 셸로 (복사는 Ctrl+Shift+C)
    sent.clear()                                                                   # Tab·Shift+Tab 은 포커스 이동이 아니라 셸로 (자동 완성)
    assert QApplication.sendEvent(t, QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Tab, Qt.KeyboardModifier.NoModifier, "\t"))
    assert QApplication.sendEvent(t, QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Backtab, Qt.KeyboardModifier.ShiftModifier, ""))
    assert sent == [b"\t", b"\x1b[Z"]                                             # (포커스는 창이 활성일 때만 확인되므로 보지 않는다)
    sent.clear()                                                                   # vim 처럼 응용 커서 모드를 켜면 방향키는 ESC O A
    t.feed(b"\x1b[?1h")
    t.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Up, Qt.KeyboardModifier.NoModifier, ""))
    t.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Left, Qt.KeyboardModifier.ControlModifier, ""))   # 수식키는 xterm 식
    t.feed(b"\x1b[?1l")
    t.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Up, Qt.KeyboardModifier.NoModifier, ""))
    t.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Delete, Qt.KeyboardModifier.NoModifier, ""))
    t.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Delete, Qt.KeyboardModifier.ShiftModifier, ""))
    assert sent == [b"\x1bOA", b"\x1b[1;5D", b"\x1b[A", b"\x1b[3~", b"\x1b[3;2~"], sent
    sent.clear()
    event = QInputMethodEvent()                                                    # 한글 입력기: 조합이 끝난 글자
    event.setCommitString("한")
    t.inputMethodEvent(event)
    assert sent == ["한".encode("utf-8")]

    QGuiApplication.clipboard().setText("echo pasted\nsecond")
    sent.clear()
    t.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_V,
                              Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier, ""))
    assert sent == [b"echo pasted\rsecond"]                                         # 붙여넣기: 줄바꿈은 Enter 로
    t.selection = ((1, 0), (1, 12))                                                # 둘째 줄을 고른 것처럼 → 복사
    assert t.selected_text() == "한글 file.txt" and t.copy_selection()
    assert QGuiApplication.clipboard().text() == "한글 file.txt"
    t.selection = ((0, 6), (1, 1))
    assert t.selected_text() == "ls\n한글"

    resized = []
    t.resized.connect(lambda c, r: resized.append((c, r)))
    t.resize(int(60 * t.cell_w) + 8, int(8 * t.cell_h) + 8)
    assert (t.cols, t.rows) == (60, 8) and resized == [(60, 8)] and t.screen.columns == 60
    t.data_in.emit(b"".join(f"line{i}\r\n".encode() for i in range(20)))        # 화면보다 긴 출력 → 지난 출력 보기
    qapp.processEvents()
    assert t.text().startswith("line13")
    t.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_PageUp, Qt.KeyboardModifier.ShiftModifier, ""))
    assert not t.text().startswith("line13")
    sent.clear()
    QTest.keyClick(t, Qt.Key.Key_X)                                                # 키를 치면 맨 아래로 돌아온다
    assert sent == [b"x"] and t.text().startswith("line13")


def test_server_page_files(qapp, tmp_path, maven_project, monkeypatch, sshd):
    """서버 화면: 접속해 폴더를 보고, 올리고(끌어다 놓기와 같은 경로), 내려받고, 새 폴더·이름 바꾸기·지우기, 기록 화면의 [서버 폴더 열기]."""
    from shipkit import history
    from sshd import LOGIN_PW
    from test_remote import bash_path
    keyring = FakeKeyring()
    monkeypatch.setattr("shipkit.secrets._keyring", lambda: keyring)
    monkeypatch.setattr("shipkit.remote.known_hosts_path", lambda: tmp_path / "known_hosts")
    server = tmp_path / "server"
    write(server / "WEB-INF/views/user/list.jsp", "OLD")
    home = (tmp_path / "home").as_posix()                       # 테스트 SSH 서버의 홈 (SFTP 가 'C:/…' 로 돌려준다)
    path = _config(tmp_path, maven_project, server_path=bash_path(tmp_path / "nowhere"),   # 없는 배포 경로 -> 홈으로
                   servers=[{"name": "운영", "host": "127.0.0.1", "port": sshd.port, "user": "deployer",
                             "log_file": "/var/log/app.log"}])
    dialogs = FakeDialogs(password=LOGIN_PW)
    w = make_window(path, dialogs)
    w.go(PAGE_SERVER)
    s = w.server_page
    assert s.card.isVisibleTo(s) and not s.empty_card.isVisibleTo(s)
    assert s.server_combo.currentText().startswith("운영") and s.prod_chip.isVisibleTo(s)
    assert not s.tree.isEnabled() and s.connect_btn.text() == "연결" and s.state_chip.text() == "연결 안 함"
    assert s.conn is None and not s.term.isEnabled()           # 창이 안 보이는 동안은 붙지 않는다

    def names():
        return [s.tree.topLevelItem(i).text(0) for i in range(s.tree.topLevelItemCount())]

    w.show()                                                    # 화면에 들어오면 바로 접속: 지문 확인 + 비밀번호(저장); 배포 경로를 못 열어 홈으로
    qapp.processEvents()
    assert s.conn is not None and s.connect_btn.text() == "연결 끊기" and s.state_chip.text() == "연결됨", dialogs.messages[-3:]
    assert [m[1] for m in dialogs.messages if m[0] in ("ask", "secret")] == ["새 서버 확인", "비밀번호 입력"]
    assert any(m[0] == "toast" and "홈 폴더를 엽니다" in m[2] for m in dialogs.messages)
    assert s.path == home and s.path_edit.text() == home and names() == [] and s.tree.isEnabled()
    assert not s.download_btn.isEnabled() and not s.delete_btn.isEnabled() and s.upload_btn.isEnabled()

    s.make_dir("deploy")                                        # 새 폴더 → 목록 갱신
    assert names() == ["deploy"] and (tmp_path / "home/deploy").is_dir() and s.count_label.text() == "폴더 1개 · 파일 0개"
    s.make_dir("a/b")
    assert dialogs.messages[-1][0] == "error" and "/ 를 쓸 수 없습니다" in dialogs.messages[-1][2]
    s.tree.setCurrentItem(s.tree.topLevelItem(0))
    s._activated(s.tree.topLevelItem(0), 0)                     # 폴더를 열면(더블클릭·Enter) 들어간다
    assert s.path == f"{home}/deploy"

    local = tmp_path / "local"
    write(local / "a.txt", "A")
    write(local / "sub/b.txt", "BB")
    write(tmp_path / "c.txt", "CCC")
    s.upload_paths([str(local), str(tmp_path / "c.txt")])      # 폴더 통째 + 파일 (탐색기에서 끌어다 놓은 것과 같은 경로)
    assert names() == ["local", "c.txt"] and (tmp_path / "home/deploy/local/sub/b.txt").read_text(encoding="utf-8") == "BB"
    assert dialogs.messages[-1] == ("toast", "success", f"파일 3개를 {home}/deploy 에 올렸습니다.")
    assert s.tree.topLevelItem(1).text(1) == "3 B" and s.tree.topLevelItem(0).text(1) == ""
    assert s.tree.topLevelItem(0).text(3).startswith("d") and s.tree.topLevelItem(1).text(3).startswith("-rw")   # 권한·소유자 열
    assert s.tree.topLevelItem(1).text(4) == s.entries[1].owner_text != "" and s.tree.topLevelItem(1).toolTip(3).startswith("6")
    s.filter_edit.setText("C.")                                 # 이름으로 거르기 (대소문자 무시)
    assert names() == ["c.txt"] and s.count_label.text() == "1개 보임 · 폴더 1개 · 파일 1개"
    s.filter_edit.clear()
    dialogs.answer = False                                      # 같은 이름이 있으면 덮어쓸지 묻고, [아니요]면 그대로
    write(tmp_path / "c.txt", "NEW")
    s.upload_paths([str(tmp_path / "c.txt")])
    assert dialogs.messages[-1][:2] == ("ask", "덮어쓰기") and "- c.txt" in dialogs.messages[-1][2]
    assert (tmp_path / "home/deploy/c.txt").read_text(encoding="utf-8") == "CCC"
    dialogs.answer = True

    s.tree.setCurrentItem(s.tree.topLevelItem(1))               # 이름 바꾸기 (하나 골랐을 때만)
    assert s.rename_btn.isEnabled() and s.download_btn.isEnabled()
    s.rename("local")
    assert dialogs.messages[-1][0] == "error" and "같은 이름이 이미" in dialogs.messages[-1][2]
    s.rename("d.txt")
    assert names() == ["local", "d.txt"]

    s.tree.setCurrentItem(s.tree.topLevelItem(1))               # 파일 편집기: 더블클릭·[편집] 으로 열어 고치고 저장 (.bak 남김)
    assert s.edit_btn.isEnabled()
    s._activated(s.tree.topLevelItem(1), 0)
    dlg = s.editor
    assert dlg is not None and dlg.path == f"{home}/deploy/d.txt" and dlg.editor.toPlainText() == "CCC"
    assert dlg.format_chip.text() == "UTF-8 · LF" and dlg.state_chip.text() == "저장됨" and not dlg.save_btn.isEnabled()
    dlg.editor.setPlainText("CCC\nDDD\n")
    assert dlg.dirty and dlg.state_chip.text() == "수정됨" and dlg.save_btn.isEnabled()
    dlg.backup_check.setChecked(True)
    dlg.save()
    assert dlg.state_chip.text() == "저장됨" and (tmp_path / "home/deploy/d.txt").read_text(encoding="utf-8") == "CCC\nDDD\n"
    assert (tmp_path / "home/deploy/d.txt.bak").read_text(encoding="utf-8") == "CCC" and "d.txt.bak" in names()
    assert dialogs.messages[-1][0] == "toast" and "d.txt.bak" in dialogs.messages[-1][2]
    write(tmp_path / "home/deploy/d.txt", "SERVER\r\nSIDE\r\n")                   # 서버에서 바뀐 것을 [다시 읽기]
    dlg.reload()
    assert dlg.editor.toPlainText() == "SERVER\nSIDE\n" and dlg.format_chip.text() == "UTF-8 · CRLF"
    dlg.editor.setPlainText("SERVER\nSIDE\nMORE\n")
    dlg.backup_check.setChecked(False)
    dlg.save()                                                  # 줄 끝(CRLF)은 그대로 되돌린다
    assert (tmp_path / "home/deploy/d.txt").read_bytes() == b"SERVER\r\nSIDE\r\nMORE\r\n"
    (tmp_path / "home/deploy/k.conf").write_bytes("키=값\n".encode("cp949"))          # 프로젝트 인코딩 순서(utf-8, cp949)로 읽는다
    s.refresh()
    s.edit_file(next(e for e in s.entries if e.name == "k.conf"))
    assert s.editor is not dlg and s.editor.editor.toPlainText() == "키=값\n" and s.editor.format_chip.text() == "CP949 · LF"
    s.editor.close()
    s.edit_file(next(e for e in s.entries if e.name == "d.txt"))  # 이미 열린 파일은 그 창을 다시 쓴다
    assert s.editor is dlg and len(s.editors) == 1
    dlg.close()
    assert s.editors == []
    (tmp_path / "home/deploy/bin.dat").write_bytes(b"\x00\x01")  # 이진 파일은 열지 않는다
    s.refresh()
    s.edit_file(next(e for e in s.entries if e.name == "bin.dat"))
    assert dialogs.messages[-1][0] == "error" and "이진 파일" in dialogs.messages[-1][2]
    for extra in ("d.txt.bak", "k.conf", "bin.dat"):
        (tmp_path / "home/deploy" / extra).unlink()
    s.refresh()
    assert names() == ["local", "d.txt"]
    s.tree.setCurrentItem(s.tree.topLevelItem(0))               # 폴더 통째로 내려받기
    out = tmp_path / "down"
    s.download(target_dir=str(out))
    assert (out / "local/sub/b.txt").read_text(encoding="utf-8") == "BB" and (out / "local/a.txt").is_file()
    assert dialogs.messages[-1] == ("toast", "success", f"파일 2개를 {out} 에 내려받았습니다.")

    s.go_up()                                                   # 위로, 경로 칸으로 이동, 없는 경로
    assert s.path == home
    s.path_edit.setText(f"{home}/deploy")
    s.path_edit.returnPressed.emit()
    assert s.path == f"{home}/deploy"
    s.navigate(f"{home}/nope")
    assert dialogs.messages[-1][0] == "error" and "그런 경로가 없습니다" in dialogs.messages[-1][2]
    assert s.path == f"{home}/deploy" and s.path_edit.text() == s.path

    s.tree.selectAll()                                          # 지우기: 폴더는 안의 것까지, 운영 서버 경고
    s.delete()
    ask = dialogs.messages[-2]
    assert ask[:2] == ("ask", "서버에서 지우기") and "운영 서버" in ask[2] and "- local/" in ask[2] and "- d.txt" in ask[2]
    assert names() == [] and not (tmp_path / "home/deploy/local").exists() and dialogs.messages[-1][2] == "5개를 지웠습니다."

    w.go(PAGE_DEPLOY)                                           # 기록 화면의 [서버 폴더 열기]: 반영 이력의 서버 폴더로
    d = w.deploy_page
    d.files_edit.setPlainText("src/main/webapp/WEB-INF/views/user/list.jsp")
    d.preview()
    d.make_package()
    history.append_deployment(d.last_result.out_dir, "운영", f"deployer@127.0.0.1:{sshd.port}", "check", 0,
                              f"{home}/deploy", bash_path(server))
    s.navigate(home)
    w.go(PAGE_HISTORY)
    h = w.history_page
    assert h.deploy_list.count() == 1 and h.browse_btn.isEnabled()
    h.browse_server()
    assert w.stack.currentWidget() is s and s.path == f"{home}/deploy"

    # 터미널: 접속하면 셸이 열리고, 친 명령이 실행되며, [터미널에서 열기] 가 왼쪽 폴더로 보낸다
    import time
    from PySide6.QtGui import QKeyEvent

    def wait_for(text, timeout=5.0):
        deadline = time.monotonic() + timeout
        while text not in s.term.text() and time.monotonic() < deadline:
            qapp.processEvents()
            time.sleep(0.02)
        return text in s.term.text()

    assert s.shell is not None and s.term.isEnabled() and s.term_open_btn.isEnabled() and not s.term_hint.isVisibleTo(s)
    assert wait_for("fake$"), s.term.text()
    for ch in "echo hi":
        s.term.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_A, Qt.KeyboardModifier.NoModifier, ch))
    s.term.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier, "\r"))
    deadline = time.monotonic() + 5                                               # 서버가 명령을 받아 실행할 때까지
    while "echo hi" not in sshd.commands and time.monotonic() < deadline:
        qapp.processEvents()
        time.sleep(0.02)
    assert "echo hi" in sshd.commands and wait_for("\nhi\n"), (sshd.commands, s.term.text())
    assert sshd.pty_sizes[-1] == (s.term.cols, s.term.rows)                        # 창이 보인 뒤 크기가 맞춰진다
    def next_command(timeout=5.0, since=None):
        """서버가 다음 명령을 받기까지 기다려 돌려준다 (따라가기의 폴더 확인 명령은 건너뛴다)."""
        n = len(sshd.commands) if since is None else since    # since: 부르기 전에 센 개수 (동기로 보낸 명령은 이미 기록돼 있을 수 있다)
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            new = [c for c in sshd.commands[n:] if not c.startswith("# shipkit-cwd")]
            if new:
                return new[0]
            qapp.processEvents()
            time.sleep(0.02)
        return sshd.commands[-1]

    def type_line(text):
        for ch in text:
            s.term.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_A, Qt.KeyboardModifier.NoModifier, ch))
        s.term.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier, "\r"))

    # 터미널 따라가기: 셸에 표식(환경 변수)이 심기고, 터미널에서 cd 하면 목록이 그 폴더로 간다
    assert sshd.envs["LC_SHIPKIT_SESSION"] == s._shell_tag and sshd.envs["XMODIFIERS"] == f"@im=shipkit{s._shell_tag}"
    assert s.follow_act.isChecked() and s._follow_timer.isActive() and s._shell_cwd == home and s._shell_pid == 4321
    assert s.path == f"{home}/deploy"                                             # 처음 확인은 기준만 잡고 목록을 옮기지 않는다
    s.make_dir("sub")
    type_line("cd deploy/sub")
    assert next_command() == "cd deploy/sub" and sshd.shell_cwd == f"{home}/deploy/sub"
    s._check_cwd()                                                                # (Enter 뒤 타이머가 하는 일)
    assert s.path == f"{home}/deploy/sub" and s._shell_cwd == f"{home}/deploy/sub"
    s.go_up()                                                                     # 목록만 옮기면 (셸은 그대로) 따라가서 되돌리지 않는다
    s._check_cwd()
    assert s.path == f"{home}/deploy" and sshd.shell_cwd == f"{home}/deploy/sub"
    s.follow_act.setChecked(False)                                                # 끄면 cd 해도 목록은 그대로
    assert not s._follow_timer.isActive()
    type_line("cd ../..")
    assert next_command() == "cd ../.." and sshd.shell_cwd == home
    s._check_cwd()
    assert s.path == f"{home}/deploy"
    s.follow_act.setChecked(True)                                                 # 다시 켜면 그 시점을 기준으로
    assert s._follow_timer.isActive() and s._shell_cwd == home and s.path == f"{home}/deploy"
    type_line("cd deploy/sub")
    assert next_command() == "cd deploy/sub"
    s._check_cwd()
    assert s.path == f"{home}/deploy/sub"
    s.navigate(f"{home}/deploy")

    s.open_in_terminal()                                                          # 긴 경로는 화면에서 줄바꿈되므로 서버가 받은 명령으로 확인
    assert next_command() == f"cd {home}/deploy"
    s.open_in_terminal(f"{home}/deploy/sub")                                      # 오른쪽 단추 메뉴: 고른 폴더로
    assert next_command() == f"cd {home}/deploy/sub"
    assert s.log_btn.isEnabled() and "/var/log/app.log" in s.log_btn.toolTip()
    n0 = len(sshd.commands)
    s.follow_log()                                                                # [로그 따라가기]: '로그' 탭을 열어 거기서 tail -F
    assert next_command(since=n0) == "tail -n 200 -F /var/log/app.log" and wait_for("(tail)")
    assert len(s.tabs) == 2 and s.tab.kind == "log" and s.term_tabs.tabText(1) == "로그 · app.log"
    s.term_tabs.setCurrentIndex(0)                                                # 명령 탭은 그대로 쓸 수 있다
    assert s.tab.kind == "shell" and s.shell is not None and s.term_open_btn.isEnabled()
    t3 = s.new_tab()                                                              # [+]: 셸 하나 더
    assert len(s.tabs) == 3 and s.tab is t3 and t3.shell is not None and wait_for("fake$") and s.term_tabs.tabText(2) == "터미널 2"
    s.close_tab(2)                                                                # 탭 닫기: 셸을 끝내고 탭이 사라진다
    assert len(s.tabs) == 2 and t3.shell is None and s.tab.kind == "log"
    n0 = len(sshd.commands)
    s.follow_log()                                                                # 다시 누르면 같은 로그 탭에서 (Ctrl+C 뒤) 새로
    assert len(s.tabs) == 2 and next_command(since=n0) == "tail -n 200 -F /var/log/app.log"
    s.close_tab(0)                                                                # 마지막 하나가 아니면 명령 탭도 닫힌다
    assert len(s.tabs) == 1 and s.tab.kind == "log"
    s.close_tab(0)                                                                # 마지막 탭은 남고 셸만 닫힌다
    assert len(s.tabs) == 1 and s.shell is None and "아무 키나 누르면" in s.term_hint.text()
    s.close_terminal()
    assert s.shell is None and not s.term_open_btn.isEnabled() and s.term.isEnabled()   # 접속은 그대로
    s.open_terminal()
    assert s.shell is not None and wait_for("fake$")
    type_line("exit")
    deadline = time.monotonic() + 5
    while s.shell is not None and time.monotonic() < deadline:                    # 셸이 끝나면(exit) 닫힘으로
        qapp.processEvents()
        time.sleep(0.02)
    assert s.shell is None and "아무 키나 누르면" in s.term_hint.text() and s.term.isEnabled()
    before = len(sshd.pty_sizes)
    s.term.keyPressEvent(QKeyEvent(QKeyEvent.Type.KeyPress, Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier, "\r"))
    assert s.shell is not None and len(sshd.pty_sizes) >= before + 1              # 키를 치면 새 셸

    s.toggle_connection()                                                         # [연결 끊기]
    assert s.conn is None and s.connect_btn.text() == "연결" and names() == [] and s.path_edit.text() == ""
    assert not s.tree.isEnabled() and s.state_chip.text() == "연결 안 함" and not s.term.isEnabled() and not s.term_open_btn.isEnabled()
    w.hide()
    w.show()                                                                      # 손으로 끊었으면 화면을 오가도 다시 붙지 않는다
    qapp.processEvents()
    assert s.conn is None
    s.connect_btn.click()                                                         # [연결]: 저장한 비밀번호로 묻지 않고 붙는다
    assert s.conn is not None and s.shell is not None and dialogs.messages[-1][0] != "secret"
    s.disconnect()
    assert not s.log_btn.isEnabled()
    w.go(PAGE_DEPLOY)
    n0 = len(sshd.commands)
    w.follow_log("운영")                                                          # 완료 화면의 [로그 보기]: 접속해 셸이 열리는 대로 tail
    assert w.stack.currentWidget() is s and s.conn is not None and s.shell is not None and s.tab.kind == "log"
    assert next_command(since=n0) == "tail -n 200 -F /var/log/app.log"
    s.disconnect()


def test_user_guide_dialog(qapp, tmp_path, maven_project):
    """화면 설명글 대신 여는 사용자 가이드: 패키지에 든 문서를 보여 주고, 목차 링크로 그 자리로 가며, 한 창만 연다."""
    from PySide6.QtCore import QUrl
    from shipkit.gui import guide_view

    w = make_window(_config(tmp_path, maven_project))
    g = guide_view.show_guide(w)
    assert g.isVisible() and g.windowTitle() == "사용자 가이드"
    text = g.browser.toPlainText()
    assert "서버에 바로 반영" in text and "문제가 생겼을 때" in text
    bar = g.browser.verticalScrollBar()
    g.browser.setSource(QUrl("#4-서버에-바로-반영"))
    assert bar.value() > 0, "목차 앵커로 스크롤"
    assert guide_view.show_guide(w) is g
    from PySide6.QtWidgets import QPushButton
    assert w.guide_btn.text() == "사용자 가이드"  # 사이드바
    assert any(b.text() == "사용자 가이드" for b in w.settings_page.findChildren(QPushButton))  # 앱 설정 → 정보
    g.close()
    qapp.processEvents()
    assert guide_view._open is None
    w.close()


def test_user_guide_images(qapp, tmp_path, maven_project):
    """가이드 그림: 문서가 가리키는 그림은 모두 패키지에 있고, 창 너비에 맞춰 줄어들며, 누르면 원래 크기로 열린다."""
    import re
    from PySide6.QtCore import QPoint
    from PySide6.QtGui import QImage, QTextCursor
    from shipkit.gui import guide_view

    names = re.findall(r"!\[[^\]]*\]\((images/[^)]+)\)", guide_view.guide_markdown())
    assert len(names) >= 15
    for name in names:
        assert not QImage(str(guide_view.docs_dir() / name)).isNull(), name

    w = make_window(_config(tmp_path, maven_project))
    g = guide_view.show_guide(w)
    g.resize(700, 600)
    qapp.processEvents()
    g._fit_images()
    frags = list(guide_view._image_fragments(g.browser.document()))
    assert {guide_view.image_name(f[2]) for f in frags} == set(names)
    avail = g.browser.viewport().width()
    for _pos, _len, fmt in frags:
        natural = QImage(str(guide_view.docs_dir() / guide_view.image_name(fmt)))
        assert 0 < fmt.width() <= min(natural.width(), avail)                      # 창보다 크지 않고, 늘리지도 않는다
        assert abs(fmt.height() / fmt.width() - natural.height() / natural.width()) < 0.01  # 비율 유지

    pos, _len, fmt = frags[0]                                                       # 그림 위치를 누르면 크게 보기
    cursor = QTextCursor(g.browser.document())
    cursor.setPosition(pos)
    g.browser.setTextCursor(cursor)
    g.browser.ensureCursorVisible()
    qapp.processEvents()
    rect = g.browser.cursorRect(cursor)
    point = QPoint(rect.x() + 20, rect.y() + 20)
    assert g.image_at(point) == guide_view.image_name(fmt)
    dialog = g.open_image(guide_view.image_name(fmt))
    assert dialog is not None and dialog.isVisible()
    dialog.close()
    assert g.open_image("images/없는그림.png") is None
    g.close()
    w.close()


def test_unexpected_error_is_logged_and_shown(qapp, tmp_path):
    """화면 스레드의 처리되지 않은 예외: 로그 파일에 추적을 남기고 창으로 알린다. 백그라운드 작업의 오류도 로그에."""
    import sys
    from PySide6.QtCore import QTimer
    from shipkit.gui import diagnostics, tasks

    path = tmp_path / "log" / "shipkit.log"
    assert diagnostics.setup_logging(path) == path
    dialogs = FakeDialogs()
    diagnostics.install_excepthook(lambda: dialogs)
    try:
        def boom():
            raise RuntimeError("터짐")
        QTimer.singleShot(0, boom)          # PySide 는 슬롯의 예외를 sys.excepthook 으로 보낸다
        for _ in range(5):
            qapp.processEvents()
        assert dialogs.messages and dialogs.messages[-1][:2] == ("error", "예상하지 못한 오류")
        assert "RuntimeError: 터짐" in dialogs.messages[-1][2] and str(path) in dialogs.messages[-1][2]

        tasks._Task(lambda: 1 / 0, tasks._Signals()).run()                       # 예상 못 한 오류: 추적까지
        tasks._Task(lambda: (_ for _ in ()).throw(tasks.ConfigError("설정 오류")), tasks._Signals()).run()  # 예상된 오류: 한 줄
        text = path.read_text(encoding="utf-8")
        assert "Traceback" in text and "RuntimeError: 터짐" in text and "ZeroDivisionError" in text
        assert "작업 실패: 설정 오류" in text and text.count("Traceback") == 2
    finally:
        diagnostics.uninstall_excepthook()
        diagnostics.close_logging()
    assert sys.excepthook is sys.__excepthook__


# ---------------------------------------------------------------------- 새 버전 알림
def test_update_notice_and_settings(qapp, tmp_path, maven_project, monkeypatch):
    """앱 설정의 확인 위치에 더 새 version.txt 가 있으면 왼쪽 아래에 알리고, 누르면 그 위치를 연다."""
    from shipkit import update

    opened = []
    monkeypatch.setattr("shipkit.gui.app.open_location", opened.append)
    monkeypatch.setattr("shipkit.gui.settings_page.open_location", opened.append)
    share = tmp_path / "share"
    update.write_version_file(share / "version.txt", "99.0.0", "새 기능")
    path = _config(tmp_path, maven_project)
    w = make_window(path)
    assert not w.update_btn.isVisibleTo(w)                                   # 확인 위치가 없으면 조용하다

    s = w.settings_page
    s.update_location.setText(str(share))
    s.check_update()                                                         # 저장 전에도 [지금 확인] 은 된다
    assert w.ctx.dialogs.messages[-1][:2] == ("ask", "새 버전 확인") and "v99.0.0" in w.ctx.dialogs.messages[-1][2]
    assert opened == [str(share)]
    s.save()
    assert config_store.load_raw(path)["update_location"] == str(share)
    assert w.update_btn.isVisibleTo(w) and w.update_btn.text() == "새 버전 v99.0.0" and "새 기능" in w.update_btn.toolTip()
    w.update_btn.click()
    assert opened == [str(share), str(share)]

    update.write_version_file(share / "version.txt", "0.0.1")               # 더 새 버전이 없으면 숨긴다
    s.check_update()
    assert w.ctx.dialogs.messages[-1][:2] == ("toast", "success") and "최신" in w.ctx.dialogs.messages[-1][2]
    s.update_location.setText(str(tmp_path / "none"))                       # 읽지 못하면 시작 때는 로그만, [지금 확인] 은 오류 창
    s.save()
    assert w.ctx.dialogs.messages[-1] == ("toast", "success", "앱 설정을 저장했습니다.")
    assert not w.update_btn.isVisibleTo(w)
    s.check_update()
    assert w.ctx.dialogs.messages[-1][:2] == ("error", "새 버전 확인") and "읽지 못했습니다" in w.ctx.dialogs.messages[-1][2]
    s.update_location.setText("")
    s.save()
    assert "update_location" not in config_store.load_raw(path)


# ---------------------------------------------------------------------- git 탭: 커밋 골라 담기, 지난 배포 이후
def test_deploy_git_tab_commits_and_since_last(qapp, tmp_path, maven_project):
    """커밋 목록에서 골라 담고, 패키지를 만든 뒤에는 [지난 배포 이후]로 그 다음 커밋만 담는다."""
    from shipkit.gui.deploy_page import TAB_GIT

    def git(*args):
        subprocess.run(["git", "-C", str(maven_project), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                       check=True, capture_output=True)
        return subprocess.run(["git", "-C", str(maven_project), "rev-parse", "HEAD"],
                              capture_output=True, text=True).stdout.strip()

    git("init", "-q", "-b", "main")
    git("add", "-A")
    first = git("commit", "-q", "-m", "first")
    jsp = maven_project / "src/main/webapp/WEB-INF/views/user/list.jsp"
    write(jsp, "v2")
    second = git("commit", "-q", "-am", "second commit")

    dialogs = FakeDialogs()
    w = make_window(_config(tmp_path, maven_project), dialogs)
    d = w.deploy_page
    assert d.tabs.isTabVisible(TAB_GIT)
    assert [d.commit_table.item(r, 2).text() for r in range(d.commit_table.rowCount())] == ["second commit", "first"]
    assert d.commit_table.item(0, 0).data(Qt.ItemDataRole.UserRole) == second
    assert not d.since_btn.isEnabled() and "커밋 정보가 없습니다" in d.since_label.text()

    d.tabs.setCurrentIndex(TAB_GIT)
    d.range_edit.setText("")
    d.preview()                                                               # 아무것도 없으면 안내
    assert dialogs.messages[-1][2].startswith("git 범위를 입력하거나")
    d.commit_table.item(0, 0).setCheckState(Qt.CheckState.Checked)
    assert not d.range_edit.isEnabled() and d.pick_summary.text().startswith(f"커밋 1개 선택됨  ·  {second[:7]}")
    d.preview()
    assert d.step == STEP_REVIEW and f"git 커밋 1개: {second[:7]}" in d.summary_label.text()
    d.make_package()
    assert d.last_result is not None and (d.last_result.out_dir / "manifest.txt").is_file()
    from shipkit import history
    record = history.read_record(d.last_result.out_dir)
    assert record.git_head == second and record.source_kind == "git-commits"

    d.start_over()                                                            # 새 배포: 체크가 풀리고 지난 배포 안내가 갱신된다
    assert d.selected_commits() == [] and d.range_edit.isEnabled()
    assert d.since_btn.isEnabled() and "이후 커밋 0개" in d.since_label.text()
    d.use_since_last()
    assert d.range_edit.text() == f"{second[:9]}..HEAD" and "새 커밋이 없습니다" in dialogs.messages[-1][2]

    write(maven_project / "src/main/webapp/js/new.js", "x")
    git("add", "-A")
    third = git("commit", "-q", "-m", "third")
    d.load_commits()
    d._refresh_since()
    assert d.commit_table.rowCount() == 3 and "이후 커밋 1개" in d.since_label.text()
    d.commit_table.item(0, 0).setCheckState(Qt.CheckState.Checked)
    d.use_since_last()                                                        # 범위를 쓰면 고른 커밋은 풀린다
    assert d.selected_commits() == [] and d.range_edit.text() == f"{second[:9]}..HEAD"
    d.preview()
    assert f"git diff {second[:9]}..HEAD" in d.summary_label.text()
    assert d.result_tree.topLevelItemCount() == 1 and third


def test_deploy_git_tab_staged_files(qapp, tmp_path, maven_project):
    """[스테이징된 파일 담기]: 스테이징이 없으면 꺼져 있고, 있으면 혼자 또는 고른 커밋과 함께 담는다."""
    from shipkit.gui.deploy_page import TAB_FILES, TAB_GIT

    def git(*args):
        subprocess.run(["git", "-C", str(maven_project), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                       check=True, capture_output=True)

    git("init", "-q", "-b", "main")
    git("add", "-A")
    git("commit", "-q", "-m", "first")

    dialogs = FakeDialogs()
    w = make_window(_config(tmp_path, maven_project), dialogs)
    d = w.deploy_page
    assert not d.staged_check.isEnabled() and d.staged_check.text() == "스테이징된 파일 없음"

    jsp = maven_project / "src/main/webapp/WEB-INF/views/user/list.jsp"
    write(jsp, "staged")
    git("add", "-A")
    d.tabs.setCurrentIndex(TAB_FILES)
    d.tabs.setCurrentIndex(TAB_GIT)                                           # git 탭으로 오면 다시 읽는다
    assert d.staged_check.isEnabled() and d.staged_check.text() == "스테이징된 파일 1개 담기 (커밋 전)"
    assert "list.jsp" in d.staged_check.toolTip()
    d.staged_check.setChecked(True)
    assert not d.range_edit.isEnabled() and d.pick_summary.text() == "스테이징된 파일 1개 (커밋 전)"
    d.preview()
    assert d.step == STEP_REVIEW and "스테이징된 파일 1개 (main, 커밋 전)" in d.summary_label.text()
    assert d.result_tree.topLevelItemCount() == 1
    d.make_package()
    from shipkit import history
    assert history.read_record(d.last_result.out_dir).source_kind == "git-staged"

    d.start_over()                                                            # 새 배포: 체크가 풀린다
    assert not d.staged_check.isChecked() and d.range_edit.isEnabled()
    d.tabs.setCurrentIndex(TAB_GIT)
    d.commit_table.item(0, 0).setCheckState(Qt.CheckState.Checked)
    d.staged_check.setChecked(True)
    assert d.pick_summary.text().startswith("커밋 1개 선택됨") and "+  스테이징된 파일 1개" in d.pick_summary.text()

    git("commit", "-q", "-m", "second")                                       # 커밋하면 스테이징이 비고 체크가 꺼진다
    d.load_commits()
    assert not d.staged_check.isEnabled() and not d.staged_check.isChecked()


def test_deploy_switch_branch(qapp, tmp_path, maven_project):
    """점검 띠의 [바꾸기]: 다른 브랜치로 checkout 하면 커밋 목록을 다시 읽고 옛 미리보기는 지운다.
    커밋 안 한 수정이 있으면 먼저 묻고, 아니오면 그대로 둔다."""
    from shipkit.gui.deploy_page import TAB_GIT
    from shipkit.sources import git_local

    def git(*args):
        subprocess.run(["git", "-C", str(maven_project), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                       check=True, capture_output=True)

    git("init", "-q", "-b", "main")
    git("add", "-A")
    git("commit", "-q", "-m", "first")
    git("checkout", "-q", "-b", "feature")
    write(maven_project / "src/main/webapp/js/new.js", "x")
    git("add", "-A")
    git("commit", "-q", "-m", "feature work")
    git("checkout", "-q", "main")

    dialogs = FakeDialogs()
    w = make_window(_config(tmp_path, maven_project), dialogs)
    d = w.deploy_page
    assert d.last_checks[0].text == "브랜치 main" and d.branch_btn.isVisibleTo(d)
    assert d.commit_table.rowCount() == 1
    branches = git_local.list_branches(maven_project)
    assert branches.current == "main" and branches.local == ["feature", "main"]

    d.tabs.setCurrentIndex(TAB_GIT)
    d.commit_table.item(0, 0).setCheckState(Qt.CheckState.Checked)
    d.preview()
    assert d.step == STEP_REVIEW and d.prepared is not None
    d.switch_branch("feature")
    assert git_local.current_branch(maven_project) == "feature"
    assert d.last_checks[0].text == "브랜치 feature" and d.commit_table.rowCount() == 2
    assert d.prepared is None and d.step == STEP_PICK
    kind, title, text = dialogs.messages[-1]
    assert title == "브랜치 바꾸기" and text.startswith("브랜치를 feature 로 바꿨습니다") and "미리보기는 지웠습니다" in text

    write(maven_project / "pom.xml", "<project><!-- local edit --></project>")                      # 커밋 안 한 수정 -> 먼저 묻는다
    d.run_preflight()
    assert any(c.text.startswith("커밋 안 된 수정") for c in d.last_checks)
    dialogs.answer = False
    d.switch_branch("main")
    assert dialogs.messages[-1][1] == "브랜치 바꾸기" and "main 로 바꿀까요?" in dialogs.messages[-1][2]
    assert git_local.current_branch(maven_project) == "feature"


def test_batch_deploy_dialog(qapp, tmp_path, maven_project, monkeypatch, sshd, open_port):
    """여러 서버에 차례로: 고른 서버마다 올리고 확인 → 백업 후 반영 → 되돌리기. 확인은 실패해도 다음 서버로, 체크 끈 서버는 건너뛴다."""
    from shipkit import history
    from sshd import LOGIN_PW
    from test_remote import bash_path
    keyring = FakeKeyring()
    monkeypatch.setattr("shipkit.secrets._keyring", lambda: keyring)
    monkeypatch.setattr("shipkit.remote.known_hosts_path", lambda: tmp_path / "known_hosts")
    servers = [tmp_path / "server1", tmp_path / "server2"]
    for server in servers:
        write(server / "WEB-INF/views/user/list.jsp", "OLD")
    home = tmp_path / "home"
    path = _config(tmp_path, maven_project, server_path=bash_path(servers[0]),
                   server={"history_file": bash_path(home / ".shipkit/history.log")},
                   servers=[{"name": "WAS1", "host": "127.0.0.1", "port": sshd.port, "user": "deployer",
                             "upload_dir": "~/deploy1", "health": {"port": open_port}},
                            {"name": "WAS2", "host": "127.0.0.1", "port": sshd.port, "user": "deployer",
                             "upload_dir": "~/deploy2", "server_path": bash_path(servers[1])},
                            {"name": "운영", "host": "127.0.0.1", "port": sshd.port, "user": "deployer",
                             "upload_dir": "~/deploy3", "server_path": bash_path(tmp_path / "missing")}])
    dialogs = FakeDialogs(password=LOGIN_PW)
    w = make_window(path, dialogs)
    d = w.deploy_page
    d.files_edit.setPlainText("src/main/webapp/WEB-INF/views/user/list.jsp")
    d.preview()
    d.make_package()
    panel = d.remote_panel
    assert panel.batch_btn.isVisibleTo(panel)
    panel.open_batch()
    dlg = panel.batch
    assert dlg is not None and dlg.tree.topLevelItemCount() == 3 and [s.name for s in dlg.selected()] == ["WAS1", "WAS2", "운영"]
    assert dlg.check_btn.isEnabled() and not dlg.apply_btn.isEnabled() and not dlg.rollback_btn.isEnabled()
    assert dlg.tree.topLevelItem(2).text(0) == "운영  (운영)"

    dlg.upload_and_check()                                      # 세 서버 차례로: 운영은 배포 경로가 없어 check 실패, 그래도 끝까지
    assert dlg.summary()["WAS1"][0] == "checked", dlg.log.toPlainText()
    assert dlg.summary()["WAS1"] == ("checked", "apply 때 바뀌는 파일 1개") and dlg.summary()["WAS2"][0] == "checked"
    assert dlg.summary()["운영"][0] == "check_failed" and not dlg._busy and dlg.apply_btn.isEnabled()
    text = dlg.log.toPlainText()
    assert text.index("━━ WAS1") < text.index("━━ WAS2") < text.index("━━ 운영") and text.count("✓ 확인 끝.") == 2
    assert "확인 끝 2" in dlg.state_chip.text() and "확인 실패 1" in dlg.state_chip.text()
    assert dlg.remote_dirs["WAS1"].endswith(d.last_result.out_dir.name) and "deploy2" in dlg.remote_dirs["WAS2"]

    dlg.tree.topLevelItem(1).setCheckState(0, Qt.CheckState.Unchecked)   # WAS2 는 빼고 반영
    dlg.apply()                                                 # 운영은 확인 실패라 대상이 아님 -> WAS1 만
    assert dialogs.messages[-1][1] == "여러 서버에 반영하기" and "1개 서버" in dialogs.messages[-1][2]
    assert dlg.summary()["WAS1"][0] == "applied" and dlg.summary()["WAS2"][0] == "checked"
    assert dlg.summary()["WAS1"][1].endswith("· 확인 ✓ (0초)") and dlg.health_results["WAS1"].ok   # 반영 뒤 포트 확인
    assert f"✓ 포트 {open_port} 응답 포트 열림" in dlg.log.toPlainText() and not dlg._health_running
    assert (servers[0] / "WEB-INF/views/user/list.jsp").read_text(encoding="utf-8") == "<%-- jsp --%>"
    assert (servers[1] / "WEB-INF/views/user/list.jsp").read_text(encoding="utf-8") == "OLD"
    record = history.read_record(d.last_result.out_dir)
    assert [(x["server"], x["action"], x["ok"]) for x in record.deployments] == [
        ("WAS1", "check", True), ("WAS2", "check", True), ("운영", "check", False), ("WAS1", "apply", True)]
    assert "지금 WAS1 서버에는" in panel.current_label.text() or panel.server_combo.currentText().startswith("WAS1")

    dlg.rollback()
    assert dlg.summary()["WAS1"][0] == "rolled_back" and dlg.summary()["WAS1"][1].startswith("되돌림")
    assert (servers[0] / "WEB-INF/views/user/list.jsp").read_text(encoding="utf-8") == "OLD"
    assert record.path == d.last_result.out_dir and len(history.read_record(d.last_result.out_dir).deployments) == 5
    dlg.close()                                                 # 닫아도 남아 있다가 다시 열면 그대로
    panel.open_batch()
    assert panel.batch is dlg and dlg.summary()["WAS1"][0] == "rolled_back"
    d.files_edit.setPlainText("src/main/webapp/WEB-INF/views/user/list.jsp")   # 새 패키지를 만들면 창은 버린다
    d.preview()
    d.make_package()
    assert panel.batch is None


def test_remote_panel_warns_when_package_branch_differs(qapp, tmp_path, maven_project):
    """서버의 배포 브랜치와 패키지를 만든 브랜치가 다르면 점검 띠에 경고, 완료 화면에 [브랜치 다름] 배지,
    올리기 전에 한 번 더 묻는다 (아니오면 올리지 않는다)."""

    def git(*args):
        subprocess.run(["git", "-C", str(maven_project), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                       check=True, capture_output=True)

    git("init", "-q", "-b", "develop")
    git("add", "-A")
    git("commit", "-q", "-m", "first")
    servers = [{"name": "운영", "host": "10.0.0.5", "user": "app", "branch": "master"},
               {"name": "개발", "host": "10.0.0.6", "user": "app", "branch": "develop"}]
    dialogs = FakeDialogs()
    w = make_window(_config(tmp_path, maven_project, servers=servers), dialogs)
    d = w.deploy_page
    assert any(c.text == "개발 서버 배포 브랜치" and c.tone == "success" for c in d.last_checks)

    d.tabs.setCurrentIndex(TAB_FILES)
    d.files_edit.setPlainText("src/main/webapp/WEB-INF/views/user/list.jsp\n")
    d.preview()
    d.make_package()
    panel = d.remote_panel
    assert panel.server_combo.currentIndex() == 0                       # 운영 (master) 인데 패키지는 develop
    assert panel.branch_chip.isVisibleTo(panel) and "develop 브랜치에서 만들었습니다" in panel.branch_chip.toolTip()
    dialogs.answer = False
    panel.upload_and_check()
    assert dialogs.messages[-1][:2] == ("ask", "브랜치 확인") and panel.stage == "ready"
    panel.server_combo.setCurrentIndex(1)                              # 개발 (develop) 은 맞음
    assert not panel.branch_chip.isVisibleTo(panel)


def test_code_editor(qapp, tmp_path, maven_project):
    """편집기 보강: 파일 종류 판별, 구문 강조 서식, 줄 번호 여백, 찾기/바꾸기(개수·순번·대소문자·끝에서 처음으로·모두 바꾸기)."""
    from PySide6.QtGui import QTextCursor
    from shipkit.gui import code_editor, theme
    from shipkit.gui.file_editor import FileEditorDialog

    assert [code_editor.kind_of(n) for n in ("a/config.properties", "server.xml", "index.jsp", "run.sh", ".bashrc", "x.yml",
                                             "q.sql", "p.json", "t.py", "App.java", "notes.txt", "Makefile")] == \
        ["properties", "xml", "xml", "shell", "shell", "yaml", "sql", "json", "python", "js", "", ""]

    theme.apply(qapp, "light")
    w = make_window(_config(tmp_path, maven_project), FakeDialogs())
    data = "# 주석\nserver.port=8080\nname=\"a b\"\nName=${X}\n".encode("utf-8")
    dlg = FileEditorDialog(w.ctx, "/etc/app/app.properties", data, ["utf-8"], w)
    assert dlg.kind == "properties" and dlg.kind_chip.text() == "설정(key=value)" and dlg.highlighter is not None
    doc = dlg.editor.document()
    qapp.processEvents()

    def color_at(line, col):
        block = doc.findBlockByNumber(line)
        for r in block.layout().formats():
            if r.start <= col < r.start + r.length:
                return r.format.foreground().color().name().upper()
        return ""
    assert color_at(0, 2) == theme.MUTED.upper()                    # 주석
    assert color_at(1, 3) == theme.PRIMARY.upper()                  # 키
    assert color_at(2, 6) == theme.TONES["success"][0].upper()      # 문자열
    assert color_at(3, 6) == theme.TONES["warning"][0].upper()      # ${변수}
    assert color_at(1, 14) == ""                                    # 값은 그대로
    assert dlg.editor.gutter_width() > 0 and dlg.editor.viewportMargins().left() == dlg.editor.gutter_width()
    assert dlg.position_label.text() == "줄 1, 칸 1"

    bar, ed = dlg.find_bar, dlg.editor
    assert not bar.isVisibleTo(dlg)
    dlg.show()
    bar.open()                                                       # Ctrl+F: 열리고 찾을 글에 초점
    assert bar.isVisibleTo(dlg) and dlg.focusWidget() is bar.find_edit and bar.count_label.text() == ""
    bar.find_edit.setText("name")
    assert bar.count_label.text() == "2개" and bar.next_btn.isEnabled() and len(ed._match_selections) == 2   # 대소문자 무시
    bar.next()
    assert ed.textCursor().selectedText() == "name" and bar.count_label.text() == "1/2"
    bar.next()
    assert ed.textCursor().selectedText() == "Name" and bar.count_label.text() == "2/2"
    bar.next()                                                       # 끝에 닿으면 처음부터
    assert bar.count_label.text() == "1/2" and ed.textCursor().blockNumber() == 2
    bar.prev()
    assert bar.count_label.text() == "2/2"
    bar.case_check.setChecked(True)
    assert bar.count_label.text() == "1개" or bar.count_label.text() == "1/1"
    bar.find_edit.setText("없는글")
    assert bar.count_label.text() == "없음" and not bar.next_btn.isEnabled() and bar.find_edit.property("invalid") is True
    bar.case_check.setChecked(False)
    bar.find_edit.setText("8080")
    bar.replace_edit.setText("9090")
    bar.next()
    bar.replace()                                                    # 고른 것을 바꾸고 다음으로
    assert "server.port=9090" in ed.toPlainText() and dlg.dirty and dlg.state_chip.text() == "수정됨"
    bar.find_edit.setText("name")
    bar.replace_edit.setText("id")
    assert bar.replace_all() == 2 and ed.toPlainText().count("id=") == 2 and bar.count_label.text() == "없음"
    cur = ed.textCursor()
    cur.movePosition(QTextCursor.MoveOperation.End)
    ed.setTextCursor(cur)
    assert dlg.position_label.text() == "줄 5, 칸 1"
    bar.hide_bar()
    assert not bar.isVisibleTo(dlg) and dlg.focusWidget() is ed and ed._match_selections == []
    dlg.saving = True                                                # 저장 중에는 바꾸기 못 함
    dlg._set_state()
    bar.find_edit.setText("id")
    assert bar.next_btn.isEnabled() and not bar.replace_btn.isEnabled()
    dlg.saving = False
    dlg._set_state()
    assert bar.replace_btn.isEnabled()
    theme.apply(qapp, "dark")                                        # 테마가 바뀌면 강조 색도
    qapp.processEvents()
    assert color_at(0, 2) == theme.MUTED.upper()
    theme.apply(qapp, "system")
    dlg.text = ed.toPlainText()
    dlg.close()
    w.close()


def test_diff_dialog(qapp):
    """차이 보기 창: unified diff 와 +/- 수, 같으면 '같음', 줄 색(+ 초록 · - 빨강 · @@ 파랑), 알림 줄."""
    from shipkit.gui import theme
    from shipkit.gui.diff_view import DiffDialog, unified_diff

    lines, added, removed = unified_diff("a\nb\nc\n", "a\nB\nc\nd\n", "서버 x", "패키지 x")
    assert (added, removed) == (2, 1) and lines[0] == "--- 서버 x" and lines[1] == "+++ 패키지 x" and lines[2].startswith("@@")
    assert lines[3:] == [" a", "-b", "+B", " c", "+d"]
    assert unified_diff("same", "same", "a", "b") == ([], 0, 0)

    theme.apply(qapp, "light")
    dlg = DiffDialog("conf/app.properties", "a\nb\n", "a\nB\n", note="줄 끝이 다릅니다")
    dlg.show()
    qapp.processEvents()
    assert dlg.stat_chip.text() == "+1 −1" and dlg.note_label.isVisibleTo(dlg) and dlg.windowTitle() == "app.properties - 차이 보기"
    doc = dlg.view.document()

    def colors(line):
        block = doc.findBlockByNumber(line)
        return [(r.format.foreground().color().name().upper(), r.format.background().color().name().upper())
                for r in block.layout().formats()]
    tones = theme.TONES
    assert colors(4) == [(tones["danger"][0].upper(), tones["danger"][1].upper())]       # -b
    assert colors(5) == [(tones["success"][0].upper(), tones["success"][1].upper())]     # +B
    assert colors(2)[0][0] == tones["info"][0].upper() and colors(3) == []               # @@ / 문맥 줄은 그대로
    dlg.close()
    same = DiffDialog("x", "k=v", "k=v")
    assert same.stat_chip.text() == "같음" and "내용이 같습니다" in same.view.toPlainText()
    theme.apply(qapp, "system")


def test_build_dialog(qapp, tmp_path, maven_project, monkeypatch):
    """배포 화면의 [빌드]: 빌드 창이 명령을 돌려 출력을 보여 주고, 끝나면 점검을 다시 한다. 명령이 없는 프리셋은 안내."""
    import sys
    from shipkit import build
    py = sys.executable.replace("\\", "/")
    path = _config(tmp_path, maven_project, build_command=f'"{py}" -c "print(\'compiling\'); print(\'BUILD OK\')"')
    dialogs = FakeDialogs()
    w = make_window(path, dialogs)
    d = w.deploy_page
    assert d.build_btn.isVisibleTo(d) and d.build_btn.text() == "빌드"
    notes = []
    w.ctx.notify = lambda title, text: notes.append((title, text))
    checks_before = d.last_checks
    d.build()
    dlg = d.build_dialog
    assert dlg is not None and dlg.label.startswith(f'"{py}"') and dlg.result is not None and dlg.result.ok and not dlg.running
    text = dlg.log.toPlainText()
    assert "compiling" in text and "BUILD OK" in text and "✓ 빌드 성공" in text and dlg.state_chip.text().startswith("빌드 성공")
    assert notes[-1][0].startswith("erp 빌드 성공") and d.last_checks is not checks_before
    assert not dlg.cancel_btn.isVisibleTo(dlg) and dlg.close_btn.isEnabled()
    dlg.close()

    monkeypatch.setattr(build, "command_for", lambda p: "")                       # 명령 실행인데 빌드 명령이 없으면 안내만
    monkeypatch.setattr(build, "uses_command", lambda p, command="": True)
    d.build()
    assert dialogs.messages[-1][:2] == ("error", "빌드") and "[빌드 명령]" in dialogs.messages[-1][2]
    w.close()
