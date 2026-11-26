"""YAML 설정 파일 로더.

설정 파일 탐색 순서: --config 인자 > 환경변수(CONFIG_ENV) > 현재 폴더의 CONFIG_NAME > 사용자 공용 설정

설정은 두 군데에 나뉜다.
- 개인 설정(CONFIG_NAME): 로컬 경로(root), 패키지 생성 경로(output_dir), GitLab·GitHub 주소 등 PC 마다 다른 값
- 프로젝트 설정(PROJECT_FILE): 프로젝트 저장소 루트에 커밋해서 팀이 공유하는 값 (프리셋, 서버 경로, hooks 등)
값의 우선순위는 개인 defaults < 프로젝트 설정 < 개인 설정의 프로젝트 항목. 목록형 값(exclude 등)은 합친다.

배포 방식(mode)
- changes: 변경 파일을 규칙(rules)에 따라 서버 경로로 매핑한다. (Java, Python, PHP, 정적 파일 등)
- sync   : 빌드 결과 폴더(build_dir) 전체를 패키지에 담고, 서버에서 다른 파일만 반영한다.
           결과 파일 이름이 빌드마다 바뀌는 프로젝트(Vue/React 등)용. prune 폴더의 옛 파일은 정리한다.
"""
from __future__ import annotations

import fnmatch
import os
import posixpath
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml

from shipkit import CLI_NAME, CONFIG_ENV, CONFIG_NAME, PROJECT_FILE, SCRIPT_NAME, SCRIPT_NAME_PS

DEFAULT_CONFIG_NAME = CONFIG_NAME
# 패키지 폴더 이름 (strftime 형식, {project} = 프로젝트 이름). 기존 툴과 같은 2026-10-26-1133 형태.
DEFAULT_PACKAGE_NAME = "%Y-%m-%d-%H%M"
_UNSAFE_DIR_CHARS = re.compile(r'[\\/:*?"<>|\x00-\x1f]')
# 서버 스크립트에 그대로 들어가므로 셸이 해석할 수 있는 문자는 허용하지 않는다.
_UNSAFE_SHELL_CHARS = re.compile(r'["\'$`\\\n\r]')
# Windows 서버(PowerShell): 경로 구분자 \ 는 허용, 따옴표·$·백틱은 금지
_UNSAFE_PS_CHARS = re.compile(r'["\'$`\n\r]')
_WIN_ABS_PATH = re.compile(r"^(?:[A-Za-z]:[\\/]|\\\\[^\\/]+[\\/][^\\/]+)")
LABEL_MAX = 60   # 패키지 이름 뒤에 붙이는 설명의 최대 길이


def safe_label(text: str) -> str:
    """패키지 폴더 이름 뒤에 붙일 설명을 폴더·서버 경로에 안전하게: 폴더에 못 쓰는 문자와 따옴표·$·백틱은 빼고,
    공백은 _ 로 바꾸고(서버 명령에 따옴표 없이 들어가도 되게), 앞뒤의 . _ - 는 뗀다. 60자까지."""
    text = re.sub(r"\s+", "_", str(text or "").strip())   # 탭·줄바꿈도 공백으로 치므로 위험 문자 제거보다 먼저
    text = _UNSAFE_DIR_CHARS.sub("", text)
    text = _UNSAFE_SHELL_CHARS.sub("", text)
    text = re.sub("_{2,}", "_", text)                       # 문자를 뺀 자리에 _ 가 겹치면 하나로
    return text.strip("._-")[:LABEL_MAX].rstrip("._-")


def is_windows_path(value: Any) -> bool:
    """'D:/...' 또는 '\\\\서버\\공유' 같은 Windows 절대 경로인가 (서버 OS 를 추정할 때)."""
    return bool(_WIN_ABS_PATH.match(str(value or "").strip()))


SERVER_OSES = ("linux", "windows")

MODES = ("changes", "sync")

# ---------------------------------------------------------------------- 프리셋
_COMMON_EXCLUDE = [
    ".git/**", ".gitignore", ".gitattributes", ".github/**", ".gitlab-ci.yml",
    ".idea/**", ".vscode/**", "**/.DS_Store", "**/Thumbs.db", "**/*.md",
]
_PYTHON_EXCLUDE = [
    "**/__pycache__/**", "**/*.pyc", ".venv/**", "venv/**", "env/**", "tests/**", "test/**",
    ".pytest_cache/**", ".tox/**", ".mypy_cache/**", "*.egg-info/**", "build/**", "dist/**",
]
_SQL_NOTICE = {"pattern": "**/*.sql", "message": "SQL 파일 변경: DB 반영이 따로 필요할 수 있습니다"}
_NODE_NOTICES = [
    {"pattern": "package.json", "message": "package.json 변경: 빌드 전에 npm install 을 했는지 확인하세요"},
    {"pattern": "package-lock.json", "message": "의존성 잠금 파일 변경: 빌드 전에 npm install(ci) 을 했는지 확인하세요"},
    {"pattern": "yarn.lock", "message": "의존성 잠금 파일 변경: 빌드 전에 yarn install 을 했는지 확인하세요"},
    {"pattern": "pnpm-lock.yaml", "message": "의존성 잠금 파일 변경: 빌드 전에 pnpm install 을 했는지 확인하세요"},
    {"pattern": ".env.production", "message": "운영 환경변수 파일 변경: 빌드 결과에 반영됐는지 확인하세요"},
]

PRESETS: Dict[str, Dict[str, Any]] = {
    "maven": {
        "description": "Java 웹 (Maven, exploded WAR): .java -> target/classes 의 .class",
        "mode": "changes",
        "rules": [
            {"src": "src/main/java", "dest": "WEB-INF/classes", "build_dir": "target/classes"},
            {"src": "src/main/resources", "dest": "WEB-INF/classes"},
            {"src": "src/main/webapp", "dest": ""},
        ],
        "notices": [
            {"pattern": "**/pom.xml", "message": "pom.xml 변경: 새 라이브러리는 WEB-INF/lib 에 따로 반영해야 할 수 있습니다"},
            _SQL_NOTICE,
        ],
    },
    "gradle": {
        "description": "Java 웹 (Gradle, exploded WAR): .java -> build/classes/java/main 의 .class",
        "mode": "changes",
        "rules": [
            {"src": "src/main/java", "dest": "WEB-INF/classes", "build_dir": "build/classes/java/main"},
            {"src": "src/main/resources", "dest": "WEB-INF/classes"},
            {"src": "src/main/webapp", "dest": ""},
        ],
        "notices": [
            {"pattern": "**/build.gradle*", "message": "build.gradle 변경: 새 라이브러리는 WEB-INF/lib 에 따로 반영해야 할 수 있습니다"},
            _SQL_NOTICE,
        ],
    },
    "python": {
        "description": "Python (Django/Flask/FastAPI 등): 바뀐 소스를 그대로 반영",
        "mode": "changes",
        "rules": [{"src": "", "dest": ""}],
        "exclude": _PYTHON_EXCLUDE,
        "notices": [
            {"pattern": "**/requirements*.txt", "message": "의존성 변경: 서버에서 pip install -r requirements.txt 가 필요합니다"},
            {"pattern": "pyproject.toml", "message": "pyproject.toml 변경: 서버에서 의존성 설치가 필요할 수 있습니다"},
            {"pattern": "Pipfile*", "message": "Pipfile 변경: 서버에서 pipenv install 이 필요합니다"},
            {"pattern": "poetry.lock", "message": "poetry.lock 변경: 서버에서 poetry install 이 필요합니다"},
            {"pattern": "**/migrations/*.py", "message": "DB 마이그레이션 변경: 서버에서 migrate 가 필요합니다"},
            _SQL_NOTICE,
        ],
    },
    "static": {
        "description": "정적 사이트·PHP·Node 서버 등: 바뀐 파일을 그대로 반영",
        "mode": "changes",
        "rules": [{"src": "", "dest": ""}],
        "exclude": ["node_modules/**"],
        "notices": [_SQL_NOTICE] + _NODE_NOTICES[:1],
    },
    "vite": {
        "description": "Vite 빌드 (Vue 3 / React 등): dist/ 전체 동기화, assets/ 옛 파일 정리",
        "mode": "sync",
        "build_dir": "dist",
        "prune": ["assets"],
        "notices": _NODE_NOTICES,
    },
    "vue-cli": {
        "description": "Vue CLI 빌드 (Vue 2/3): dist/ 전체 동기화, js/ css/ img/ fonts/ 옛 파일 정리",
        "mode": "sync",
        "build_dir": "dist",
        "prune": ["js", "css", "img", "fonts", "media"],
        "notices": _NODE_NOTICES,
    },
}
PRESET_ALIASES = {"vue-vite": "vite", "react-vite": "vite", "vue": "vite", "php": "static", "node": "static"}

# 실수로 배포되면 안 되는 파일 (allow 로 예외 지정 가능)
DEFAULT_DENY = [
    "**/.env", "**/.env.*", "**/*.pem", "**/*.key", "**/*.p12", "**/*.pfx", "**/*.jks", "**/*.keystore",
    "**/id_rsa", "**/id_rsa.*", "**/id_ed25519", "**/id_ed25519.*", "**/*.kdbx", "**/.npmrc", "**/.pypirc",
]
DEFAULT_ALLOW = ["**/.env.example", "**/.env.sample", "**/.env.template", "**/*.pub"]


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class Rule:
    src: str               # 모듈 기준 소스 경로 접두어 (예: src/main/java, "" = 저장소 전체)
    dest: str              # 서버 배포 경로 기준 대상 접두어 (예: WEB-INF/classes, "" = 루트)
    build_dir: Optional[str] = None  # 지정 시 소스 대신 빌드 산출물을 복사 (.java -> .class)


@dataclass(frozen=True)
class Notice:
    pattern: str
    message: str


HOOK_STAGES = ("pre_apply", "post_apply", "post_rollback")
_OWNER_RE = re.compile(r"^[A-Za-z0-9._-]+(:[A-Za-z0-9._-]+)?$")
_MODE_RE = re.compile(r"^[0-7]{3,4}$")
DEFAULT_HISTORY_FILE = f"~/.{CLI_NAME}/history.log"


@dataclass(frozen=True)
class Hook:
    """서버에서 실행할 명령. when 이 있으면 그 패턴의 파일이 바뀐 경우에만 패키지에 넣는다."""
    run: str
    when: Optional[str] = None


@dataclass
class ServerOptions:
    owner: Optional[str] = None       # 새로 만든 파일·폴더의 소유자 ("user:group" 또는 "inherit")
    file_mode: Optional[str] = None   # 새로 만든 파일 권한 (예: 644)
    dir_mode: Optional[str] = None    # 새로 만든 폴더 권한 (예: 755)
    history_file: str = DEFAULT_HISTORY_FILE


SERVER_AUTHS = ("password", "key")      # 비밀번호 / SSH 키 파일
RUN_WITH = ("sudo", "su")               # 다른 계정으로 실행하는 방법
_HOST_RE = re.compile(r"^[A-Za-z0-9._:\[\]-]+$")
_ACCOUNT_RE = re.compile(r"^[A-Za-z0-9._][A-Za-z0-9._-]*$")

# 메신저 알림(웹훅) 형식: 메시지 글을 담을 JSON 키. custom 은 key 를 직접 적는다
NOTIFY_FORMATS = {"slack": "text", "mattermost": "text", "teams": "text", "jandi": "body", "discord": "content"}
NOTIFY_LABELS = {"slack": "Slack", "mattermost": "Mattermost", "teams": "Teams", "jandi": "잔디", "discord": "Discord",
                 "custom": "직접 입력"}
NOTIFY_DETAILS = {"none": "한 줄만", "requests": "MR·PR 제목 붙이기", "files": "MR·PR 제목과 파일 목록 붙이기"}
_JSON_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


HEALTH_WAIT = 60          # 반영 후 확인: 기본으로 기다리는 시간(초)
HEALTH_WAIT_MAX = 3600


@dataclass(frozen=True)
class HealthConfig:
    """반영 뒤 서비스가 살아 있는지 이 PC 에서 확인하는 설정. URL(HTTP 응답) 또는 포트(TCP 연결) 하나."""
    url: str = ""
    port: int = 0
    wait: int = HEALTH_WAIT   # 최대 기다리는 시간(초). 서비스가 재시작되는 동안 몇 초마다 다시 본다 (0 이면 한 번만)
    text: str = ""            # 응답 본문에 있어야 할 글 (URL 일 때만, 예: UP)

    @property
    def target(self) -> str:
        return self.url or f"포트 {self.port}"


@dataclass(frozen=True)
class NotifyConfig:
    """반영·되돌리기가 끝나면 메신저(웹훅)로 알리는 설정. URL 로 JSON 하나를 POST 한다."""
    url: str
    format: str = "slack"     # NOTIFY_FORMATS 의 키 또는 custom
    key: str = ""             # custom 일 때 메시지 글을 담을 JSON 키
    detail: str = "none"      # 반영 알림에 붙일 변경 내역: none(한 줄만) / requests(MR·PR 제목) / files(제목 + 파일 목록)

    @property
    def field(self) -> str:
        return self.key if self.format == "custom" else NOTIFY_FORMATS[self.format]

    @property
    def label(self) -> str:
        return NOTIFY_LABELS.get(self.format, self.format)


@dataclass
class ServerProfile:
    """패키지를 올리고 서버 스크립트를 실행할 서버 (SSH/SFTP). 비밀번호·키 암호는 여기에 두지 않는다(키링)."""
    name: str                           # 화면에 보일 이름 (예: 개발, 운영)
    host: str
    user: str                           # 접속 계정
    port: int = 22
    auth: str = "password"              # password | key
    key_file: Optional[str] = None      # auth=key 일 때 개인 키 파일
    upload_dir: str = "~/deploy"        # 패키지 폴더를 올릴 곳 (이 아래에 날짜 폴더)
    run_as: Optional[str] = None        # 서버 스크립트를 다른 계정으로 실행 (비우면 접속 계정)
    run_with: str = "sudo"              # sudo | su
    run_password: bool = False          # 다른 계정으로 실행할 때 비밀번호가 필요한지 (sudo·su 비밀번호)
    chown: bool = False                 # 올린 패키지 폴더 소유자를 실행 계정으로 바꾼다
    server_path: Optional[str] = None   # 이 서버만 배포 경로가 다르면 (비우면 프로젝트 server_path)
    server_os: str = "linux"            # linux: bash 로 shipkit.sh / windows: OpenSSH 서버에서 PowerShell 로 shipkit.ps1
    notify: Optional[NotifyConfig] = None   # 반영·되돌리기가 끝나면 알릴 메신저 웹훅 (비우면 알리지 않음)
    branch: str = ""                    # 이 서버에 배포할 브랜치 (비우면 확인하지 않음). 점검 띠·서버 반영에서 다르면 경고
    log_file: str = ""                  # 서버 로그 파일 (예: /opt/tomcat/logs/catalina.out). 완료 화면 [로그 보기]·서버 화면 [로그 따라가기]
    health: Optional[HealthConfig] = None   # 반영 뒤 이 PC 에서 URL·포트로 서비스가 살아 있는지 확인 (비우면 하지 않음)
    legacy_ssh: bool = False            # 구버전 OpenSSH(7.2 미만) 호환: 이 서버에만 ssh-rsa·SHA-1 키 교환을 허용 (legacy_ssh.py)

    @property
    def address(self) -> str:
        return f"{self.user}@{self.host}" + ("" if self.port == 22 else f":{self.port}")

    @property
    def is_production(self) -> bool:
        """이름으로 보는 운영 서버 (운영·상용·prod·production·live·real). 화면에서 빨간 배지와 확인 창 경고에 쓴다."""
        name = self.name.lower().replace(" ", "")
        return any(word in name for word in ("운영", "상용", "prod", "live", "real"))

    @property
    def runner(self) -> str:
        """서버 스크립트를 실행하는 계정."""
        return self.run_as or self.user


@dataclass
class GitLabConfig:
    url: str
    token_env: str = "GITLAB_TOKEN"
    verify_ssl: bool = True
    ca_bundle: Optional[str] = None
    timeout: float = 15.0
    label = "GitLab"


GITHUB_API_URL = "https://api.github.com"
_GITHUB_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


@dataclass
class GitHubConfig:
    """GitHub(또는 GitHub Enterprise: url 에 https://<호스트>/api/v3) API 설정."""
    url: str = GITHUB_API_URL
    token_env: str = "GITHUB_TOKEN"
    verify_ssl: bool = True
    ca_bundle: Optional[str] = None
    timeout: float = 15.0
    label = "GitHub"


@dataclass
class ProjectConfig:
    name: str
    root: Path
    output_dir: Path
    server_path: str
    gitlab_project: Optional[str] = None
    github_repo: Optional[str] = None     # "owner/name"
    server_os: str = "linux"              # linux (shipkit.sh) | windows (shipkit.ps1)
    preset: Optional[str] = None
    mode: str = "changes"
    modules: List[str] = field(default_factory=lambda: [""])
    rules: List[Rule] = field(default_factory=list)
    build_dir: Optional[str] = None      # sync 모드: 빌드 결과 폴더 (root 기준)
    dest: str = ""                       # sync 모드: 서버 배포 경로 아래 반영 위치
    prune: List[str] = field(default_factory=list)  # sync 모드: 옛 파일을 정리할 서버 폴더
    exclude: List[str] = field(default_factory=list)
    notices: List[Notice] = field(default_factory=list)
    deny: List[str] = field(default_factory=lambda: list(DEFAULT_DENY))
    allow: List[str] = field(default_factory=lambda: list(DEFAULT_ALLOW))
    source_encodings: List[str] = field(default_factory=lambda: ["utf-8", "cp949"])
    package_name: str = DEFAULT_PACKAGE_NAME
    build_command: str = ""              # 배포 화면 [빌드]·shipkit build 가 로컬 경로에서 실행할 명령 (비우면 프리셋 기본값)
    build_mode: str = "command"          # ide: javac + WEB-INF/lib 로 직접 컴파일 (maven 기본) / command: 빌드 명령 실행
    hooks: Dict[str, List[Hook]] = field(default_factory=dict)
    server: ServerOptions = field(default_factory=ServerOptions)
    servers: List[ServerProfile] = field(default_factory=list)  # 패키지를 바로 올릴 서버 (SSH/SFTP)
    project_file: Optional[Path] = None   # 읽어 들인 프로젝트 설정 파일 (없으면 None)
    discovered: bool = False              # 개인 설정에 없고 프로젝트 설정 파일만으로 찾은 프로젝트

    def is_excluded(self, path: str) -> bool:
        return any(glob_match(path, pat) for pat in self.exclude)

    def is_sensitive(self, path: str) -> bool:
        return any(glob_match(path, p) for p in self.deny) and not any(glob_match(path, p) for p in self.allow)

    def notices_for(self, path: str) -> List[str]:
        return [n.message for n in self.notices if glob_match(path, n.pattern)]

    @property
    def script_name(self) -> str:
        """패키지에 들어가는 서버 스크립트 이름 (리눅스: .sh, Windows: .ps1)."""
        return SCRIPT_NAME_PS if self.server_os == "windows" else SCRIPT_NAME

    def render_package_name(self, when: datetime, label: str = "") -> str:
        """패키지 폴더 이름: 날짜 형식(package_name) + 설명이 있으면 '_설명' (예: 2026-11-06-1430_에디터_호환성_추가)."""
        base = when.strftime(self.package_name.replace("{project}", self.name.replace("%", "%%")))
        label = safe_label(label)
        return f"{base}_{label}" if label else base

    @property
    def describe_mode(self) -> str:
        preset = f"preset {self.preset}" if self.preset else "직접 규칙"
        if self.mode == "sync":
            dest = self.dest or "/"
            prune = ", ".join(self.prune) if self.prune else "없음"
            return f"빌드 결과 동기화 ({preset}: {self.build_dir} -> {dest}, 정리 폴더: {prune})"
        return f"변경 파일 매핑 ({preset})"


@dataclass
class Config:
    path: Optional[Path]
    gitlab: Optional[GitLabConfig]
    projects: Dict[str, ProjectConfig]
    defaults: Dict[str, Any] = field(default_factory=dict)
    github: Optional[GitHubConfig] = None
    base_dir: Path = field(default_factory=Path.cwd)
    update_location: str = ""   # 새 버전 확인 위치: version.txt 가 있는 공유 폴더 또는 URL (비우면 확인 안 함)

    def project(self, name: Optional[str], cwd: Optional[Path] = None) -> ProjectConfig:
        """이름으로 찾고, 이름이 없으면 현재 폴더로 추정한다.

        현재 폴더가 등록된 프로젝트 안이면 그 프로젝트, 아니면 상위 폴더의 프로젝트 설정 파일로 찾은 프로젝트,
        그것도 없고 등록된 프로젝트가 하나뿐이면 그 프로젝트.
        """
        if name is not None:
            if name not in self.projects:
                raise ConfigError(
                    f"설정에 없는 프로젝트입니다: {name}. 등록된 프로젝트: " + (", ".join(sorted(self.projects)) or "없음")
                )
            return self.projects[name]
        cwd = (cwd or Path.cwd()).resolve()
        inside = [p for p in self.projects.values() if _is_within(cwd, p.root)]
        if inside:
            return max(inside, key=lambda p: len(p.root.parts))
        found = self.discover(cwd)
        if found is not None:
            return found
        if len(self.projects) == 1:
            return next(iter(self.projects.values()))
        raise ConfigError(
            "프로젝트를 지정해주세요 (-p), 또는 프로젝트 폴더 안에서 실행하세요. 등록된 프로젝트: "
            + (", ".join(sorted(self.projects)) or "없음")
        )

    def discover(self, cwd: Path) -> Optional[ProjectConfig]:
        """개인 설정에 없는 저장소라도 프로젝트 설정 파일이 있으면 프로젝트로 쓴다."""
        for d in [cwd] + list(cwd.parents):
            if (d / PROJECT_FILE).is_file():
                shared = load_project_file(d / PROJECT_FILE)
                name = str(shared.get("name") or d.name)
                if "output_dir" not in self.defaults:
                    raise ConfigError(
                        f"{d / PROJECT_FILE} 를 찾았지만 개인 설정에 defaults.output_dir 가 없습니다. "
                        "예: output_dir: D:/deploy/{project}"
                    )
                project = _parse_project(name, {"root": str(d)}, self.defaults, self.base_dir)
                project.discovered = True
                return project
        return None


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root.resolve())
        return True
    except ValueError:
        return False


# 프로젝트 설정 파일에 넣으면 안 되는 개인 값
_PERSONAL_KEYS = ("root", "output_dir", "token")


def load_project_file(path: Path) -> Dict[str, Any]:
    try:
        with open(path, encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
    except yaml.YAMLError as e:
        raise ConfigError(f"프로젝트 설정 파일 YAML 문법 오류 ({path}): {e}") from e
    data = _require_dict(data, str(path))
    personal = [k for k in _PERSONAL_KEYS if k in data]
    if personal:
        raise ConfigError(
            f"{path} 에는 개인 설정({', '.join(personal)})을 넣을 수 없습니다. "
            f"PC 마다 다른 값은 개인 설정({CONFIG_NAME})에 적으세요."
        )
    return data


def glob_match(path: str, pattern: str) -> bool:
    """fnmatch 기반 매칭. '**/x' 는 루트의 'x' 도 매칭한다."""
    if fnmatch.fnmatchcase(path, pattern):
        return True
    return pattern.startswith("**/") and fnmatch.fnmatchcase(path, pattern[3:])


def user_config_path() -> Path:
    """사용자 공용 설정 위치: Windows 는 %APPDATA%\\<CLI_NAME>\\<CONFIG_NAME>"""
    base = os.environ.get("APPDATA") if os.name == "nt" else None
    if base:
        return Path(base) / CLI_NAME / CONFIG_NAME
    return Path.home() / ".config" / CLI_NAME / CONFIG_NAME


def find_config(explicit: Optional[str]) -> Path:
    """설정 파일 탐색: --config > 환경변수 > ./설정파일 > 사용자 공용 설정"""
    if explicit:
        p = Path(explicit)
        if not p.is_file():
            raise ConfigError(f"설정 파일을 찾을 수 없습니다: {p}")
        return p
    env = os.environ.get(CONFIG_ENV)
    if env:
        p = Path(env)
        if not p.is_file():
            raise ConfigError(f"{CONFIG_ENV} 가 가리키는 설정 파일이 없습니다: {p}")
        return p
    for p in (Path.cwd() / CONFIG_NAME, user_config_path()):
        if p.is_file():
            return p
    raise ConfigError(
        f"설정 파일이 없습니다. '{CLI_NAME} init' 으로 {user_config_path()} 를 만들거나 --config 로 지정하세요."
    )


def load_config(explicit: Optional[str] = None) -> Config:
    path = find_config(explicit)
    try:
        with open(path, encoding="utf-8") as f:
            data = yaml.safe_load(f) or {}
    except yaml.YAMLError as e:
        raise ConfigError(f"설정 파일 YAML 문법 오류 ({path}): {e}") from e
    return parse_config(data, path)


def parse_config(data: Dict[str, Any], path: Optional[Path] = None) -> Config:
    if not isinstance(data, dict):
        raise ConfigError("설정 파일 최상위는 매핑(key: value)이어야 합니다.")
    base_dir = path.parent if path else Path.cwd()

    gitlab = _parse_service(data, "gitlab", GitLabConfig, default_url=None)
    github = _parse_service(data, "github", GitHubConfig, default_url=GITHUB_API_URL)

    defaults = _require_dict(data.get("defaults") or {}, "defaults")
    raw_projects = _require_dict(data.get("projects") or {}, "projects")

    projects = {}
    for name, raw in raw_projects.items():
        projects[str(name)] = _parse_project(str(name), _require_dict(raw, f"projects.{name}"), defaults, base_dir)
    update_location = data.get("update_location") or ""
    if not isinstance(update_location, str):
        raise ConfigError("update_location 은 폴더 경로나 URL 문자열이어야 합니다.")
    return Config(path=path, gitlab=gitlab, projects=projects, defaults=defaults, base_dir=base_dir, github=github,
                  update_location=update_location.strip())


def _parse_service(data: Dict[str, Any], key: str, cls: Any, default_url: Optional[str]) -> Any:
    """gitlab / github 섹션. 키만 있고 값이 비어 있으면(github: {}) 기본값으로 만든다."""
    if key not in data:
        return None
    g = _require_dict(data[key] or {}, key)
    url = str(g.get("url") or default_url or "").strip()
    if not url:
        raise ConfigError(f"{key}.url 이 비어 있습니다.")
    if "token" in g:
        raise ConfigError(
            f"{key}.token 은 지원하지 않습니다(평문 저장 금지). "
            f"환경변수({key}.token_env) 또는 '{CLI_NAME} token set {key}' 을 사용하세요."
        )
    kwargs = {"url": url.rstrip("/"), "verify_ssl": bool(g.get("verify_ssl", True)),
              "ca_bundle": _opt_str(g.get("ca_bundle")), "timeout": float(g.get("timeout", 15))}
    if g.get("token_env"):
        kwargs["token_env"] = str(g["token_env"])
    return cls(**kwargs)


def resolve_preset(name: str, where: str) -> Dict[str, Any]:
    key = PRESET_ALIASES.get(name, name)
    if key not in PRESETS:
        names = ", ".join(list(PRESETS) + list(PRESET_ALIASES))
        raise ConfigError(f"{where}.preset 은 다음 중 하나여야 합니다: {names} (입력값: {name})")
    return PRESETS[key]


def _parse_project(name: str, raw: Dict[str, Any], defaults: Dict[str, Any], base_dir: Path) -> ProjectConfig:
    where = f"projects.{name}"
    root_value = raw.get("root") or defaults.get("root")
    if not root_value:
        raise ConfigError(f"{where}.root (프로젝트 로컬 경로)가 필요합니다.")
    root = _resolve(root_value, base_dir)
    project_file = root / PROJECT_FILE
    shared = load_project_file(project_file) if project_file.is_file() else {}
    layers = [defaults, shared, raw]  # 뒤가 우선

    def get(key: str, default: Any = None) -> Any:
        for layer in reversed(layers):
            if key in layer:
                return layer[key]
        return default

    def get_list(key: str) -> List[Any]:
        merged: List[Any] = []
        for layer in layers:
            merged.extend(layer.get(key) or [])
        return merged

    output_dir = raw.get("output_dir") or defaults.get("output_dir")
    if not output_dir:
        raise ConfigError(f"{where}.output_dir (패키지 생성 경로)가 필요합니다.")
    output_dir = str(output_dir).replace("{project}", name)
    server_os = str(get("server_os", "linux")).lower()
    if server_os not in SERVER_OSES:
        raise ConfigError(f"{where}.server_os 는 {', '.join(SERVER_OSES)} 중 하나여야 합니다: {server_os}")
    server_path = _parse_server_path(get("server_path"), where, server_os)

    # 직접 규칙(rules)만 주고 preset 을 안 주면 프리셋 없이 changes 모드로 동작한다.
    preset_name = get("preset")
    if preset_name is None and not get("rules") and not get("build_dir"):
        preset_name = "maven"  # 0.1 설정 호환
    preset = resolve_preset(str(preset_name), where) if preset_name else {}
    canonical = PRESET_ALIASES.get(str(preset_name), str(preset_name)) if preset_name else None

    mode = str(get("mode", preset.get("mode", "sync" if get("build_dir") else "changes")))
    if mode not in MODES:
        raise ConfigError(f"{where}.mode 는 {', '.join(MODES)} 중 하나여야 합니다: {mode}")

    rules: List[Rule] = []
    build_dir = dest = None
    prune: List[str] = []
    if mode == "changes":
        rules_raw = get("rules") or preset.get("rules")
        if not rules_raw:
            raise ConfigError(f"{where}: changes 모드에는 preset 또는 rules 가 필요합니다.")
        for i, r in enumerate(rules_raw):
            r = _require_dict(r, f"{where}.rules[{i}]")
            if "src" not in r or "dest" not in r:
                raise ConfigError(f"{where}.rules[{i}] 에 src, dest 가 필요합니다.")
            rules.append(Rule(
                src=_clean_prefix(str(r["src"] or "")),
                dest=_clean_prefix(str(r["dest"] or "")),
                build_dir=_clean_prefix(str(r["build_dir"])) if r.get("build_dir") else None,
            ))
    else:
        build_dir = _clean_prefix(str(get("build_dir", preset.get("build_dir")) or ""))
        if not build_dir:
            raise ConfigError(f"{where}.build_dir (빌드 결과 폴더, 예: dist)가 필요합니다.")
        _check_relative(build_dir, f"{where}.build_dir")
        dest = _clean_prefix(str(get("dest", "") or ""))
        if dest:
            _check_relative(dest, f"{where}.dest")
        for p in get("prune", preset.get("prune", [])) or []:
            p = str(p).strip().replace("\\", "/")
            if p.startswith("/"):
                raise ConfigError(f"{where}.prune 은 server_path 기준 상대 경로여야 합니다: {p}")
            p = p.strip("/")
            if not p:
                raise ConfigError(f"{where}.prune 에 빈 값이 있습니다. 서버 경로 전체를 정리하려면 '.' 을 명시하세요.")
            if p != ".":
                _check_relative(p, f"{where}.prune")
            if _UNSAFE_SHELL_CHARS.search(p):
                raise ConfigError(f"{where}.prune 에 사용할 수 없는 문자가 있습니다: {p}")
            prune.append(p)

    modules = [_clean_prefix(str(m)) for m in (get("modules") or ["."])]
    encodings = get("source_encoding", ["utf-8", "cp949"])
    if isinstance(encodings, str):
        encodings = [encodings]

    notices = [Notice(**n) for n in preset.get("notices", [])]
    for i, n in enumerate(get_list("notices")):
        n = _require_dict(n, f"{where}.notices[{i}]")
        if not n.get("pattern") or not n.get("message"):
            raise ConfigError(f"{where}.notices[{i}] 에 pattern, message 가 필요합니다.")
        notices.append(Notice(str(n["pattern"]), str(n["message"])))

    exclude = list(_COMMON_EXCLUDE) + list(preset.get("exclude", [])) + [str(x) for x in get_list("exclude")]

    gp = get("gitlab_project")
    repo = _opt_str(get("github_repo"))
    if repo and not _GITHUB_REPO_RE.match(repo):
        raise ConfigError(f"{where}.github_repo 는 'owner/name' 형식이어야 합니다: {repo}")
    return ProjectConfig(
        name=name,
        root=root,
        output_dir=_resolve(output_dir, base_dir),
        server_path=server_path,
        gitlab_project=str(gp) if gp not in (None, "") else None,
        github_repo=repo,
        preset=canonical,
        mode=mode,
        modules=modules,
        rules=rules,
        build_dir=build_dir,
        dest=dest or "",
        prune=prune,
        exclude=list(dict.fromkeys(exclude)),
        notices=notices,
        deny=list(dict.fromkeys(list(DEFAULT_DENY) + [str(x) for x in get_list("deny")])),
        allow=list(dict.fromkeys(list(DEFAULT_ALLOW) + [str(x) for x in get_list("allow")])),
        source_encodings=[str(e) for e in encodings],
        package_name=_parse_package_name(str(get("package_name", DEFAULT_PACKAGE_NAME)), name, where),
        build_command=str(get("build_command", "") or "").strip(),
        build_mode=_parse_build_mode(get("build_mode"), canonical, where),
        hooks=_parse_hooks(get("hooks"), where),
        server=_parse_server_options(get("server"), where, server_os),
        servers=parse_servers(get("servers"), where, server_os),
        server_os=server_os,
        project_file=project_file if project_file.is_file() else None,
    )


def _parse_hooks(raw: Any, where: str) -> Dict[str, List[Hook]]:
    if not raw:
        return {}
    raw = _require_dict(raw, f"{where}.hooks")
    hooks: Dict[str, List[Hook]] = {}
    for stage, items in raw.items():
        if stage not in HOOK_STAGES:
            raise ConfigError(f"{where}.hooks 의 단계는 {', '.join(HOOK_STAGES)} 중 하나여야 합니다: {stage}")
        if isinstance(items, (str, dict)):
            items = [items]
        parsed = []
        for i, item in enumerate(items or []):
            if isinstance(item, str):
                item = {"run": item}
            item = _require_dict(item, f"{where}.hooks.{stage}[{i}]")
            run = str(item.get("run") or "").strip()
            if not run or "\0" in run:
                raise ConfigError(f"{where}.hooks.{stage}[{i}].run 이 비어 있습니다.")
            parsed.append(Hook(run=run, when=_opt_str(item.get("when"))))
        if parsed:
            hooks[stage] = parsed
    return hooks


def _parse_server_options(raw: Any, where: str, server_os: str = "linux") -> ServerOptions:
    if not raw:
        return ServerOptions()
    raw = _require_dict(raw, f"{where}.server")
    if server_os == "windows":
        unsupported = [k for k in ("owner", "file_mode", "dir_mode") if raw.get(k) not in (None, "")]
        if unsupported:
            raise ConfigError(f"{where}.server.{unsupported[0]} 은 리눅스 서버에서만 쓸 수 있습니다 (server_os: windows).")
        history = str(raw.get("history_file") or DEFAULT_HISTORY_FILE).strip()
        if _UNSAFE_PS_CHARS.search(history) or not (history.startswith("~/") or _WIN_ABS_PATH.match(history)):
            raise ConfigError(f"{where}.server.history_file 은 '~/' 또는 'D:/...' 같은 절대 경로여야 합니다: {history}")
        return ServerOptions(history_file=history)
    owner = _opt_str(raw.get("owner"))
    if owner and owner != "inherit" and not _OWNER_RE.match(owner):
        raise ConfigError(f"{where}.server.owner 는 'user', 'user:group' 또는 'inherit' 여야 합니다: {owner}")
    modes = {}
    for key in ("file_mode", "dir_mode"):
        value = _opt_str(raw.get(key))
        if value is not None:
            value = value.zfill(3) if value.isdigit() else value
            if not _MODE_RE.match(value):
                raise ConfigError(f"{where}.server.{key} 는 8진수 권한이어야 합니다 (예: 644): {value}")
        modes[key] = value
    history = str(raw.get("history_file") or DEFAULT_HISTORY_FILE).strip()
    if _UNSAFE_SHELL_CHARS.search(history) or not (history.startswith("/") or history.startswith("~/")):
        raise ConfigError(f"{where}.server.history_file 은 '/' 또는 '~/' 로 시작하고 따옴표·$ 등을 쓸 수 없습니다: {history}")
    return ServerOptions(owner=owner, file_mode=modes["file_mode"], dir_mode=modes["dir_mode"], history_file=history)


def parse_servers(raw: Any, where: str, server_os: str) -> List[ServerProfile]:
    if not raw:
        return []
    if not isinstance(raw, list):
        raise ConfigError(f"{where}.servers 는 목록이어야 합니다.")
    windows = server_os == "windows"
    servers: List[ServerProfile] = []
    for i, item in enumerate(raw):
        at = f"{where}.servers[{i}]"
        item = _require_dict(item, at)
        name = str(item.get("name") or "").strip()
        if not name:
            raise ConfigError(f"{at}.name (서버 이름, 예: 개발)이 필요합니다.")
        if name in (s.name for s in servers):
            raise ConfigError(f"{where}.servers 에 같은 이름이 있습니다: {name}")
        at = f"{where}.servers.{name}"
        host = str(item.get("host") or "").strip()
        if not host or not _HOST_RE.match(host):
            raise ConfigError(f"{at}.host (서버 주소)가 비었거나 올바르지 않습니다: {host}")
        user = str(item.get("user") or "").strip()
        if not user or not _ACCOUNT_RE.match(user):
            raise ConfigError(f"{at}.user (접속 계정)가 비었거나 올바르지 않습니다: {user}")
        try:
            port = int(item.get("port") or 22)
        except (TypeError, ValueError):
            raise ConfigError(f"{at}.port 는 숫자여야 합니다: {item.get('port')}") from None
        if not 0 < port < 65536:
            raise ConfigError(f"{at}.port 는 1~65535 여야 합니다: {port}")
        auth = str(item.get("auth") or "password")
        if auth not in SERVER_AUTHS:
            raise ConfigError(f"{at}.auth 는 {', '.join(SERVER_AUTHS)} 중 하나여야 합니다: {auth}")
        key_file = _opt_str(item.get("key_file"))
        if auth == "key" and not key_file:
            raise ConfigError(f"{at}.key_file (SSH 개인 키 파일)이 필요합니다.")
        upload_dir = str(item.get("upload_dir") or "~/deploy").strip()
        if windows:  # Windows OpenSSH 서버: '~/...' 또는 'D:/...' (SFTP 가 쓰는 / 구분자로 맞춘다)
            upload_dir = upload_dir.replace("\\", "/").rstrip("/")
            if _UNSAFE_PS_CHARS.search(upload_dir) or not (upload_dir.startswith("~") or _WIN_ABS_PATH.match(upload_dir)):
                raise ConfigError(f"{at}.upload_dir 는 '~/' 또는 'D:/...' 같은 Windows 절대 경로여야 합니다: {upload_dir}")
            if item.get("run_as") not in (None, "") or item.get("chown"):
                raise ConfigError(f"{at}: Windows 서버에서는 다른 계정으로 실행(run_as)·소유자 변경(chown)을 쓸 수 없습니다. "
                                  "접속 계정으로 바로 실행합니다.")
        else:
            upload_dir = upload_dir.rstrip("/") or "/"
            if _UNSAFE_SHELL_CHARS.search(upload_dir) or not (upload_dir.startswith("/") or upload_dir.startswith("~")):
                raise ConfigError(f"{at}.upload_dir 는 '/' 나 '~' 로 시작하는 경로여야 합니다: {upload_dir}")
        run_as = _opt_str(item.get("run_as"))
        if run_as and not _ACCOUNT_RE.match(run_as):
            raise ConfigError(f"{at}.run_as (실행 계정)가 올바르지 않습니다: {run_as}")
        run_with = str(item.get("run_with") or "sudo")
        if run_with not in RUN_WITH:
            raise ConfigError(f"{at}.run_with 는 {', '.join(RUN_WITH)} 중 하나여야 합니다: {run_with}")
        path = item.get("server_path")
        branch = _opt_str(item.get("branch")) or ""
        if branch and not re.match(r"^[\w][\w./-]*$", branch):
            raise ConfigError(f"{at}.branch (배포 브랜치)가 올바르지 않습니다: {branch}")
        log_file = (_opt_str(item.get("log_file")) or "").replace("\\", "/")
        if log_file:
            if server_os == "windows":
                if _UNSAFE_PS_CHARS.search(log_file) or not (log_file.startswith("~/") or _WIN_ABS_PATH.match(log_file)):
                    raise ConfigError(f"{at}.log_file (로그 파일)은 '~/' 또는 'D:/...' 같은 절대 경로여야 합니다: {log_file}")
            elif _UNSAFE_SHELL_CHARS.search(log_file) or not (log_file.startswith("/") or log_file.startswith("~/")):
                raise ConfigError(f"{at}.log_file (로그 파일)은 '/' 또는 '~/' 로 시작하는 경로여야 합니다: {log_file}")
        servers.append(ServerProfile(
            name=name, host=host, user=user, port=port, auth=auth, key_file=key_file, upload_dir=upload_dir,
            run_as=None if run_as == user else run_as, run_with=run_with,
            run_password=bool(item.get("run_password", False)), chown=bool(item.get("chown", False)),
            server_path=_parse_server_path(path, at, server_os) if path else None, server_os=server_os,
            notify=_parse_notify(item.get("notify"), at), branch=branch, log_file=log_file,
            health=_parse_health(item.get("health"), at), legacy_ssh=bool(item.get("legacy_ssh", False)),
        ))
    return servers


def _parse_notify(raw: Any, where: str) -> Optional[NotifyConfig]:
    """servers[].notify: {url, format, key}. notify 가 없으면(또는 비어 있으면) 알리지 않는다."""
    if not raw:
        return None
    raw = _require_dict(raw, f"{where}.notify")
    url = str(raw.get("url") or "").strip()
    if not url:
        raise ConfigError(f"{where}.notify.url (메신저 웹훅 주소)가 필요합니다. 알리지 않으려면 notify 를 지우세요.")
    if not re.match(r"^https?://[^\s\"'<>]+$", url):
        raise ConfigError(f"{where}.notify.url 은 http:// 또는 https:// 로 시작하는 웹훅 주소여야 합니다: {url}")
    fmt = str(raw.get("format") or "slack").strip().lower()
    if fmt not in NOTIFY_FORMATS and fmt != "custom":
        raise ConfigError(f"{where}.notify.format 은 {', '.join(NOTIFY_FORMATS)}, custom 중 하나여야 합니다: {fmt}")
    key = str(raw.get("key") or "").strip()
    if fmt == "custom" and not _JSON_KEY_RE.match(key):
        raise ConfigError(f"{where}.notify.key (메시지를 담을 JSON 키, 예: text)가 필요합니다. 영문·숫자·_ 만 쓸 수 있습니다.")
    detail = str(raw.get("detail") or "none").strip().lower()
    if detail not in NOTIFY_DETAILS:
        raise ConfigError(f"{where}.notify.detail 은 {', '.join(NOTIFY_DETAILS)} 중 하나여야 합니다: {detail}")
    return NotifyConfig(url=url, format=fmt, key=key if fmt == "custom" else "", detail=detail)


def _parse_health(raw: Any, where: str) -> Optional[HealthConfig]:
    """servers[].health: {url | port, wait, text} 또는 글 하나('http://…' 나 포트 번호). 없으면 확인하지 않는다."""
    if raw is None or raw == "" or raw == {}:
        return None
    if isinstance(raw, (str, int)):
        raw = {"port": raw} if str(raw).strip().isdigit() else {"url": raw}
    raw = _require_dict(raw, f"{where}.health")
    url = str(raw.get("url") or "").strip()
    port_raw = raw.get("port")
    if url and port_raw not in (None, "", 0):
        raise ConfigError(f"{where}.health 는 url 과 port 중 하나만 적습니다.")
    if url:
        if not re.match(r"^https?://[^\s\"'<>]+$", url):
            raise ConfigError(f"{where}.health.url 은 http:// 또는 https:// 로 시작하는 주소여야 합니다: {url}")
        port = 0
    else:
        try:
            port = int(str(port_raw).strip())
        except (TypeError, ValueError):
            raise ConfigError(f"{where}.health 에 확인할 url 또는 port 를 적으세요 (예: http://10.0.0.5:8080/health 또는 8080).") from None
        if not 1 <= port <= 65535:
            raise ConfigError(f"{where}.health.port 는 1~65535 사이여야 합니다: {port}")
    try:
        wait = int(raw.get("wait", HEALTH_WAIT))
    except (TypeError, ValueError):
        raise ConfigError(f"{where}.health.wait (기다리는 시간, 초)는 숫자여야 합니다: {raw.get('wait')}") from None
    if not 0 <= wait <= HEALTH_WAIT_MAX:
        raise ConfigError(f"{where}.health.wait (기다리는 시간, 초)는 0~{HEALTH_WAIT_MAX} 사이여야 합니다: {wait}")
    text = str(raw.get("text") or "").strip()
    if text and not url:
        raise ConfigError(f"{where}.health.text (응답에 있어야 할 글)는 url 로 확인할 때만 쓸 수 있습니다.")
    return HealthConfig(url=url, port=port, wait=wait, text=text)


def _parse_server_path(value: Any, where: str, server_os: str = "linux") -> str:
    server_path = str(value or "").strip()
    if not server_path:
        raise ConfigError(f"{where}.server_path (서버 배포 경로, 예: /app/tomcat/webapps/ROOT)가 필요합니다.")
    if server_os == "windows":
        if not _WIN_ABS_PATH.match(server_path):
            raise ConfigError(f"{where}.server_path 는 'D:/...' 또는 '\\\\서버\\공유' 같은 Windows 절대 경로여야 합니다: {server_path}")
        if _UNSAFE_PS_CHARS.search(server_path):
            raise ConfigError(f"{where}.server_path 에 사용할 수 없는 문자(\" ' $ `)가 있습니다.")
        normalized = server_path.replace("/", "\\")
        return normalized if re.match(r"^[A-Za-z]:\\$", normalized) else normalized.rstrip("\\")
    if not server_path.startswith("/"):
        raise ConfigError(f"{where}.server_path 는 '/' 로 시작하는 리눅스 절대 경로여야 합니다: {server_path}")
    if _UNSAFE_SHELL_CHARS.search(server_path):
        raise ConfigError(f"{where}.server_path 에 사용할 수 없는 문자(\" ' $ ` \\)가 있습니다.")
    return server_path.rstrip("/") or "/"


BUILD_MODES = ("ide", "command")


def _parse_build_mode(raw: Any, preset: Optional[str], where: str) -> str:
    """build_mode: ide(javac + WEB-INF/lib, maven 프리셋 기본) / command(빌드 명령 실행, 그 밖의 기본)."""
    if raw in (None, ""):
        return "ide" if preset == "maven" else "command"
    mode = str(raw).strip().lower()
    if mode not in BUILD_MODES:
        raise ConfigError(f"{where}.build_mode 는 ide 또는 command 여야 합니다: {raw}")
    return mode


def _parse_package_name(package_name: str, name: str, where: str) -> str:
    sample = package_name.replace("{project}", name.replace("%", "%%"))
    try:
        rendered = datetime(2026, 1, 2, 3, 4, 5).strftime(sample)
    except ValueError as e:
        raise ConfigError(f"{where}.package_name 형식 오류: {e}") from e
    if not rendered.strip() or _UNSAFE_DIR_CHARS.search(rendered) or rendered.strip(".") == "":
        raise ConfigError(f"{where}.package_name 으로 만든 폴더 이름이 올바르지 않습니다: {rendered!r}")
    return package_name


def _check_relative(p: str, where: str) -> None:
    norm = posixpath.normpath(p)
    if p.startswith("/") or (len(p) > 1 and p[1] == ":") or norm == ".." or norm.startswith("../"):
        raise ConfigError(f"{where} 는 상대 경로여야 하고 상위 폴더(..)를 가리킬 수 없습니다: {p}")


def _clean_prefix(p: str) -> str:
    p = p.strip().replace("\\", "/").strip("/")
    return "" if p in ("", ".") else p


def _resolve(p: Any, base_dir: Path) -> Path:
    path = Path(os.path.expandvars(os.path.expanduser(str(p))))
    return path if path.is_absolute() else (base_dir / path).resolve()


def _opt_str(v: Any) -> Optional[str]:
    return None if v in (None, "") else str(v)


def _require_dict(v: Any, where: str) -> Dict[str, Any]:
    if not isinstance(v, dict):
        raise ConfigError(f"{where} 는 매핑(key: value)이어야 합니다.")
    return v
