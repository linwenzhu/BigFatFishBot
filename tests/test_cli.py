import os
import signal
import subprocess
import sys

from bigfatfish.cli import main


def test_demo_cli_approval_and_backup(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.chdir(tmp_path)
    run = subprocess.run(
        [sys.executable, "-m", "bigfatfish.cli", "run", "--channel", "console", "--demo"],
        input="/help\n/consent\n你好\n/usage\n/forget\n/quit\n",
        text=True,
        check=True,
        capture_output=True,
        timeout=30,  # Includes importing the application on a cold or busy host.
    )
    assert "已记录同意" in run.stdout
    assert "本地演练回复：你好" in run.stdout
    assert "已删除" in run.stdout
    assert '"event": "service_stopped"' in run.stderr
    monkeypatch.setattr(sys, "argv", ["bigfatfish", "init-db"])
    assert main() == 0
    snapshot = tmp_path / "backup" / "bot.sqlite3"
    monkeypatch.setattr(sys, "argv", ["bigfatfish", "backup", str(snapshot)])
    assert main() == 0
    assert snapshot.is_file()


def test_signal_closes_idle_console(tmp_path):
    with subprocess.Popen(
        [sys.executable, "-m", "bigfatfish.cli", "run", "--channel", "console", "--demo"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=os.environ | {"DATA_DIR": str(tmp_path / "data")},
        cwd=tmp_path,
    ) as proc:
        try:
            assert "本地终端已启动" in proc.stdout.readline()
            proc.send_signal(signal.SIGTERM)
            proc.wait(timeout=5)
            assert proc.returncode == 0
            assert "service_stopped" in proc.stderr.read()
        finally:
            if proc.poll() is None:
                proc.kill()
