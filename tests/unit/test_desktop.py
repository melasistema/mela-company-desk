"""What the desktop app and the server have to agree on. The server image holds no app."""

import re
from pathlib import Path
from typing import get_args

import pytest

from mela_company_desk.config.desk import Icon

UI = Path(__file__).parents[2] / "desktop" / "ui"


@pytest.mark.skipif(not UI.is_dir(), reason="the desktop app is not here")
def test_the_app_has_every_icon_that_desk_yaml_may_name():
    drawn = re.findall(r"^  (\w+): \"", (UI / "icons.js").read_text(encoding="utf-8"), re.M)
    assert set(get_args(Icon.__value__)) <= set(drawn)
