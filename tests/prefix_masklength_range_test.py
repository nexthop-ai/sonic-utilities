# Copyright 2026 Nexthop Systems Inc. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

from unittest import mock

import pytest

from utilities_common.prefix_masklength_range import (LOW_BOUND_MUST, PREFIX_TABLE, masklength_range_refusal,
                                                      models_refuse_low_bound_below_prefix_length,
                                                      models_refuse_malformed_masklength_range,
                                                      plan_prefix_low_bound_raises, prefix_row_refusal,
                                                      raise_prefix_low_bounds, raised_masklength_range,
                                                      split_malformed_prefix_rows)

YANG_DIR = '/usr/local/yang-models'


def yang_leaf(name, patterns=(), musts=()):
    leaf = mock.Mock()
    leaf.keyword.return_value = 'leaf'
    leaf.name.return_value = name
    leaf.type.return_value.pattern_details.side_effect = lambda: iter(patterns)
    leaf.must_conditions.side_effect = lambda: iter(musts)
    return leaf


def models_with_masklength_range(patterns, musts=()):
    lists = []
    for _ in ('PREFIX_LIST', 'PREFIX_NOSEQ_LIST'):
        entry = mock.Mock()
        entry.children.return_value = [yang_leaf('ip_prefix'), yang_leaf('masklength_range', patterns, musts)]
        lists.append(entry)
    container = mock.Mock()
    container.children.return_value = lists
    sy = mock.Mock()
    sy.confDbYangMap = {PREFIX_TABLE: {'container': container}}
    return sy


class TestModelsRefuseMalformedMasklengthRange(object):

    def test_models_with_a_pattern(self):
        assert models_refuse_malformed_masklength_range(models_with_masklength_range([('exact|...', False)]))

    def test_models_without_a_pattern(self):
        assert not models_refuse_malformed_masklength_range(models_with_masklength_range([]))

    def test_models_without_the_table(self):
        sy = mock.Mock()
        sy.confDbYangMap = {}
        assert not models_refuse_malformed_masklength_range(sy)


class TestMasklengthRangeRefusal(object):

    @pytest.mark.parametrize('ip_prefix,masklength_range', [
        ('10.0.0.0/8', 'exact'),
        ('10.0.0.0/8', '8..32'),
        ('10.1.0.0/16', '8..24'),
        ('2001:db8::/32', '48..64'),
        ('2001:db8::/32', '128..128'),
        ('::ffff:10.0.0.0/104', '104..128'),
    ])
    def test_accepted(self, ip_prefix, masklength_range):
        assert masklength_range_refusal(ip_prefix, masklength_range) is None

    @pytest.mark.parametrize('ip_prefix,masklength_range,reason', [
        ('10.0.0.0/8', '', "is not 'exact'"),
        ('10.0.0.0/8', '24', "is not 'exact'"),
        ('10.0.0.0/8', '24..', "is not 'exact'"),
        ('10.0.0.0/8', '8..129', "is not 'exact'"),
        ('10.0.0.0/8', '024..32', "is not 'exact'"),
        ('10.0.0.0/8', '24..8', 'low bound above its high bound'),
        ('10.1.2.0/28', '16..24', 'high bound below the prefix length'),
        ('2001:db8::/64', '32..48', 'high bound below the prefix length'),
        ('10.0.0.0/8', '8..64', 'above 32 for an IPv4 prefix'),
    ])
    def test_refused(self, ip_prefix, masklength_range, reason):
        assert reason in masklength_range_refusal(ip_prefix, masklength_range)

    def test_a_row_key_with_and_without_a_sequence_number(self):
        assert prefix_row_refusal(('PL', '10', '10.0.0.0/8', '')) is not None
        assert prefix_row_refusal(('PL', '10.0.0.0/8', '24..8')) is not None
        assert prefix_row_refusal(('PL', '10', '10.0.0.0/8', '8..24')) is None
        assert prefix_row_refusal('PL') is None


class TestSplitMalformedPrefixRows(object):

    def test_refused_rows_are_split_out_whole(self):
        config = {
            'PREFIX': {
                'PL_S3_LO_V4|10|10.8.13.1/32|': {'action': 'permit'},
                'PL_S3_LO_V4|20|10.2.0.0/16|16..24': {'action': 'permit'},
                'PL|10.0.0.0/8|24..8': {},
            },
            'PREFIX_SET': {'PL_S3_LO_V4': {'mode': 'IPv4'}},
        }
        kept, removed, reasons = split_malformed_prefix_rows(config)
        assert kept == {
            'PREFIX': {'PL_S3_LO_V4|20|10.2.0.0/16|16..24': {'action': 'permit'}},
            'PREFIX_SET': {'PL_S3_LO_V4': {'mode': 'IPv4'}},
        }
        assert removed == {'PREFIX': {
            'PL_S3_LO_V4|10|10.8.13.1/32|': {'action': 'permit'},
            'PL|10.0.0.0/8|24..8': {},
        }}
        assert reasons == [
            "PREFIX|PL_S3_LO_V4|10|10.8.13.1/32| dropped: its masklength_range is not 'exact' or <low>..<high> "
            "with bounds 0 to 128",
            "PREFIX|PL|10.0.0.0/8|24..8 dropped: its masklength_range has a low bound above its high bound",
        ]
        assert 'PL_S3_LO_V4|10|10.8.13.1/32|' in config['PREFIX'], "the input is left as it was"

    def test_tuple_keys(self):
        kept, removed, _ = split_malformed_prefix_rows({'PREFIX': {('PL', '10', '10.0.0.0/8', ''): {}}})
        assert kept == {'PREFIX': {}}
        assert removed == {'PREFIX': {('PL', '10', '10.0.0.0/8', ''): {}}}

    @pytest.mark.parametrize('config', [
        {},
        {'PREFIX': {'PL|10|10.0.0.0/8|exact': {}}},
    ])
    def test_nothing_refused(self, config):
        assert split_malformed_prefix_rows(config) == (config, {}, [])


class TestModelsRefuseLowBoundBelowPrefixLength(object):

    def test_models_with_the_must(self):
        sy = models_with_masklength_range([('exact|...', False)], ["current() = 'exact' or ...", LOW_BOUND_MUST])
        assert models_refuse_low_bound_below_prefix_length(sy)

    def test_models_with_the_must_laid_out_over_lines(self):
        laid_out = LOW_BOUND_MUST.replace(" or ", " or\n                ").replace(" >= ", ">=")
        sy = models_with_masklength_range([('exact|...', False)], [laid_out])
        assert models_refuse_low_bound_below_prefix_length(sy)

    def test_models_without_the_must(self):
        sy = models_with_masklength_range([('exact|...', False)], ["current() = 'exact' or ..."])
        assert not models_refuse_low_bound_below_prefix_length(sy)

    def test_models_without_the_table(self):
        sy = mock.Mock()
        sy.confDbYangMap = {}
        assert not models_refuse_low_bound_below_prefix_length(sy)


class TestRaisedMasklengthRange(object):

    @pytest.mark.parametrize('ip_prefix,masklength_range,raised', [
        ('10.1.0.0/16', '8..24', '16..24'),
        ('10.1.0.0/16', '0..16', '16..16'),
        ('10.1.0.0/16', '15..32', '16..32'),
        ('2001:db8::/48', '32..64', '48..64'),
    ])
    def test_raised(self, ip_prefix, masklength_range, raised):
        assert raised_masklength_range(ip_prefix, masklength_range) == raised

    @pytest.mark.parametrize('ip_prefix,masklength_range', [
        ('10.1.0.0/16', 'exact'),
        ('10.1.0.0/16', '16..24'),
        ('10.1.0.0/16', '20..24'),
        ('10.1.0.0/16', '24..8'),
        ('10.1.0.0/16', ''),
        ('10.1.2.0/28', '16..24'),
        ('10.1.0.0', '8..24'),
    ])
    def test_left_alone(self, ip_prefix, masklength_range):
        assert raised_masklength_range(ip_prefix, masklength_range) is None


class TestRaisePrefixLowBounds(object):

    def test_rows_move_to_the_raised_key(self):
        config = {
            'PREFIX': {
                'PL|10|10.1.0.0/16|8..24': {'action': 'deny'},
                'PL|10.2.0.0/16|0..32': {'action': 'permit'},
                'PL|20|10.3.0.0/16|16..24': {'action': 'permit'},
                'PL6|2001:db8::/48|32..64': {},
            },
            'PREFIX_SET': {'PL': {'mode': 'IPv4'}},
        }
        kept, raised, reasons = raise_prefix_low_bounds(config)
        assert kept == {
            'PREFIX': {
                'PL|10|10.1.0.0/16|16..24': {'action': 'deny'},
                'PL|10.2.0.0/16|16..32': {'action': 'permit'},
                'PL|20|10.3.0.0/16|16..24': {'action': 'permit'},
                'PL6|2001:db8::/48|48..64': {},
            },
            'PREFIX_SET': {'PL': {'mode': 'IPv4'}},
        }
        assert raised == {'PREFIX': {
            'PL|10|10.1.0.0/16|8..24': {'action': 'deny'},
            'PL|10.2.0.0/16|0..32': {'action': 'permit'},
            'PL6|2001:db8::/48|32..64': {},
        }}
        assert reasons == [
            'PREFIX|PL6|2001:db8::/48|32..64 moved to PREFIX|PL6|2001:db8::/48|48..64: a masklength_range low bound '
            'below the prefix length matches nothing more',
            'PREFIX|PL|10.2.0.0/16|0..32 moved to PREFIX|PL|10.2.0.0/16|16..32: a masklength_range low bound '
            'below the prefix length matches nothing more',
            'PREFIX|PL|10|10.1.0.0/16|8..24 moved to PREFIX|PL|10|10.1.0.0/16|16..24: a masklength_range low bound '
            'below the prefix length matches nothing more',
        ]
        assert 'PL|10|10.1.0.0/16|8..24' in config['PREFIX'], "the input is left as it was"

    def test_a_row_whose_raised_key_is_taken_is_dropped(self):
        config = {'PREFIX': {
            'PL|10.1.0.0/16|16..24': {'action': 'permit'},
            'PL|10.1.0.0/16|8..24': {'action': 'deny'},
            'PL|10.2.0.0/16|12..24': {'action': 'deny'},
            'PL|10.2.0.0/16|8..24': {'action': 'permit'},
            'PL|10.3.0.0/16|16..24': {'action': 'permit'},
            'PL|10.3.0.0/16|8..24': {},
        }}
        kept, raised, reasons = raise_prefix_low_bounds(config)
        assert kept == {'PREFIX': {
            'PL|10.1.0.0/16|16..24': {'action': 'permit'},
            'PL|10.2.0.0/16|16..24': {'action': 'deny'},
            'PL|10.3.0.0/16|16..24': {'action': 'permit'},
        }}
        assert raised == {'PREFIX': {
            'PL|10.1.0.0/16|8..24': {'action': 'deny'},
            'PL|10.2.0.0/16|12..24': {'action': 'deny'},
            'PL|10.2.0.0/16|8..24': {'action': 'permit'},
            'PL|10.3.0.0/16|8..24': {},
        }}
        assert reasons == [
            'PREFIX|PL|10.1.0.0/16|8..24 dropped: with its low bound raised to the prefix length it is '
            'PREFIX|PL|10.1.0.0/16|16..24, which the config already holds with action permit rather than deny',
            'PREFIX|PL|10.2.0.0/16|12..24 moved to PREFIX|PL|10.2.0.0/16|16..24: a masklength_range low bound '
            'below the prefix length matches nothing more',
            'PREFIX|PL|10.2.0.0/16|8..24 dropped: with its low bound raised to the prefix length it is '
            'PREFIX|PL|10.2.0.0/16|16..24, which the config already holds with action deny rather than permit',
            'PREFIX|PL|10.3.0.0/16|8..24 dropped: with its low bound raised to the prefix length it is '
            'PREFIX|PL|10.3.0.0/16|16..24, which the config already holds',
        ]
        assert [repair.conflicts for repair in plan_prefix_low_bound_raises(config['PREFIX'])] == \
            [True, False, True, False]

    def test_tuple_keys(self):
        kept, raised, _ = raise_prefix_low_bounds({'PREFIX': {('PL', '10', '10.1.0.0/16', '8..24'): {}}})
        assert kept == {'PREFIX': {('PL', '10', '10.1.0.0/16', '16..24'): {}}}
        assert raised == {'PREFIX': {('PL', '10', '10.1.0.0/16', '8..24'): {}}}
        repair, = plan_prefix_low_bound_raises({('PL', '10', '10.1.0.0/16', '8..24'): {}})
        assert (repair.key, repair.raised_key) == \
            (('PL', '10', '10.1.0.0/16', '8..24'), ('PL', '10', '10.1.0.0/16', '16..24'))

    def test_a_moved_rows_masklength_range_field_takes_the_raised_range(self):
        row = {'name': 'PL', 'sequence_number': '10', 'ip_prefix': '10.1.0.0/16', 'masklength_range': '8..24',
               'action': 'deny'}
        kept, raised, _ = raise_prefix_low_bounds({'PREFIX': {'PL|10|10.1.0.0/16|8..24': row}})
        assert kept == {'PREFIX': {'PL|10|10.1.0.0/16|16..24': dict(row, masklength_range='16..24')}}
        assert raised == {'PREFIX': {'PL|10|10.1.0.0/16|8..24': row}}
        assert row['masklength_range'] == '8..24', "the input row is left as it was"

    @pytest.mark.parametrize('config', [
        {},
        {'PREFIX': {'PL|10|10.0.0.0/8|exact': {}, 'PL|10.1.0.0/16|16..24': {}, 'PL|10|10.1.0.0/16|': {}}},
        {'PREFIX': {'PL': {}}},
    ])
    def test_nothing_to_raise(self, config):
        assert raise_prefix_low_bounds(config) == (config, {}, [])


class TestGatesAgainstRealYangModels(object):
    """
    Each gate is on exactly when the models the image ships refuse the range
    its repair handles.
    """

    @staticmethod
    def refused(sy, masklength_range):
        import sonic_yang
        cfg = {
            'PREFIX_SET': {'PL': {'mode': 'IPv4'}},
            'PREFIX': {'PL|10|10.1.0.0/16|{}'.format(masklength_range): {'action': 'permit'}},
        }
        try:
            sy.loadData(configdbJson=cfg)
            sy.validate_data_tree()
            return False
        except sonic_yang.SonicYangException:
            return True

    @pytest.mark.parametrize('gate, masklength_range', [
        (models_refuse_malformed_masklength_range, 'x'),
        (models_refuse_low_bound_below_prefix_length, '8..24'),
    ], ids=['malformed', 'low-bound'])
    def test_gate_matches_what_the_models_refuse(self, gate, masklength_range):
        sonic_yang = pytest.importorskip('sonic_yang')
        sy = sonic_yang.SonicYang(YANG_DIR)
        sy.loadYangModel()

        # The row is valid with its low bound at the prefix length, so a refusal can only be the range.
        assert not self.refused(sy, '16..24')
        refused = self.refused(sy, masklength_range)
        assert gate(sy) == refused
        if not refused:
            pytest.skip("gate checked only as 'accepts': the loaded models accept masklength_range {}".format(
                masklength_range))
