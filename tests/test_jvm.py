import shutil
import subprocess

import pytest

from support import child_env, run_watch

JAVA_SOURCE = """
public class Sleeper {
    public static void main(String[] args) throws Exception {
        System.out.println("jvm ready");
        System.out.flush();
        Thread.sleep(120000);
    }
}
"""


@pytest.mark.skipif(
    not all(shutil.which(tool) for tool in ("javac", "java", "jcmd")),
    reason="JDK tools are required",
)
def test_jvm_thread_dump_is_captured_on_stall(mark, tmp_path):
    source_dir = tmp_path / "java-src"
    source_dir.mkdir()
    (source_dir / "Sleeper.java").write_text(JAVA_SOURCE)
    subprocess.run(["javac", "-d", str(source_dir), str(source_dir / "Sleeper.java")], check=True, env=child_env(mark))
    result = run_watch(
        mark,
        ["--stall", "4", "--poll", "0.2", "--grace", "2", "--", "java", "-cp", str(source_dir), "Sleeper"],
        RUNNER_TEMP=str(tmp_path),
    )
    assert result.returncode == 124
    assert "== JVM thread dump (pid" in result.stderr
    assert "Full thread dump" in result.stderr
    assert "Sleeper.main" in result.stderr
    report = next((tmp_path / "ci-watchdog").glob("stall-*.txt")).read_text()
    assert "Sleeper.main" in report
