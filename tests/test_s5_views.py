import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_stage5_view_builders_render_the_api_shapes():
    js = Path(__file__).parent / "s5_render_test.js"
    out = subprocess.run(["node", str(js)], capture_output=True, text=True)
    assert out.returncode == 0, out.stdout + out.stderr
