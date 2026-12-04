from __future__ import annotations

import pytest

from ec2rightsize.instancetypes import bundled_table
from ec2rightsize.models import Thresholds
from ec2rightsize.pricing import MappingPriceBook

from .helpers import NOW, PRICES


@pytest.fixture
def table():
    return bundled_table()


@pytest.fixture
def prices():
    return MappingPriceBook(PRICES)


@pytest.fixture
def thresholds():
    return Thresholds(window_days=30)


@pytest.fixture
def now():
    return NOW
