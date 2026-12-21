"""프로젝트 빌드 (shipkit.build): 프리셋 기본 명령, 설정 build_command, 실행·출력·종료 코드·취소, 명령어 shipkit build."""
import sys
import threading
import time

import pytest
import yaml

from shipkit import build, cli
from shipkit.config import parse_config

PY = sys.executable.replace("\\", "/")


def _project(tmp_path, **extra):
    root = tmp_path / "proj"
    root.mkdir(exist_ok=True)
    data = {"projects": {"erp": dict({"root": root.as_posix(), "output_dir": (tmp_path / "out").as_posix(),
                                     "server_path": "/app"}, **extra)}}
    return parse_config(data).project("erp")


def test_default_and_configured_command(tmp_path):
    p = _project(tmp_path, preset="maven")
    assert build.command_for(p) == "mvn -DskipTests compile" and p.build_command == ""
    assert build.command_for(_project(tmp_path, preset="vite")) == "npm run build"
    assert build.command_for(_project(tmp_path, preset="static")) == ""            # 빌드가 필요 없는 프리셋
    assert build.command_for(_project(tmp_path, preset="maven", build_command="  mvn package  ")) == "mvn package"
    g = _project(tmp_path, preset="gradle")
    assert build.command_for(g) == "gradle classes"
    (g.root / ("gradlew.bat" if sys.platform == "win32" else "gradlew")).write_text("", encoding="utf-8")
    assert build.command_for(g).endswith("gradlew classes") or build.command_for(g) == "gradlew.bat classes"


def test_run_build_streams_output_and_exit_code(tmp_path):
    p = _project(tmp_path, preset="maven")
    lines = []
    cmd = f'"{PY}" -c "print(\'hello\'); print(\'\\ud55c\\uae00\'); import sys; sys.exit(3)"'
    r = build.run_build(p, lines.append, command=cmd)
    text = "".join(lines)
    assert r.code == 3 and not r.ok and not r.cancelled and r.command == cmd and r.summary().startswith("빌드 실패 (종료 코드 3")
    assert text.startswith(f"$ {cmd}\n") and "hello\n" in text and "한글" in text and str(p.root) in text
    ok = build.run_build(p, lines.append, command=f'"{PY}" -c "print(1)"')
    assert ok.ok and ok.summary().startswith("빌드 성공 (")
    with pytest.raises(build.BuildError, match="빌드 명령이 없습니다"):
        build.run_build(_project(tmp_path, preset="static"), lines.append)
    bad = _project(tmp_path, preset="maven")
    bad.root = tmp_path / "nowhere"
    with pytest.raises(build.BuildError, match="로컬 경로가 없습니다"):
        build.run_build(bad, lines.append, command="echo x")


def test_run_build_cancel(tmp_path):
    p = _project(tmp_path, preset="maven")
    lines, stop = [], [False]
    cmd = f'"{PY}" -c "import time,sys; print(\'start\', flush=True); time.sleep(30); print(\'late\')"'

    def cancel_soon():
        while not any("start" in ln for ln in lines):
            time.sleep(0.05)
        stop[0] = True

    threading.Thread(target=cancel_soon, daemon=True).start()
    t0 = time.monotonic()
    r = build.run_build(p, lines.append, is_cancelled=lambda: stop[0], command=cmd)
    assert r.cancelled and not r.ok and time.monotonic() - t0 < 15 and "[취소]" in "".join(lines)
    assert not any(ln.strip() == "late" for ln in lines)                           # 멈춘 뒤의 출력은 없다
    assert r.summary().startswith("빌드를 취소했습니다")


def test_cli_build(tmp_path, capsys):
    root = tmp_path / "proj"
    root.mkdir()
    cfg = tmp_path / "shipkit.yaml"
    cfg.write_text(yaml.safe_dump({"projects": {"erp": {"root": root.as_posix(), "output_dir": (tmp_path / "out").as_posix(),
                                                         "server_path": "/app", "preset": "maven",
                                                         "build_command": f'"{PY}" -c "print(\'built\')"'}}}), encoding="utf-8")
    assert cli.main(["build", "-c", str(cfg), "-p", "erp"]) == 0
    out = capsys.readouterr().out
    assert "built" in out and "빌드 성공" in out
    assert cli.main(["build", "-c", str(cfg), "-p", "erp", "--command", f'"{PY}" -c "raise SystemExit(2)"']) == 1
    assert "빌드 실패 (종료 코드 2" in capsys.readouterr().out


def test_find_tools_when_not_on_path(tmp_path, monkeypatch):
    """PATH 에 mvn·JDK 가 없는 PC(IDE 로만 빌드하던): 래퍼 → MAVEN_HOME → IntelliJ 의 Maven → 설치 폴더 순으로 찾고,
    JAVA_HOME 이 없으면 JDK 폴더를 찾아 환경에 넣는다. 못 찾으면 어떻게 하라고 알려 준다."""
    programs = tmp_path / "programs"
    monkeypatch.setattr(build, "_PROGRAM_DIRS", [str(programs)])
    monkeypatch.setattr(build.shutil, "which", lambda name: None)
    monkeypatch.setattr(build, "_registry_jdks", lambda: [])
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    monkeypatch.setattr(build.Path, "home", lambda: tmp_path / "me")
    monkeypatch.delenv("JAVA_HOME", raising=False)
    monkeypatch.delenv("MAVEN_HOME", raising=False)
    monkeypatch.delenv("M2_HOME", raising=False)
    root = tmp_path / "proj"
    root.mkdir()
    assert build.find_tool("mvn", root) is None and build.find_java_home() is None
    with pytest.raises(build.BuildError, match="'mvn' 을 찾지 못했습니다.*IntelliJ"):
        build.resolve_command("mvn -DskipTests compile", root)
    assert build.resolve_command('"C:/x/mvn.cmd" compile', root) == ('"C:/x/mvn.cmd" compile', [])   # 전체 경로는 그대로
    assert build.resolve_command("echo hi", root) == ("echo hi", [])

    idea = programs / "JetBrains" / "IntelliJ IDEA 2025.3" / "plugins" / "maven" / "lib" / "maven3" / "bin"
    idea.mkdir(parents=True)
    mvn = idea / ("mvn.cmd" if sys.platform == "win32" else "mvn")
    mvn.write_text("", encoding="utf-8")
    assert build.find_tool("mvn", root) == mvn
    cmd, notes = build.resolve_command("mvn -DskipTests compile", root)
    assert cmd == f'"{mvn}" -DskipTests compile' and notes == [f"  (mvn 이 PATH 에 없어 {mvn} 를 씁니다)"]
    wrapper = root / ("mvnw.cmd" if sys.platform == "win32" else "mvnw")
    wrapper.write_text("", encoding="utf-8")
    assert build.find_tool("mvn", root) == wrapper                                   # 프로젝트 래퍼가 먼저
    home = tmp_path / "maven-home" / "bin"
    home.mkdir(parents=True)
    (home / mvn.name).write_text("", encoding="utf-8")
    wrapper.unlink()
    monkeypatch.setenv("MAVEN_HOME", str(home.parent))
    assert build.find_tool("mvn", root) == home / mvn.name                           # MAVEN_HOME 이 IntelliJ 보다 먼저

    jdk = _fake_java(programs / "Java" / "jdk-17") / "bin"
    assert build.find_java_home() == jdk.parent
    env, notes = build.build_env()
    assert env["JAVA_HOME"] == str(jdk.parent) and env["PATH"].startswith(str(jdk)) and notes == [f"  (JAVA_HOME 이 없어 {jdk.parent} 를 씁니다)"]
    monkeypatch.setenv("JAVA_HOME", str(jdk.parent))
    assert build.build_env()[1] == []                                                  # JAVA_HOME 이 있으면 그대로


def _fake_java(home, javac=True, version=""):
    ext = ".exe" if sys.platform == "win32" else ""
    (home / "bin").mkdir(parents=True)
    for name in ("java", "javac") if javac else ("java",):
        (home / "bin" / (name + ext)).write_text("", encoding="utf-8")
    if version:
        (home / "release").write_text(f'IMPLEMENTOR="x"\nJAVA_VERSION="{version}"\n', encoding="utf-8")
    return home


def test_jdk_found_when_only_jre_is_configured(tmp_path, monkeypatch):
    """PATH 나 JAVA_HOME 이 JRE(javac 없음)를 가리켜도 설치된 JDK 를 찾아 쓰고, 프로젝트의 자바 버전에 맞는 것을 고른다."""
    from pathlib import Path
    programs, me = tmp_path / "programs", tmp_path / "me"
    on_path = {}
    monkeypatch.setattr(build, "_PROGRAM_DIRS", [str(programs)])
    monkeypatch.setattr(build, "_registry_jdks", lambda: [])
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    monkeypatch.setattr(build.Path, "home", lambda: me)
    monkeypatch.setattr(build.shutil, "which", lambda name: on_path.get(name))
    monkeypatch.delenv("JAVA_HOME", raising=False)
    ext = ".exe" if sys.platform == "win32" else ""
    jre = _fake_java(tmp_path / "javapath", javac=False)
    on_path["java"] = str(jre / "bin" / ("java" + ext))
    assert build.find_java_home() is None and build.build_env()[1] == []              # JDK 가 정말 없으면 못 찾는다
    _fake_java(programs / "Java" / "jdk-empty", javac=False)                          # 이름만 JDK 인 폴더는 치지 않는다
    assert build.find_java_home() is None

    jdk8 = _fake_java(programs / "Java" / "jdk1.8.0_301")
    env, notes = build.build_env(8)                                                   # PATH 에 JRE 만
    assert env["JAVA_HOME"] == str(jdk8) and env["PATH"].startswith(str(jdk8 / "bin"))
    assert notes == [f"  (PATH 의 java 에 컴파일러(javac)가 없어 {jdk8} 를 씁니다)"]
    monkeypatch.setenv("JAVA_HOME", str(jre))                                         # JAVA_HOME 이 JRE
    env, notes = build.build_env(8)
    assert env["JAVA_HOME"] == str(jdk8) and notes == [f"  (JAVA_HOME({jre})이 JDK 폴더가 아니어서 {jdk8} 를 씁니다)"]
    monkeypatch.setenv("JAVA_HOME", str(jdk8 / "bin"))                                # JAVA_HOME 에 bin 까지 적은 경우
    assert build.find_java_home() == jdk8
    _fake_java(jdk8 / "jre", javac=False)
    monkeypatch.setenv("JAVA_HOME", str(jdk8 / "jre"))                                # JDK 안의 jre
    assert build.find_java_home() == jdk8
    monkeypatch.delenv("JAVA_HOME")
    on_path["java"] = str(jdk8 / "jre" / "bin" / ("java" + ext))
    assert build.find_java_home() == jdk8
    on_path["java"] = str(jre / "bin" / ("java" + ext))

    jdk17 = _fake_java(me / ".jdks" / "openjdk-17.0.2")                               # IntelliJ 가 받은 JDK
    jbr21 = _fake_java(programs / "JetBrains" / "IntelliJ IDEA 2025.3" / "jbr", version="21.0.5")
    jdk11 = _fake_java(tmp_path / "D" / "java11", version="11.0.2")                   # 다른 곳에 설치 (레지스트리)
    monkeypatch.setattr(build, "_registry_jdks", lambda: [jdk11, Path(tmp_path / "gone")])
    assert set(build.installed_jdks()) == {jdk8, jdk17, jbr21, jdk11}
    assert [build.find_java_home(v) for v in (8, 11, 17, 21)] == [jdk8, jdk11, jdk17, jbr21]
    assert build.find_java_home(7) == jdk8 and build.find_java_home(16) == jdk17      # 없으면 가까운 위 버전
    assert build.choose_jdk([jbr21, jdk17], 7) == jdk17                               # 21 의 javac 는 7 을 컴파일하지 못한다
    monkeypatch.setenv("JAVA_HOME", str(jdk17))
    assert build.find_java_home(8) == jdk17 and build.build_env(8)[1] == []           # 제대로 둔 JAVA_HOME 은 그대로 따른다

    assert [build.java_major(v) for v in ("1.8", "1.8.0_301", "17", "jdk-17.0.2", "", "x")] == [8, 8, 17, 17, 0, 0]
    assert build.project_java(tmp_path) == 0
    (tmp_path / "pom.xml").write_text("<project><properties><maven.compiler.source>1.8</maven.compiler.source></properties></project>",
                                      encoding="utf-8")
    assert build.project_java(tmp_path) == 8


def test_ide_build_uses_project_java_version(tmp_path, monkeypatch):
    """IDE 식 빌드는 프로젝트의 자바 버전에 맞는 JDK 를 쓴다: JAVA_HOME 이 다른 버전이어도, IntelliJ 에만 등록돼 있어도.
    버전을 모르면 최신이 아니라 8 에 가까운 것 (최신으로 만든 class 는 서버에서 돌지 않는다)."""
    monkeypatch.setattr(build, "_PROGRAM_DIRS", [])
    monkeypatch.setattr(build, "_registry_jdks", lambda: [])
    monkeypatch.setattr(build.Path, "home", lambda: tmp_path / "me")
    monkeypatch.setattr(build.shutil, "which", lambda name: None)
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    monkeypatch.delenv("JAVA_HOME", raising=False)
    jdk26 = _fake_java(tmp_path / "me" / ".jdks" / "openjdk-26.0.1", version="26.0.1")
    assert build.find_java_home(8, ide=True) == jdk26                                 # 그것뿐이면 그것
    jdk8 = _fake_java(tmp_path / "tools" / "java8", version="1.8.0_202")
    jdk17 = _fake_java(tmp_path / "me" / "sdk17", version="17.0.9")
    table = tmp_path / "appdata" / "JetBrains" / "IntelliJIdea2025.3" / "options" / "jdk.table.xml"
    table.parent.mkdir(parents=True)
    table.write_text(f'''<application><component name="ProjectJdkTable">
<jdk version="2"><name value="1.8" /><homePath value="{jdk8.as_posix()}" /></jdk>
<jdk version="2"><name value="17" /><homePath value="$USER_HOME$/sdk17" /></jdk>
<jdk version="2"><name value="Python" /><homePath value="C:/py/python.exe" /></jdk></component></application>''', encoding="utf-8")
    assert set(build.installed_jdks()) == {jdk26, jdk8, jdk17}
    assert [build.find_java_home(v, ide=True) for v in (8, 17, 26, 0)] == [jdk8, jdk17, jdk26, jdk8]
    monkeypatch.setenv("JAVA_HOME", str(jdk26))
    env, notes = build.build_env(8, ide=True)
    assert env["JAVA_HOME"] == str(jdk8) and notes == [f"  (프로젝트가 자바 8 이라 {jdk8} 를 씁니다)"]
    assert build.build_env(8)[1] == [] and build.find_java_home(8) == jdk26           # 명령 실행은 JAVA_HOME 그대로
    assert build.build_env(0, ide=True)[1] == []                                      # 버전을 모르면 JAVA_HOME 을 따른다
    monkeypatch.setenv("JAVA_HOME", str(jdk17))
    assert build.find_java_home(11, ide=True) == jdk17                                # 같은 버전이 없고 JAVA_HOME 으로 되면 그것
    monkeypatch.setenv("JAVA_HOME", str(jdk8))
    assert build.find_java_home(11, ide=True) == jdk17                                # JAVA_HOME 으로는 안 되면 되는 것


def test_read_project_java_settings(tmp_path):
    """자바 버전·-parameters 는 pluginManagement(전자정부 표준 pom)·java.version·IDE 설정에서도 읽는다."""
    from shipkit import idebuild
    pom = tmp_path / "pom.xml"

    def read(body):
        pom.write_text(f'<project xmlns="http://maven.apache.org/POM/4.0.0">{body}</project>', encoding="utf-8")
        return idebuild.read_project(tmp_path)

    def plugin(conf):
        return f"<plugins><plugin><artifactId>maven-compiler-plugin</artifactId><configuration>{conf}</configuration></plugin></plugins>"

    managed = "<build><pluginManagement>" + plugin("<source>1.8</source><target>1.8</target><encoding>UTF-8</encoding>") + "</pluginManagement>"
    i = read(managed + "</build>")
    assert (i.java, i.source, i.target, i.encoding, i.parameters) == (8, "1.8", "1.8", "UTF-8", False)
    assert read(managed + plugin("<source>11</source>") + "</build>").source == "11"  # build/plugins 가 이긴다
    i = read("<properties><java.version>17</java.version></properties><build><pluginManagement>"
             + plugin("<release>${java.version}</release><parameters>true</parameters>") + "</pluginManagement></build>")
    assert i.java == 17 and i.release == "17" and i.parameters
    assert read("<build>" + plugin("<compilerArgs><arg>-parameters</arg></compilerArgs>") + "</build>").parameters
    assert read("<properties><java.version>17</java.version></properties>").java == 17
    assert read("").java == 0
    (tmp_path / ".idea").mkdir()
    (tmp_path / ".idea/misc.xml").write_text('<component languageLevel="JDK_1_8" project-jdk-name="1.8" />', encoding="utf-8")
    assert read("").source == "1.8"
    (tmp_path / ".settings").mkdir()
    (tmp_path / ".settings/org.eclipse.jdt.core.prefs").write_text(
        "eclipse.preferences.version=1\norg.eclipse.jdt.core.compiler.source=11\n", encoding="utf-8")
    assert read("").java == 11


def test_ide_build_javac_options(tmp_path):
    """javac 옵션: 늘 -g, pom 에 있으면 -parameters, JDK 23 부터 -proc:full. JDK 8 에는 --release 를 쓰지 않는다. 버전이 달라 실패하면 안내."""
    from shipkit import idebuild
    p = _project(tmp_path, preset="maven")
    (p.root / "src/main/java").mkdir(parents=True)
    (p.root / "src/main/java/A.java").write_text("class A {}", encoding="utf-8")
    (p.root / "pom.xml").write_text("<project><properties><maven.compiler.release>8</maven.compiler.release>"
                                    "<maven.compiler.parameters>true</maven.compiler.parameters></properties></project>", encoding="utf-8")

    def run(version, code):
        home, seen, lines = _fake_java(tmp_path / ("jdk" + version), version=version), [], []
        idebuild.run(p, lines.append, lambda args, cwd: (seen.append(args), (code, False))[1], lambda: [], home)
        return seen[0], "".join(lines)

    args, out = run("26.0.1", 1)
    assert "-g" in args and "-parameters" in args and "-proc:full" in args and args[args.index("--release") + 1] == "8"
    assert "프로젝트는 자바 8" in out and "JDK 26" in out and "Lombok" in out
    args, out = run("1.8.0_301", 1)
    assert "-g" in args and "-proc:full" not in args and "--release" not in args and args[args.index("-source") + 1] == "8"
    assert "[안내]" not in out                                                         # 버전이 맞으면 소스의 오류다
    assert "[안내]" not in run("17.0.2", 0)[1]


def _jdk():
    from shipkit import idebuild
    home = build.find_java_home()
    return idebuild.javac_path(home)


@pytest.mark.skipif(_jdk() is None, reason="javac 없음")
def test_ide_build(tmp_path, monkeypatch):
    """IDE 식 빌드: pom 의 인코딩·출력 폴더를 읽고, Maven 의존성(캐시) + WEB-INF/lib 의 jar 를 classpath 로 javac,
    리소스 복사. pom.xml 이 바뀌면 의존성 경로를 다시 받는다. 멀티모듈·pom 없음은 안내."""
    import subprocess
    import zipfile
    from shipkit import idebuild
    root = tmp_path / "gw"
    (root / "src/main/java/kr/co/x").mkdir(parents=True)
    (root / "src/main/resources/conf").mkdir(parents=True)
    (root / "src/main/webapp/WEB-INF/lib").mkdir(parents=True)
    (root / "pom.xml").write_text("""<project xmlns="http://maven.apache.org/POM/4.0.0"><modelVersion>4.0.0</modelVersion>
<groupId>kr.co</groupId><artifactId>gw</artifactId><version>1</version><packaging>war</packaging>
<properties><project.build.sourceEncoding>UTF-8</project.build.sourceEncoding><jdk>1.8</jdk></properties>
<build><plugins><plugin><artifactId>maven-compiler-plugin</artifactId><configuration><source>${jdk}</source><target>${jdk}</target></configuration></plugin></plugins></build>
</project>""", encoding="utf-8")
    info = idebuild.read_pom(root / "pom.xml")
    assert (info.source, info.target, info.encoding, info.output_dir, info.packaging) == ("1.8", "1.8", "UTF-8", "target/classes", "war")
    # pom 에 없는 jar: WEB-INF/lib 에만 있다 (IntelliJ 라이브러리) -> javac 로 Lib 를 만들어 jar 로
    (tmp_path / "libsrc").mkdir()
    (tmp_path / "libsrc/Lib.java").write_text("package lib;\npublic class Lib { public static String hi() { return \"hi\"; } }", encoding="utf-8")
    subprocess.run([str(_jdk()), "-d", str(tmp_path / "libsrc"), str(tmp_path / "libsrc/Lib.java")], check=True, capture_output=True)
    with zipfile.ZipFile(root / "src/main/webapp/WEB-INF/lib/lib.jar", "w") as z:
        z.write(tmp_path / "libsrc/lib/Lib.class", "lib/Lib.class")
    (root / "src/main/java/kr/co/x/Hello.java").write_text("package kr.co.x;\nimport lib.Lib;\npublic class Hello { String s = Lib.hi(); }\n",
                                                           encoding="utf-8")
    (root / "src/main/resources/conf/app.properties").write_text("k=v\n", encoding="utf-8")
    p = _project(tmp_path, preset="maven")
    p.root = root
    assert p.build_mode == "ide" and not build.uses_command(p) and build.describe(p).startswith("IDE 식 빌드")
    calls = []
    monkeypatch.setattr(build, "maven_classpath", lambda project, output, env, is_cancelled=None: (calls.append(1), [])[1])
    lines = []
    r = build.run_build(p, lines.append)
    text = "".join(lines)
    assert r.ok and r.command.startswith("javac (소스 1개, WEB-INF/lib jar 1개)"), text
    assert (root / "target/classes/kr/co/x/Hello.class").is_file() and (root / "target/classes/conf/app.properties").read_text() == "k=v\n"
    assert calls == [1] and "의존성 경로를 Maven 에서 가져옵니다" in text and "리소스 1개를" in text and "-encoding UTF-8" in text
    assert "-nowarn -g -source 1.8 -target 1.8" in text and (root / "target" / idebuild.CLASSPATH_CACHE).is_file()
    lines.clear()
    r = build.run_build(p, lines.append)                                            # pom 그대로 -> 의존성 경로는 지난번 것
    assert r.ok and calls == [1] and "의존성 경로 0개 (지난번 것" in "".join(lines)
    (root / "src/main/java/kr/co/x/Hello.java").write_text("package kr.co.x;\npublic class Hello { String s = Nope.hi(); }\n", encoding="utf-8")
    lines.clear()
    r = build.run_build(p, lines.append)                                            # 컴파일 오류 -> 실패, javac 메시지 그대로
    assert not r.ok and r.code == 1 and "Nope" in "".join(lines)
    (root / "pom.xml").write_text((root / "pom.xml").read_text(encoding="utf-8") + "\n", encoding="utf-8")
    (root / "src/main/java/kr/co/x/Hello.java").write_text("package kr.co.x;\npublic class Hello {}\n", encoding="utf-8")
    assert build.run_build(p, lines.append).ok and calls == [1, 1]                  # pom 이 바뀌면 다시 받는다
    (root / "pom.xml").write_text("<project><modules><module>a</module></modules></project>", encoding="utf-8")
    with pytest.raises(build.BuildError, match="멀티모듈"):
        build.run_build(p, lines.append)
    (root / "pom.xml").unlink()
    with pytest.raises(build.BuildError, match="pom.xml 이 있는 Maven"):
        build.run_build(p, lines.append)
    cmd_mode = _project(tmp_path, preset="maven", build_mode="command")
    assert cmd_mode.build_mode == "command" and build.uses_command(cmd_mode) and build.describe(cmd_mode) == "mvn -DskipTests compile"
    assert _project(tmp_path, preset="vite").build_mode == "command"
    assert build.uses_command(_project(tmp_path, preset="maven", build_command="mvn package"))
    with pytest.raises(Exception, match="build_mode"):
        _project(tmp_path, preset="maven", build_mode="javac")
