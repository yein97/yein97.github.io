import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from engine.calendar import Calendar  # noqa: E402
from engine.config import load_config  # noqa: E402


@pytest.fixture(scope='session')
def cal():
    return Calendar()


@pytest.fixture(scope='session')
def cfg():
    return load_config()
