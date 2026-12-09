import subprocess
import sys

from adsagent.config import ROOT


def test_demo_runs_end_to_end():
    env = {"PATH": "/usr/bin:/bin", "ANTHROPIC_API_KEY": ""}
    out = subprocess.run([sys.executable, "-m", "adsagent", "demo", "--fast"], cwd=ROOT, env=env,
                         capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr
    for expected in ("BLOCKED", "Dry run", "Paused ad", "Demo finished"):
        assert expected in out.stdout
    assert not (ROOT / "demo" / "demo.db").exists()
