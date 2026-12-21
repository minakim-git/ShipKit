# ShipKit

**Safe Deployment & Rollback Tool**

ShipKit is a lightweight deployment tool that collects changed files from a GitLab MR, GitHub PR, git diff, or file list, maps them to server paths, and applies them safely with automatic backup and one-command rollback.

ShipKit은 GitLab MR·GitHub PR·git diff·파일 목록에서 바뀐 파일만 모아 서버 경로에 맞게 정리하고, 자동 백업 후 반영하며, 문제가 생기면 명령 한 줄로 되돌리는 가벼운 배포 도구입니다.

Java, Vue/React, Python, PHP, 정적 사이트 등 언어와 상관없이 쓸 수 있습니다. 빌드(컴파일)는 하지 않으니, 빌드가 필요한 프로젝트는 빌드를 끝낸 뒤 실행하세요.

## 주요 기능

- **변경 파일 수집**: GitLab MR, GitHub PR(여러 개 합치기 가능, GitHub Enterprise 포함), 로컬 `git diff` 범위, 파일 목록, 경로 직접 입력
- **두 가지 배포 방식**
  - `changes` (변경 파일 매핑): 바뀐 파일만 서버 경로로 매핑합니다. Java는 `X.java` → `X.class` + 내부 클래스(`X$*.class`)로 바꿉니다.
  - `sync` (빌드 결과 동기화): Vue/React처럼 결과 파일 이름이 빌드마다 바뀌는 프로젝트용입니다. 빌드 결과 폴더 전체를 담고, 서버에서 **내용이 다른 파일만** 반영하며, 지정한 폴더의 **옛 빌드 파일을 정리**합니다.
- **프리셋**: `maven`, `gradle`, `vite`, `vue-cli`, `python`, `static` (`shipkit presets`로 확인)
- **삭제·이름변경 처리**: 서버에서 지울 파일을 `delete.txt`로 만들고, 원복 시 되살립니다.
- **안전장치**: 실패 항목이 있으면 패키지를 만들지 않습니다. 빌드 누락, 커밋되지 않은 로컬 수정, 브랜치 불일치, pull 누락을 경고합니다. 서버 명령(hooks) 설정이 지난 패키지 때와 달라졌으면(저장소의 `.shipkit.yml`을 누가 고쳤을 때) 무엇이 추가·삭제됐는지 경고하고, 서버에서 반영하기 전 확인 창에도 다시 보여 줍니다.
- **민감 파일 차단**: `.env`, `*.pem`, `*.key`, `*.jks`, `id_rsa` 같은 파일은 기본으로 패키지에 넣지 않습니다(`allow`로 예외 지정).
- **알림**: 의존성 파일(`pom.xml`, `requirements.txt`, `package.json` 등), DB 마이그레이션, SQL 파일이 바뀌면 "패키지 외에 따로 할 일"로 알려줍니다.
- **서버 스크립트 `shipkit.sh`**: `check` → `backup` → `apply` → `rollback`, `history`. 줄바꿈은 항상 LF이고, 한 번 만든 백업은 덮어쓰지 않으며, 서버와 같은 파일은 건드리지 않습니다.
- **반영 전·후 명령(hooks)**: WAS 재시작, `pip install` 같은 명령을 설정해 두면 apply·rollback 때 확인을 받고 실행합니다. 특정 파일이 바뀐 경우에만 넣을 수도 있습니다(`when`).
- **서버 안전장치**: 체크섬으로 업로드 중 손상 검증, 같은 대상에 대한 동시 배포 잠금, 서버별 배포 이력, 새로 만든 파일·폴더의 소유자·권한 지정, 반영 후 서비스 자동 확인(URL·포트, 실패하면 되돌리기 안내)
- **팀 공유 설정 `.shipkit.yml`**: 프로젝트 저장소에 커밋해 두면 팀원은 clone 만 해도 프리셋·서버 경로·hooks 가 맞춰집니다. 개인 설정에는 로컬 경로와 토큰만 남습니다.
- **프로젝트 자동 인식**: 프로젝트 폴더 안에서 실행하면 `-p` 없이 그 프로젝트를 고릅니다.
- **화면(GUI) 프로그램 `ShipKit.exe`**: 고르기 → 확인 → 완료 세 단계로 패키지를 만들고, 만든 패키지 기록을 찾아보거나 같은 내용으로 다시 만듭니다. 처음 실행 안내, 프로젝트 설정(반영 규칙 경로 시험 포함), GitLab·GitHub 연결과 토큰 저장도 화면에서 합니다.
- **여러 서버에 차례로 반영**: 서버가 둘 이상이면 완료 화면의 **여러 서버에 차례로…** 로 같은 패키지를 고른 서버들에 순서대로 올리고 확인 → 백업 후 반영(→ 되돌리기)합니다. 서버마다 결과가 한 줄로 보이고, 반영은 한 서버라도 실패하면 멈춥니다.
- **서버 화면(파일 + 터미널)**: 서버 연결로 접속해 서버 폴더를 보고, 탐색기에서 끌어다 놓아 올리고, 내려받고, 새 폴더·이름 바꾸기·지우기를 하며, 텍스트 파일은 **편집**으로 열어 고치고 저장하고(인코딩·줄 끝 유지, 저장 전 .bak, 줄 번호·찾기/바꾸기·설정/XML/셸 구문 강조), 옆의 터미널(pty, 색·화면형 명령 지원, 탭으로 셸을 여러 개)에서 명령을 치며, 터미널에서 cd 하면 목록이 따라갑니다. 반영 뒤 로그를 받거나 설정 파일 하나를 고쳐 올리고 서비스를 재시작하는 일을 WinSCP·PuTTY 없이 합니다(기록 화면의 반영 이력에서 그때의 서버 패키지 폴더를 바로 열 수 있음).
- **빌드**: 배포 화면의 **빌드**(망치) 단추와 `shipkit build`. Maven 프로젝트는 기본이 **IDE 식 빌드**(IntelliJ 처럼 `pom.xml` 에 없는 `WEB-INF/lib` 의 jar 까지 classpath 에 넣고 javac 로 직접 컴파일, 의존성은 Maven 에서, 리소스 복사)라 `mvn compile` 로는 실패하는 프로젝트도 IDE 에서 되던 그대로 됩니다. 빌드 방식을 **명령 실행**으로 두거나 빌드 명령(설정 `build_command`)을 적으면 그 명령을 로컬 경로에서 돌려 출력을 보여 줍니다(비우면 프리셋 기본값). 빌드만 하려고 IDE 를 켜지 않아도 됩니다. `mvn` 이 PATH 에 없으면 래퍼(mvnw)·MAVEN_HOME·IntelliJ 에 딸린 Maven·설치 폴더에서 찾고, IDE 식 빌드는 `pom.xml`(없으면 이클립스·IntelliJ 설정)의 자바 버전과 같은 JDK 를 설치된 것 중에서 찾아 씁니다(JAVA_HOME 이 다른 버전이거나 JRE 여도).
- **명령어(CLI)·대화형 모드**: Jenkins 같은 자동화나 명령어에 익숙한 사람을 위해 같은 기능을 명령어로도 제공합니다.
- **보고서 `report.md`**: MR 정보, 파일별 처리 결과, 알림, 서버 반영 절차
- **보안**: 토큰은 환경변수나 OS 키링(Windows 자격 증명 관리자)에만 둡니다. 설정 파일에 넣으면 거부합니다. SSL 검증은 기본으로 켜져 있고, 모든 요청에 타임아웃이 있습니다.

## 프리셋

| 프리셋 | 방식 | 대상 | 동작 |
|---|---|---|---|
| `maven` | changes | Java 웹 (Maven, exploded WAR) | `.java` → `target/classes`의 `.class`, 리소스 → `WEB-INF/classes`, webapp → 루트 |
| `gradle` | changes | Java 웹 (Gradle) | `maven`과 같고, 클래스 위치만 `build/classes/java/main` |
| `python` | changes | Django, Flask, FastAPI 등 | 바뀐 소스를 그대로 반영. `__pycache__`, 가상환경, 테스트는 제외 |
| `static` | changes | 정적 사이트, PHP, Node 서버 등 | 바뀐 파일을 그대로 반영. `node_modules` 제외 |
| `vite` | sync | Vue 3, React 등 (Vite) | `dist/` 전체 동기화, `assets/`의 옛 파일 정리 |
| `vue-cli` | sync | Vue 2/3 (Vue CLI) | `dist/` 전체 동기화, `js/`, `css/`, `img/`, `fonts/`, `media/`의 옛 파일 정리 |

별칭: `vue-vite`, `react-vite`, `vue` → `vite` / `php`, `node` → `static`

프리셋이 맞지 않으면 `rules`(changes 방식)나 `build_dir`·`prune`(sync 방식)으로 직접 지정할 수 있습니다.

## 설치

### 방법 1: exe (Python 없이) - 팀원에게 권장

| 파일 | 용도 |
|---|---|
| **`ShipKit.exe`** (약 55MB) | 화면 프로그램. 더블클릭해서 씁니다. |
| `shipkit-cli.exe` (약 16MB) | 명령어 버전. 아래 [사용법](#사용법)의 `shipkit` 명령을 `shipkit-cli`로 바꿔 쓰면 됩니다. |

원하는 폴더(예: `C:\Tools\ShipKit`)에 두고 실행하면 됩니다. exe 만드는 방법은 [exe 만들기](#exe-만들기)를 참고하세요.

새 버전을 나눠 줄 때는 `dist` 의 `ShipKit.exe` 와 `version.txt` 를 공유 폴더에 복사해 두면 됩니다. 각 PC 에서 앱 설정 → **새 버전 확인**에 그 폴더(또는 URL)를 한 번 저장해 두면, 앱을 켤 때 `version.txt` 를 읽어 더 새 버전이 있을 때만 왼쪽 아래에 알리고 누르면 그 폴더가 열립니다. 바깥 서비스는 보지 않습니다.

### 방법 2: Python 으로 설치

Python 3.9 이상이 필요합니다.

```bash
python -m venv .venv
.venv\Scripts\pip install -e ".[keyring,gui]"
```

설치하면 `.venv\Scripts\shipkit.exe`(명령어)와 `.venv\Scripts\shipkit-gui.exe`(화면)가 생깁니다.

## 사용법

### 화면 프로그램 (`ShipKit.exe`)

예상하지 못한 오류는 창으로 알리고 `%APPDATA%\shipkit\shipkit.log`에 남깁니다(앱 설정 → 정보 → **로그 파일 열기**). 화면에는 긴 설명글을 두지 않습니다. 각 화면과 칸의 뜻은 [사용자 가이드](src/shipkit/docs/user-guide.md)에 있고, 프로그램 왼쪽 아래 **사용자 가이드**(또는 앱 설정 → 정보)로 앱 안에서 바로 열 수 있습니다.

**처음 실행**하면 안내 창이 세 단계로 설정을 도와줍니다. 모두 나중에 바꿀 수 있습니다.

1. **연결**: GitLab 주소와 토큰(`read_api`)을 넣고 **연결 확인**을 누릅니다. 기존 배포 툴(compiled-java-deployer) 설정이 있으면 프로젝트와 GitLab 주소를 그대로 가져올 수 있습니다(토큰은 다시 넣어야 합니다). 서버 경로가 `D:/…` 같은 Windows 경로인 프로젝트는 Windows 서버(`server_os: windows`)로 가져옵니다.
2. **패키지 위치**: 패키지를 만들 폴더입니다. `{project}`는 프로젝트 이름으로 바뀝니다 (예: `D:/deploy/{project}`).
3. **프로젝트**: 로컬 git 저장소 폴더를 고르면 이름·프리셋·GitLab 프로젝트를 알아서 채웁니다. 서버 배포 경로만 입력하면 됩니다.

왼쪽 위 **작업할 프로젝트**에서 프로젝트를 고르면 모든 메뉴가 그 프로젝트 기준으로 바뀝니다.

| 메뉴 | 하는 일 |
|---|---|
| **배포** | ① 고르기(MR/PR 체크, git 범위·커밋·스테이징된 파일 고르기, 파일 목록, 빌드 결과 전체) → ② 확인(반영·삭제될 파일, 실패·경고, 알림) → ③ 완료(서버 연결을 등록했으면 **서버에 바로 반영**: 올리고 check → backup·apply → 필요하면 rollback, 아니면 서버에서 실행할 명령을 순서대로 복사). 위쪽 점검 띠가 브랜치·pull 누락·커밋 안 한 수정·빌드 결과·토큰을 미리 확인하고, 원격보다 뒤처졌으면 **pull 받기**(fast-forward 만, merge 는 하지 않음)로 바로 받을 수 있습니다. 브랜치 배지 옆 **바꾸기**로 다른 브랜치(원격에만 있는 것도)로 checkout 할 수 있습니다 (merge·stash 는 하지 않음). 보고서는 ShipKit 안의 창으로 열립니다. |
| **서버** | 고른 서버에 바로 접속해 서버 파일을 보고(권한·소유자 열) 올리고 내려받고(끌어다 놓기, 새 폴더·이름 바꾸기·지우기), 터미널에서 명령을 칩니다(**터미널에서 열기**로 목록의 폴더로 이동, 터미널에서 `cd` 하면 목록이 따라감). 여기서 한 일은 배포의 백업·되돌리기 대상이 아닙니다. |
| **기록** | 이 프로젝트로 만든 패키지 목록과 검색. 요청(MR/PR)·파일·서버 명령을 다시 보고, **다시 만들기**(같은 내용으로)를 할 수 있습니다. 서버 연결을 등록했으면 화면에서 올리고 반영한 이력이 패키지마다 남고(**서버 반영** 탭, 서버별 "반영됨/되돌림" 배지), **서버 상태**로 서버의 배포 이력을 읽어 지금 어떤 패키지가 반영돼 있는지 보며, 반영돼 있는 패키지는 **서버에서 되돌리기**로 바로 rollback 합니다. |
| **프로젝트** | 기본(경로·서버·GitLab), 반영 규칙(프리셋 규칙을 복사해 고치기, **경로 시험**), 서버 명령(반영 전·후 명령, 새 파일 소유자·권한), 제외·알림, **서버 연결**(바로 반영할 서버). 비워 둔 칸에는 지금 쓰이는 값이 흐리게 보입니다. **복제…** 로 설정을 그대로 가진 새 프로젝트를 만듭니다. |
| **연결** | GitLab·GitHub 주소, 토큰 저장·삭제, 연결 테스트 |
| **앱 설정** | 화면 테마(밝은 테마 4개·어두운 테마 4개, Windows 밝게/어둡게 설정 따르기)·글자 크기, 기본 패키지 생성 경로·날짜 폴더 이름, 설정 파일 위치와 **설정 내보내기·가져오기**(다른 PC·팀원과 나누기, 토큰·비밀번호 제외), 처음 실행 안내 다시 보기, 기존 툴에서 가져오기, 새 버전 확인 |

GitLab 조회나 패키지 생성 중에도 창이 멈추지 않습니다. 화면과 명령어는 같은 설정 파일을 씁니다. 화면에서 저장하면 설정 파일의 주석은 사라지며, 저장 직전 내용은 `.bak` 파일로 남습니다.

### 대화형 모드 (명령어)

```bash
shipkit
```

순서대로 물어봅니다. 언제든 `q`를 입력하면 그만둡니다.
1. **프로젝트**: 현재 폴더의 프로젝트가 기본값입니다.
2. **무엇을 배포할지**: GitLab MR·GitHub PR 고르기, git(**지난 배포 이후** 한 번에, 최근 커밋 목록에서 골라 담기, 스테이징(git add)한 커밋 전 파일, 또는 범위 직접 입력), 파일 목록 붙여넣기, (sync 방식) 빌드 결과 전체
3. **미리보기 확인 후 생성**: 실패 항목이 있으면 빼고 만들지 묻고, `.tar.gz` 압축 여부도 묻습니다.

### 명령어

```bash
shipkit init                      # 개인 설정 파일을 만들어 직접 작성
#   또는 shipkit import-legacy    # 기존 배포 툴(compiled-java-deployer)의 프로젝트 설정 가져오기 (토큰·비밀번호 제외)
shipkit token set gitlab          # 토큰을 OS 키링에 저장 (gitlab / github, 하나만 설정했으면 생략 가능)
shipkit check                     # 설정·경로·빌드 폴더·GitLab/GitHub 연결 점검
shipkit presets                   # 사용 가능한 프리셋 목록
shipkit init-project              # 프로젝트 저장소에 팀 공유 설정(.shipkit.yml) 만들기 (프리셋 자동 추정)

shipkit mr -p erp                       # GitLab: 최근 머지된 MR 목록 (--state opened|closed|all, --search)
shipkit pr -p web                       # GitHub: 최근 머지된 PR 목록
shipkit package -p erp --mr 128 131     # GitLab MR 기준 패키지
shipkit package -p web --pr 12          # GitHub PR 기준 패키지
shipkit package -p erp --git v1.2..HEAD # 로컬 git 범위 기준 (토큰 불필요)
shipkit package -p erp --since-last     # 지난 패키지를 만들 때의 커밋부터 HEAD 까지 (기록 파일의 git.head)
shipkit package -p erp --commits a1b2c3d 9f8e7d6   # 고른 커밋들이 바꾼 파일 (연속이 아니어도 됨)
shipkit package -p erp --staged                # 지금 브랜치에서 스테이징(git add)한, 아직 커밋 전 파일 (--commits 와 함께 가능)
shipkit package -p erp --files 목록.txt # 파일 목록 기준
shipkit package -p erp src/main/webapp/a.jsp  # 경로 직접 나열

shipkit package -p web                  # sync 방식(vite 등)은 변경 출처 없이 빌드 결과 전체로 패키지
shipkit package -p web --mr 42          # MR 을 같이 주면 보고서에 소스 변경 내역이 남고 빌드 누락도 검사
```

옵션:
- `--archive tar|zip`: 패키지를 압축합니다. 서버용으로는 `tar`(.tar.gz)를 권장합니다. 실행 권한이 들어 있어 `chmod` 없이 바로 실행할 수 있습니다.
- `--label 이름`: 패키지 폴더 이름 뒤에 설명을 붙입니다 (`--label "에디터 호환성 추가"` → `2026-11-06-1430_에디터_호환성_추가`). 공백은 `_`로 바뀝니다.
- `--dry-run`: 패키지를 만들지 않고 결과만 출력합니다.
- `--strict`: 경고도 실패로 처리합니다.
- `--force`: 실패한 항목을 빼고 나머지로 패키지를 만듭니다.

`--files` 목록에는 `git diff --name-status` 출력을 그대로 붙여넣어도 됩니다(`D<TAB>경로`는 삭제, `R100<TAB>이전<TAB>새`는 이름변경).

**실패 항목이 하나라도 있으면 기본적으로 패키지를 만들지 않습니다.** 빌드 누락 같은 문제가 있는 채로 일부만 배포되는 사고를 막기 위해서입니다.

다음 경우에는 경고를 띄웁니다(`--strict`를 붙이면 경고도 실패로 처리).
- 소스가 클래스 파일(또는 빌드 결과)보다 최신일 때: 빌드 누락이 의심됩니다.
- 배포 파일에 커밋되지 않은 로컬 수정이 있을 때: 테스트용 설정 등이 운영에 섞일 수 있습니다.
- `--git`의 범위 끝과 지금 브랜치(HEAD)가 다를 때: 복사되는 파일은 지금 작업 폴더의 파일입니다.
- `--mr`/`--pr`인데 로컬 저장소에 그 MR/PR 커밋이 없을 때: git pull이 필요합니다.

## 설정 파일

설정은 두 군데에 나뉩니다.

| 파일 | 위치 | 담는 값 |
|---|---|---|
| **개인 설정** `shipkit.yaml` | 내 PC (`%APPDATA%\shipkit\`) | 로컬 경로(`root`), 패키지 생성 경로(`output_dir`), GitLab·GitHub 주소. 토큰은 키링에 둡니다. |
| **프로젝트 설정** `.shipkit.yml` | 프로젝트 저장소 루트 (커밋) | 프리셋, 서버 경로, hooks, 제외 규칙 등 팀이 같이 쓰는 값 |

값의 우선순위는 **개인 `defaults` < `.shipkit.yml` < 개인 설정의 프로젝트 항목**입니다. 예를 들어 서버 경로는 `.shipkit.yml`에 두고, 개발 서버로 보낼 때만 개인 설정에서 덮어쓸 수 있습니다. 목록형 값(`exclude`, `notices`, `allow`, `deny`)은 세 곳의 값을 합칩니다.

`.shipkit.yml`에는 개인 값(`root`, `output_dir`, `token`)을 넣을 수 없습니다. `shipkit init-project`로 만들면 저장소를 보고 프리셋을 추정해 줍니다(pom.xml → maven, vite → vite, requirements.txt → python 등).

```yaml
# .shipkit.yml (프로젝트 저장소에 커밋)
name: web
preset: vite
server_path: /var/www/web
gitlab_project: 42
hooks:
  post_apply: ["sudo systemctl reload nginx"]
```

```yaml
# 개인 설정 (내 PC)
gitlab:
  url: https://gitlab.example.com
defaults:
  output_dir: D:/deploy/{project}     # {project} = 프로젝트 이름
update_location: \\fileserver\tools\ShipKit   # 새 버전 확인 위치 (version.txt 가 있는 공유 폴더 또는 URL, 선택)
projects:
  web:
    root: C:/workspace/web            # 나머지 값은 .shipkit.yml 에서 가져옴
```

### GitHub 저장소

```yaml
# 개인 설정
github: {}                            # github.com 이면 이것만으로 충분
#   url: https://ghe.acme.local/api/v3   # GitHub Enterprise
#   token_env: GITHUB_TOKEN

# .shipkit.yml 또는 개인 설정의 프로젝트 항목
github_repo: owner/name
```

토큰은 `shipkit token set github`로 저장합니다(저장소 읽기 권한이면 충분, fine-grained 토큰은 Contents·Pull requests 읽기). 공개 저장소는 토큰 없이도 되지만 GitHub 조회 한도가 작습니다. GitLab과 GitHub 토큰은 API 주소별로 따로 저장되어 섞이지 않습니다.

개인 설정에 등록하지 않은 저장소라도 `.shipkit.yml`이 있으면, 그 폴더 안에서 실행할 때 바로 인식합니다. 이때 `defaults.output_dir`가 필요합니다.

개인 설정 파일은 다음 순서로 찾습니다.

1. `--config` 인자
2. 환경변수 `SHIPKIT_CONFIG`
3. 현재 폴더의 `shipkit.yaml`
4. `%APPDATA%\shipkit\shipkit.yaml`

`init`과 `import-legacy`는 기본으로 4번 위치에 만들기 때문에, 어느 폴더에서 실행해도 같은 설정을 씁니다. 전체 예시는 [config.example.yaml](src/shipkit/templates/config.example.yaml)에 있습니다.

```yaml
gitlab:
  url: https://gitlab.example.com
  verify_ssl: true

defaults:
  package_name: "%Y-%m-%d-%H%M"     # 날짜 폴더 이름 -> 2026-10-27-1530
  build_mode: ide                   # ide: javac + WEB-INF/lib 로 직접 컴파일 (maven 기본) / command: 빌드 명령 실행
  # build_command: mvn -DskipTests compile   # 적으면 방식과 상관없이 이 명령을 실행 (비우면 프리셋 기본값)

projects:
  erp:                                      # Java 웹
    preset: maven
    root: C:/workspace/erp                  # 로컬 git 저장소 최상위 폴더
    output_dir: D:/deploy/erp               # 이 아래에 날짜 폴더가 생김
    server_path: /app/tomcat/webapps/ROOT   # 서버의 WEB-INF 바로 위 폴더
    gitlab_project: 123

  web:                                      # Vue (Vite)
    preset: vite
    root: C:/workspace/web
    output_dir: D:/deploy/web
    server_path: /var/www/web               # dist/ 의 내용이 들어갈 서버 폴더
    # prune: [assets]                       # 옛 빌드 파일을 정리할 서버 폴더 (프리셋 기본값)

  api:                                      # Python
    preset: python
    root: C:/workspace/api
    output_dir: D:/deploy/api
    server_path: /srv/api
```

Windows 경로는 `/`로 적는 것을 권장합니다. 프리셋을 생략하면 `maven`으로 동작합니다(0.1 설정 호환).

공통 옵션:
- `exclude`: 배포에서 뺄 파일(glob). 프리셋의 기본 제외 목록에 추가됩니다.
- `notices`: `{pattern, message}` 목록. 해당 파일이 바뀌면 알림을 띄웁니다.
- `allow` / `deny`: 민감 파일 차단의 예외 / 추가 대상
- `hooks`: 서버에서 실행할 명령 (아래 참고)
- `server`: 새로 만든 파일·폴더의 소유자·권한, 배포 이력 파일 위치 (아래 참고)

```yaml
    hooks:
      pre_apply:  ["sudo systemctl stop tomcat"]        # 실패하면 apply 를 중단 (서버 파일은 그대로)
      post_apply:
        - "sudo systemctl start tomcat"
        - { run: "pip install -r requirements.txt", when: "requirements*.txt" }  # 이 파일이 바뀐 경우에만
      post_rollback: ["sudo systemctl restart tomcat"]
    server:
      owner: tomcat:tomcat      # 새로 만든 파일·폴더 소유자 ("inherit" = 상위 폴더와 같게)
      file_mode: "644"          # 새로 만든 파일 권한
      dir_mode: "755"           # 새로 만든 폴더 권한
      history_file: ~/.shipkit/history.log
```

기존 파일을 덮어쓸 때는 원래 소유자·권한을 그대로 유지하므로(서버의 `cp` 가 파일을 새로 만들어 권한이 바뀌면 백업본 기준으로 다시 맞춥니다), `server` 설정은 새로 생기는 파일·폴더에만 적용됩니다. `chown`은 권한이 있을 때만 성공하고, 실패하면 경고만 띄웁니다.

## 패키지 구조와 서버 반영

`output_dir` 아래에 날짜 폴더가 생깁니다. 이름 형식은 `package_name`으로 바꿀 수 있고(예: `%Y%m%d_%H%M`), 화면의 **패키지 이름**이나 `--label`로 설명을 붙이면 뒤에 `_설명`이 붙습니다. 같은 이름이 이미 있으면 뒤에 `_2`를 붙입니다.

```
D:/deploy/erp/2026-10-27-1530/      ← 패키지 폴더
├─ files/          서버 배포 경로 기준 그대로 (WEB-INF/classes/..., *.jsp, css, js)
├─ shipkit.sh      서버용 스크립트 (LF)
├─ manifest.txt    반영할 파일 목록
├─ delete.txt      서버에서 삭제할 파일 목록
├─ prune.txt       (sync 방식) 옛 빌드 파일을 정리할 서버 폴더 목록
├─ hooks/          반영 전·후에 서버에서 실행할 명령 (설정한 경우만)
├─ checksums.sha256  패키지 파일 검증용
└─ report.md       배포 보고서
```

**패키지 폴더는 날짜 폴더 자체입니다.** 이 폴더를 통째로(또는 .tar.gz로) 서버에 올리되, 서버 배포 경로 **밖**(예: `~/deploy/2026-10-27-1530`)에 두세요. 그 폴더로 이동해 다음을 실행합니다.

```bash
chmod +x shipkit.sh       # 실행 권한 부여 (tar.gz로 올렸다면 필요 없음)
./shipkit.sh check        # 신규/변경/동일/삭제예정/정리예정 확인 (서버 변경 없음)
./shipkit.sh backup       # 바뀌거나 지워질 기존 파일을 backup/ 에 보관
./shipkit.sh apply        # 반영 + 삭제 + 정리 (backup 없이는 실행되지 않음)
./shipkit.sh rollback     # backup 기준으로 원복 (새로 추가된 파일과, apply 가 새로 만든 빈 폴더는 제거)
./shipkit.sh history      # 이 서버의 배포 이력 (최근 20건)
```

`chmod` 없이 `bash shipkit.sh check`처럼 실행해도 됩니다.

옵션:
- `-y`: 반영 전·후 명령을 묻지 않고 실행합니다(Jenkins 등 자동화용). 터미널이 아닌 곳에서 `-y` 없이 실행하면 명령을 실행하지 않고, `pre_apply`가 있으면 apply를 중단합니다.
- `--no-hooks`: 반영 전·후 명령을 실행하지 않고 진행합니다. 필요한 명령은 직접 실행하세요.

서버 스크립트는 다음 안전장치를 갖고 있습니다.
- **패키지 검증**: `check`·`backup`·`apply` 전에 `checksums.sha256`으로 업로드 중 깨지거나 바뀐 파일이 없는지 확인합니다(`sha256sum` 또는 `shasum` 사용).
- **동시 실행 잠금**: 같은 대상 경로에 다른 사람이 `backup`·`apply`·`rollback` 중이면 멈춥니다. 비정상 종료로 남은 잠금은 자동으로 정리합니다.
- **배포 이력**: `backup`·`apply`·`rollback` 결과를 서버의 `~/.shipkit/history.log`에 남깁니다(실행한 계정, 대상, 패키지, 결과).

배포 파일은 `files/` 아래에 따로 들어 있습니다. 그래서 WinSCP 등으로 직접 옮길 때도 `files/` 안의 내용만 `server_path`로 복사하면 되고, 스크립트나 보고서가 웹 루트에 섞이지 않습니다.

대상 경로는 설정의 `server_path`가 기본값이고, 두 번째 인자로 바꿀 수 있습니다(`./shipkit.sh apply /app/other/ROOT`).

- `apply`는 서버와 내용이 같은 파일은 건드리지 않고, 바뀐 파일만 수정 시각을 '지금'으로 두어 WAS가 변경을 감지하게 합니다. WAS 재시작은 하지 않습니다.
- **sync 방식의 옛 파일 정리**: `prune.txt`에 적힌 서버 폴더(예: `assets/`) 안에서 이번 빌드에 없는 파일을 지웁니다. 정리 대상은 `backup` 때 확정되어 함께 백업되므로 `rollback`으로 되살릴 수 있습니다. 정리 폴더 밖(예: `uploads/`)은 건드리지 않습니다.

### Windows 서버 (`server_os: windows`)

IIS, Windows용 Tomcat 같은 Windows 서버에 배포할 때는 프로젝트 설정에 `server_os: windows`를 적습니다. 그러면 `shipkit.sh` 대신 PowerShell 스크립트 `shipkit.ps1`이 들어갑니다. 기능은 같습니다(check·backup·apply·rollback·history, 체크섬, 잠금, 반영 전·후 명령, 옛 파일 정리).

```yaml
server_os: windows
server_path: D:/tomcat/webapps/ROOT     # 또는 \\서버\공유\web
hooks:
  post_apply: ["Restart-Service Tomcat9"]   # Windows 서버의 hooks 는 PowerShell 명령
```

서버에서는 패키지 폴더로 이동해 PowerShell로 실행합니다.

```powershell
powershell -ExecutionPolicy Bypass -File .\shipkit.ps1 check
powershell -ExecutionPolicy Bypass -File .\shipkit.ps1 backup
powershell -ExecutionPolicy Bypass -File .\shipkit.ps1 apply      # -Yes: 확인 없이 hooks 실행, -NoHooks: hooks 실행 안 함
powershell -ExecutionPolicy Bypass -File .\shipkit.ps1 rollback
```

- `-ExecutionPolicy Bypass`는 이번 실행에만 서명되지 않은 스크립트를 허용합니다. 서버 설정은 바뀌지 않습니다.
- 메일이나 인터넷으로 받은 파일은 Windows가 실행을 막을 수 있습니다. 그럴 때는 패키지 폴더에서 `Get-ChildItem -Recurse | Unblock-File`을 실행하세요.
- `shipkit.ps1`은 Windows PowerShell 5.1에서도 한글이 깨지지 않도록 UTF-8(BOM)로 만듭니다.
- 새 파일 소유자·권한 설정(`server.owner`, `file_mode`, `dir_mode`)은 리눅스 전용이라, Windows 서버에서는 쓸 수 없습니다.
- 서버에 OpenSSH 서버가 있으면 [서버에 바로 반영](#서버에-바로-반영-sshsftp)도 됩니다. 이때 ShipKit 이 `powershell -EncodedCommand` 로 스크립트를 실행하므로 기본 셸이 cmd 든 PowerShell 이든 상관없습니다.

## 종료 코드

| 코드 | 의미 |
|---|---|
| 0 | 성공 |
| 1 | 처리 실패, `--strict` 경고, GitLab/GitHub/git 오류 |
| 2 | 설정·사용법 오류 |

Jenkins 등에서 그대로 쓸 수 있습니다.

## 개발

```bash
.venv\Scripts\pip install -e ".[keyring,dev]"
.venv\Scripts\python -m pytest
```

테스트는 bash(Windows에서는 Git Bash)로 `shipkit.sh`를, PowerShell로 `shipkit.ps1`을 실제로 실행해 check·backup·apply·rollback을 검증합니다. bash나 PowerShell이 없으면 해당 테스트는 건너뜁니다.

### exe 만들기

```bash
.venv\Scripts\pip install -e ".[keyring,gui,build]"
.venv\Scripts\python scripts\build_exe.py          # 둘 다 (gui / cli 로 하나만도 가능)
```

`dist\ShipKit.exe`(화면, 약 55MB)와 `dist\shipkit-cli.exe`(명령어, 약 16MB)가 만들어집니다. 서버 스크립트 템플릿과 키링(Windows 자격 증명 관리자) 연동이 들어 있고, 파일 속성에 버전 정보가 표시됩니다. 팀원에게는 `ShipKit.exe`만 전달하면 됩니다. 같이 만들어지는 `dist\version.txt`(첫 줄 버전, 둘째 줄부터 안내문)를 exe 와 함께 공유 폴더에 두면 새 버전 알림에 쓰입니다. 버전은 `src/shipkit/__init__.py` 의 `__version__` 을 올립니다.

GUI 테스트는 화면 없이(`QT_QPA_PLATFORM=offscreen`) 실제 위젯을 조작해 확인합니다. PySide6가 설치되어 있지 않으면 건너뜁니다.

### 서버에 바로 반영 (SSH/SFTP)

프로젝트 설정의 **서버 연결** 탭에 서버를 등록하면(개발·운영처럼 여러 대), 배포 완료 화면에서 WinSCP 없이 바로 올리고 실행합니다.

| 항목 | 고를 수 있는 것 |
|---|---|
| 접속 | 호스트, 포트, 접속 계정 |
| 인증 | 비밀번호 / SSH 키 파일(암호가 있으면 함께) |
| 올릴 위치 | 패키지 폴더를 올릴 곳 (기본 `~/deploy`) |
| 실행 계정 | 접속한 계정 그대로 / 다른 계정으로 실행 (`sudo -u 계정` 또는 `su - 계정`, 필요하면 비밀번호). `sudo -u` 면 파일 올리기도 실행 계정으로(tar 스트림), `su -` 면 접속 계정으로 올린 뒤 소유자 바꾸기 |
| 서버 배포 경로 | 서버마다 다르면 따로 (비우면 프로젝트 값) |
| 로그 파일 | 적어 두면 완료 화면의 **로그 보기**·서버 화면의 **로그 따라가기**가 터미널에서 `tail -F` 로 따라감 (Windows 는 `Get-Content -Wait`) |
| 메신저 알림 | 반영·되돌리기가 끝나면 웹훅으로 한 줄: Slack·Mattermost·Teams(`text`) / 잔디(`body`) / Discord(`content`) / 직접 입력(JSON 키 지정). **알림 시험**으로 채널에 도착하는지 확인 |

- 비밀번호·키 암호는 처음 접속할 때 묻고, 저장을 고르면 Windows 자격 증명 관리자에 넣어 다음부터 묻지 않습니다. 설정 파일에는 들어가지 않습니다. 로그인에 실패하면 저장한 비밀번호를 지우고 다음에 다시 묻습니다.
- **연결 시험**은 접속해서 접속 계정, 실행 계정 전환(설정한 방법이 되는지, 비밀번호 없이 `sudo -u` 가 되는지), 올릴 위치·서버 배포 경로의 쓰기 권한, 서버 스크립트가 쓰는 명령, 로그 파일을 항목별로 진단하고, 설정으로 고칠 수 있는 것(전환 방법·비밀번호 필요·소유자 변경)은 **추천 설정 적용**으로 폼에 넣습니다.
- 처음 접속하는 서버는 지문(host key)을 보여 주고 확인을 받은 뒤 `%APPDATA%\shipkit\known_hosts` 에 기억합니다. 지문이 바뀌면 접속하지 않습니다. 서버를 다시 설치했다면 서버 연결 탭의 **서버 지문 잊기**(명령어는 `--forget-host-key`)로 지운 뒤 다시 확인합니다.
- 올리고 확인(check)이 끝나면 표의 파일을 골라 **차이 보기**로 지금 서버 내용(-)과 패키지 내용(+)을 줄 단위로 비교할 수 있습니다(신규·삭제예정 포함, 줄 끝·인코딩 차이는 따로 알림).
- 올리고 확인(check)이 끝나면 로그 위에 결과가 표로 정리됩니다: apply 때 바뀌는 파일 수와, 신규·변경·동일·삭제예정·이미없음·정리예정별 파일 목록.
- 반영·되돌리기 전에 항상 확인을 받고, 서버 명령(hooks)이 있으면 함께 실행할지 묻습니다.
- 서버 연결에 **반영 후 확인** URL·포트를 적어 두면 반영 뒤 이 PC 에서 접속해 서비스가 살아 있는지 봅니다(재시작되는 동안 최대 기다림까지 3초마다, URL 은 HTTP 2xx·3xx 와 응답 글, 포트는 TCP 연결). 안 되면 되돌릴지 묻고, 명령어는 종료 코드 1 로 끝납니다(`--no-health` 로 끔). 결과는 메신저 알림에도 붙습니다.
- 서버 연결에 웹훅을 적어 두면 반영·되돌리기가 끝났을 때(실패도) 메신저 채널에 한 줄 보냅니다: `✅ erp 운영에 2026-11-06-1430_에디터_호환성_추가 반영, 파일 12개 (minakim)`. 메신저가 받지 못해도 반영 결과는 바뀌지 않고 경고만 남습니다. 기록 화면의 **서버에서 되돌리기**도 알립니다(명령어는 `--no-notify` 로 끌 수 있음). **알림 내용**을 바꾸면 반영 알림 아래에 MR·PR 제목(`• !612 제목 (작성자)`)과 파일 목록이 줄로 붙어 채널만 봐도 무엇이 올라갔는지 알 수 있습니다.
- 진행 중에는 **취소** 버튼으로 올리기·실행을 끊을 수 있습니다(서버에서 이미 시작된 명령은 끝까지 돌 수 있습니다). 서버 출력이 10분 동안 없으면 네트워크가 끊긴 것으로 보고 저절로 중단합니다.
- 명령어로도 같은 일을 할 수 있습니다(Jenkins 등). 처음 접속하는 서버는 `--accept-host-key`로 지문을 기억하고, 비밀번호는 환경변수 `SHIPKIT_SSH_PASSWORD`(접속)·`SHIPKIT_RUN_PASSWORD`(sudo/su)나 화면에서 저장한 키링 값을 씁니다. 터미널에서는 없으면 물어봅니다.

  ```bash
  shipkit deploy -p erp --server 개발                       # 가장 최근 패키지를 올리고 check 만
  shipkit deploy -p erp --server 개발 --apply --no-hooks    # check 뒤 backup → apply (--hooks: 서버 명령도 실행)
  shipkit deploy -p erp --server 개발 --rollback            # 올려 둔 패키지 폴더에서 rollback
  shipkit deploy -p erp --server 개발 --apply --no-hooks --no-notify   # 메신저 알림 없이 (설정돼 있어도)
  shipkit deploy -p erp --server 개발 --apply --no-hooks --no-health   # 반영 후 서비스 확인 없이 (설정돼 있어도)
  shipkit build -p erp                                                 # 프로젝트 빌드 (설정의 build_command, 비우면 프리셋 기본값)
  shipkit deploy -p erp --server 개발 --package D:/deploy/erp/2026-10-30-1523   # 특정 패키지
  shipkit server-status -p erp --server 개발               # 지금 반영된 패키지와 최근 이력
  ```

- 올리고 실행한 결과는 패키지의 `shipkit-record.json`에 남아 **기록** 화면에서 보입니다. 기록 화면의 **서버 상태**는 서버의 `~/.shipkit/history.log`(설정 `server.history_file`)를 실행 계정으로 읽어 지금 반영된 패키지와 최근 이력을 보여 주고, **서버에서 되돌리기**는 그 패키지의 서버 폴더에서 `shipkit.sh rollback`을 실행합니다.
- Windows 서버(`server_os: windows`)도 OpenSSH 서버가 켜져 있으면 됩니다. 패키지를 SFTP 로 올린 뒤 `shipkit.ps1`을 PowerShell 로 실행하며, 올릴 위치는 `~/deploy` 또는 `D:/deploy` 같은 절대 경로입니다. 다른 계정으로 실행(sudo/su)과 소유자 변경은 리눅스 전용이라 Windows 서버에서는 접속 계정으로 바로 실행합니다.

```yaml
projects:
  erp:
    servers:
      - name: 개발
        host: 10.0.0.5
        user: deployer
      - name: 운영
        host: prod.example.com
        user: admin            # 접속 계정
        run_as: app            # 서버 스크립트를 실행할 계정 (비우면 접속 계정)
        run_with: su           # sudo | su
        run_password: true     # 계정을 바꿀 때 비밀번호가 필요하면 (끄면 묻지 않고 실행하고, 서버가 비밀번호를 물으면 바로 실패)
                               # su 는 서버 로케일과 상관없이 암호 질문을 알아챕니다 (LC_ALL=C 로 띄우고, 번역된 질문도 인식)
        chown: true            # 올린 패키지 폴더 소유자를 실행 계정으로
        upload_dir: /home/app/deploy   # sudo 로 실행하면 실행 계정으로 바로 올리므로 실행 계정만 쓸 수 있으면 된다
        branch: master         # 이 서버에 배포할 브랜치 (비우면 확인하지 않음). 점검 띠·서버 반영에서 다르면 경고
        log_file: /opt/tomcat/logs/catalina.out   # 적어 두면 완료 화면 [로그 보기]·서버 화면 [로그 따라가기]가 터미널에서 tail -F
        health:                # 반영 뒤 이 PC 에서 서비스 확인 (비우면 하지 않음). 포트만 보려면 health: 8080
          url: http://10.0.0.5:8080/health   # HTTP 2xx·3xx 면 성공
          wait: 60             # 재시작되는 동안 이 시간(초)까지 3초마다 다시 봄 (0 이면 한 번만)
          # text: UP           # 응답 본문에 있어야 할 글 (선택)
        notify:                # 반영·되돌리기가 끝나면 메신저로 한 줄 (비우면 알리지 않음)
          url: https://hooks.slack.com/services/T000/B000/xxxx
          format: slack        # slack | mattermost | teams ({"text"}) / jandi ({"body"}) / discord ({"content"}) / custom (key 지정)
          # key: message       # custom 일 때 메시지를 담을 JSON 키
          detail: requests     # 반영 알림 아래에 붙일 변경 내역: none(한 줄만, 기본) / requests(MR·PR 제목) / files(제목 + 파일 목록)
```

## 알려진 제한

- 멀티모듈 프로젝트에서 다른 모듈의 클래스가 `WEB-INF/lib/*.jar`로 들어가는 구조는 지원하지 않습니다(jar를 다시 빌드해야 함).
- 리눅스 서버는 bash, Windows 서버는 PowerShell 5.1 이상을 가정합니다.
- 로컬 경로(`root`)는 git 저장소 최상위 폴더여야 합니다.
- sync 방식은 매번 빌드 결과 전체를 패키지에 담습니다(서버에는 바뀐 파일만 반영).
- 의존성 설치, DB 마이그레이션, WAS 재시작은 `hooks`에 직접 적어야 실행됩니다. 적지 않으면 알림만 띄웁니다.
- 서버 스크립트 메시지는 한국어만 지원합니다.
