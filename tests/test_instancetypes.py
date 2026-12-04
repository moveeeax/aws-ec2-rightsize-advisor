from __future__ import annotations

import pytest

from ec2rightsize.instancetypes import bundled_table


@pytest.fixture
def table():
    return bundled_table()


@pytest.mark.parametrize("instance_type,vcpu,memory", [
    ("m6i.2xlarge", 8, 32.0),
    ("m6i.xlarge", 4, 16.0),
    ("c6i.2xlarge", 8, 16.0),
    ("r6i.xlarge", 4, 32.0),
    ("t3.micro", 2, 1.0),
    ("t3.large", 2, 8.0),
])
def test_shapes_follow_the_published_family_ratio(table, instance_type, vcpu, memory):
    info = table.get(instance_type)
    assert (info.vcpu, info.memory_gib) == (vcpu, memory)


def test_unknown_type_is_none_not_a_crash(table):
    assert table.get("x9z.nonexistent") is None
    assert table.next_size_down("x9z.nonexistent") is None


def test_size_ladder_walks_both_ways(table):
    assert table.next_size_down("m6i.2xlarge") == "m6i.xlarge"
    assert table.next_size_up("m6i.2xlarge") == "m6i.4xlarge"


def test_smallest_size_has_nowhere_to_shrink(table):
    assert table.next_size_down("m6i.large") is None
    assert table.next_size_down("t3.nano") is None


def test_successor_keeps_the_size(table):
    assert table.successor("m5.xlarge") == "m6i.xlarge"
    assert table.successor("c5.2xlarge") == "c6i.2xlarge"
    assert table.successor("t2.micro") == "t3.micro"


def test_newest_generation_has_no_successor(table):
    assert table.successor("m7i.xlarge") is None


def test_burstable_equivalent_never_shrinks(table):
    assert table.fixed_equivalent("t3.large") == "m6i.large"
    # t3.nano has no fixed-performance counterpart that small, so the mapping
    # climbs the ladder instead of proposing a downgrade.
    assert table.fixed_equivalent("t3.nano") == "m6i.large"


def test_fixed_instances_have_no_burstable_mapping(table):
    assert table.fixed_equivalent("m6i.large") is None
    assert table.baseline_cpu("m6i.large") is None
    assert table.is_burstable("t3.medium") is True
