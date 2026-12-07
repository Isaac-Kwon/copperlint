import json

import pytest

pytestmark = pytest.mark.live


def test_probe_passes(kicad_box):
    rc, out, err = kicad_box.exec("/opt/kipy/bin/python", "/opt/box_probe.py")
    assert rc == 0, out + err
    assert json.loads(out)["ok"]
