import os
import pytest
import sys
import argparse
from unittest import mock
from deepdiff import DeepDiff
import json

from swsscommon.swsscommon import SonicV2Connector, SonicDBConfig
from sonic_py_common import device_info

from .mock_tables import dbconnector

import config.main as config
from utilities_common.db import Db

test_path = os.path.dirname(os.path.abspath(__file__))
mock_db_path = os.path.join(test_path, "db_migrator_input")
modules_path = os.path.dirname(test_path)
scripts_path = os.path.join(modules_path, "scripts")
sys.path.insert(0, test_path)
sys.path.insert(0, modules_path)
sys.path.insert(0, scripts_path)



def get_sonic_version_info_mlnx():
    return {'asic_type': 'mellanox'}

def version_greater_than(v1, v2):
    # Return True when v1 is later than v2. Otherwise return False.
    if 'master' in v1:
        if 'master' in v2:
            # both are master versions, directly compare.
            return v1 > v2

        # v1 is master verson and v2 is not, v1 is higher
        return True

    if 'master' in v2:
        # v2 is master version and v1 is not.
        return False

    s1 = v1.split('_')
    s2 = v2.split('_')
    if len(s1) == 3:
        # new format version_<barnch>_<ver>
        if len(s2) == 3:
            # Both are new format version string
            return v1 > v2
        return True

    if len(s2) == 3:
        # v2 is new format and v1 is old format.
        return False

    # Both are old format version_a_b_c
    return v1 > v2


def advance_version_for_expected_database(migrated_db, expected_db, last_interested_version):
    # In case there are new db versions greater than the latest one that mellanox buffer migrator is interested,
    # we just advance the database version in the expected database to make the test pass
    expected_dbversion = expected_db.get_entry('VERSIONS', 'DATABASE')
    dbmgtr_dbversion = migrated_db.get_entry('VERSIONS', 'DATABASE')
    if expected_dbversion and dbmgtr_dbversion:
        if expected_dbversion['VERSION'] == last_interested_version and version_greater_than(dbmgtr_dbversion['VERSION'], expected_dbversion['VERSION']):
            expected_dbversion['VERSION'] = dbmgtr_dbversion['VERSION']
            expected_db.set_entry('VERSIONS', 'DATABASE', expected_dbversion)


class TestVersionComparison(object):
    @classmethod
    def setup_class(cls):
        cls.version_comp_list = [
                                  # Old format v.s old format
                                  {'v1': 'version_1_0_1', 'v2': 'version_1_0_2', 'result': False},
                                  {'v1': 'version_1_0_2', 'v2': 'version_1_0_1', 'result': True},
                                  {'v1': 'version_1_0_1', 'v2': 'version_2_0_1', 'result': False},
                                  {'v1': 'version_2_0_1', 'v2': 'version_1_0_1', 'result': True},
                                  # New format v.s old format
                                  {'v1': 'version_1_0_1', 'v2': 'version_202311_01', 'result': False},
                                  {'v1': 'version_202311_01', 'v2': 'version_1_0_1', 'result': True},
                                  {'v1': 'version_1_0_1', 'v2': 'version_master_01', 'result': False},
                                  {'v1': 'version_master_01', 'v2': 'version_1_0_1', 'result': True},
                                  # New format v.s new format
                                  {'v1': 'version_202311_01', 'v2': 'version_202311_02', 'result': False},
                                  {'v1': 'version_202311_02', 'v2': 'version_202311_01', 'result': True},
                                  {'v1': 'version_202305_01', 'v2': 'version_202311_01', 'result': False},
                                  {'v1': 'version_202311_01', 'v2': 'version_202305_01', 'result': True},
                                  {'v1': 'version_202405_01', 'v2': 'version_202411_02', 'result': False},
                                  {'v1': 'version_202411_02', 'v2': 'version_202405_01', 'result': True},
                                  {'v1': 'version_202411_02', 'v2': 'version_202505_01', 'result': False},
                                  {'v1': 'version_202505_01', 'v2': 'version_202411_02', 'result': True},
                                  {'v1': 'version_202505_01', 'v2': 'version_202511_01', 'result': False},
                                  {'v1': 'version_202511_01', 'v2': 'version_202505_01', 'result': True},
                                  {'v1': 'version_202511_01', 'v2': 'version_master_01', 'result': False},
                                  {'v1': 'version_202411_02', 'v2': 'version_master_01', 'result': False},
                                  {'v1': 'version_202311_01', 'v2': 'version_master_01', 'result': False},
                                  {'v1': 'version_master_01', 'v2': 'version_202311_01', 'result': True},
                                  {'v1': 'version_master_01', 'v2': 'version_master_02', 'result': False},
                                  {'v1': 'version_master_02', 'v2': 'version_master_01', 'result': True},
                                ]

    def test_version_comparison(self):
        for rec in self.version_comp_list:
            assert version_greater_than(rec['v1'], rec['v2']) == rec['result'], 'test failed: {}'.format(rec)


class TestMellanoxBufferMigrator(object):
    @classmethod
    def setup_class(cls):
        cls.config_db_tables_to_verify = ['BUFFER_POOL', 'BUFFER_PROFILE', 'BUFFER_PG', 'DEFAULT_LOSSLESS_BUFFER_PARAMETER', 'LOSSLESS_TRAFFIC_PATTERN', 'VERSIONS', 'DEVICE_METADATA']
        cls.appl_db_tables_to_verify = ['BUFFER_POOL_TABLE:*', 'BUFFER_PROFILE_TABLE:*', 'BUFFER_PG_TABLE:*', 'BUFFER_QUEUE:*', 'BUFFER_PORT_INGRESS_PROFILE_LIST:*', 'BUFFER_PORT_EGRESS_PROFILE_LIST:*']
        cls.warm_reboot_from_version = 'version_1_0_6'
        cls.warm_reboot_to_version = 'version_3_0_3'

        cls.version_list = ['version_1_0_1', 'version_1_0_2', 'version_1_0_3', 'version_1_0_4', 'version_1_0_5', 'version_1_0_6', 'version_3_0_0', 'version_3_0_3']


    def make_db_name_by_sku_topo_version(self, sku, topo, version):
        return sku + '-' + topo + '-' + version

    def mock_dedicated_config_db(self, filename):
        jsonfile = os.path.join(mock_db_path, 'config_db', filename)
        dbconnector.dedicated_dbs['CONFIG_DB'] = jsonfile
        db = Db()
        return db

    def mock_dedicated_state_db(self):
        dbconnector.dedicated_dbs['STATE_DB'] = os.path.join(mock_db_path, 'state_db')

    def mock_dedicated_appl_db(self, filename):
        jsonfile = os.path.join(mock_db_path, 'appl_db', filename)
        dbconnector.dedicated_dbs['APPL_DB'] = jsonfile
        appl_db = SonicV2Connector(host='127.0.0.1')
        appl_db.connect(appl_db.APPL_DB)
        return appl_db

    def clear_dedicated_mock_dbs(self):
        dbconnector.dedicated_dbs['CONFIG_DB'] = None
        dbconnector.dedicated_dbs['STATE_DB'] = None
        dbconnector.dedicated_dbs['APPL_DB'] = None

    def check_config_db(self, result, expected, tables_to_verify=None):
        if not tables_to_verify:
            tables_to_verify = self.config_db_tables_to_verify
        for table in tables_to_verify:
            assert result.get_table(table) == expected.get_table(table)

    def check_appl_db(self, result, expected):
        for table in self.appl_db_tables_to_verify:
            keys = expected.keys(expected.APPL_DB, table)
            assert keys == result.keys(result.APPL_DB, table)
            if keys is None:
                continue
            for key in keys:
                assert expected.get_all(expected.APPL_DB, key) == result.get_all(result.APPL_DB, key)

    @pytest.mark.parametrize('scenario',
                             ['empty-config',
                              'empty-config-with-device-info-generic',
                              'empty-config-with-device-info-traditional',
                              'empty-config-with-device-info-nvidia',
                              'non-default-config',
                              'non-default-xoff',
                              'non-default-lossless-profile-in-pg',
                              'non-default-lossy-profile-in-pg',
                              'non-default-pg',
                              # An explicit buffer_model=dynamic must survive migration on any SKU for which
                              # dynamic is not the default-traditional model, ie. non "Mellanox-" prefixed SKUs
                              # and the SKUs listed in mellanox_buffer_migrator.dynamic_model_skus.
                              'non-default-config-dynamic-acs',
                              'non-default-config-dynamic-nvidia',
                              # A "Mellanox-" prefixed SKU outside that list is still forced to traditional
                              'non-default-config-dynamic-mellanox',
                              'non-default-config-traditional-acs'
                             ])
    def test_mellanox_buffer_migrator_negative_cold_reboot(self, scenario):
        db_before_migrate = scenario + '-input'
        db_after_migrate = scenario + '-expected'
        device_info.get_sonic_version_info = get_sonic_version_info_mlnx
        db = self.mock_dedicated_config_db(db_before_migrate)
        import db_migrator
        dbmgtr = db_migrator.DBMigrator(None)
        dbmgtr.migrate()
        expected_db = self.mock_dedicated_config_db(db_after_migrate)
        advance_version_for_expected_database(dbmgtr.configDB, expected_db.cfgdb, self.version_list[-1])
        self.check_config_db(dbmgtr.configDB, expected_db.cfgdb)
        assert not dbmgtr.mellanox_buffer_migrator.is_buffer_config_default

    @pytest.mark.parametrize('sku_version',
                             [('ACS-MSN2700', 'version_1_0_1'),
                              ('Mellanox-SN2700', 'version_1_0_1'),
                              ('Mellanox-SN2700-Single-Pool', 'version_1_0_4'),
                              ('Mellanox-SN2700-C28D8', 'version_1_0_1'),
                              ('Mellanox-SN2700-C28D8-Single-Pool', 'version_1_0_4'),
                              ('Mellanox-SN2700-D48C8', 'version_1_0_1'),
                              ('Mellanox-SN2700-D48C8-Single-Pool', 'version_1_0_4'),
                              ('Mellanox-SN2700-D40C8S8', 'version_1_0_5'),
                              ('ACS-MSN3700', 'version_1_0_2'),
                              ('ACS-MSN3800', 'version_1_0_5'),
                              ('Mellanox-SN3800-C64', 'version_1_0_5'),
                              ('Mellanox-SN3800-D112C8', 'version_1_0_5'),
                              ('Mellanox-SN3800-D24C52', 'version_1_0_5'),
                              ('Mellanox-SN3800-D28C50', 'version_1_0_5'),
                              ('ACS-MSN4700', 'version_1_0_4')
                             ])
    @pytest.mark.parametrize('topo', ['t0', 't1'])
    def test_mellanox_buffer_migrator_for_cold_reboot(self, sku_version, topo):
        device_info.get_sonic_version_info = get_sonic_version_info_mlnx
        sku, start_version = sku_version
        version = start_version
        start_index = self.version_list.index(start_version)

        # start_version represents the database version from which the SKU is supported
        # For each SKU,
        # migration from any version between start_version and the current version (inclusive) to the current version will be verified
        for version in self.version_list[start_index:]:
            _ = self.mock_dedicated_config_db(self.make_db_name_by_sku_topo_version(sku, topo, version))
            import db_migrator
            dbmgtr = db_migrator.DBMigrator(None)
            dbmgtr.migrate()

            # Eventually, the config db should be migrated to the latest version
            expected_db = self.mock_dedicated_config_db(self.make_db_name_by_sku_topo_version(sku, topo, self.version_list[-1]))
            advance_version_for_expected_database(dbmgtr.configDB, expected_db.cfgdb, self.version_list[-1])
            self.check_config_db(dbmgtr.configDB, expected_db.cfgdb)
            assert dbmgtr.mellanox_buffer_migrator.is_buffer_config_default

        self.clear_dedicated_mock_dbs()

    def mellanox_buffer_migrator_warm_reboot_runner(self, input_config_db, input_appl_db, expected_config_db, expected_appl_db, is_buffer_config_default_expected):
        expected_config_db = self.mock_dedicated_config_db(expected_config_db)
        expected_appl_db = self.mock_dedicated_appl_db(expected_appl_db)
        self.mock_dedicated_state_db()
        _ = self.mock_dedicated_config_db(input_config_db)
        _ = self.mock_dedicated_appl_db(input_appl_db)

        import db_migrator
        dbmgtr = db_migrator.DBMigrator(None)
        dbmgtr.migrate()
        advance_version_for_expected_database(dbmgtr.configDB, expected_config_db.cfgdb, self.version_list[-1])
        assert dbmgtr.mellanox_buffer_migrator.is_buffer_config_default == is_buffer_config_default_expected
        self.check_config_db(dbmgtr.configDB, expected_config_db.cfgdb)
        self.check_appl_db(dbmgtr.appDB, expected_appl_db)

        self.clear_dedicated_mock_dbs()

    @pytest.mark.parametrize('sku',
                             ['ACS-MSN2700',
                              'Mellanox-SN2700', 'Mellanox-SN2700-Single-Pool', 'Mellanox-SN2700-C28D8', 'Mellanox-SN2700-C28D8-Single-Pool',
                              'Mellanox-SN2700-D48C8', 'Mellanox-SN2700-D48C8-Single-Pool',
                              'Mellanox-SN2700-D40C8S8',
                              'ACS-MSN3700',
                              'ACS-MSN3800',
                              'Mellanox-SN3800-C64',
                              'Mellanox-SN3800-D112C8',
                              'Mellanox-SN3800-D24C52',
                              'Mellanox-SN3800-D28C50',
                              'ACS-MSN4700'
                             ])
    @pytest.mark.parametrize('topo', ['t0', 't1'])
    def test_mellanox_buffer_migrator_for_warm_reboot(self, sku, topo):
        device_info.get_sonic_version_info = get_sonic_version_info_mlnx
        # Eventually, the config db should be migrated to the latest version
        expected_db_name = self.make_db_name_by_sku_topo_version(sku, topo, self.warm_reboot_to_version)
        input_db_name = self.make_db_name_by_sku_topo_version(sku, topo, self.warm_reboot_from_version)
        self.mellanox_buffer_migrator_warm_reboot_runner(input_db_name, input_db_name, expected_db_name, expected_db_name, True)

    def test_mellanox_buffer_migrator_negative_nondefault_for_warm_reboot(self):
        device_info.get_sonic_version_info = get_sonic_version_info_mlnx
        expected_config_db = 'non-default-config-expected'
        expected_appl_db = 'non-default-expected'
        input_config_db = 'non-default-config-input'
        input_appl_db = 'non-default-input'
        self.mellanox_buffer_migrator_warm_reboot_runner(input_config_db, input_appl_db, expected_config_db, expected_appl_db, False)

    def test_mellanox_buffer_migrator_dynamic_preserved_for_warm_reboot(self):
        """
        mlnx_flush_new_buffer_configuration is reached from the warm reboot path as well,
        verify the explicit buffer_model=dynamic is preserved there too
        """
        device_info.get_sonic_version_info = get_sonic_version_info_mlnx
        expected_config_db = 'non-default-config-dynamic-acs-expected'
        expected_appl_db = 'non-default-expected'
        input_config_db = 'non-default-config-dynamic-acs-input'
        input_appl_db = 'non-default-input'
        self.mellanox_buffer_migrator_warm_reboot_runner(input_config_db,
                                                         input_appl_db,
                                                         expected_config_db,
                                                         expected_appl_db,
                                                         is_buffer_config_default_expected=False)

    @pytest.mark.parametrize('buffer_model', ['traditional', 'dynamic'])
    @pytest.mark.parametrize('ingress_pools', ['double-pools', 'single-pool'])
    def test_mellanox_buffer_reclaiming(self, buffer_model, ingress_pools):
        device_info.get_sonic_version_info = get_sonic_version_info_mlnx
        db_before_migrate = 'reclaiming-buffer-' + buffer_model + '-' + ingress_pools + '-input'
        db_after_migrate = 'reclaiming-buffer-' + buffer_model + '-' + ingress_pools + '-expected'

        db = self.mock_dedicated_config_db(db_before_migrate)
        import db_migrator
        dbmgtr = db_migrator.DBMigrator(None)
        dbmgtr.migrate()
        expected_db = self.mock_dedicated_config_db(db_after_migrate)
        advance_version_for_expected_database(dbmgtr.configDB, expected_db.cfgdb, 'version_3_0_3')
        tables_to_verify = self.config_db_tables_to_verify
        tables_to_verify.extend(['BUFFER_QUEUE', 'BUFFER_PORT_INGRESS_PROFILE_LIST', 'BUFFER_PORT_EGRESS_PROFILE_LIST'])
        self.check_config_db(dbmgtr.configDB, expected_db.cfgdb, tables_to_verify)

    def test_mellanox_buffer_reclaiming_warm_reboot(self):
        device_info.get_sonic_version_info = get_sonic_version_info_mlnx
        input_db_name = 'reclaiming-buffer-warmreboot-input'
        expected_db_name = 'reclaiming-buffer-warmreboot-expected'
        self.mellanox_buffer_migrator_warm_reboot_runner(input_db_name, input_db_name, expected_db_name,expected_db_name, True)


class TestAutoNegMigrator(object):


    def test_port_autoneg_migrator(self):
        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(mock_db_path, 'config_db', 'port-an-input')
        import db_migrator
        dbmgtr = db_migrator.DBMigrator(None)
        dbmgtr.migrate()

        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(mock_db_path, 'config_db', 'port-an-expected')
        expected_db = Db()
        advance_version_for_expected_database(dbmgtr.configDB, expected_db.cfgdb, 'version_3_0_1')

        assert dbmgtr.configDB.get_table('PORT') == expected_db.cfgdb.get_table('PORT')
        assert dbmgtr.configDB.get_table('VERSIONS') == expected_db.cfgdb.get_table('VERSIONS')

class TestInitConfigMigrator(object):


    def test_init_config_feature_migration(self):
        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(mock_db_path, 'config_db', 'feature-input')
        import db_migrator
        dbmgtr = db_migrator.DBMigrator(None)
        dbmgtr.migrate()
        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(mock_db_path, 'config_db', 'feature-expected')
        expected_db = Db()

        resulting_table = dbmgtr.configDB.get_table('FEATURE')
        expected_table = expected_db.cfgdb.get_table('FEATURE')

        diff = DeepDiff(resulting_table, expected_table, ignore_order=True)
        assert not diff

        assert not expected_db.cfgdb.get_table('CONTAINER_FEATURE')

class TestLacpKeyMigrator(object):


    def test_lacp_key_migrator(self):
        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(mock_db_path, 'config_db', 'portchannel-input')
        import db_migrator
        dbmgtr = db_migrator.DBMigrator(None)
        dbmgtr.migrate()
        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(mock_db_path, 'config_db', 'portchannel-expected')
        expected_db = Db()
        advance_version_for_expected_database(dbmgtr.configDB, expected_db.cfgdb, 'version_3_0_2')

        assert dbmgtr.configDB.get_table('PORTCHANNEL') == expected_db.cfgdb.get_table('PORTCHANNEL')
        assert dbmgtr.configDB.get_table('VERSIONS') == expected_db.cfgdb.get_table('VERSIONS')

class TestDnsNameserverMigrator(object):


    def test_dns_nameserver_migrator(self):
        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(mock_db_path, 'config_db', 'dns-nameserver-input')
        import db_migrator
        dbmgtr = db_migrator.DBMigrator(None)
        # Set config_src_data to DNS_NAMESERVERS
        dbmgtr.config_src_data = {
            'DNS_NAMESERVER': {
                '1.1.1.1': {},
                '2001:1001:110:1001::1': {}
            }
        }
        dbmgtr.migrate()
        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(mock_db_path, 'config_db', 'dns-nameserver-expected')
        expected_db = Db()
        advance_version_for_expected_database(dbmgtr.configDB, expected_db.cfgdb, 'version_202411_02')
        resulting_keys = dbmgtr.configDB.keys(dbmgtr.configDB.CONFIG_DB, 'DNS_NAMESERVER*')
        expected_keys = expected_db.cfgdb.keys(expected_db.cfgdb.CONFIG_DB, 'DNS_NAMESERVER*')

        diff = DeepDiff(resulting_keys, expected_keys, ignore_order=True)
        assert not diff

class TestQosDBFieldValueReferenceRemoveMigrator(object):
    @classmethod
    def setup_class(cls):
        cls.config_db_tables_to_verify = ['QUEUE', 'PORT_QOS_MAP', 'BUFFER_PROFILE', 'BUFFER_PG', 'BUFFER_PORT_INGRESS_PROFILE_LIST', 'BUFFER_PORT_EGRESS_PROFILE_LIST', 'VERSIONS']
        cls.appl_db_tables_to_verify = ['BUFFER_PROFILE_TABLE:*', 'BUFFER_PG_TABLE:*', 'BUFFER_QUEUE_TABLE:*', 'BUFFER_PORT_INGRESS_PROFILE_LIST_TABLE:*', 'BUFFER_PORT_EGRESS_PROFILE_LIST_TABLE:*']


    def mock_dedicated_config_db(self, filename):
        jsonfile = os.path.join(mock_db_path, 'config_db', filename)
        dbconnector.dedicated_dbs['CONFIG_DB'] = jsonfile
        db = Db()
        return db

    def mock_dedicated_appl_db(self, filename):
        jsonfile = os.path.join(mock_db_path, 'appl_db', filename)
        dbconnector.dedicated_dbs['APPL_DB'] = jsonfile
        appl_db = SonicV2Connector(host='127.0.0.1')
        appl_db.connect(appl_db.APPL_DB)
        return appl_db

    def clear_dedicated_mock_dbs(self):
        dbconnector.dedicated_dbs['CONFIG_DB'] = None
        dbconnector.dedicated_dbs['APPL_DB'] = None

    def check_config_db(self, result, expected):
        for table in self.config_db_tables_to_verify:
            assert result.get_table(table) == expected.get_table(table)

    def check_appl_db(self, result, expected):
        for table in self.appl_db_tables_to_verify:
            keys = expected.keys(expected.APPL_DB, table)
            if keys is None:
                continue
            for key in keys:
                assert expected.get_all(expected.APPL_DB, key) == result.get_all(result.APPL_DB, key)

    def test_qos_buffer_migrator_for_cold_reboot(self):
        db_before_migrate = 'qos_tables_db_field_value_reference_format_3_0_1'
        db_after_migrate = 'qos_tables_db_field_value_reference_format_3_0_3'
        db = self.mock_dedicated_config_db(db_before_migrate)
        _ = self.mock_dedicated_appl_db(db_before_migrate)
        import db_migrator
        dbmgtr = db_migrator.DBMigrator(None)
        dbmgtr.migrate()
        expected_db = self.mock_dedicated_config_db(db_after_migrate)
        expected_appl_db = self.mock_dedicated_appl_db(db_after_migrate)
        advance_version_for_expected_database(dbmgtr.configDB, expected_db.cfgdb, 'version_3_0_3')

        self.check_config_db(dbmgtr.configDB, expected_db.cfgdb)
        self.check_appl_db(dbmgtr.appDB, expected_appl_db)
        self.clear_dedicated_mock_dbs()


class TestPfcEnableMigrator(object):


    def test_pfc_enable_migrator(self):
        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(mock_db_path, 'config_db', 'qos_map_table_input')
        import db_migrator
        dbmgtr = db_migrator.DBMigrator(None)
        dbmgtr.migrate()
        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(mock_db_path, 'config_db', 'qos_map_table_expected')
        expected_db = Db()

        resulting_table = dbmgtr.configDB.get_table('PORT_QOS_MAP')
        expected_table = expected_db.cfgdb.get_table('PORT_QOS_MAP')

        diff = DeepDiff(resulting_table, expected_table, ignore_order=True)
        assert not diff

class TestGlobalDscpToTcMapMigrator(object):


    def test_global_dscp_to_tc_map_migrator(self):
        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(mock_db_path, 'config_db', 'qos_map_table_global_input')
        import db_migrator
        dbmgtr = db_migrator.DBMigrator(None)
        dbmgtr.asic_type = "broadcom"
        dbmgtr.hwsku = "vs"
        dbmgtr.migrate()
        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(mock_db_path, 'config_db', 'qos_map_table_global_expected')
        expected_db = Db()

        resulting_table = dbmgtr.configDB.get_table('PORT_QOS_MAP')
        expected_table = expected_db.cfgdb.get_table('PORT_QOS_MAP')

        diff = DeepDiff(resulting_table, expected_table, ignore_order=True)
        assert not diff

        # Check port_qos_map|global is not generated on mellanox asic
        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(mock_db_path, 'config_db', 'qos_map_table_global_input')
        dbmgtr_mlnx = db_migrator.DBMigrator(None)
        dbmgtr_mlnx.asic_type = "mellanox"
        dbmgtr_mlnx.hwsku = "vs"
        dbmgtr_mlnx.migrate()
        resulting_table = dbmgtr_mlnx.configDB.get_table('PORT_QOS_MAP')
        assert resulting_table == {}

class TestMoveLoggerTablesInWarmUpgrade(object):


    def mock_dedicated_loglevel_db(self, filename):
        jsonfile = os.path.join(mock_db_path, 'loglevel_db', filename)
        dbconnector.dedicated_dbs['LOGLEVEL_DB'] = jsonfile
        loglevel_db = SonicV2Connector(host='127.0.0.1')
        loglevel_db.connect(loglevel_db.LOGLEVEL_DB)
        return loglevel_db

    def test_move_logger_tables_in_warm_upgrade(self):
        device_info.get_sonic_version_info = get_sonic_version_info_mlnx

        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(mock_db_path, 'config_db', 'logger_tables_input')
        dbconnector.dedicated_dbs['LOGLEVEL_DB'] = os.path.join(mock_db_path, 'loglevel_db', 'logger_tables_input')
        dbconnector.dedicated_dbs['STATE_DB'] = os.path.join(mock_db_path, 'state_db')

        import db_migrator
        dbmgtr = db_migrator.DBMigrator(None)
        dbmgtr.migrate()

        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(mock_db_path, 'config_db', 'logger_tables_expected')
        dbconnector.dedicated_dbs['LOGLEVEL_DB'] = os.path.join(mock_db_path, 'loglevel_db', 'logger_tables_expected')

        expected_db = Db()

        resulting_table = dbmgtr.configDB.get_table('LOGGER')
        expected_table = expected_db.cfgdb.get_table('LOGGER')

        diff = DeepDiff(resulting_table, expected_table, ignore_order=True)
        assert not diff

class TestFastRebootTableModification(object):


    def mock_dedicated_state_db(self):
        dbconnector.dedicated_dbs['STATE_DB'] = os.path.join(mock_db_path, 'state_db')

    def test_rename_fast_reboot_table_check_enable(self):
        device_info.get_sonic_version_info = get_sonic_version_info_mlnx
        dbconnector.dedicated_dbs['STATE_DB'] = os.path.join(mock_db_path, 'state_db', 'fast_reboot_input')
        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(mock_db_path, 'config_db', 'empty-config-input')

        import db_migrator
        dbmgtr = db_migrator.DBMigrator(None)
        dbmgtr.migrate()

        dbconnector.dedicated_dbs['STATE_DB'] = os.path.join(mock_db_path, 'state_db', 'fast_reboot_expected')
        expected_db = SonicV2Connector(host='127.0.0.1')
        expected_db.connect(expected_db.STATE_DB)

        resulting_table = dbmgtr.stateDB.get_all(dbmgtr.stateDB.STATE_DB, 'FAST_RESTART_ENABLE_TABLE|system')
        expected_table = expected_db.get_all(expected_db.STATE_DB, 'FAST_RESTART_ENABLE_TABLE|system')

        diff = DeepDiff(resulting_table, expected_table, ignore_order=True)
        assert not diff

    def test_ignore_rename_fast_reboot_table(self):
        device_info.get_sonic_version_info = get_sonic_version_info_mlnx
        dbconnector.dedicated_dbs['STATE_DB'] = os.path.join(mock_db_path, 'state_db', 'fast_reboot_upgrade_from_202205')
        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(mock_db_path, 'config_db', 'empty-config-input')

        import db_migrator
        dbmgtr = db_migrator.DBMigrator(None)
        dbmgtr.migrate()

        dbconnector.dedicated_dbs['STATE_DB'] = os.path.join(mock_db_path, 'state_db', 'fast_reboot_upgrade_from_202205')
        expected_db = SonicV2Connector(host='127.0.0.1')
        expected_db.connect(expected_db.STATE_DB)

        resulting_table = dbmgtr.stateDB.get_all(dbmgtr.stateDB.STATE_DB, 'FAST_RESTART_ENABLE_TABLE|system')
        expected_table = expected_db.get_all(expected_db.STATE_DB, 'FAST_RESTART_ENABLE_TABLE|system')

        diff = DeepDiff(resulting_table, expected_table, ignore_order=True)
        assert not diff

class TestWarmUpgrade_to_2_0_2(object):


    def test_warm_upgrade_to_2_0_2(self):
        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(mock_db_path, 'config_db', 'cross_branch_upgrade_to_version_2_0_2_input')
        import db_migrator
        dbmgtr = db_migrator.DBMigrator(None)
        dbmgtr.migrate()
        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(mock_db_path, 'config_db', 'cross_branch_upgrade_to_version_2_0_2_expected')
        expected_db = Db()

        new_tables = ["RESTAPI", "CONSOLE_SWITCH"]
        for table in new_tables:
            resulting_table = dbmgtr.configDB.get_table(table)
            expected_table = expected_db.cfgdb.get_table(table)
            if table == "RESTAPI":
                # for RESTAPI - just make sure if the new fields are added, and ignore values match
                # values are ignored as minigraph parser is expected to generate different
                # results for cert names based on the project specific config.
                diff = set(resulting_table.get("certs").keys()) != set(expected_table.get("certs").keys())
            else:
                diff = DeepDiff(resulting_table, expected_table, ignore_order=True)
            assert not diff

        target_routing_mode_result = dbmgtr.configDB.get_table("DEVICE_METADATA")['localhost']['docker_routing_config_mode']
        target_routing_mode_expected = expected_db.cfgdb.get_table("DEVICE_METADATA")['localhost']['docker_routing_config_mode']
        diff = DeepDiff(resulting_table, expected_table, ignore_order=True)
        assert target_routing_mode_result == target_routing_mode_expected,\
            "After migration: {}. Expected after migration: {}".format(
                target_routing_mode_result, target_routing_mode_expected)

    def test_warm_upgrade__without_mg_to_2_0_2(self):
        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(mock_db_path, 'config_db', 'cross_branch_upgrade_to_version_2_0_2_input')
        import db_migrator
        dbmgtr = db_migrator.DBMigrator(None)
        # set config_src_data to None to mimic the missing minigraph.xml scenario
        dbmgtr.config_src_data = None
        dbmgtr.migrate()
        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(mock_db_path, 'config_db', 'cross_branch_upgrade_without_mg_2_0_2_expected.json')
        expected_db = Db()

        new_tables = ["RESTAPI", "CONSOLE_SWITCH"]
        for table in new_tables:
            resulting_table = dbmgtr.configDB.get_table(table)
            expected_table = expected_db.cfgdb.get_table(table)
            print(resulting_table)
            diff = DeepDiff(resulting_table, expected_table, ignore_order=True)
            assert not diff

class Test_Migrate_Loopback(object):


    def test_migrate_loopback_int(self):
        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(mock_db_path, 'config_db', 'loopback_interface_migrate_from_1_0_1_input')
        dbconnector.dedicated_dbs['APPL_DB'] = os.path.join(mock_db_path, 'appl_db', 'loopback_interface_migrate_from_1_0_1_input')

        import db_migrator
        dbmgtr = db_migrator.DBMigrator(None)
        dbmgtr.migrate()
        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(mock_db_path, 'config_db', 'loopback_interface_migrate_from_1_0_1_expected')
        dbconnector.dedicated_dbs['APPL_DB'] = os.path.join(mock_db_path, 'appl_db', 'loopback_interface_migrate_from_1_0_1_expected')
        expected_db = Db()

        # verify migrated configDB
        resulting_table = dbmgtr.configDB.get_table("LOOPBACK_INTERFACE")
        expected_table = expected_db.cfgdb.get_table("LOOPBACK_INTERFACE")
        diff = DeepDiff(resulting_table, expected_table, ignore_order=True)
        assert not diff

        # verify migrated appDB
        expected_appl_db = SonicV2Connector(host='127.0.0.1')
        expected_appl_db.connect(expected_appl_db.APPL_DB)
        expected_keys = expected_appl_db.keys(expected_appl_db.APPL_DB, "INTF_TABLE:*")
        expected_keys.sort()
        resulting_keys = dbmgtr.appDB.keys(dbmgtr.appDB.APPL_DB, "INTF_TABLE:*")
        resulting_keys.sort()
        assert expected_keys == resulting_keys
        for key in expected_keys:
            resulting_keys = dbmgtr.appDB.get_all(dbmgtr.appDB.APPL_DB, key)
            expected_keys = expected_appl_db.get_all(expected_appl_db.APPL_DB, key)
            diff = DeepDiff(resulting_keys, expected_keys, ignore_order=True)
            assert not diff

class TestWarmUpgrade_T0_EdgeZoneAggregator(object):


    def test_warm_upgrade_t0_edgezone_aggregator_diff_cable_length(self):
        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(mock_db_path, 'config_db', 'sample-t0-edgezoneagg-config-input')
        import db_migrator
        dbmgtr = db_migrator.DBMigrator(None)
        dbmgtr.migrate()
        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(mock_db_path, 'config_db', 'sample-t0-edgezoneagg-config-output')
        expected_db = Db()

        resulting_table = dbmgtr.configDB.get_table('CABLE_LENGTH')
        expected_table = expected_db.cfgdb.get_table('CABLE_LENGTH')

        diff = DeepDiff(resulting_table, expected_table, ignore_order=True)
        assert not diff

    def test_warm_upgrade_t0_edgezone_aggregator_same_cable_length(self):
        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(mock_db_path, 'config_db', 'sample-t0-edgezoneagg-config-same-cable-input')
        import db_migrator
        dbmgtr = db_migrator.DBMigrator(None)
        dbmgtr.migrate()
        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(mock_db_path, 'config_db', 'sample-t0-edgezoneagg-config-same-cable-output')
        expected_db = Db()

        resulting_table = dbmgtr.configDB.get_table('CABLE_LENGTH')
        expected_table = expected_db.cfgdb.get_table('CABLE_LENGTH')

        diff = DeepDiff(resulting_table, expected_table, ignore_order=True)
        assert not diff


class TestFastUpgrade_to_4_0_3(object):
    @classmethod
    def setup_class(cls):
        cls.config_db_tables_to_verify = ['FLEX_COUNTER_TABLE']
        dbconnector.dedicated_dbs['STATE_DB'] = os.path.join(mock_db_path, 'state_db', 'fast_reboot_upgrade')


    def mock_dedicated_config_db(self, filename):
        jsonfile = os.path.join(mock_db_path, 'config_db', filename)
        dbconnector.dedicated_dbs['CONFIG_DB'] = jsonfile
        db = Db()
        return db

    def check_config_db(self, result, expected):
        for table in self.config_db_tables_to_verify:
            assert result.get_table(table) == expected.get_table(table)

    def test_fast_reboot_upgrade_to_4_0_3(self):
        db_before_migrate = 'cross_branch_upgrade_to_4_0_3_input'
        db_after_migrate = 'cross_branch_upgrade_to_4_0_3_expected'
        device_info.get_sonic_version_info = get_sonic_version_info_mlnx
        db = self.mock_dedicated_config_db(db_before_migrate)
        import db_migrator
        dbmgtr = db_migrator.DBMigrator(None)
        dbmgtr.migrate()
        expected_db = self.mock_dedicated_config_db(db_after_migrate)
        advance_version_for_expected_database(dbmgtr.configDB, expected_db.cfgdb, 'version_4_0_3')
        assert not self.check_config_db(dbmgtr.configDB, expected_db.cfgdb)
        assert dbmgtr.CURRENT_VERSION == expected_db.cfgdb.get_entry('VERSIONS', 'DATABASE')['VERSION'], '{} {}'.format(dbmgtr.CURRENT_VERSION, dbmgtr.get_version())


class TestSflowSampleDirectionMigrator(object):


    def test_sflow_migrator(self):
        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(mock_db_path, 'config_db', 'sflow_table_input')
        dbconnector.dedicated_dbs['APPL_DB'] = os.path.join(mock_db_path, 'appl_db', 'sflow_table_input')
        import db_migrator
        dbmgtr = db_migrator.DBMigrator(None)
        dbmgtr.migrate()
        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(mock_db_path, 'config_db', 'sflow_table_expected')
        dbconnector.dedicated_dbs['APPL_DB'] = os.path.join(mock_db_path, 'appl_db', 'sflow_table_expected')
        expected_db = Db()

        # verify migrated config DB
        resulting_table = dbmgtr.configDB.get_table('SFLOW')
        expected_table = expected_db.cfgdb.get_table('SFLOW')
        diff = DeepDiff(resulting_table, expected_table, ignore_order=True)
        assert not diff

        resulting_table = dbmgtr.configDB.get_table('SFLOW_SESSION')
        expected_table = expected_db.cfgdb.get_table('SFLOW_SESSION')
        diff = DeepDiff(resulting_table, expected_table, ignore_order=True)
        assert not diff

        # verify migrated appDB
        expected_appl_db = SonicV2Connector(host='127.0.0.1')
        expected_appl_db.connect(expected_appl_db.APPL_DB)


        expected_keys = expected_appl_db.keys(expected_appl_db.APPL_DB, "SFLOW_TABLE:global")
        expected_keys.sort()
        resulting_keys = dbmgtr.appDB.keys(dbmgtr.appDB.APPL_DB, "SFLOW_TABLE:global")
        resulting_keys.sort()
        for key in expected_keys:
            resulting_keys = dbmgtr.appDB.get_all(dbmgtr.appDB.APPL_DB, key)
            expected_keys = expected_appl_db.get_all(expected_appl_db.APPL_DB, key)
            diff = DeepDiff(resulting_keys, expected_keys, ignore_order=True)
            assert not diff

        expected_keys = expected_appl_db.keys(expected_appl_db.APPL_DB, "SFLOW_SESSION_TABLE:*")
        expected_keys.sort()
        resulting_keys = dbmgtr.appDB.keys(dbmgtr.appDB.APPL_DB, "SFLOW_SESSION_TABLE:*")
        resulting_keys.sort()
        assert expected_keys == resulting_keys
        for key in expected_keys:
            resulting_keys = dbmgtr.appDB.get_all(dbmgtr.appDB.APPL_DB, key)
            expected_keys = expected_appl_db.get_all(expected_appl_db.APPL_DB, key)
            diff = DeepDiff(resulting_keys, expected_keys, ignore_order=True)
            assert not diff

class TestGoldenConfig(object):
    @classmethod
    def setup_class(cls):
        os.system("cp %s %s" % (mock_db_path + '/golden_config_db.json.test', mock_db_path + '/golden_config_db.json'))


    def test_golden_config_hostname(self):
        import db_migrator
        dbmgtr = db_migrator.DBMigrator(None)
        config = dbmgtr.config_src_data
        device_metadata = config.get('DEVICE_METADATA', {})
        assert device_metadata != {}
        host = device_metadata.get('localhost', {})
        assert host != {}
        hostname = host.get('hostname', '')
        # hostname is from golden_config_db.json
        assert hostname == 'SONiC-Golden-Config'

    def test_golden_config_ns(self):
        # golden_config_db.json.test has no namespace
        import db_migrator
        dbmgtr = db_migrator.DBMigrator("asic0")
        result = json.dumps(dbmgtr.config_src_data)
        assert 'SONiC-Golden-Config' not in result

    @classmethod
    def teardown_class(cls):
        os.system("rm %s" % (mock_db_path + '/golden_config_db.json'))

class TestGoldenConfigInvalid(object):
    @classmethod
    def setup_class(cls):
        os.system("cp %s %s" % (mock_db_path + '/golden_config_db.json.invalid', mock_db_path + '/golden_config_db.json'))


    def test_golden_config_hostname(self):
        import db_migrator
        dbmgtr = db_migrator.DBMigrator(None)
        config = dbmgtr.config_src_data
        device_metadata = config.get('DEVICE_METADATA', {})
        assert device_metadata != {}
        host = device_metadata.get('localhost', {})
        assert host != {}
        hostname = host.get('hostname', '')
        # hostname is from minigraph.xml
        assert hostname == 'SONiC-Dummy'


    @classmethod
    def teardown_class(cls):
        os.system("rm %s" % (mock_db_path + '/golden_config_db.json'))


class TestMain(object):

    @mock.patch('argparse.ArgumentParser.parse_args')
    def test_init(self, mock_args):
        mock_args.return_value=argparse.Namespace(namespace=None, operation='get_version', socket=None)
        import db_migrator
        db_migrator.main()

    @mock.patch('argparse.ArgumentParser.parse_args')
    @mock.patch('swsscommon.swsscommon.SonicDBConfig.isInit', mock.MagicMock(return_value=False))
    @mock.patch('swsscommon.swsscommon.SonicDBConfig.initialize', mock.MagicMock())
    def test_init_no_namespace(self, mock_args):
        mock_args.return_value = argparse.Namespace(namespace=None, operation='version_202411_02', socket=None)
        import db_migrator
        db_migrator.main()

    @mock.patch('argparse.ArgumentParser.parse_args')
    @mock.patch('swsscommon.swsscommon.SonicDBConfig.isGlobalInit', mock.MagicMock(return_value=False))
    @mock.patch('swsscommon.swsscommon.SonicDBConfig.initializeGlobalConfig', mock.MagicMock())
    def test_init_namespace(self, mock_args):
        mock_args.return_value = argparse.Namespace(namespace="asic0", operation='version_202411_02', socket=None)
        import db_migrator
        db_migrator.main()


class TestGNMIMigrator(object):


    def test_dns_nameserver_migrator_minigraph(self):
        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(mock_db_path, 'config_db', 'gnmi-input')
        import db_migrator
        dbmgtr = db_migrator.DBMigrator(None)
        # Set config_src_data
        dbmgtr.config_src_data = {
            'GNMI': {
                'gnmi': {
                    "client_auth": "true", 
                    "log_level": "2", 
                    "port": "50052"
                }, 
                'certs': {
                    "server_key": "/etc/sonic/telemetry/streamingtelemetryserver.key", 
                    "ca_crt": "/etc/sonic/telemetry/dsmsroot.cer", 
                    "server_crt": "/etc/sonic/telemetry/streamingtelemetryserver.cer"
                }
            }
        }
        dbmgtr.migrate()
        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(mock_db_path, 'config_db', 'gnmi-minigraph-expected')
        expected_db = Db()
        advance_version_for_expected_database(dbmgtr.configDB, expected_db.cfgdb, 'version_202411_02')
        resulting_table = dbmgtr.configDB.get_table("GNMI")
        expected_table = expected_db.cfgdb.get_table("GNMI")

        diff = DeepDiff(resulting_table, expected_table, ignore_order=True)
        assert not diff

    @pytest.mark.parametrize('input_db, expected_db_name', [
        ('gnmi-input', 'gnmi-configdb-expected'),
        ('gnmi-existing-input', 'gnmi-existing-expected'),
        ('gnmi-empty-input', 'gnmi-empty-expected'),
        ('gnmi-partial-input', 'gnmi-partial-expected'),
        ('gnmi-conflict-input', 'gnmi-conflict-expected'),
        ('gnmi-certs-present-input', 'gnmi-certs-present-expected'),
    ])
    def test_telemetry_to_gnmi_migrator(self, input_db, expected_db_name):
        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(mock_db_path, 'config_db', input_db)
        import db_migrator
        dbmgtr = db_migrator.DBMigrator(None)
        dbmgtr.config_src_data = {}
        dbmgtr.migrate()
        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(mock_db_path, 'config_db', expected_db_name)
        expected_db = Db()
        resulting_table = dbmgtr.configDB.get_table("GNMI")
        expected_table = expected_db.cfgdb.get_table("GNMI")

        diff = DeepDiff(resulting_table, expected_table, ignore_order=True)
        assert not diff
        assert not dbmgtr.configDB.get_table("TELEMETRY")
        assert not dbmgtr.configDB.get_entry("FEATURE", "telemetry")

    def test_telemetry_kept_when_image_has_telemetry(self):
        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(mock_db_path, 'config_db', 'gnmi-input')
        import db_migrator
        dbmgtr = db_migrator.DBMigrator(None)
        dbmgtr.config_src_data = {}
        telemetry_before = dbmgtr.configDB.get_table("TELEMETRY")
        init_cfg = os.path.join(mock_db_path, 'init_cfg_telemetry.json')
        with mock.patch.object(db_migrator, 'INIT_CFG_FILE', init_cfg):
            dbmgtr.migrate()

        assert telemetry_before
        assert dbmgtr.configDB.get_table("TELEMETRY") == telemetry_before
        assert dbmgtr.configDB.get_entry("FEATURE", "telemetry").get("state") == "enabled"
        assert not dbmgtr.configDB.get_table("GNMI")

class TestAAAMigrator(object):


    def load_golden_config(self, dbmgtr, test_json):
        dbmgtr.config_src_data = {}

        json_path = os.path.join(mock_db_path, 'config_db', test_json + ".json")
        if os.path.exists(json_path):
            with open(json_path) as f:
                dbmgtr.config_src_data = json.load(f)
                print("test_per_command_aaa load golden config success, config_src_data: {}".format(dbmgtr.config_src_data))
        else:
            print("test_per_command_aaa load golden config failed, file {} does not exist.".format(test_json))


    @pytest.mark.parametrize('test_json', ['per_command_aaa_enable',
                                           'per_command_aaa_no_passkey',
                                           'per_command_aaa_disable',
                                           'per_command_aaa_no_change',
                                           'per_command_aaa_no_tacplus',
                                           'per_command_aaa_no_authentication'])
    def test_per_command_aaa(self, test_json):
        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(mock_db_path, 'config_db', test_json)
        import db_migrator
        dbmgtr = db_migrator.DBMigrator(None)
        self.load_golden_config(dbmgtr, test_json + '_golden')
        dbmgtr.migrate_tacplus()
        dbmgtr.migrate_aaa()
        resulting_table = dbmgtr.configDB.get_table("AAA")

        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(mock_db_path, 'config_db', test_json + '_expected')
        expected_db = Db()
        expected_table = expected_db.cfgdb.get_table("AAA")

        print("test_per_command_aaa: {}".format(test_json))
        print("test_per_command_aaa, resulting_table: {}".format(resulting_table))
        print("test_per_command_aaa, expected_table: {}".format(expected_table))

        diff = DeepDiff(resulting_table, expected_table, ignore_order=True)
        assert not diff


class TestIPinIPTunnelMigrator(object):


    def test_tunnel_migrator(self):
        dbconnector.dedicated_dbs['APPL_DB'] = os.path.join(mock_db_path, 'appl_db', 'tunnel_table_input')
        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(mock_db_path, 'config_db', 'tunnel_table_input')

        import db_migrator
        dbmgtr = db_migrator.DBMigrator(None)
        dbmgtr.migrate()

        dbconnector.dedicated_dbs['APPL_DB'] = os.path.join(mock_db_path, 'appl_db', 'tunnel_table_expected')
        expected_appl_db = SonicV2Connector(host='127.0.0.1')
        expected_appl_db.connect(expected_appl_db.APPL_DB)
        expected_keys = expected_appl_db.keys(expected_appl_db.APPL_DB, "*")
        resulting_keys = dbmgtr.appDB.keys(dbmgtr.appDB.APPL_DB, "*")
        expected_keys.sort()
        resulting_keys.sort()
        assert expected_keys == resulting_keys
        for key in expected_keys:
            resulting_keys = dbmgtr.appDB.get_all(dbmgtr.appDB.APPL_DB, key)
            expected_keys = expected_appl_db.get_all(expected_appl_db.APPL_DB, key)
            diff = DeepDiff(resulting_keys, expected_keys, ignore_order=True)
            assert not diff


class TestDhcpv4RelayMigrator(object):


    def test_check_has_sonic_dhcpv4_relay_flag_true(self):
        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(mock_db_path, 'config_db', 'dns_nameserver_expected')
        import db_migrator
        dbmgtr = db_migrator.DBMigrator(None)

        # Set the flag to True
        dbmgtr.configDB.set_entry("DEVICE_METADATA", "localhost", {
            "has_sonic_dhcpv4_relay": "True"
        })

        assert dbmgtr.check_has_sonic_dhcpv4_relay_flag() is True

    def test_check_has_sonic_dhcpv4_relay_flag_false(self):
        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(mock_db_path, 'config_db', 'dns_nameserver_expected')
        import db_migrator
        dbmgtr = db_migrator.DBMigrator(None)

        # Set the flag to False
        dbmgtr.configDB.set_entry("DEVICE_METADATA", "localhost", {
            "has_sonic_dhcpv4_relay": "False"
        })

        assert dbmgtr.check_has_sonic_dhcpv4_relay_flag() is False

    def test_check_has_sonic_dhcpv4_relay_flag_not_set(self):
        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(mock_db_path, 'config_db', 'dns_nameserver_expected')
        import db_migrator
        dbmgtr = db_migrator.DBMigrator(None)

        # Ensure flag is not set
        dbmgtr.configDB.set_entry("DEVICE_METADATA", "localhost", {})

        assert dbmgtr.check_has_sonic_dhcpv4_relay_flag() is False

    def test_migrate_dhcp_servers_to_dhcpv4_relay_success(self):
        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(mock_db_path, 'config_db', 'dns_nameserver_expected')
        import db_migrator
        dbmgtr = db_migrator.DBMigrator(None)

        # Setup initial VLAN with dhcp_servers
        dbmgtr.configDB.set_entry("VLAN", "Vlan100", {
            "vlanid": "100",
            "dhcp_servers": ["192.0.2.1", "192.0.2.2"]
        })

        # Run migration
        dbmgtr.migrate_dhcp_servers_to_dhcpv4_relay()

        # Verify DHCPV4_RELAY entry created
        relay_entry = dbmgtr.configDB.get_entry("DHCPV4_RELAY", "Vlan100")
        assert relay_entry.get("dhcpv4_servers") == ["192.0.2.1", "192.0.2.2"]

        # Verify dhcp_servers removed from VLAN
        vlan_entry = dbmgtr.configDB.get_entry("VLAN", "Vlan100")
        assert "dhcp_servers" not in vlan_entry
        assert vlan_entry.get("vlanid") == "100"

    def test_migrate_dhcp_servers_skip_if_no_dhcp_servers(self):
        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(mock_db_path, 'config_db', 'dns_nameserver_expected')
        import db_migrator
        dbmgtr = db_migrator.DBMigrator(None)

        # Setup VLAN without dhcp_servers
        dbmgtr.configDB.set_entry("VLAN", "Vlan200", {"vlanid": "200"})

        # Run migration
        dbmgtr.migrate_dhcp_servers_to_dhcpv4_relay()

        # Verify no DHCPV4_RELAY entry created
        relay_entry = dbmgtr.configDB.get_entry("DHCPV4_RELAY", "Vlan200")
        assert not relay_entry or "dhcpv4_servers" not in relay_entry

    def test_migrate_dhcp_servers_skip_if_already_migrated(self):
        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(mock_db_path, 'config_db', 'dns_nameserver_expected')
        import db_migrator
        dbmgtr = db_migrator.DBMigrator(None)

        # Setup VLAN with dhcp_servers
        dbmgtr.configDB.set_entry("VLAN", "Vlan300", {
            "vlanid": "300",
            "dhcp_servers": ["192.0.2.1"]
        })

        # Setup existing DHCPV4_RELAY entry
        dbmgtr.configDB.set_entry("DHCPV4_RELAY", "Vlan300", {
            "dhcpv4_servers": ["10.0.0.1"]
        })

        # Run migration
        dbmgtr.migrate_dhcp_servers_to_dhcpv4_relay()

        # Verify existing entry not overwritten
        relay_entry = dbmgtr.configDB.get_entry("DHCPV4_RELAY", "Vlan300")
        assert relay_entry.get("dhcpv4_servers") == ["10.0.0.1"]

        vlan_entry = dbmgtr.configDB.get_entry("VLAN", "Vlan300")
        assert "dhcp_servers" not in vlan_entry

    def test_migrate_dhcp_servers_multiple_vlans(self):
        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(mock_db_path, 'config_db', 'dns_nameserver_expected')
        import db_migrator
        dbmgtr = db_migrator.DBMigrator(None)

        # Setup multiple VLANs with dhcp_servers
        dbmgtr.configDB.set_entry("VLAN", "Vlan400", {
            "vlanid": "400",
            "dhcp_servers": ["192.0.2.10"]
        })
        dbmgtr.configDB.set_entry("VLAN", "Vlan500", {
            "vlanid": "500",
            "dhcp_servers": ["192.0.2.20"]
        })

        # Run migration
        dbmgtr.migrate_dhcp_servers_to_dhcpv4_relay()

        # Verify both VLANs migrated
        relay_entry_400 = dbmgtr.configDB.get_entry("DHCPV4_RELAY", "Vlan400")
        assert relay_entry_400.get("dhcpv4_servers") == ["192.0.2.10"]

        relay_entry_500 = dbmgtr.configDB.get_entry("DHCPV4_RELAY", "Vlan500")
        assert relay_entry_500.get("dhcpv4_servers") == ["192.0.2.20"]

        # Verify dhcp_servers removed from both VLANs
        vlan_entry_400 = dbmgtr.configDB.get_entry("VLAN", "Vlan400")
        assert "dhcp_servers" not in vlan_entry_400

        vlan_entry_500 = dbmgtr.configDB.get_entry("VLAN", "Vlan500")
        assert "dhcp_servers" not in vlan_entry_500

    @pytest.mark.parametrize("version_method,vlan_id,dhcp_server", [
        ("version_202305_01", "100", "192.0.2.1"),
        ("version_202311_01", "200", "192.0.2.2"),
        ("version_202311_02", "300", "192.0.2.3"),
        ("version_202311_03", "400", "192.0.2.4"),
        ("version_202405_01", "500", "192.0.2.5"),
        ("version_202405_02", "600", "192.0.2.6"),
        ("version_202411_01", "700", "192.0.2.7"),
        ("version_202411_02", "800", "192.0.2.8"),
        ("version_202505_01", "900", "192.0.2.9"),
    ])
    def test_version_methods_with_dhcp_migration(self, version_method, vlan_id, dhcp_server):
        """Test all version methods call dhcp migration when flag is True"""
        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(mock_db_path, 'config_db', 'dns_nameserver_expected')
        import db_migrator
        dbmgtr = db_migrator.DBMigrator(None)

        # Set flag to True and setup VLAN with dhcp_servers
        dbmgtr.configDB.set_entry("DEVICE_METADATA", "localhost", {"has_sonic_dhcpv4_relay": "True"})
        vlan_name = f"Vlan{vlan_id}"
        dbmgtr.configDB.set_entry("VLAN", vlan_name, {"vlanid": vlan_id, "dhcp_servers": [dhcp_server]})

        # Call the version method dynamically
        getattr(dbmgtr, version_method)()

        # Verify migration was executed
        relay_entry = dbmgtr.configDB.get_entry("DHCPV4_RELAY", vlan_name)
        assert relay_entry.get("dhcpv4_servers") == [dhcp_server]


class TestIPinIPTunnelEcnModeMigrator(object):


    def compare_keys(self, expected_db, resulting_db, db_name):
        expected_values = sorted(expected_db.keys(db_name, "*"))
        resulting_values = sorted(resulting_db.keys(db_name, "*"))
        assert expected_values == resulting_values
        for key in expected_values:
            expected_values = expected_db.get_all(db_name, key)
            resulting_values = resulting_db.get_all(db_name, key)
            diff = DeepDiff(resulting_values, expected_values, ignore_order=True)
            assert not diff

    def test_ipinip_tunnel_ecn_mode_migrator(self):
        dbconnector.dedicated_dbs['APPL_DB'] = os.path.join(mock_db_path, 'appl_db', 'tunnel_table_ecn_mode_input')
        dbconnector.dedicated_dbs['STATE_DB'] = os.path.join(mock_db_path, 'state_db', 'tunnel_table_ecn_mode_input')

        device_info.get_sonic_version_info = get_sonic_version_info_mlnx
        import db_migrator
        dbmgtr = db_migrator.DBMigrator(None)
        dbmgtr.migrate_ipinip_tunnel_ecn_mode_mellanox()

        dbconnector.dedicated_dbs['APPL_DB'] = os.path.join(mock_db_path, 'appl_db', 'tunnel_table_ecn_mode_expected')
        dbconnector.dedicated_dbs['STATE_DB'] = os.path.join(mock_db_path, 'state_db', 'tunnel_table_ecn_mode_expected')

        expected_appl_db = SonicV2Connector(host='127.0.0.1')
        expected_appl_db.connect(expected_appl_db.APPL_DB)
        self.compare_keys(expected_appl_db, dbmgtr.appDB, 'APPL_DB')

        expected_state_db = SonicV2Connector(host='127.0.0.1')
        expected_state_db.connect(expected_state_db.STATE_DB)
        self.compare_keys(expected_state_db, dbmgtr.stateDB, 'STATE_DB')
<<<<<<< HEAD
=======


class TestRoutePerformanceKnobsMigrator(object):
    """
    The four DEVICE_METADATA route performance knobs were removed in the
    sonic-device_metadata 2026-06-02 revision and replaced by the
    SYSTEM_DEFAULTS entries swss_zmq and async_rec.
    """

    @classmethod
    def setup_class(cls):
        cls.saved_version_info = device_info.get_sonic_version_info
        device_info.get_sonic_version_info = get_sonic_version_info_broadcom

    @classmethod
    def teardown_class(cls):
        device_info.get_sonic_version_info = cls.saved_version_info
        dbconnector.dedicated_dbs.clear()

    def setup_method(self):
        self.patchers = []

    def teardown_method(self):
        # Stop only the patches this test started, rather than every patch
        # active in the process.
        while self.patchers:
            self.patchers.pop().stop()

    def compare_tables(self, dbmgtr, expected_fixture):
        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(
            mock_db_path, 'config_db', expected_fixture)
        expected_db = Db()
        for table in ('DEVICE_METADATA', 'SYSTEM_DEFAULTS'):
            diff = DeepDiff(dbmgtr.configDB.get_table(table),
                            expected_db.cfgdb.get_table(table),
                            ignore_order=True)
            assert not diff, "{} mismatch: {}".format(table, diff)

    def patch(self, target, attribute, value):
        patcher = mock.patch.object(target, attribute, value)
        patcher.start()
        self.patchers.append(patcher)

    def migrator(self, input_fixture, quarantine=None, tmp_path=None,
                 saved_config=None):
        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(
            mock_db_path, 'config_db', input_fixture)
        import db_migrator
        if quarantine is not None or saved_config is not None:
            config_db_file = os.path.join(str(tmp_path), 'config_db.json')
            if saved_config is not None:
                with open(config_db_file, 'w') as f:
                    json.dump(saved_config, f)
            if quarantine is not None:
                with open(config_db_file + db_migrator.CONFIG_DB_QUARANTINE_SUFFIX, 'w') as f:
                    json.dump(quarantine, f)
            self.patch(db_migrator, 'CONFIG_DB_FILE', config_db_file)
        return db_migrator.DBMigrator(None)

    def test_knobs_enabled_move_to_system_defaults(self):
        dbmgtr = self.migrator('route_perf_knobs_input')
        dbmgtr.migrate_route_performance_knobs()
        self.compare_tables(dbmgtr, 'route_perf_knobs_expected')

    def test_disabled_knob_collapses_to_disabled(self):
        dbmgtr = self.migrator('route_perf_knobs_disabled_input')
        dbmgtr.migrate_route_performance_knobs()
        self.compare_tables(dbmgtr, 'route_perf_knobs_disabled_expected')

    def test_entry_in_the_saved_config_wins(self, tmp_path):
        saved = {'SYSTEM_DEFAULTS': {'swss_zmq': {'status': 'enabled'}}}
        dbmgtr = self.migrator('route_perf_knobs_operator_set_input',
                               saved_config=saved, tmp_path=tmp_path)
        dbmgtr.migrate_route_performance_knobs()
        self.compare_tables(dbmgtr, 'route_perf_knobs_operator_set_expected')

    def test_value_read_from_quarantine_file(self, tmp_path):
        # Cold upgrade boot: 'config reload' already stripped the field from
        # CONFIG_DB, so the old value only exists in the quarantine file.
        quarantine = {
            'DEVICE_METADATA': {
                'localhost': {'orch_northbond_route_zmq_enabled': 'false'}
            }
        }
        dbmgtr = self.migrator('route_perf_knobs_quarantine_input',
                               quarantine=quarantine, tmp_path=tmp_path)
        dbmgtr.migrate_route_performance_knobs()
        self.compare_tables(dbmgtr, 'route_perf_knobs_quarantine_expected')

    def test_image_default_in_configdb_does_not_block_the_migration(self, tmp_path):
        # config reload loads init_cfg before the config file, so an entry is
        # always in CONFIG_DB by the time this runs. Absent from the saved
        # config, it is only the image default and must not win.
        dbmgtr = self.migrator('route_perf_knobs_operator_set_input',
                               saved_config={}, tmp_path=tmp_path)
        dbmgtr.migrate_route_performance_knobs()
        assert dbmgtr.configDB.get_entry('SYSTEM_DEFAULTS', 'swss_zmq') == \
            {'status': 'disabled'}
        assert 'orch_northbond_route_zmq_enabled' not in \
            dbmgtr.configDB.get_entry('DEVICE_METADATA', 'localhost')

    def test_saved_value_equal_to_the_image_default_still_wins(self, tmp_path):
        # The case that decides this cannot be judged from CONFIG_DB: somebody
        # chose the value the image also defaults to. Saved, so it stands, and
        # the every-boot re-run must not keep reverting it.
        saved = {'SYSTEM_DEFAULTS': {'swss_zmq': {'status': 'enabled'}}}
        quarantine = {
            'DEVICE_METADATA': {
                'localhost': {'orch_northbond_route_zmq_enabled': 'false'}
            }
        }
        # CONFIG_DB carries the saved value, as it would after a reload.
        dbmgtr = self.migrator('route_perf_knobs_operator_set_input',
                               quarantine=quarantine, saved_config=saved,
                               tmp_path=tmp_path)
        dbmgtr.migrate_route_performance_knobs()
        dbmgtr.migrate_route_performance_knobs()
        assert dbmgtr.configDB.get_entry('SYSTEM_DEFAULTS', 'swss_zmq') == \
            {'status': 'enabled'}

    def test_northbound_only_source_migrates_on_its_own(self, tmp_path):
        # 202511 has no southbound ZMQ at all, so a config carried from there
        # has only the northbound knob and its value stands alone.
        quarantine = {
            'DEVICE_METADATA': {
                'localhost': {'orch_northbond_route_zmq_enabled': 'true'}
            }
        }
        dbmgtr = self.migrator('route_perf_knobs_quarantine_input',
                               quarantine=quarantine, tmp_path=tmp_path)
        dbmgtr.migrate_route_performance_knobs()
        assert dbmgtr.configDB.get_entry('SYSTEM_DEFAULTS', 'swss_zmq') == \
            {'status': 'enabled'}
        assert dbmgtr.configDB.get_entry('SYSTEM_DEFAULTS', 'async_rec') == {}

    def test_async_rec_read_from_quarantine_file(self, tmp_path):
        # The async fields take the same quarantine path as the ZMQ ones, and
        # carry an enabled/disabled enum rather than a boolean.
        quarantine = {
            'DEVICE_METADATA': {
                'localhost': {'async_swss_rec': 'enabled',
                              'route_state_async_publish': 'enabled'}
            }
        }
        dbmgtr = self.migrator('route_perf_knobs_quarantine_input',
                               quarantine=quarantine, tmp_path=tmp_path)
        dbmgtr.migrate_route_performance_knobs()
        assert dbmgtr.configDB.get_entry('SYSTEM_DEFAULTS', 'async_rec') == \
            {'status': 'enabled'}
        assert dbmgtr.configDB.get_entry('SYSTEM_DEFAULTS', 'swss_zmq') == {}

    def test_route_state_async_publish_does_not_feed_async_rec(self, tmp_path):
        # Nothing ever read route_state_async_publish out of CONFIG_DB, so it
        # must not be able to switch off a recorder somebody had on.
        quarantine = {
            'DEVICE_METADATA': {
                'localhost': {'async_swss_rec': 'enabled',
                              'route_state_async_publish': 'disabled'}
            }
        }
        dbmgtr = self.migrator('route_perf_knobs_quarantine_input',
                               quarantine=quarantine, tmp_path=tmp_path)
        dbmgtr.migrate_route_performance_knobs()
        assert dbmgtr.configDB.get_entry('SYSTEM_DEFAULTS', 'async_rec') == \
            {'status': 'enabled'}

    def test_no_knobs_present_is_a_noop(self):
        dbmgtr = self.migrator('route_perf_knobs_quarantine_input')
        dbmgtr.migrate_route_performance_knobs()
        assert dbmgtr.configDB.get_table('SYSTEM_DEFAULTS') == {}

    def test_version_202605_01_runs_the_migration(self):
        # A DUT upgrading from 202605 enters the chain already stamped
        # version_202605_01, so the migration has to hang off that handler
        # rather than an earlier one. The stamp does not advance.
        dbmgtr = self.migrator('route_perf_knobs_input')
        assert dbmgtr.get_version() == 'version_202605_01'
        with mock.patch.object(type(dbmgtr), 'common_migration_ops'):
            dbmgtr.migrate()
        assert dbmgtr.get_version() == 'version_202605_01'
        assert dbmgtr.configDB.get_entry('SYSTEM_DEFAULTS', 'swss_zmq') == {'status': 'enabled'}
        assert 'orch_northbond_route_zmq_enabled' not in \
            dbmgtr.configDB.get_entry('DEVICE_METADATA', 'localhost')

    def test_version_202511_01_walks_into_the_migration(self):
        # A DUT upgrading from 202511 enters the chain earlier and reaches the
        # same handler, so one hook covers both populations.
        dbmgtr = self.migrator('route_perf_knobs_input')
        dbmgtr.set_version('version_202511_01')
        with mock.patch.object(type(dbmgtr), 'common_migration_ops'):
            dbmgtr.migrate()
        assert dbmgtr.get_version() == 'version_202605_01'
        assert dbmgtr.configDB.get_entry('SYSTEM_DEFAULTS', 'swss_zmq') == {'status': 'enabled'}

    def test_migration_is_idempotent_across_boots(self):
        # version_202605_01 is terminal, so db_migrator re-runs it on every
        # boot. A second pass must not change what the first produced.
        dbmgtr = self.migrator('route_perf_knobs_input')
        with mock.patch.object(type(dbmgtr), 'common_migration_ops'):
            dbmgtr.migrate()
            dbmgtr.migrate()
        assert dbmgtr.get_version() == 'version_202605_01'
        self.compare_tables(dbmgtr, 'route_perf_knobs_expected')


class TestBgpNeighborPeerTypeAsnConflictMigrator(object):
    """
    asn and peer_type became mutually exclusive on BGP_NEIGHBOR and
    BGP_PEER_GROUP rows. A row carrying both, left over from before that
    constraint existed, has peer_type dropped so it validates going forward.
    """

    @classmethod
    def setup_class(cls):
        cls.saved_version_info = device_info.get_sonic_version_info
        device_info.get_sonic_version_info = get_sonic_version_info_broadcom

    @classmethod
    def teardown_class(cls):
        device_info.get_sonic_version_info = cls.saved_version_info
        dbconnector.dedicated_dbs.clear()

    def setup_method(self):
        self.patchers = []

    def teardown_method(self):
        while self.patchers:
            self.patchers.pop().stop()

    def compare_tables(self, dbmgtr, expected_fixture):
        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(
            mock_db_path, 'config_db', expected_fixture)
        expected_db = Db()
        for table in ('BGP_NEIGHBOR', 'BGP_PEER_GROUP'):
            diff = DeepDiff(dbmgtr.configDB.get_table(table),
                            expected_db.cfgdb.get_table(table),
                            ignore_order=True)
            assert not diff, "{} mismatch: {}".format(table, diff)

    def patch(self, target, attribute, value):
        patcher = mock.patch.object(target, attribute, value)
        patcher.start()
        self.patchers.append(patcher)

    def migrator(self, input_fixture, tmp_path=None, saved_config=None):
        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(
            mock_db_path, 'config_db', input_fixture)
        import db_migrator
        if saved_config is not None:
            config_db_file = os.path.join(str(tmp_path), 'config_db.json')
            with open(config_db_file, 'w') as f:
                json.dump(saved_config, f)
            self.patch(db_migrator, 'CONFIG_DB_FILE', config_db_file)
        return db_migrator.DBMigrator(None)

    def test_both_set_drops_peer_type_on_neighbor_and_peer_group(self):
        dbmgtr = self.migrator('bgp_neighbor_peer_type_asn_conflict_input')
        dbmgtr.migrate_bgp_neighbor_peer_type_asn_conflict()
        self.compare_tables(dbmgtr, 'bgp_neighbor_peer_type_asn_conflict_expected')

    def test_asn_only_is_a_noop(self):
        dbmgtr = self.migrator('bgp_neighbor_peer_type_asn_conflict_input')
        dbmgtr.migrate_bgp_neighbor_peer_type_asn_conflict()
        assert dbmgtr.configDB.get_entry('BGP_NEIGHBOR', ('default', '192.0.2.2')) == \
            {'asn': '65002'}

    def test_peer_type_only_is_a_noop(self):
        dbmgtr = self.migrator('bgp_neighbor_peer_type_asn_conflict_input')
        dbmgtr.migrate_bgp_neighbor_peer_type_asn_conflict()
        assert dbmgtr.configDB.get_entry('BGP_NEIGHBOR', ('default', '192.0.2.3')) == \
            {'peer_type': 'internal'}

    def test_single_key_template_row_is_skipped(self):
        # BGP_NEIGHBOR_TEMPLATE_LIST rows are keyed on neighbor alone (a
        # single-part key) and never carry peer_type in the first place;
        # the tuple-length check must not touch them regardless.
        dbmgtr = self.migrator('bgp_neighbor_peer_type_asn_conflict_input')
        dbmgtr.migrate_bgp_neighbor_peer_type_asn_conflict()
        assert dbmgtr.configDB.get_entry('BGP_NEIGHBOR', '10.0.0.1') == {'asn': '65200'}

    def test_migration_is_idempotent(self):
        dbmgtr = self.migrator('bgp_neighbor_peer_type_asn_conflict_input')
        dbmgtr.migrate_bgp_neighbor_peer_type_asn_conflict()
        dbmgtr.migrate_bgp_neighbor_peer_type_asn_conflict()
        self.compare_tables(dbmgtr, 'bgp_neighbor_peer_type_asn_conflict_expected')

    def test_saved_config_file_is_also_repaired(self, tmp_path):
        # A plain 'config reload' YANG-validates the saved config_db.json
        # before db_migrator ever runs, so a both-set row left there aborts
        # every such reload unless the file itself is fixed too.
        saved = {
            'BGP_NEIGHBOR': {
                'default|192.0.2.1': {'asn': '65001', 'peer_type': 'external'}
            }
        }
        dbmgtr = self.migrator('bgp_neighbor_peer_type_asn_conflict_input',
                               saved_config=saved, tmp_path=tmp_path)
        dbmgtr.migrate_bgp_neighbor_peer_type_asn_conflict()
        import db_migrator
        with open(db_migrator.CONFIG_DB_FILE) as f:
            file_cfg = json.load(f)
        assert file_cfg['BGP_NEIGHBOR']['default|192.0.2.1'] == {'asn': '65001'}

    def test_version_202605_01_runs_the_migration(self):
        dbmgtr = self.migrator('bgp_neighbor_peer_type_asn_conflict_input')
        assert dbmgtr.get_version() == 'version_202605_01'
        with mock.patch.object(type(dbmgtr), 'common_migration_ops'):
            dbmgtr.migrate()
        assert dbmgtr.get_version() == 'version_202605_01'
        self.compare_tables(dbmgtr, 'bgp_neighbor_peer_type_asn_conflict_expected')


class TestRouterInterfaceVlanConflictMigrator(object):
    """
    A port left both a VLAN member and a router interface loses one side.
    """

    @classmethod
    def setup_class(cls):
        os.environ['UTILITIES_UNIT_TESTING'] = "2"

    @classmethod
    def teardown_class(cls):
        os.environ['UTILITIES_UNIT_TESTING'] = "0"
        dbconnector.dedicated_dbs['CONFIG_DB'] = None

    def migrator(self):
        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(
            mock_db_path, 'config_db', 'dns_nameserver_expected')
        import db_migrator
        return db_migrator.DBMigrator(None)

    def test_membership_of_an_addressed_router_interface_is_removed(self):
        dbmgtr = self.migrator()
        dbmgtr.configDB.set_entry("PORTCHANNEL_INTERFACE", ("PortChannel0001", "10.0.0.1/31"), {"NULL": "NULL"})
        dbmgtr.configDB.set_entry("VLAN_MEMBER", ("Vlan1000", "PortChannel0001"), {"tagging_mode": "tagged"})

        dbmgtr.migrate_router_interface_vlan_conflicts()

        assert dbmgtr.configDB.get_entry("VLAN_MEMBER", ("Vlan1000", "PortChannel0001")) == {}
        assert ("PortChannel0001", "10.0.0.1/31") in dbmgtr.configDB.get_keys("PORTCHANNEL_INTERFACE")

    def test_bare_router_interface_row_of_a_vlan_member_is_removed(self):
        dbmgtr = self.migrator()
        dbmgtr.configDB.set_entry("INTERFACE", "Ethernet4", {"mpls": "enable"})
        dbmgtr.configDB.set_entry("VLAN_MEMBER", ("Vlan1000", "Ethernet4"), {"tagging_mode": "untagged"})

        dbmgtr.migrate_router_interface_vlan_conflicts()

        assert dbmgtr.configDB.get_entry("INTERFACE", "Ethernet4") == {}
        assert dbmgtr.configDB.get_entry("VLAN_MEMBER", ("Vlan1000", "Ethernet4")) == {"tagging_mode": "untagged"}

    def test_config_without_a_conflict_is_left_alone(self):
        dbmgtr = self.migrator()
        dbmgtr.configDB.set_entry("INTERFACE", "Ethernet0", {"mpls": "enable"})
        dbmgtr.configDB.set_entry("VLAN_MEMBER", ("Vlan1000", "Ethernet4"), {"tagging_mode": "untagged"})
        before = {table: dbmgtr.configDB.get_table(table)
                  for table in ("INTERFACE", "PORTCHANNEL_INTERFACE", "VLAN_MEMBER")}

        dbmgtr.migrate_router_interface_vlan_conflicts()

        assert {table: dbmgtr.configDB.get_table(table) for table in before} == before

    def test_wired_into_version_202605_01(self):
        dbmgtr = self.migrator()
        import db_migrator

        with mock.patch.object(db_migrator.DBMigrator, 'migrate_router_interface_vlan_conflicts') as mock_migrate:
            assert dbmgtr.version_202511_01() == 'version_202605_01'
            mock_migrate.assert_not_called()
            with mock.patch.object(db_migrator.DBMigrator, 'migrate_route_performance_knobs'), \
                    mock.patch.object(db_migrator.DBMigrator, 'migrate_bgp_neighbor_peer_type_asn_conflict'), \
                    mock.patch.object(db_migrator.DBMigrator, 'migrate_dangling_interface_references'), \
                    mock.patch.object(db_migrator.DBMigrator, 'migrate_remove_switchport_mode'), \
                    mock.patch.object(db_migrator.DBMigrator, 'migrate_vlan_mtu_conflicts'), \
                    mock.patch.object(db_migrator.DBMigrator, 'migrate_orphaned_stp_rows'), \
                    mock.patch.object(db_migrator.DBMigrator, 'migrate_evpn_nvo_kernel_mode'):
                dbmgtr.version_202605_01()
            mock_migrate.assert_called_once()


class TestOrphanedQueueRowMigrator(object):
    """
    QUEUE rows whose local port no longer exists are dropped; rows of other
    chassis ASICs are kept.
    """

    @classmethod
    def setup_class(cls):
        os.environ['UTILITIES_UNIT_TESTING'] = "2"

    @classmethod
    def teardown_class(cls):
        os.environ['UTILITIES_UNIT_TESTING'] = "0"
        dbconnector.dedicated_dbs['CONFIG_DB'] = None

    def migrator(self):
        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(
            mock_db_path, 'config_db', 'orphaned_queue_rows_input')
        import db_migrator
        return db_migrator.DBMigrator(None)

    def test_local_voq_rows_of_a_missing_port_are_removed(self):
        dbmgtr = self.migrator()

        dbmgtr.migrate_orphaned_queue_rows()

        assert set(dbmgtr.configDB.get_table("QUEUE")) == {
            ("lc1", "asic0", "Ethernet0", "3"),
            ("lc1", "asic1", "Ethernet216", "3"),
            ("lc2", "asic0", "Ethernet216", "3"),
        }

    def test_non_voq_rows_of_a_missing_port_are_removed(self):
        dbmgtr = self.migrator()
        dbmgtr.configDB.set_entry("QUEUE", ("Ethernet0", "0"), {"scheduler": "scheduler.0"})
        dbmgtr.configDB.set_entry("QUEUE", ("Ethernet8", "0"), {"scheduler": "scheduler.0"})
        dbmgtr.configDB.set_entry("QUEUE", ("CPU", "0-47"), {"scheduler": "scheduler.0"})
        dbmgtr.configDB.set_entry("QUEUE", ("Ethernet0,Ethernet4", "3"), {"scheduler": "scheduler.0"})

        dbmgtr.migrate_orphaned_queue_rows()

        assert dbmgtr.configDB.get_entry("QUEUE", ("Ethernet8", "0")) == {}
        assert dbmgtr.configDB.get_entry("QUEUE", ("Ethernet0", "0")) != {}
        assert dbmgtr.configDB.get_entry("QUEUE", ("CPU", "0-47")) != {}
        assert dbmgtr.configDB.get_entry("QUEUE", ("Ethernet0,Ethernet4", "3")) != {}

    def test_buffer_queue_orphans_are_removed_too(self):
        # `config reload` splits orphans out of QUEUE and BUFFER_QUEUE alike, so
        # the migrator has to cover both: a BUFFER_QUEUE orphan left behind
        # aborts YANG validation before migrate_db_to_lastest() is reached, and
        # the switch never gets the key migration at all.
        dbmgtr = self.migrator()
        profile = {"profile": "egress_lossy_profile"}
        dbmgtr.configDB.set_entry("BUFFER_QUEUE", ("Ethernet0", "0"), profile)
        dbmgtr.configDB.set_entry("BUFFER_QUEUE", ("Ethernet8", "0"), profile)
        dbmgtr.configDB.set_entry("BUFFER_QUEUE", ("lc1", "asic0", "Ethernet8", "0"), profile)

        dbmgtr.migrate_orphaned_queue_rows()

        assert dbmgtr.configDB.get_entry("BUFFER_QUEUE", ("Ethernet8", "0")) == {}
        assert dbmgtr.configDB.get_entry("BUFFER_QUEUE", ("lc1", "asic0", "Ethernet8", "0")) == {}
        assert dbmgtr.configDB.get_entry("BUFFER_QUEUE", ("Ethernet0", "0")) != {}

    def test_voq_rows_kept_when_localhost_names_no_asic(self):
        dbmgtr = self.migrator()
        dbmgtr.configDB.set_entry("DEVICE_METADATA", "localhost", {"hostname": "lc1", "switch_type": "voq"})
        before = dbmgtr.configDB.get_table("QUEUE")

        dbmgtr.migrate_orphaned_queue_rows()

        assert dbmgtr.configDB.get_table("QUEUE") == before

    def test_no_ports_at_all_is_a_noop(self):
        dbmgtr = self.migrator()
        dbmgtr.configDB.set_entry("PORT", "Ethernet0", None)
        before = dbmgtr.configDB.get_table("QUEUE")

        dbmgtr.migrate_orphaned_queue_rows()

        assert dbmgtr.configDB.get_table("QUEUE") == before

    def test_is_idempotent(self):
        dbmgtr = self.migrator()

        dbmgtr.migrate_orphaned_queue_rows()
        after_first = dbmgtr.configDB.get_table("QUEUE")
        dbmgtr.migrate_orphaned_queue_rows()

        assert dbmgtr.configDB.get_table("QUEUE") == after_first

    def test_read_failure_changes_nothing(self):
        dbmgtr = self.migrator()
        before = dbmgtr.configDB.get_table("QUEUE")

        with mock.patch.object(dbmgtr.configDB, 'get_entry', side_effect=Exception("db down")), \
                mock.patch.object(dbmgtr.configDB, 'set_entry') as set_entry:
            dbmgtr.migrate_orphaned_queue_rows()

        set_entry.assert_not_called()
        assert dbmgtr.configDB.get_table("QUEUE") == before

    def test_a_failed_delete_does_not_stop_the_others(self):
        dbmgtr = self.migrator()
        real_set_entry = dbmgtr.configDB.set_entry
        failing = ("lc1", "asic0", "Ethernet216", "3")

        def set_entry(table, key, data):
            if key == failing:
                raise Exception("write failed")
            real_set_entry(table, key, data)

        with mock.patch.object(dbmgtr.configDB, 'set_entry', side_effect=set_entry):
            dbmgtr.migrate_orphaned_queue_rows()

        queue = dbmgtr.configDB.get_table("QUEUE")
        assert failing in queue
        assert ("lc1", "asic0", "Ethernet216", "4") not in queue

    def test_wired_into_version_202605_01(self):
        # An empty CONFIG_DB, as the other wiring tests use, keeps the VOQ
        # fixture away from the system-port migrations.
        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(
            mock_db_path, 'config_db', 'dns_nameserver_expected')
        import db_migrator
        dbmgtr = db_migrator.DBMigrator(None)

        with mock.patch.object(db_migrator.DBMigrator, 'migrate_orphaned_queue_rows') as mock_migrate:
            with mock.patch.object(db_migrator.DBMigrator, 'migrate_route_performance_knobs'), \
                    mock.patch.object(db_migrator.DBMigrator, 'migrate_bgp_neighbor_peer_type_asn_conflict'), \
                    mock.patch.object(db_migrator.DBMigrator, 'migrate_dangling_interface_references'), \
                    mock.patch.object(db_migrator.DBMigrator, 'migrate_remove_switchport_mode'), \
                    mock.patch.object(db_migrator.DBMigrator, 'migrate_router_interface_vlan_conflicts'), \
                    mock.patch.object(db_migrator.DBMigrator, 'migrate_vlan_mtu_conflicts'), \
                    mock.patch.object(db_migrator.DBMigrator, 'migrate_evpn_nvo_kernel_mode'):
                dbmgtr.version_202605_01()
            mock_migrate.assert_called_once()


class TestVlanMtuConflictsMigrator(object):
    """
    A VLAN whose mtu is above one of its members' is lowered to the smallest
    member's, for CONFIG_DB that a warm upgrade brought back without reload.
    """

    @classmethod
    def setup_class(cls):
        os.environ['UTILITIES_UNIT_TESTING'] = "2"

    @classmethod
    def teardown_class(cls):
        os.environ['UTILITIES_UNIT_TESTING'] = "0"
        dbconnector.dedicated_dbs['CONFIG_DB'] = None

    def migrator(self):
        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(
            mock_db_path, 'config_db', 'dns_nameserver_expected')
        import db_migrator
        return db_migrator.DBMigrator(None)

    def test_vlan_above_a_member_is_lowered(self):
        dbmgtr = self.migrator()
        dbmgtr.configDB.set_entry("VLAN", "Vlan30", {"vlanid": "30", "mtu": "9216"})
        dbmgtr.configDB.set_entry("PORT", "Ethernet0", {"mtu": "9000"})
        dbmgtr.configDB.set_entry("VLAN_MEMBER", ("Vlan30", "Ethernet0"), {"tagging_mode": "untagged"})

        dbmgtr.migrate_vlan_mtu_conflicts()
        assert dbmgtr.configDB.get_entry("VLAN", "Vlan30") == {"vlanid": "30", "mtu": "9000"}

        # Idempotent: a second boot finds nothing to change
        with mock.patch.object(dbmgtr.configDB, 'mod_entry') as mod_entry:
            dbmgtr.migrate_vlan_mtu_conflicts()
        mod_entry.assert_not_called()

    def test_vlan_within_its_members_is_left_alone(self):
        dbmgtr = self.migrator()
        dbmgtr.configDB.set_entry("VLAN", "Vlan30", {"vlanid": "30", "mtu": "9000"})
        dbmgtr.configDB.set_entry("PORT", "Ethernet0", {"mtu": "9000"})
        dbmgtr.configDB.set_entry("VLAN_MEMBER", ("Vlan30", "Ethernet0"), {"tagging_mode": "untagged"})

        with mock.patch.object(dbmgtr.configDB, 'mod_entry') as mod_entry:
            dbmgtr.migrate_vlan_mtu_conflicts()
        mod_entry.assert_not_called()

    def test_wired_into_version_202605_01(self):
        dbmgtr = self.migrator()
        import db_migrator

        with mock.patch.object(db_migrator.DBMigrator, 'migrate_vlan_mtu_conflicts') as mock_migrate:
            with mock.patch.object(db_migrator.DBMigrator, 'migrate_route_performance_knobs'), \
                    mock.patch.object(db_migrator.DBMigrator, 'migrate_bgp_neighbor_peer_type_asn_conflict'), \
                    mock.patch.object(db_migrator.DBMigrator, 'migrate_dangling_interface_references'), \
                    mock.patch.object(db_migrator.DBMigrator, 'migrate_remove_switchport_mode'), \
                    mock.patch.object(db_migrator.DBMigrator, 'migrate_router_interface_vlan_conflicts'), \
                    mock.patch.object(db_migrator.DBMigrator, 'migrate_orphaned_stp_rows'), \
                    mock.patch.object(db_migrator.DBMigrator, 'migrate_evpn_nvo_kernel_mode'):
                dbmgtr.version_202605_01()
            mock_migrate.assert_called_once()


class TestRemoveSwitchportModeMigrator(object):
    """
    PORT and PORTCHANNEL rows carrying the mode field have it dropped.
    """

    @classmethod
    def setup_class(cls):
        os.environ['UTILITIES_UNIT_TESTING'] = "2"

    @classmethod
    def teardown_class(cls):
        os.environ['UTILITIES_UNIT_TESTING'] = "0"
        dbconnector.dedicated_dbs['CONFIG_DB'] = None

    def migrator(self):
        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(
            mock_db_path, 'config_db', 'dns_nameserver_expected')
        import db_migrator
        return db_migrator.DBMigrator(None)

    def test_mode_is_removed_and_other_fields_survive(self):
        dbmgtr = self.migrator()
        dbmgtr.configDB.set_entry("PORT", "Ethernet0", {"lanes": "0", "mode": "access"})
        dbmgtr.configDB.set_entry("PORTCHANNEL", "PortChannel0001", {"mtu": "9100", "mode": "trunk"})

        dbmgtr.migrate_remove_switchport_mode()

        port_entry = dbmgtr.configDB.get_entry("PORT", "Ethernet0")
        assert "mode" not in port_entry
        assert port_entry.get("lanes") == "0"

        po_entry = dbmgtr.configDB.get_entry("PORTCHANNEL", "PortChannel0001")
        assert "mode" not in po_entry
        assert po_entry.get("mtu") == "9100"

    def test_rows_without_mode_are_left_alone(self):
        dbmgtr = self.migrator()
        dbmgtr.configDB.set_entry("PORT", "Ethernet4", {"lanes": "4"})

        dbmgtr.migrate_remove_switchport_mode()

        assert dbmgtr.configDB.get_entry("PORT", "Ethernet4") == {"lanes": "4"}

    def test_is_idempotent(self):
        # The migration may run more than once.
        dbmgtr = self.migrator()
        dbmgtr.configDB.set_entry("PORT", "Ethernet8", {"lanes": "8", "mode": "trunk"})

        dbmgtr.migrate_remove_switchport_mode()
        first = dbmgtr.configDB.get_entry("PORT", "Ethernet8")
        dbmgtr.migrate_remove_switchport_mode()

        assert dbmgtr.configDB.get_entry("PORT", "Ethernet8") == first
        assert "mode" not in first

    def test_wired_into_version_202605_01(self):
        dbmgtr = self.migrator()
        import db_migrator

        with mock.patch.object(db_migrator.DBMigrator, 'migrate_route_performance_knobs'), \
                mock.patch.object(db_migrator.DBMigrator, 'migrate_bgp_neighbor_peer_type_asn_conflict'), \
                mock.patch.object(db_migrator.DBMigrator, 'migrate_dangling_interface_references'), \
                mock.patch.object(db_migrator.DBMigrator,
                                  'migrate_remove_switchport_mode') as mock_migrate:
            dbmgtr.version_202605_01()

        mock_migrate.assert_called_once()

    def test_unreadable_table_does_not_stop_the_other(self):
        dbmgtr = self.migrator()
        dbmgtr.configDB.set_entry("PORTCHANNEL", "PortChannel0001", {"mtu": "9100", "mode": "trunk"})
        get_table = dbmgtr.configDB.get_table

        def failing_get_table(table):
            if table == "PORT":
                raise RuntimeError("read failed")
            return get_table(table)

        with mock.patch.object(dbmgtr.configDB, 'get_table', side_effect=failing_get_table):
            dbmgtr.migrate_remove_switchport_mode()

        assert dbmgtr.configDB.get_entry("PORTCHANNEL", "PortChannel0001") == {"mtu": "9100"}

    def test_unwritable_row_does_not_stop_the_others(self):
        dbmgtr = self.migrator()
        dbmgtr.configDB.set_entry("PORT", "Ethernet0", {"lanes": "0", "mode": "access"})
        dbmgtr.configDB.set_entry("PORT", "Ethernet4", {"lanes": "4", "mode": "trunk"})
        set_entry = dbmgtr.configDB.set_entry

        def failing_set_entry(table, key, data):
            if key == "Ethernet0":
                raise RuntimeError("write failed")
            return set_entry(table, key, data)

        with mock.patch.object(dbmgtr.configDB, 'set_entry', side_effect=failing_set_entry):
            dbmgtr.migrate_remove_switchport_mode()

        assert dbmgtr.configDB.get_entry("PORT", "Ethernet0")["mode"] == "access"
        assert dbmgtr.configDB.get_entry("PORT", "Ethernet4") == {"lanes": "4"}


class TestEmptyQueueRowsMigrator(object):
    """
    QUEUE and BUFFER_QUEUE rows left with no field, in either key form,
    are dropped on upgrade, from CONFIG_DB and the saved file; rows with a field stay.
    """

    TABLES = ("QUEUE", "BUFFER_QUEUE")

    @classmethod
    def setup_class(cls):
        os.environ['UTILITIES_UNIT_TESTING'] = "2"

    @classmethod
    def teardown_class(cls):
        os.environ['UTILITIES_UNIT_TESTING'] = "0"
        dbconnector.dedicated_dbs['CONFIG_DB'] = None

    def run_version_step(self, tmp_path, chassis_state):
        """version_202605_01 on a VOQ switch whose CONFIG_DB and saved file hold, in each
        table, an empty and a non-empty row of each key form."""
        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(
            mock_db_path, 'config_db', 'dns_nameserver_expected')
        import db_migrator
        dbmgtr = db_migrator.DBMigrator(None)
        dbmgtr.configDB.mod_entry("DEVICE_METADATA", "localhost",
                                  {"hostname": "sonic", "asic_name": "Asic0", "switch_type": "voq", "switch_id": "0"})
        for table in ("PORT", "SYSTEM_PORT") + self.TABLES:
            for key in dbmgtr.configDB.get_table(table):
                dbmgtr.configDB.set_entry(table, key, None)
        for i, port in enumerate(("Ethernet0", "Ethernet4", "Ethernet8")):
            dbmgtr.configDB.set_entry("PORT", port, {"lanes": "0", "admin_status": "up"})
            dbmgtr.configDB.set_entry("SYSTEM_PORT", ("sonic", "Asic0", port),
                                      {"switch_id": "0", "system_port_id": str(i + 1), "num_voq": "8"})
        dbmgtr.stateDB.delete(dbmgtr.stateDB.STATE_DB, 'WARM_RESTART_ENABLE_TABLE|system')
        dbmgtr.stateDB.delete(dbmgtr.stateDB.STATE_DB, 'WARM_RESTART_ENABLE_TABLE|swss')

        field = {"QUEUE": {"scheduler": "scheduler.0"}, "BUFFER_QUEUE": {"profile": "q_lossy_profile"}}
        rows = {
            # bare keys: empty, and with a field
            ("Ethernet0", "3"): {}, ("Ethernet0", "4"): field,
            # hostname-keyed: empty, and with a field
            ("sonic", "Asic0", "Ethernet8", "3"): {}, ("sonic", "Asic0", "Ethernet8", "4"): field,
            # one queue in both forms: the bare row is empty, the hostname-keyed one is not
            ("Ethernet4", "5"): {}, ("sonic", "Asic0", "Ethernet4", "5"): field,
        }
        saved = {}
        for table in self.TABLES:
            for key, row in rows.items():
                dbmgtr.configDB.set_entry(table, key, row.get(table, row))
                saved.setdefault(table, {})['|'.join(key)] = row.get(table, row)
        config_db_file = tmp_path / "config_db.json"
        config_db_file.write_text(json.dumps(dict(saved, PORT={"Ethernet0": {}, "Ethernet4": {}, "Ethernet8": {}},
                                                  DEVICE_METADATA={"localhost": {"hostname": "sonic",
                                                                                 "asic_name": "Asic0"}})))

        with mock.patch.object(db_migrator, 'voq_chassis_state', return_value=chassis_state), \
                mock.patch.object(db_migrator, 'CONFIG_DB_FILE', str(config_db_file)):
            dbmgtr.version_202605_01()
        db = {table: {'|'.join(k) if isinstance(k, tuple) else k: v
                      for k, v in dbmgtr.configDB.get_table(table).items()} for table in self.TABLES}
        return db, json.loads(config_db_file.read_text())

    def test_standalone_switch(self, tmp_path):
        """The empty rows go before the rekey, so the queue in both forms keeps its field."""
        db, saved = self.run_version_step(tmp_path, 'standalone')

        for table in ("QUEUE", "BUFFER_QUEUE"):
            field = {"QUEUE": {"scheduler": "scheduler.0"}, "BUFFER_QUEUE": {"profile": "q_lossy_profile"}}[table]
            expected = {"Ethernet0|4": field, "Ethernet8|4": field, "Ethernet4|5": field}
            assert db[table] == expected, table
            assert saved[table] == expected, table

    def test_chassis_keeps_hostname_keys(self, tmp_path):
        """On a chassis nothing is rekeyed: empty rows of both forms go, the others stay as they are."""
        db, saved = self.run_version_step(tmp_path, 'chassis')

        for table in self.TABLES:
            expected = {"Ethernet0|4", "sonic|Asic0|Ethernet8|4", "sonic|Asic0|Ethernet4|5"}
            assert set(db[table]) == expected, table
            assert set(saved[table]) == expected, table
            assert all(db[table].values()) and all(saved[table].values()), table

    def migrator_with_file(self, tmp_path, text):
        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(
            mock_db_path, 'config_db', 'dns_nameserver_expected')
        import db_migrator
        dbmgtr = db_migrator.DBMigrator(None)
        config_db_file = tmp_path / "config_db.json"
        config_db_file.write_text(text)
        return db_migrator, dbmgtr, config_db_file

    def test_a_table_that_cannot_be_read_is_logged_and_the_next_is_still_cleaned(self, tmp_path):
        """QUEUE is read first; its failure must not stop BUFFER_QUEUE. An unreadable file is logged and left."""
        db_migrator, dbmgtr, config_db_file = self.migrator_with_file(tmp_path, "{")
        dbmgtr.configDB.set_entry("BUFFER_QUEUE", ("Ethernet0", "3"), {})
        real_get_table = dbmgtr.configDB.get_table

        def get_table(table):
            if table == "QUEUE":
                raise RuntimeError("boom")
            return real_get_table(table)

        with mock.patch.object(dbmgtr.configDB, 'get_table', side_effect=get_table), \
                mock.patch.object(db_migrator, 'CONFIG_DB_FILE', str(config_db_file)), \
                mock.patch.object(db_migrator, 'log') as mock_log:
            dbmgtr.migrate_empty_queue_rows()

        assert ("Ethernet0", "3") not in real_get_table("BUFFER_QUEUE")
        errors = [c[0][0] for c in mock_log.log_error.call_args_list]
        assert "Failed to read QUEUE table: boom" in errors, errors
        assert any(e.startswith("Failed to read {}".format(config_db_file)) for e in errors), errors
        assert config_db_file.read_text() == "{"

    def test_a_failed_delete_is_logged_and_the_row_stays(self, tmp_path):
        db_migrator, dbmgtr, config_db_file = self.migrator_with_file(tmp_path, "{}")
        dbmgtr.configDB.set_entry("QUEUE", ("Ethernet0", "3"), {})
        real_set_entry = dbmgtr.configDB.set_entry

        def set_entry(table, key, data):
            if data is None:
                raise RuntimeError("busy")
            return real_set_entry(table, key, data)

        with mock.patch.object(dbmgtr.configDB, 'set_entry', side_effect=set_entry), \
                mock.patch.object(db_migrator, 'CONFIG_DB_FILE', str(config_db_file)), \
                mock.patch.object(db_migrator, 'log') as mock_log:
            dbmgtr.migrate_empty_queue_rows()

        assert ("Ethernet0", "3") in dbmgtr.configDB.get_table("QUEUE")
        assert "Failed to remove QUEUE|Ethernet0|3: busy" in [c[0][0] for c in mock_log.log_error.call_args_list]
        assert not mock_log.log_warning.call_args_list

    def test_a_namespace_leaves_the_file_alone(self, tmp_path):
        """config_db.json is the host's file; an ASIC namespace cleans its own CONFIG_DB only."""
        saved = json.dumps({"QUEUE": {"Ethernet0|3": {}}})
        db_migrator, dbmgtr, config_db_file = self.migrator_with_file(tmp_path, saved)
        dbmgtr.configDB.set_entry("QUEUE", ("Ethernet0", "3"), {})
        dbmgtr.namespace = "asic0"

        with mock.patch.object(db_migrator, 'CONFIG_DB_FILE', str(config_db_file)):
            dbmgtr.migrate_empty_queue_rows()

        assert ("Ethernet0", "3") not in dbmgtr.configDB.get_table("QUEUE")
        assert config_db_file.read_text() == saved

    def test_a_failed_file_write_logs_no_removal(self, tmp_path):
        saved = json.dumps({"QUEUE": {"Ethernet0|3": {}}})
        db_migrator, dbmgtr, config_db_file = self.migrator_with_file(tmp_path, saved)

        with mock.patch.object(db_migrator, 'CONFIG_DB_FILE', str(config_db_file)), \
                mock.patch.object(db_migrator, '_write_config_db_file', return_value=False), \
                mock.patch.object(db_migrator, 'log') as mock_log:
            dbmgtr.migrate_empty_queue_rows()

        assert not mock_log.log_notice.call_args_list
        assert config_db_file.read_text() == saved


class TestOrphanedStpRowMigrator(object):
    """
    Spanning-tree rows whose interface no longer exists are dropped.
    """

    @classmethod
    def setup_class(cls):
        os.environ['UTILITIES_UNIT_TESTING'] = "2"

    @classmethod
    def teardown_class(cls):
        os.environ['UTILITIES_UNIT_TESTING'] = "0"
        dbconnector.dedicated_dbs['CONFIG_DB'] = None

    def migrator(self):
        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(
            mock_db_path, 'config_db', 'dns_nameserver_expected')
        import db_migrator
        dbmgtr = db_migrator.DBMigrator(None)
        dbmgtr.configDB.set_entry("PORT", "Ethernet0", {"lanes": "0"})
        dbmgtr.configDB.set_entry("PORTCHANNEL", "PortChannel0001", {"mtu": "9100"})
        return dbmgtr

    def test_rows_of_a_missing_interface_are_removed(self):
        dbmgtr = self.migrator()
        dbmgtr.configDB.set_entry("STP_PORT", "Ethernet8", {"enabled": "true"})
        dbmgtr.configDB.set_entry("STP_VLAN_PORT", ("Vlan100", "Ethernet8"), {"path_cost": "200"})
        dbmgtr.configDB.set_entry("STP_MST_PORT", ("0", "PortChannel0002"), {"priority": "128"})

        dbmgtr.migrate_orphaned_stp_rows()

        assert dbmgtr.configDB.get_entry("STP_PORT", "Ethernet8") == {}
        assert dbmgtr.configDB.get_entry("STP_VLAN_PORT", ("Vlan100", "Ethernet8")) == {}
        assert dbmgtr.configDB.get_entry("STP_MST_PORT", ("0", "PortChannel0002")) == {}

    def test_rows_of_existing_interfaces_are_left_alone(self):
        dbmgtr = self.migrator()
        dbmgtr.configDB.set_entry("STP_PORT", "Ethernet0", {"enabled": "true"})
        dbmgtr.configDB.set_entry("STP_PORT", "PortChannel0001", {"enabled": "true", "bpdu_guard": "true"})
        dbmgtr.configDB.set_entry("STP_VLAN_PORT", ("Vlan100", "Ethernet0"), {"path_cost": "200"})
        dbmgtr.configDB.set_entry("STP_MST_PORT", ("0", "PortChannel0001"), {"priority": "128"})
        before = {table: dbmgtr.configDB.get_table(table)
                  for table in ("STP_PORT", "STP_VLAN_PORT", "STP_MST_PORT")}

        dbmgtr.migrate_orphaned_stp_rows()

        assert {table: dbmgtr.configDB.get_table(table) for table in before} == before

    def test_no_interfaces_at_all_is_a_noop(self):
        dbmgtr = self.migrator()
        dbmgtr.configDB.set_entry("PORT", "Ethernet0", None)
        dbmgtr.configDB.set_entry("PORTCHANNEL", "PortChannel0001", None)
        for name in dbmgtr.configDB.get_table("PORT"):
            dbmgtr.configDB.set_entry("PORT", name, None)
        for name in dbmgtr.configDB.get_table("PORTCHANNEL"):
            dbmgtr.configDB.set_entry("PORTCHANNEL", name, None)
        dbmgtr.configDB.set_entry("STP_PORT", "Ethernet8", {"enabled": "true"})

        dbmgtr.migrate_orphaned_stp_rows()

        assert dbmgtr.configDB.get_entry("STP_PORT", "Ethernet8") == {"enabled": "true"}

    def test_is_idempotent(self):
        dbmgtr = self.migrator()
        dbmgtr.configDB.set_entry("STP_PORT", "Ethernet8", {"enabled": "true"})
        dbmgtr.configDB.set_entry("STP_PORT", "Ethernet0", {"enabled": "true"})

        dbmgtr.migrate_orphaned_stp_rows()
        after_first = dbmgtr.configDB.get_table("STP_PORT")
        dbmgtr.migrate_orphaned_stp_rows()

        assert dbmgtr.configDB.get_table("STP_PORT") == after_first == {"Ethernet0": {"enabled": "true"}}

    def test_unwritable_row_does_not_stop_the_others(self):
        dbmgtr = self.migrator()
        dbmgtr.configDB.set_entry("STP_PORT", "Ethernet8", {"enabled": "true"})
        dbmgtr.configDB.set_entry("STP_PORT", "Ethernet12", {"enabled": "true"})
        set_entry = dbmgtr.configDB.set_entry

        def failing_set_entry(table, key, data):
            if key == "Ethernet8":
                raise RuntimeError("write failed")
            return set_entry(table, key, data)

        with mock.patch.object(dbmgtr.configDB, 'set_entry', side_effect=failing_set_entry):
            dbmgtr.migrate_orphaned_stp_rows()

        assert dbmgtr.configDB.get_entry("STP_PORT", "Ethernet8") == {"enabled": "true"}
        assert dbmgtr.configDB.get_entry("STP_PORT", "Ethernet12") == {}

    def test_wired_into_version_202605_01(self):
        dbmgtr = self.migrator()
        import db_migrator

        with mock.patch.object(db_migrator.DBMigrator, 'migrate_orphaned_stp_rows') as mock_migrate:
            with mock.patch.object(db_migrator.DBMigrator, 'migrate_route_performance_knobs'), \
                    mock.patch.object(db_migrator.DBMigrator, 'migrate_bgp_neighbor_peer_type_asn_conflict'), \
                    mock.patch.object(db_migrator.DBMigrator, 'migrate_dangling_interface_references'), \
                    mock.patch.object(db_migrator.DBMigrator, 'migrate_remove_switchport_mode'), \
                    mock.patch.object(db_migrator.DBMigrator, 'migrate_router_interface_vlan_conflicts'), \
                    mock.patch.object(db_migrator.DBMigrator, 'migrate_vlan_mtu_conflicts'), \
                    mock.patch.object(db_migrator.DBMigrator, 'migrate_evpn_nvo_kernel_mode'):
                dbmgtr.version_202605_01()
            mock_migrate.assert_called_once()


class TestLegacyStaticRoutesMigrator(object):
    """
    A static route with its nexthops in comma-separated lists gets one
    STATIC_ROUTE_NEXTHOP row per nexthop.
    """
    ROUTE = ("default", "198.51.100.0/24")

    @classmethod
    def setup_class(cls):
        os.environ['UTILITIES_UNIT_TESTING'] = "2"

    @classmethod
    def teardown_class(cls):
        os.environ['UTILITIES_UNIT_TESTING'] = "0"
        dbconnector.dedicated_dbs['CONFIG_DB'] = None

    def migrator(self):
        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(
            mock_db_path, 'config_db', 'dns_nameserver_expected')
        import db_migrator
        dbmgtr = db_migrator.DBMigrator(None)
        dbmgtr.configDB.set_entry("STATIC_ROUTE", self.ROUTE, {
            'blackhole': 'false,false', 'distance': '0,0', 'ifname': ',',
            'nexthop': '172.30.0.10,172.30.4.97', 'nexthop-vrf': 'default,default'})
        dbmgtr.configDB.set_entry("STATIC_ROUTE", "203.0.113.0/24", {'nexthop': '172.30.0.10', 'color': '100'})
        return dbmgtr

    def test_rows_are_converted_once(self):
        dbmgtr = self.migrator()
        routes = {self.ROUTE: {'advertise': 'true'}, "203.0.113.0/24": {'advertise': 'true'}}
        nexthops = {
            self.ROUTE + ("172.30.0.10", "none"): {'blackhole': 'false', 'nexthop-vrf': 'default'},
            self.ROUTE + ("172.30.4.97", "none"): {'blackhole': 'false', 'nexthop-vrf': 'default'},
            ("203.0.113.0/24", "172.30.0.10", "none"): {'blackhole': 'false', 'color': ['00:100']}}
        for _ in range(2):
            dbmgtr.migrate_legacy_static_routes()
            assert dbmgtr.configDB.get_table("STATIC_ROUTE") == routes
            assert dbmgtr.configDB.get_table("STATIC_ROUTE_NEXTHOP") == nexthops

    @pytest.mark.parametrize('refused', ['172.30.0.10', '172.30.4.97'])
    def test_failed_nexthop_write_is_undone_and_retried(self, refused):
        dbmgtr = self.migrator()
        before = dbmgtr.configDB.get_entry("STATIC_ROUTE", self.ROUTE)
        set_entry = dbmgtr.configDB.set_entry

        def refuse_one(table, key, data):
            if table == "STATIC_ROUTE_NEXTHOP" and refused in key and data is not None:
                raise RuntimeError("write failed")
            set_entry(table, key, data)

        with mock.patch.object(dbmgtr.configDB, 'set_entry', side_effect=refuse_one):
            dbmgtr.migrate_legacy_static_routes()
        assert dbmgtr.configDB.get_entry("STATIC_ROUTE", self.ROUTE) == before
        assert not [key for key in dbmgtr.configDB.get_table("STATIC_ROUTE_NEXTHOP") if key[:2] == self.ROUTE]

        dbmgtr.migrate_legacy_static_routes()
        assert {key[2] for key in dbmgtr.configDB.get_table("STATIC_ROUTE_NEXTHOP") if key[:2] == self.ROUTE} == \
            {'172.30.0.10', '172.30.4.97'}

    def test_old_row_without_a_vrf_goes_when_the_route_was_added_again(self):
        dbmgtr = self.migrator()
        dbmgtr.configDB.set_entry("STATIC_ROUTE", self.ROUTE, {"NULL": "NULL"})
        dbmgtr.configDB.set_entry("STATIC_ROUTE_NEXTHOP", self.ROUTE + ("172.30.0.10", "none"), {"NULL": "NULL"})
        dbmgtr.configDB.set_entry("STATIC_ROUTE", self.ROUTE[1], {'nexthop': '172.30.4.97'})
        dbmgtr.migrate_legacy_static_routes()
        assert set(dbmgtr.configDB.get_table("STATIC_ROUTE")) == {self.ROUTE, "203.0.113.0/24"}
        assert set(dbmgtr.configDB.get_table("STATIC_ROUTE_NEXTHOP")) == {
            self.ROUTE + ("172.30.0.10", "none"), ("203.0.113.0/24", "172.30.0.10", "none")}

    def test_runs_before_the_dangling_interface_step(self):
        dbmgtr = self.migrator()
        calls = mock.Mock()
        names = [name for name in dir(dbmgtr) if name.startswith('migrate_')]
        with mock.patch.multiple(dbmgtr, **{name: getattr(calls, name) for name in names}):
            dbmgtr.version_202605_01()
        order = [call[0] for call in calls.mock_calls]
        assert order.index('migrate_legacy_static_routes') < order.index('migrate_dangling_interface_references')


class TestDanglingInterfaceReferencesMigrator(object):
    """
    A reference to an interface that no longer exists is repaired for each
    spec the models give a rule: static route nexthops and BFD peers are
    dropped, with a static route left without a nexthop, link-group elements
    are removed and a TACPLUS source interface is deleted.
    """

    @classmethod
    def setup_class(cls):
        os.environ['UTILITIES_UNIT_TESTING'] = "2"

    @classmethod
    def teardown_class(cls):
        os.environ['UTILITIES_UNIT_TESTING'] = "0"
        dbconnector.dedicated_dbs['CONFIG_DB'] = None

    DANGLING = [
        ("STATIC_ROUTE_NEXTHOP", ("10.0.0.0/24", "10.1.1.1", "Ethernet8")),
        ("STATIC_ROUTE_NEXTHOP", ("default", "10.0.1.0/24", "none", "PortChannel0002")),
        ("STATIC_ROUTE_NEXTHOP", ("default", "10.0.2.0/24", "none", "Vlan200")),
        ("BFD_PEER_SINGLE_HOP", ("10.1.1.2", "Ethernet12", "default", "null")),
    ]
    KEPT = [
        ("STATIC_ROUTE_NEXTHOP", ("default", "10.0.2.0/24", "10.1.1.1", "Ethernet0")),
        ("STATIC_ROUTE_NEXTHOP", ("default", "10.0.3.0/24", "10.1.1.1", "PortChannel0001")),
        ("STATIC_ROUTE_NEXTHOP", ("default", "10.0.4.0/24", "10.1.1.1", "Vlan100")),
        ("STATIC_ROUTE_NEXTHOP", ("default", "10.0.5.0/24", "10.1.1.1", "eth0")),
        ("STATIC_ROUTE_NEXTHOP", ("default", "10.0.6.0/24", "10.1.1.1", "none")),
        ("BFD_PEER_SINGLE_HOP", ("10.1.1.3", "PortChannel0001", "default", "null")),
        ("BFD_PEER_SINGLE_HOP", ("10.1.1.4", "Vlan100", "default", "null")),
    ]
    ROUTES = ["10.0.0.0/24", ("default", "10.0.1.0/24"), ("default", "10.0.2.0/24"), ("default", "10.0.3.0/24")]

    def rules(self):
        import re
        from utilities_common.dangling_interface_references import INTERFACE_REFERENCES, InterfaceRule
        specs = {(spec.table, spec.leaf): spec for spec in INTERFACE_REFERENCES}
        return {
            specs["STATIC_ROUTE_NEXTHOP", "ifname"]: InterfaceRule(
                (((re.compile("eth[0-9]+|sr[0-9]+|none"), False),),), ("PORT", "PORTCHANNEL", "VLAN"), 1),
            specs["BFD_PEER_SINGLE_HOP", "interface"]: InterfaceRule((), ("PORT", "PORTCHANNEL", "VLAN"), 1),
            specs["MONITOR_LINK_GROUP", "uplinks"]: InterfaceRule((), ("PORT", "PORTCHANNEL"), 0),
            specs["MONITOR_LINK_GROUP", "downlinks"]: InterfaceRule((), ("PORT", "PORTCHANNEL"), 0),
            specs["TACPLUS", "src_intf"]: InterfaceRule(
                (), ("PORT", "PORTCHANNEL", "VLAN", "LOOPBACK_INTERFACE", "MGMT_PORT"), 0),
        }

    def migrator(self):
        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(
            mock_db_path, 'config_db', 'dns_nameserver_expected')
        import db_migrator
        dbmgtr = db_migrator.DBMigrator(None)
        dbmgtr.load_yang_models = mock.Mock()
        dbmgtr.configDB.set_entry("PORT", "Ethernet0", {"lanes": "0"})
        dbmgtr.configDB.set_entry("PORTCHANNEL", "PortChannel0001", {"mtu": "9100"})
        dbmgtr.configDB.set_entry("VLAN", "Vlan100", {"vlanid": "100"})
        for table, key in self.DANGLING + self.KEPT:
            dbmgtr.configDB.set_entry(table, key, {"NULL": "NULL"})
        for key in self.ROUTES:
            dbmgtr.configDB.set_entry("STATIC_ROUTE", key, {"advertise": "false"})
        return dbmgtr

    def rows(self, dbmgtr):
        return {(table, key) for table in ("STATIC_ROUTE_NEXTHOP", "BFD_PEER_SINGLE_HOP")
                for key in dbmgtr.configDB.get_table(table)}

    def migrate(self, dbmgtr, rules=None):
        with mock.patch('db_migrator.interface_reference_rules',
                        return_value=self.rules() if rules is None else rules):
            dbmgtr.migrate_dangling_interface_references()

    def test_dangling_rows_and_their_orphaned_routes_are_removed(self):
        dbmgtr = self.migrator()
        with mock.patch('db_migrator.log.log_warning') as log_warning:
            self.migrate(dbmgtr)

        assert self.rows(dbmgtr) == set(self.KEPT)
        # 10.0.2.0/24 keeps its Ethernet0 nexthop, so it stays.
        assert set(dbmgtr.configDB.get_table("STATIC_ROUTE")) == {("default", "10.0.2.0/24"),
                                                                  ("default", "10.0.3.0/24")}
        log_warning.assert_any_call("STATIC_ROUTE_NEXTHOP|10.0.0.0/24|10.1.1.1|Ethernet8 dropped: "
                                    "ifname Ethernet8 is in none of PORT, PORTCHANNEL, VLAN")
        log_warning.assert_any_call("BFD_PEER_SINGLE_HOP|10.1.1.2|Ethernet12|default|null dropped: "
                                    "interface Ethernet12 is in none of PORT, PORTCHANNEL, VLAN")
        log_warning.assert_any_call("STATIC_ROUTE|default|10.0.1.0/24 dropped: its last nexthop was dropped")
        log_warning.assert_any_call("STATIC_ROUTE|10.0.0.0/24 dropped: its last nexthop was dropped")

    def test_a_leaf_list_element_and_an_optional_field_are_removed(self):
        dbmgtr = self.migrator()
        dbmgtr.configDB.set_entry("MONITOR_LINK_GROUP", "g1",
                                  {"uplinks": ["Ethernet0", "Ethernet8"], "downlinks": ["Ethernet12"],
                                   "description": "d"})
        dbmgtr.configDB.set_entry("MONITOR_LINK_GROUP", "g2", {"uplinks": ["Ethernet8"]})
        dbmgtr.configDB.set_entry("TACPLUS", "global", {"src_intf": "Ethernet8", "timeout": "5"})
        with mock.patch('db_migrator.log.log_warning') as log_warning:
            self.migrate(dbmgtr)

        assert dbmgtr.configDB.get_entry("MONITOR_LINK_GROUP", "g1") == {"uplinks": ["Ethernet0"],
                                                                         "description": "d"}
        # The model gives uplinks no min-elements, so an emptied group stays.
        assert "g2" in dbmgtr.configDB.get_keys("MONITOR_LINK_GROUP")
        assert "uplinks" not in dbmgtr.configDB.get_entry("MONITOR_LINK_GROUP", "g2")
        assert dbmgtr.configDB.get_entry("TACPLUS", "global") == {"timeout": "5"}
        log_warning.assert_any_call("MONITOR_LINK_GROUP|g1 uplinks Ethernet8 dropped: in none of PORT, PORTCHANNEL")
        log_warning.assert_any_call("MONITOR_LINK_GROUP|g2 uplinks dropped: Ethernet8 is in none of PORT, "
                                    "PORTCHANNEL, and it held nothing else")
        log_warning.assert_any_call("TACPLUS|global src_intf Ethernet8 dropped: it is in none of PORT, PORTCHANNEL, "
                                    "VLAN, LOOPBACK_INTERFACE, MGMT_PORT")

    def test_a_table_holding_str_and_tuple_keys(self):
        # get_table gives a one-part key as a str beside the tuples of longer ones.
        dbmgtr = self.migrator()
        dbmgtr.configDB.set_entry("BFD_PEER_SINGLE_HOP", "malformed", {"NULL": "NULL"})
        self.migrate(dbmgtr)

        assert self.rows(dbmgtr) == set(self.KEPT) | {("BFD_PEER_SINGLE_HOP", "malformed")}

    def bgp_rules(self):
        import re
        from utilities_common.dangling_interface_references import INTERFACE_REFERENCES, InterfaceRule, ScopedTarget
        specs = {(spec.table, spec.leaf): spec for spec in INTERFACE_REFERENCES}
        return {specs["BGP_NEIGHBOR", "neighbor"]: InterfaceRule(
                    (((re.compile(r"[0-9.]+"), False),),), ("PORT", "PORTCHANNEL", "VLAN"), 1),
                specs["BGP_NEIGHBOR_AF", "neighbor"]: InterfaceRule(
                    (), (ScopedTarget("BGP_NEIGHBOR", 2, 0, 1, 0, "vrf_name"),), 1)}

    def bgp_migrator(self):
        dbmgtr = self.migrator()
        for key in (("default", "Vlan100"), ("default", "Vlan200")):
            dbmgtr.configDB.set_entry("BGP_NEIGHBOR", key, {"asn": "65001"})
            dbmgtr.configDB.set_entry("BGP_NEIGHBOR_AF", key + ("ipv4_unicast",), {"admin_status": "up"})
        return dbmgtr

    def test_a_bgp_neighbor_drops_with_its_address_families(self):
        dbmgtr = self.bgp_migrator()
        # get_table gives the one-part key as a str beside the tuples.
        dbmgtr.configDB.set_entry("BGP_NEIGHBOR", "10.0.0.1", {"asn": "65002"})
        with mock.patch('db_migrator.log.log_warning') as log_warning:
            self.migrate(dbmgtr, rules=self.bgp_rules())

        assert set(dbmgtr.configDB.get_table("BGP_NEIGHBOR")) == {("default", "Vlan100"), "10.0.0.1"}
        assert set(dbmgtr.configDB.get_table("BGP_NEIGHBOR_AF")) == {("default", "Vlan100", "ipv4_unicast")}
        log_warning.assert_any_call("BGP_NEIGHBOR|default|Vlan200 dropped: neighbor Vlan200 is in none of PORT, "
                                    "PORTCHANNEL, VLAN")
        log_warning.assert_any_call("BGP_NEIGHBOR_AF|default|Vlan200|ipv4_unicast dropped: neighbor Vlan200 is in "
                                    "none of BGP_NEIGHBOR of the same vrf_name")

    def test_an_address_family_of_another_vrfs_neighbor_drops(self):
        dbmgtr = self.bgp_migrator()
        dbmgtr.configDB.set_entry("BGP_NEIGHBOR_AF", ("Vrf1", "Vlan100", "ipv4_unicast"), {"admin_status": "up"})
        self.migrate(dbmgtr, rules=self.bgp_rules())

        assert ("Vrf1", "Vlan100", "ipv4_unicast") not in dbmgtr.configDB.get_table("BGP_NEIGHBOR_AF")
        assert ("default", "Vlan100", "ipv4_unicast") in dbmgtr.configDB.get_table("BGP_NEIGHBOR_AF")

    def test_the_address_families_of_a_neighbor_that_cannot_be_dropped_stay(self):
        dbmgtr = self.bgp_migrator()
        set_entry = dbmgtr.configDB.set_entry

        def failing_set_entry(table, key, data):
            if (table, key) == ("BGP_NEIGHBOR", ("default", "Vlan200")):
                raise RuntimeError("write failed")
            return set_entry(table, key, data)

        with mock.patch.object(dbmgtr.configDB, 'set_entry', side_effect=failing_set_entry):
            self.migrate(dbmgtr, rules=self.bgp_rules())

        assert ("default", "Vlan200") in dbmgtr.configDB.get_table("BGP_NEIGHBOR")
        assert ("default", "Vlan200", "ipv4_unicast") in dbmgtr.configDB.get_table("BGP_NEIGHBOR_AF")

    def test_an_empty_port_table_keeps_port_references(self):
        dbmgtr = self.migrator()
        dbmgtr.configDB.set_entry("PORT", "Ethernet0", None)
        dbmgtr.configDB.set_entry("LOOPBACK_INTERFACE", "Loopback0", {"NULL": "NULL"})
        with mock.patch('db_migrator.log.log_warning') as log_warning:
            self.migrate(dbmgtr)

        assert self.rows(dbmgtr) == set(self.DANGLING + self.KEPT)
        log_warning.assert_any_call("No rows in PORT, so the references that may name a port are left alone")

    def test_rows_are_kept_when_the_models_reference_no_table(self):
        dbmgtr = self.migrator()
        self.migrate(dbmgtr, rules={})

        assert self.rows(dbmgtr) == set(self.DANGLING + self.KEPT)
        assert set(dbmgtr.configDB.get_table("STATIC_ROUTE")) == set(self.ROUTES)

    def test_only_the_table_with_a_rule_is_touched(self):
        dbmgtr = self.migrator()
        self.migrate(dbmgtr, rules={spec: rule for spec, rule in self.rules().items()
                                    if spec.table == "BFD_PEER_SINGLE_HOP"})

        assert self.rows(dbmgtr) == set(self.KEPT + self.DANGLING[:3])
        assert set(dbmgtr.configDB.get_table("STATIC_ROUTE")) == set(self.ROUTES)

    def test_no_rows_loads_no_models(self):
        dbmgtr = self.migrator()
        for table, key in self.DANGLING + self.KEPT:
            dbmgtr.configDB.set_entry(table, key, None)

        dbmgtr.migrate_dangling_interface_references()

        dbmgtr.load_yang_models.assert_not_called()

    def test_every_interface_existing_loads_no_models(self):
        dbmgtr = self.migrator()
        for table, key in self.DANGLING:
            dbmgtr.configDB.set_entry(table, key, None)

        dbmgtr.migrate_dangling_interface_references()

        dbmgtr.load_yang_models.assert_not_called()
        assert self.rows(dbmgtr) == set(self.KEPT)

    def test_no_interfaces_at_all_is_a_noop(self):
        dbmgtr = self.migrator()
        for table in ("PORT", "PORTCHANNEL", "VLAN"):
            for name in dbmgtr.configDB.get_table(table):
                dbmgtr.configDB.set_entry(table, name, None)

        with mock.patch.object(dbmgtr.configDB, 'set_entry') as mock_set:
            self.migrate(dbmgtr)

        mock_set.assert_not_called()

    def test_is_idempotent(self):
        dbmgtr = self.migrator()
        self.migrate(dbmgtr)
        with mock.patch.object(dbmgtr.configDB, 'set_entry') as mock_set:
            self.migrate(dbmgtr)

        mock_set.assert_not_called()
        assert self.rows(dbmgtr) == set(self.KEPT)

    def test_unwritable_row_does_not_stop_the_others(self):
        dbmgtr = self.migrator()
        set_entry = dbmgtr.configDB.set_entry

        def failing_set_entry(table, key, data):
            if key == ("10.0.0.0/24", "10.1.1.1", "Ethernet8"):
                raise RuntimeError("write failed")
            return set_entry(table, key, data)

        with mock.patch.object(dbmgtr.configDB, 'set_entry', side_effect=failing_set_entry):
            self.migrate(dbmgtr)

        assert self.rows(dbmgtr) == set(self.KEPT + self.DANGLING[:1])
        # Its nexthop is still there, so the route stays.
        assert "10.0.0.0/24" in dbmgtr.configDB.get_table("STATIC_ROUTE")
        assert ("default", "10.0.1.0/24") not in dbmgtr.configDB.get_table("STATIC_ROUTE")

    def test_unloadable_models_drop_nothing(self):
        dbmgtr = self.migrator()
        dbmgtr.load_yang_models.return_value = None
        dbmgtr.migrate_dangling_interface_references()

        assert self.rows(dbmgtr) == set(self.DANGLING + self.KEPT)

    def test_unreadable_models_change_nothing_and_the_migration_goes_on(self):
        dbmgtr = self.migrator()
        others = [name for name in dir(dbmgtr)
                  if name.startswith('migrate_') and name != 'migrate_dangling_interface_references']
        with contextlib.ExitStack() as stack:
            for name in others:
                stack.enter_context(mock.patch.object(dbmgtr, name))
            common_ops = stack.enter_context(mock.patch.object(dbmgtr, 'common_migration_ops'))
            stack.enter_context(mock.patch.object(dbmgtr, 'get_version', return_value='version_202605_01'))
            log_error = stack.enter_context(mock.patch('db_migrator.log.log_error'))
            stack.enter_context(mock.patch('db_migrator.interface_reference_rules',
                                           side_effect=AttributeError("no union_member_types")))
            dbmgtr.migrate()

        assert self.rows(dbmgtr) == set(self.DANGLING + self.KEPT)
        log_error.assert_called_once_with(
            "Could not derive interface reference rules from the YANG models: no union_member_types. "
            "References left unchanged")
        common_ops.assert_called_once_with()

    def test_wired_into_version_202605_01(self):
        dbmgtr = self.migrator()
        # Stub every migration, so ones added to the handler later cannot fail this test.
        with contextlib.ExitStack() as stack:
            stubs = {name: stack.enter_context(mock.patch.object(dbmgtr, name))
                     for name in dir(dbmgtr) if name.startswith('migrate_')}
            assert dbmgtr.version_202605_01() is None
        stubs['migrate_dangling_interface_references'].assert_called_once_with()


class TestExtraSystemPortsMigrator(object):
    """
    The HWSKU's extra system ports (e.g. the DNX Eventor) are added to a
    carried-over SYSTEM_PORT table that lacks them.
    """

    EXTRA_INI = (
        "# name      speed    index   core_id   core_port_id   num_voq\n"
        "Eventor0    100000   554     0         223            8\n"
    )
    EVENTOR_ROW = {
        "switch_id": "0", "speed": "100000", "core_index": "0",
        "core_port_index": "223", "num_voq": "8", "system_port_id": "554",
    }

    @classmethod
    def setup_class(cls):
        os.environ['UTILITIES_UNIT_TESTING'] = "2"

    @classmethod
    def teardown_class(cls):
        os.environ['UTILITIES_UNIT_TESTING'] = "0"
        dbconnector.dedicated_dbs['CONFIG_DB'] = None

    def migrator(self, switch_type="voq"):
        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(
            mock_db_path, 'config_db', 'dns_nameserver_expected')
        import db_migrator
        dbmgtr = db_migrator.DBMigrator(None)
        dbmgtr.configDB.mod_entry("DEVICE_METADATA", "localhost",
                                  {"hostname": "sonic", "asic_name": "Asic0", "switch_type": switch_type})
        for key in dbmgtr.configDB.get_table("SYSTEM_PORT"):
            dbmgtr.configDB.set_entry("SYSTEM_PORT", key, None)
        dbmgtr.configDB.set_entry("SYSTEM_PORT", ("sonic", "Asic0", "Cpu0"), {
            "switch_id": "0", "speed": "10000", "core_index": "0",
            "core_port_index": "0", "num_voq": "8", "system_port_id": "0"})
        dbmgtr.configDB.set_entry("SYSTEM_PORT", ("sonic", "Asic0", "Ethernet0"), {
            "switch_id": "0", "speed": "400000", "core_index": "0",
            "core_port_index": "1", "num_voq": "8", "system_port_id": "1"})
        return dbmgtr

    @contextlib.contextmanager
    def hwsku_dir(self, tmp_path, extra=EXTRA_INI):
        port_config = tmp_path / "port_config.ini"
        port_config.write_text("# name lanes alias index speed\nEthernet0 0,1,2,3 Eth0 1 400000\n")
        if extra is not None:
            (tmp_path / "extra_system_ports.ini").write_text(extra)
        with mock.patch.object(device_info, 'get_path_to_system_port_config_file',
                               return_value=str(port_config)) as mock_path:
            yield mock_path

    def test_missing_extra_port_is_added(self, tmp_path):
        dbmgtr = self.migrator()

        with self.hwsku_dir(tmp_path):
            dbmgtr.migrate_extra_system_ports()

        assert dbmgtr.configDB.get_entry("SYSTEM_PORT", ("sonic", "Asic0", "Eventor0")) == self.EVENTOR_ROW
        assert len(dbmgtr.configDB.get_table("SYSTEM_PORT")) == 3

    def test_is_idempotent(self, tmp_path):
        dbmgtr = self.migrator()

        with self.hwsku_dir(tmp_path):
            dbmgtr.migrate_extra_system_ports()
            after_first = dbmgtr.configDB.get_table("SYSTEM_PORT")
            dbmgtr.migrate_extra_system_ports()

        assert dbmgtr.configDB.get_table("SYSTEM_PORT") == after_first

    def test_existing_row_is_left_alone(self, tmp_path):
        dbmgtr = self.migrator()
        mine = dict(self.EVENTOR_ROW, speed="50000")
        dbmgtr.configDB.set_entry("SYSTEM_PORT", ("sonic", "Asic0", "Eventor0"), mine)

        with self.hwsku_dir(tmp_path):
            dbmgtr.migrate_extra_system_ports()

        assert dbmgtr.configDB.get_entry("SYSTEM_PORT", ("sonic", "Asic0", "Eventor0")) == mine

    def test_system_port_id_in_use_is_not_added(self, tmp_path):
        dbmgtr = self.migrator()
        dbmgtr.configDB.set_entry("SYSTEM_PORT", ("lc2", "Asic0", "Ethernet8"), {
            "switch_id": "2", "speed": "400000", "core_index": "0",
            "core_port_index": "2", "num_voq": "8", "system_port_id": "554"})

        with self.hwsku_dir(tmp_path):
            dbmgtr.migrate_extra_system_ports()

        assert dbmgtr.configDB.get_entry("SYSTEM_PORT", ("sonic", "Asic0", "Eventor0")) == {}

    def test_row_under_an_earlier_hostname_is_not_duplicated(self, tmp_path):
        dbmgtr = self.migrator()
        stale = dict(self.EVENTOR_ROW, system_port_id="66")
        dbmgtr.configDB.set_entry("SYSTEM_PORT", ("oldhost", "Asic0", "Eventor0"), stale)

        with self.hwsku_dir(tmp_path):
            dbmgtr.migrate_extra_system_ports()

        assert dbmgtr.configDB.get_entry("SYSTEM_PORT", ("sonic", "Asic0", "Eventor0")) == {}

    def test_rows_are_written_to_the_saved_config(self, tmp_path):
        import db_migrator
        dbmgtr = self.migrator()
        dbmgtr.configDB.set_entry("SYSTEM_PORT", ("sonic", "Asic0", "Eventor0"), self.EVENTOR_ROW)
        eventor1 = dict(self.EVENTOR_ROW, core_index="4", system_port_id="555")
        cpu0 = {"switch_id": "0", "core_index": "0", "core_port_index": "0"}
        config_db_file = tmp_path / "config_db.json"
        config_db_file.write_text(json.dumps({"SYSTEM_PORT": {"sonic|Asic0|Cpu0": cpu0}}))

        with self.hwsku_dir(tmp_path, extra=self.EXTRA_INI + "Eventor1 100000 555 4 223 8\n"), \
                mock.patch.object(db_migrator, 'CONFIG_DB_FILE', str(config_db_file)):
            dbmgtr.migrate_extra_system_ports()
            first = config_db_file.read_text()
            dbmgtr.migrate_extra_system_ports()

        assert json.loads(first)["SYSTEM_PORT"] == {"sonic|Asic0|Cpu0": cpu0,
                                                    "sonic|Asic0|Eventor0": self.EVENTOR_ROW,
                                                    "sonic|Asic0|Eventor1": eventor1}
        assert config_db_file.read_text() == first

    def test_keyed_to_this_host_on_a_chassis(self, tmp_path):
        dbmgtr = self.migrator()
        dbmgtr.configDB.set_entry("SYSTEM_PORT", ("lc2", "Asic0", "Ethernet0"), {
            "switch_id": "2", "speed": "400000", "core_index": "0",
            "core_port_index": "1", "num_voq": "8", "system_port_id": "1001"})
        dbmgtr.configDB.set_entry("SYSTEM_PORT", ("sonic", "Asic0", "Cpu0"), {
            "switch_id": "4", "speed": "10000", "core_index": "0",
            "core_port_index": "0", "num_voq": "8", "system_port_id": "0"})
        dbmgtr.configDB.mod_entry("SYSTEM_PORT", ("sonic", "Asic0", "Ethernet0"), {"switch_id": "4"})

        with self.hwsku_dir(tmp_path):
            dbmgtr.migrate_extra_system_ports()

        assert dbmgtr.configDB.get_entry("SYSTEM_PORT", ("sonic", "Asic0", "Eventor0")) == \
            dict(self.EVENTOR_ROW, switch_id="4")
        assert dbmgtr.configDB.get_entry("SYSTEM_PORT", ("lc2", "Asic0", "Eventor0")) == {}

    def test_bare_keys_on_a_standalone_switch(self, tmp_path):
        """A standalone VOQ switch keys SYSTEM_PORT by interface name, and so does the row added here."""
        dbmgtr = self.migrator()
        for key in list(dbmgtr.configDB.get_table("SYSTEM_PORT")):
            dbmgtr.configDB.set_entry("SYSTEM_PORT", key, None)
        dbmgtr.configDB.set_entry("SYSTEM_PORT", "Cpu0", {
            "switch_id": "0", "speed": "10000", "core_index": "0",
            "core_port_index": "0", "num_voq": "8", "system_port_id": "0"})
        dbmgtr.configDB.set_entry("SYSTEM_PORT", "Ethernet0", {
            "switch_id": "0", "speed": "400000", "core_index": "0",
            "core_port_index": "1", "num_voq": "8", "system_port_id": "1"})

        with self.hwsku_dir(tmp_path):
            dbmgtr.migrate_extra_system_ports()

        assert dbmgtr.configDB.get_entry("SYSTEM_PORT", "Eventor0") == self.EVENTOR_ROW
        assert set(dbmgtr.configDB.get_table("SYSTEM_PORT")) == {"Cpu0", "Ethernet0", "Eventor0"}

    def test_no_extra_system_ports_file_is_a_noop(self, tmp_path):
        dbmgtr = self.migrator()
        before = dbmgtr.configDB.get_table("SYSTEM_PORT")

        with self.hwsku_dir(tmp_path, extra=None):
            dbmgtr.migrate_extra_system_ports()

        assert dbmgtr.configDB.get_table("SYSTEM_PORT") == before

    def test_not_a_voq_switch_is_a_noop(self, tmp_path):
        dbmgtr = self.migrator(switch_type="switch")
        before = dbmgtr.configDB.get_table("SYSTEM_PORT")

        with self.hwsku_dir(tmp_path):
            dbmgtr.migrate_extra_system_ports()

        assert dbmgtr.configDB.get_table("SYSTEM_PORT") == before

    def test_no_local_system_ports_is_a_noop(self, tmp_path):
        dbmgtr = self.migrator()
        dbmgtr.configDB.mod_entry("DEVICE_METADATA", "localhost", {"hostname": "other"})
        before = dbmgtr.configDB.get_table("SYSTEM_PORT")

        with self.hwsku_dir(tmp_path):
            dbmgtr.migrate_extra_system_ports()

        assert dbmgtr.configDB.get_table("SYSTEM_PORT") == before

    def test_existing_config_gets_eventor_and_keeps_its_rows(self, tmp_path):
        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(mock_db_path, 'config_db', 'system-port-eventor-input')
        import db_migrator
        with mock.patch.object(device_info, 'get_sonic_version_info', get_sonic_version_info_broadcom):
            dbmgtr = db_migrator.DBMigrator(None)
        eventor = {'core_index': '0', 'core_port_index': '230', 'num_voq': '8',
                   'speed': '10000', 'switch_id': '0', 'system_port_id': '330'}
        cpu = {'core_index': '9', 'core_port_index': '9', 'num_voq': '8',
               'speed': '10000', 'switch_id': '0', 'system_port_id': '9'}
        extra = {'humm170|Asic0|Eventor0': eventor, 'humm170|Asic0|Cpu0': cpu}

        with self.hwsku_dir(tmp_path, extra=None) as mock_path, \
                mock.patch.object(db_migrator, 'get_extra_system_ports', return_value=extra) as m:
            dbmgtr.migrate_extra_system_ports()

        # The fixture is keyed hostname|asic|ifname, so the migrator reads it as a chassis
        m.assert_called_once_with(dbmgtr.hwsku, 'humm170', 'Asic0', '0', mock_path.return_value)
        assert dbmgtr.configDB.get_entry('SYSTEM_PORT', ('humm170', 'Asic0', 'Eventor0')) == eventor
        # An existing row is never overwritten.
        assert dbmgtr.configDB.get_entry('SYSTEM_PORT', ('humm170', 'Asic0', 'Cpu0'))['system_port_id'] == '0'

    def test_single_asic_looks_up_the_hwsku_port_config(self, tmp_path):
        dbmgtr = self.migrator()

        with self.hwsku_dir(tmp_path) as mock_path:
            dbmgtr.migrate_extra_system_ports()

        mock_path.assert_called_once_with(dbmgtr.hwsku, None)

    def test_asic_namespace_looks_up_that_asics_port_config(self, tmp_path):
        dbmgtr = self.migrator()
        dbmgtr.namespace = 'asic0'

        with self.hwsku_dir(tmp_path) as mock_path:
            dbmgtr.migrate_extra_system_ports()

        mock_path.assert_called_once_with(dbmgtr.hwsku, '0')
        assert dbmgtr.configDB.get_entry("SYSTEM_PORT", ("sonic", "Asic0", "Eventor0")) == self.EVENTOR_ROW

    def test_wired_into_version_202605_01(self):
        dbmgtr = self.migrator()
        import db_migrator

        with mock.patch.object(db_migrator.DBMigrator, 'migrate_extra_system_ports') as mock_migrate:
            with mock.patch.object(db_migrator.DBMigrator, 'migrate_route_performance_knobs'), \
                    mock.patch.object(db_migrator.DBMigrator, 'migrate_bgp_neighbor_peer_type_asn_conflict'), \
                    mock.patch.object(db_migrator.DBMigrator, 'migrate_dangling_interface_references'), \
                    mock.patch.object(db_migrator.DBMigrator, 'migrate_remove_switchport_mode'), \
                    mock.patch.object(db_migrator.DBMigrator, 'migrate_router_interface_vlan_conflicts'), \
                    mock.patch.object(db_migrator.DBMigrator, 'migrate_vlan_mtu_conflicts'), \
                    mock.patch.object(db_migrator.DBMigrator, 'migrate_orphaned_stp_rows'), \
                    mock.patch.object(db_migrator.DBMigrator, 'migrate_evpn_nvo_kernel_mode'):
                dbmgtr.version_202605_01()
            mock_migrate.assert_called_once()


class TestMissingRecyclePortsMigrator(object):
    """
    A recycle port the HWSKU has and the carried-over config lacks gets its
    PORT, SYSTEM_PORT and, when routed, INTERFACE rows.

    The HWSKU directory is laid out as on NH-5010 main: platform.json with
    port_config_fallback lists only the breakout port, and port_config.ini
    supplies the rest, the recycle ports among them. device_info resolves the
    path for real.
    """

    SKU = "TEST-SKU"
    PORT_CONFIG = (
        "# name          lanes    alias     index   role   speed    asic_port_name   core_id   core_port_id   num_voq   fec   subport\n"
        "Ethernet0       0,1      etp1      1       Ext    400000   Eth0             0         1              8         rs    0\n"
        "Ethernet8       8,9      etp2      2       Ext    400000   Eth8             0         2              8         rs    0\n"
        "Ethernet-Rec0   621      Recirc0   67      Rec    400000   Rcy0             0         221            8         none  0\n"
        "Ethernet-Rec1   622      Recirc1   68      Rec    400000   Rcy1             4         222            8         none  0\n"
    )
    PLATFORM_JSON = {
        "port_config_fallback": True,
        "interfaces": {"Ethernet0": {
            "index": "1,1", "lanes": "0,1", "asic_port_name": "Eth0,Eth1", "core_id": "0,0",
            "core_port_id": "1,1", "breakout_modes": {"1x400G": ["etp1"]}}},
    }
    HWSKU_JSON = {"interfaces": {"Ethernet0": {"default_brkout_mode": "1x400G", "fec": "rs", "num_voq": "8"}}}
    REC1_PORT = {
        "lanes": "622", "alias": "Recirc1", "index": "68", "role": "Rec", "speed": "400000",
        "asic_port_name": "Rcy1", "core_id": "4", "core_port_id": "222", "num_voq": "8",
        "fec": "none", "subport": "0", "admin_status": "up", "mtu": "9100",
    }
    REC1_SYSTEM_PORT = {
        "switch_id": "0", "speed": "400000", "core_index": "4", "core_port_index": "222",
        "num_voq": "8", "system_port_id": "68",
    }
    TABLES = ("PORT", "SYSTEM_PORT", "INTERFACE")

    @classmethod
    def setup_class(cls):
        os.environ['UTILITIES_UNIT_TESTING'] = "2"

    @classmethod
    def teardown_class(cls):
        os.environ['UTILITIES_UNIT_TESTING'] = "0"
        dbconnector.dedicated_dbs['CONFIG_DB'] = None

    @pytest.fixture(autouse=True)
    def standalone_switch(self):
        import db_migrator
        with mock.patch.object(db_migrator, 'voq_chassis_state', return_value='standalone'), \
                mock.patch('utilities_common.voq.is_voq_chassis', return_value=False):
            yield

    def migrator(self, switch_type="voq", routed=True, prefixed=False):
        """A GA-shaped config: Ethernet0 and Ethernet-Rec0, no Ethernet-Rec1, no Ethernet8."""
        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(
            mock_db_path, 'config_db', 'dns_nameserver_expected')
        import db_migrator
        dbmgtr = db_migrator.DBMigrator(None)
        dbmgtr.hwsku = self.SKU
        db = dbmgtr.configDB
        db.mod_entry("DEVICE_METADATA", "localhost",
                     {"hostname": "sonic", "asic_name": "Asic0", "switch_type": switch_type, "switch_id": "0"})
        for table in self.TABLES:
            for key in db.get_keys(table):
                db.set_entry(table, key, None)
        db.set_entry("PORT", "Ethernet0", {"lanes": "0,1", "alias": "etp1", "index": "1",
                                           "role": "Ext", "speed": "400000"})
        db.set_entry("PORT", "Ethernet-Rec0", {"lanes": "621", "alias": "Recirc0", "index": "67",
                                               "role": "Rec", "speed": "400000", "admin_status": "up"})
        if routed:
            db.set_entry("INTERFACE", "Ethernet-Rec0", {})
        for name, core, core_port, port_id in (("Cpu0", "0", "0", "0"), ("Ethernet0", "0", "1", "1"),
                                               ("Ethernet-Rec0", "0", "221", "67")):
            key = ("sonic", "Asic0", name) if prefixed else name
            db.set_entry("SYSTEM_PORT", key, {"switch_id": "0", "speed": "400000", "core_index": core,
                                              "core_port_index": core_port, "num_voq": "8",
                                              "system_port_id": port_id})
        return dbmgtr

    @staticmethod
    def run_steps(dbmgtr):
        dbmgtr.migrate_missing_recycle_ports()
        dbmgtr.migrate_missing_recycle_system_ports()

    def tables(self, dbmgtr):
        return {table: dbmgtr.configDB.get_table(table) for table in self.TABLES}

    @contextlib.contextmanager
    def platform_dir(self, tmp_path, layout="fallback", saved=None):
        """layout: fallback (platform.json + port_config.ini), ini (port_config.ini alone),
        json_only (platform.json without port_config_fallback)."""
        sku_dir = tmp_path / self.SKU
        sku_dir.mkdir()
        (sku_dir / "port_config.ini").write_text(self.PORT_CONFIG)
        if layout != "ini":
            platform = dict(self.PLATFORM_JSON)
            if layout == "json_only":
                del platform["port_config_fallback"]
            if layout == "breakout2":
                platform = json.loads(json.dumps(platform))
                platform["interfaces"]["Ethernet0"]["breakout_modes"]["2x200G"] = ["etp1a", "etp1b"]
            (tmp_path / "platform.json").write_text(json.dumps(platform))
            (sku_dir / "hwsku.json").write_text(json.dumps(self.HWSKU_JSON))
        config_file = tmp_path / "config_db.json"
        if saved is not None:
            config_file.write_text(json.dumps(saved))
        import db_migrator
        with mock.patch.object(device_info, 'get_platform', return_value='x86_64-test-r0'), \
                mock.patch.object(device_info, 'get_path_to_platform_dir', return_value=str(tmp_path)), \
                mock.patch.object(db_migrator, 'get_hwsku_file_name', return_value=str(sku_dir / "hwsku.json")), \
                mock.patch.object(db_migrator, 'CONFIG_DB_FILE', str(config_file)):
            yield config_file

    @pytest.mark.parametrize("layout", ["fallback", "ini"])
    def test_missing_recycle_port_gets_port_system_port_and_interface(self, tmp_path, layout):
        dbmgtr = self.migrator()

        with self.platform_dir(tmp_path, layout):
            self.run_steps(dbmgtr)

        db = dbmgtr.configDB
        assert db.get_entry("PORT", "Ethernet-Rec1") == self.REC1_PORT
        assert db.get_entry("SYSTEM_PORT", "Ethernet-Rec1") == self.REC1_SYSTEM_PORT
        assert "Ethernet-Rec1" in db.get_keys("INTERFACE")

    def test_added_recycle_port_takes_the_generated_fields_of_its_sibling(self, tmp_path):
        # A minigraph-built config gives each recycle port mtu, tpid, pfc_asym and its
        # alias as description; the added port gets the same, from Ethernet-Rec0.
        dbmgtr = self.migrator()
        dbmgtr.configDB.mod_entry("PORT", "Ethernet-Rec0", {"mtu": "9100", "tpid": "0x8100",
                                                            "pfc_asym": "off", "description": "Recirc0"})

        with self.platform_dir(tmp_path):
            self.run_steps(dbmgtr)

        assert dbmgtr.configDB.get_entry("PORT", "Ethernet-Rec1") == dict(
            self.REC1_PORT, mtu="9100", tpid="0x8100", pfc_asym="off", description="Recirc1")

    def test_ga_config_comes_out_short_with_both_recycle_ports_and_both_eventors(self, tmp_path):
        # End to end through migrate(): a GA-shaped NH-5010-F-O64 config keyed host|asic, with
        # no Ethernet-Rec1 and no Eventor rows, comes out with short keys only, Ethernet-Rec1
        # in PORT and SYSTEM_PORT, and both Eventors.
        dbmgtr = self.migrator(prefixed=True)
        db = dbmgtr.configDB
        db.set_entry("QUEUE", "sonic|Asic0|Ethernet0|3", {"wred_profile": "AZURE_LOSSLESS"})
        db.set_entry("BUFFER_QUEUE", "sonic|Asic0|Ethernet0|3-4", {"profile": "egress_lossless_profile"})
        extra = ("# name      speed    index   core_id   core_port_id   num_voq\n"
                 "Eventor0    10000    330     0         230            8\n"
                 "Eventor1    10000    331     4         231            8\n")

        with self.platform_dir(tmp_path) as config_file:
            sku_dir = config_file.parent / self.SKU
            (sku_dir / "extra_system_ports.ini").write_text(extra)
            with mock.patch.object(device_info, 'get_path_to_system_port_config_file',
                                   return_value=str(sku_dir / "port_config.ini")), \
                    mock.patch.object(dbmgtr, 'get_version', return_value='version_202605_01'), \
                    mock.patch.object(dbmgtr, 'common_migration_ops'):
                dbmgtr.migrate()

        keys = {table: [k if isinstance(k, str) else '|'.join(k) for k in db.get_keys(table)]
                for table in ("SYSTEM_PORT", "QUEUE", "BUFFER_QUEUE")}
        assert [k for keys_ in keys.values() for k in keys_ if k.count('|') > 1 or k.startswith('sonic|')] == []
        assert sorted(keys["SYSTEM_PORT"]) == ["Cpu0", "Ethernet-Rec0", "Ethernet-Rec1", "Ethernet0",
                                               "Eventor0", "Eventor1"]
        assert keys["QUEUE"] == ["Ethernet0|3"] and keys["BUFFER_QUEUE"] == ["Ethernet0|3-4"]
        assert db.get_entry("PORT", "Ethernet-Rec1") == self.REC1_PORT
        assert db.get_entry("SYSTEM_PORT", "Ethernet-Rec1") == self.REC1_SYSTEM_PORT

    def test_system_port_id_is_numbered_as_sonic_cfggen_numbers_it(self, tmp_path):
        # platform.json breaks Ethernet0 out two ways, so sonic-cfggen gives every index a
        # block of two ids: index 68 is system port 135, not 68.
        dbmgtr = self.migrator()

        with self.platform_dir(tmp_path, "breakout2"):
            self.run_steps(dbmgtr)

        expected = dict(self.REC1_SYSTEM_PORT, system_port_id="135")
        assert dbmgtr.configDB.get_entry("SYSTEM_PORT", "Ethernet-Rec1") == expected

    def test_long_keys_with_nothing_missing_log_no_error(self, tmp_path):
        import db_migrator
        dbmgtr = self.migrator(prefixed=True)
        dbmgtr.configDB.set_entry("PORT", "Ethernet-Rec1", self.REC1_PORT)
        dbmgtr.configDB.set_entry("SYSTEM_PORT", ("sonic", "Asic0", "Ethernet-Rec1"), self.REC1_SYSTEM_PORT)

        with self.platform_dir(tmp_path), mock.patch.object(db_migrator, 'log') as mock_log:
            self.run_steps(dbmgtr)

        assert mock_log.log_error.call_args_list == []

    def test_taken_core_port_adds_the_port_only(self, tmp_path):
        dbmgtr = self.migrator()
        dbmgtr.configDB.set_entry("SYSTEM_PORT", "Eventor9", {"switch_id": "0", "core_index": "4",
                                                              "core_port_index": "222", "system_port_id": "99"})

        with self.platform_dir(tmp_path):
            self.run_steps(dbmgtr)

        assert dbmgtr.configDB.get_entry("PORT", "Ethernet-Rec1") == self.REC1_PORT
        assert "Ethernet-Rec1" not in dbmgtr.configDB.get_keys("SYSTEM_PORT")

    def test_empty_system_port_table_gets_no_rows(self, tmp_path):
        dbmgtr = self.migrator()
        for key in dbmgtr.configDB.get_keys("SYSTEM_PORT"):
            dbmgtr.configDB.set_entry("SYSTEM_PORT", key, None)

        with self.platform_dir(tmp_path):
            self.run_steps(dbmgtr)

        assert dbmgtr.configDB.get_entry("PORT", "Ethernet-Rec1") == self.REC1_PORT
        assert dbmgtr.configDB.get_table("SYSTEM_PORT") == {}

    def test_unreadable_hwsku_files_add_nothing(self, tmp_path):
        dbmgtr = self.migrator()
        before = self.tables(dbmgtr)

        with self.platform_dir(tmp_path) as config_file:
            (config_file.parent / self.SKU / "port_config.ini").write_text("not a port config\x00")
            (config_file.parent / "platform.json").write_text("{")
            self.run_steps(dbmgtr)

        assert self.tables(dbmgtr) == before

    def test_saved_row_for_an_added_key_is_kept(self, tmp_path):
        dbmgtr = self.migrator()
        mine = {"lanes": "622", "role": "Rec", "description": "kept"}
        saved = {"PORT": {"Ethernet-Rec1": mine}}

        with self.platform_dir(tmp_path, saved=saved) as config_file:
            self.run_steps(dbmgtr)

        assert json.loads(config_file.read_text())["PORT"]["Ethernet-Rec1"] == mine

    def test_asic_namespace_leaves_the_saved_file_alone(self, tmp_path):
        dbmgtr = self.migrator()
        dbmgtr.namespace = 'asic0'
        saved = {"PORT": {}}

        with self.platform_dir(tmp_path, saved=saved) as config_file:
            dbmgtr._add_rows_to_config_file({"PORT": {"Ethernet-Rec1": self.REC1_PORT}})

        assert json.loads(config_file.read_text()) == saved

    def test_a_failing_system_port_build_adds_the_port_only(self, tmp_path):
        import db_migrator
        import portconfig
        dbmgtr = self.migrator()

        with self.platform_dir(tmp_path), mock.patch.object(db_migrator, 'log') as mock_log, \
                mock.patch.object(portconfig, 'get_system_port_config', side_effect=RuntimeError("bad ids")):
            self.run_steps(dbmgtr)

        assert dbmgtr.configDB.get_entry("PORT", "Ethernet-Rec1") == self.REC1_PORT
        assert "Ethernet-Rec1" not in dbmgtr.configDB.get_keys("SYSTEM_PORT")
        errors = [c.args[0] for c in mock_log.log_error.call_args_list]
        assert any("Not adding system ports" in e and "bad ids" in e for e in errors), errors

    def test_added_system_port_takes_the_switch_id_of_the_table(self, tmp_path):
        dbmgtr = self.migrator()
        for key, row in dbmgtr.configDB.get_table("SYSTEM_PORT").items():
            dbmgtr.configDB.mod_entry("SYSTEM_PORT", key, {"switch_id": "2"})

        with self.platform_dir(tmp_path):
            self.run_steps(dbmgtr)

        assert dbmgtr.configDB.get_entry("SYSTEM_PORT", "Ethernet-Rec1") == dict(self.REC1_SYSTEM_PORT, switch_id="2")

    def test_a_sibling_description_that_is_not_its_alias_is_not_copied(self, tmp_path):
        dbmgtr = self.migrator()
        dbmgtr.configDB.mod_entry("PORT", "Ethernet-Rec0", {"description": "to spine"})

        with self.platform_dir(tmp_path):
            self.run_steps(dbmgtr)

        assert "description" not in dbmgtr.configDB.get_entry("PORT", "Ethernet-Rec1")

    def test_front_panel_port_missing_from_the_config_is_not_added(self, tmp_path):
        dbmgtr = self.migrator()

        with self.platform_dir(tmp_path):
            self.run_steps(dbmgtr)

        assert "Ethernet8" not in dbmgtr.configDB.get_keys("PORT")
        assert "Ethernet8" not in dbmgtr.configDB.get_keys("SYSTEM_PORT")

    def test_unrouted_recycle_ports_get_no_interface(self, tmp_path):
        dbmgtr = self.migrator(routed=False)

        with self.platform_dir(tmp_path):
            self.run_steps(dbmgtr)

        assert dbmgtr.configDB.get_entry("PORT", "Ethernet-Rec1") == self.REC1_PORT
        assert dbmgtr.configDB.get_keys("INTERFACE") == []

    def test_is_idempotent(self, tmp_path):
        dbmgtr = self.migrator()

        with self.platform_dir(tmp_path):
            self.run_steps(dbmgtr)
            after_first = self.tables(dbmgtr)
            self.run_steps(dbmgtr)

        assert self.tables(dbmgtr) == after_first

    def test_lanes_in_use_are_not_taken(self, tmp_path):
        dbmgtr = self.migrator()
        dbmgtr.configDB.set_entry("PORT", "Ethernet-Other", {"lanes": "622", "index": "99"})

        with self.platform_dir(tmp_path):
            self.run_steps(dbmgtr)

        assert "Ethernet-Rec1" not in dbmgtr.configDB.get_keys("PORT")
        assert "Ethernet-Rec1" not in dbmgtr.configDB.get_keys("SYSTEM_PORT")

    def test_taken_system_port_id_adds_the_port_only(self, tmp_path):
        import db_migrator
        dbmgtr = self.migrator()
        dbmgtr.configDB.set_entry("SYSTEM_PORT", "Eventor9", {"switch_id": "0", "core_index": "1",
                                                              "core_port_index": "9", "system_port_id": "68"})

        with self.platform_dir(tmp_path), mock.patch.object(db_migrator, 'log') as mock_log:
            self.run_steps(dbmgtr)

        assert dbmgtr.configDB.get_entry("PORT", "Ethernet-Rec1") == self.REC1_PORT
        assert "Ethernet-Rec1" not in dbmgtr.configDB.get_keys("SYSTEM_PORT")
        errors = [c.args[0] for c in mock_log.log_error.call_args_list]
        assert any("SYSTEM_PORT|Ethernet-Rec1" in e and "already has a system port" in e for e in errors), errors

    def test_the_file_skips_a_system_port_whose_id_another_row_holds_there(self, tmp_path):
        # A minigraph-built config numbers Eventor0 68; migrate_system_port_ids moves it in CONFIG_DB
        # only, so the saved file still gives 68 to Eventor0 when Ethernet-Rec1 takes it.
        dbmgtr = self.migrator()
        dbmgtr.configDB.set_entry("SYSTEM_PORT", "Eventor0", {"switch_id": "0", "core_index": "0",
                                                              "core_port_index": "223", "system_port_id": "330"})
        saved = {"SYSTEM_PORT": {"Eventor0": {"switch_id": "0", "core_index": "0", "core_port_index": "223",
                                              "system_port_id": "68"}}}

        with self.platform_dir(tmp_path, saved=saved) as config_file:
            self.run_steps(dbmgtr)

        assert dbmgtr.configDB.get_entry("SYSTEM_PORT", "Ethernet-Rec1") == self.REC1_SYSTEM_PORT
        cfg = json.loads(config_file.read_text())
        assert "Ethernet-Rec1" not in cfg["SYSTEM_PORT"] and cfg["PORT"]["Ethernet-Rec1"] == self.REC1_PORT

    def test_no_port_file_for_the_system_port_logs_nothing(self, tmp_path):
        import db_migrator
        dbmgtr = self.migrator()
        dbmgtr.configDB.set_entry("PORT", "Ethernet-Rec1", self.REC1_PORT)

        with self.platform_dir(tmp_path), mock.patch.object(db_migrator, 'log') as mock_log, \
                mock.patch.object(device_info, 'get_path_to_port_config_file', return_value=None):
            dbmgtr.migrate_missing_recycle_system_ports()

        assert "Ethernet-Rec1" not in dbmgtr.configDB.get_keys("SYSTEM_PORT")
        assert mock_log.log_warning.call_args_list == [] and mock_log.log_error.call_args_list == []

    def test_asic_namespace_looks_up_that_asics_port_file_for_the_system_port(self, tmp_path):
        dbmgtr = self.migrator()
        dbmgtr.namespace = 'asic0'
        dbmgtr.configDB.set_entry("PORT", "Ethernet-Rec1", self.REC1_PORT)

        with self.platform_dir(tmp_path), \
                mock.patch.object(device_info, 'get_path_to_port_config_file', return_value=None) as mock_path:
            dbmgtr.migrate_missing_recycle_system_ports()

        mock_path.assert_called_once_with(self.SKU, '0')

    def test_recycle_port_already_in_port_gets_its_missing_system_port(self, tmp_path):
        dbmgtr = self.migrator()
        dbmgtr.configDB.set_entry("PORT", "Ethernet-Rec1", self.REC1_PORT)

        with self.platform_dir(tmp_path):
            self.run_steps(dbmgtr)

        assert dbmgtr.configDB.get_entry("SYSTEM_PORT", "Ethernet-Rec1") == self.REC1_SYSTEM_PORT

    @pytest.mark.parametrize("flag", ["system", "swss"])
    def test_warm_start_adds_the_port_but_no_system_port(self, tmp_path, flag):
        dbmgtr = self.migrator()
        before = dbmgtr.configDB.get_table("SYSTEM_PORT")

        with self.platform_dir(tmp_path), \
                mock.patch.object(dbmgtr.stateDB, 'get',
                                  side_effect=lambda db, key, field: 'true' if key.endswith('|' + flag) else None):
            self.run_steps(dbmgtr)

        assert dbmgtr.configDB.get_entry("PORT", "Ethernet-Rec1") == self.REC1_PORT
        assert dbmgtr.configDB.get_table("SYSTEM_PORT") == before

    def test_host_asic_keys_get_the_system_port_once_rekeyed(self, tmp_path):
        dbmgtr = self.migrator(prefixed=True)

        with self.platform_dir(tmp_path):
            self.run_steps(dbmgtr)
            assert dbmgtr.configDB.get_entry("PORT", "Ethernet-Rec1") == self.REC1_PORT
            assert "Ethernet-Rec1" not in dbmgtr.configDB.get_keys("SYSTEM_PORT")
            dbmgtr.migrate_voq_local_key_prefix()
            self.run_steps(dbmgtr)

        assert dbmgtr.configDB.get_entry("SYSTEM_PORT", "Ethernet-Rec1") == self.REC1_SYSTEM_PORT

    def test_host_asic_keys_left_after_the_rekey_are_logged_as_an_error(self, tmp_path):
        import db_migrator
        dbmgtr = self.migrator(prefixed=True)

        with self.platform_dir(tmp_path), mock.patch.object(db_migrator, 'log') as mock_log:
            self.run_steps(dbmgtr)

        errors = [c.args[0] for c in mock_log.log_error.call_args_list]
        assert any("host|asic" in e and "config reload" in e for e in errors), errors

    def test_a_recycle_port_the_port_files_give_no_system_port_for_is_logged(self, tmp_path):
        import db_migrator
        import portconfig
        dbmgtr = self.migrator()

        with self.platform_dir(tmp_path), mock.patch.object(db_migrator, 'log') as mock_log, \
                mock.patch.object(portconfig, 'get_system_port_config', return_value={}):
            self.run_steps(dbmgtr)

        assert dbmgtr.configDB.get_entry("PORT", "Ethernet-Rec1") == self.REC1_PORT
        assert "Ethernet-Rec1" not in dbmgtr.configDB.get_keys("SYSTEM_PORT")
        warnings = [c.args[0] for c in mock_log.log_warning.call_args_list]
        assert any("SYSTEM_PORT|Ethernet-Rec1" in w and "gives no row" in w for w in warnings), warnings

    def test_a_missing_rec0_is_added_too(self, tmp_path):
        dbmgtr = self.migrator()
        db = dbmgtr.configDB
        for table in self.TABLES:
            db.set_entry(table, "Ethernet-Rec0", None)

        with self.platform_dir(tmp_path):
            self.run_steps(dbmgtr)

        assert db.get_entry("PORT", "Ethernet-Rec0")["role"] == "Rec"
        assert db.get_entry("PORT", "Ethernet-Rec1") == self.REC1_PORT
        assert db.get_entry("SYSTEM_PORT", "Ethernet-Rec0")["system_port_id"] == "67"
        assert db.get_entry("SYSTEM_PORT", "Ethernet-Rec1") == self.REC1_SYSTEM_PORT

    def test_a_port_missing_beside_its_system_port_gets_the_port_only(self, tmp_path):
        dbmgtr = self.migrator()
        dbmgtr.configDB.set_entry("SYSTEM_PORT", "Ethernet-Rec1", self.REC1_SYSTEM_PORT)
        before = dbmgtr.configDB.get_table("SYSTEM_PORT")

        with self.platform_dir(tmp_path):
            self.run_steps(dbmgtr)

        assert dbmgtr.configDB.get_entry("PORT", "Ethernet-Rec1") == self.REC1_PORT
        assert dbmgtr.configDB.get_table("SYSTEM_PORT") == before

    def test_an_inband_port_is_added_down(self, tmp_path):
        dbmgtr = self.migrator()
        inband = "Ethernet-IB0   700      Inband0   69      Inb    100000   Ib0              0         223            8         none  0\n"

        with mock.patch.object(self, 'PORT_CONFIG', self.PORT_CONFIG + inband), self.platform_dir(tmp_path):
            self.run_steps(dbmgtr)

        row = dbmgtr.configDB.get_entry("PORT", "Ethernet-IB0")
        assert row["role"] == "Inb" and "admin_status" not in row
        assert "Ethernet-IB0" not in dbmgtr.configDB.get_keys("INTERFACE")

    @pytest.mark.parametrize("saved", ["absent", "unreadable"])
    def test_an_absent_or_unreadable_saved_config_still_gets_config_db_rows(self, tmp_path, saved):
        dbmgtr = self.migrator()

        with self.platform_dir(tmp_path) as config_file:
            if saved == "unreadable":
                config_file.write_text("{not json")
            self.run_steps(dbmgtr)

        assert dbmgtr.configDB.get_entry("PORT", "Ethernet-Rec1") == self.REC1_PORT
        assert dbmgtr.configDB.get_entry("SYSTEM_PORT", "Ethernet-Rec1") == self.REC1_SYSTEM_PORT

    def test_chassis_adds_the_port_but_no_system_port(self, tmp_path):
        # Short keys, so only the chassis check can keep the row out
        dbmgtr = self.migrator()
        before = dbmgtr.configDB.get_table("SYSTEM_PORT")

        with self.platform_dir(tmp_path), mock.patch('utilities_common.voq.is_voq_chassis', return_value=True):
            self.run_steps(dbmgtr)

        assert dbmgtr.configDB.get_entry("PORT", "Ethernet-Rec1") == self.REC1_PORT
        assert dbmgtr.configDB.get_table("SYSTEM_PORT") == before

    def test_asic_namespace_looks_up_that_asics_ports(self, tmp_path):
        dbmgtr = self.migrator()
        dbmgtr.namespace = 'asic0'

        with self.platform_dir(tmp_path), \
                mock.patch.object(device_info, 'get_path_to_port_config_file', return_value=None) as mock_path:
            self.run_steps(dbmgtr)

        mock_path.assert_called_once_with(self.SKU, '0')

    @pytest.mark.parametrize("case", ["not_voq", "no_ports", "json_only"])
    def test_noop(self, tmp_path, case):
        dbmgtr = self.migrator(switch_type="switch" if case == "not_voq" else "voq")
        if case == "no_ports":
            for key in dbmgtr.configDB.get_keys("PORT"):
                dbmgtr.configDB.set_entry("PORT", key, None)
        before = self.tables(dbmgtr)

        with self.platform_dir(tmp_path, "json_only" if case == "json_only" else "fallback"):
            self.run_steps(dbmgtr)

        assert self.tables(dbmgtr) == before

    def test_saved_config_gets_the_rows_and_keeps_its_own(self, tmp_path):
        dbmgtr = self.migrator()
        mine = {"lanes": "621", "role": "Rec", "description": "kept"}
        saved = {"PORT": {"Ethernet-Rec0": mine}, "SYSTEM_PORT": {"Cpu0": {"system_port_id": "0"}}}

        with self.platform_dir(tmp_path, saved=saved) as config_file:
            self.run_steps(dbmgtr)

        cfg = json.loads(config_file.read_text())
        assert cfg["PORT"] == {"Ethernet-Rec0": mine, "Ethernet-Rec1": self.REC1_PORT}
        assert cfg["SYSTEM_PORT"]["Ethernet-Rec1"] == self.REC1_SYSTEM_PORT
        assert cfg["INTERFACE"] == {"Ethernet-Rec1": {}}

    def test_runs_after_the_rekey_and_before_the_extra_system_ports(self):
        dbmgtr = self.migrator()
        import db_migrator
        calls = []
        names = [name for name in dir(db_migrator.DBMigrator)
                 if name.startswith('migrate_') and name in db_migrator.DBMigrator.version_202605_01.__code__.co_names]
        with contextlib.ExitStack() as stack:
            for name in names:
                stack.enter_context(mock.patch.object(db_migrator.DBMigrator, name,
                                                      side_effect=lambda *a, n=name, **k: calls.append(n)))
            dbmgtr.version_202605_01()

        mine = calls.index('migrate_missing_recycle_ports')
        assert calls.index('migrate_voq_local_key_prefix') < mine < calls.index('migrate_extra_system_ports')
        # The system port is added once the ids are renumbered, so it is checked against the final ids
        assert calls.index('migrate_system_port_ids') < calls.index('migrate_missing_recycle_system_ports')


class TestVoqLocalKeyPrefixMigrator(object):
    """
    A standalone VOQ switch's SYSTEM_PORT, QUEUE and BUFFER_QUEUE rows are
    rekeyed from hostname|asic|ifname to the interface name alone.
    """

    @classmethod
    def setup_class(cls):
        os.environ['UTILITIES_UNIT_TESTING'] = "2"
        from utilities_common import voq
        cls.real_is_voq_chassis = staticmethod(voq.is_voq_chassis)

    @classmethod
    def teardown_class(cls):
        os.environ['UTILITIES_UNIT_TESTING'] = "0"
        dbconnector.dedicated_dbs['CONFIG_DB'] = None

    @pytest.fixture(autouse=True)
    def standalone_switch(self):
        """
        Every case here is a standalone switch unless it says otherwise. The real
        test reads database_config.json, which says nothing useful under pytest, so
        pin it rather than let the outcome follow the machine the tests run on.
        """
        import db_migrator
        with mock.patch.object(db_migrator, 'voq_chassis_state', return_value='standalone'):
            yield

    def migrator(self, switch_type="voq", switch_id="0"):
        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(
            mock_db_path, 'config_db', 'dns_nameserver_expected')
        import db_migrator
        dbmgtr = db_migrator.DBMigrator(None)
        dbmgtr.configDB.mod_entry("DEVICE_METADATA", "localhost",
                                  {"hostname": "sonic", "asic_name": "Asic0",
                                   "switch_type": switch_type, "switch_id": switch_id})
        for table in ("SYSTEM_PORT", "QUEUE", "BUFFER_QUEUE"):
            for key in dbmgtr.configDB.get_table(table):
                dbmgtr.configDB.set_entry(table, key, None)
        dbmgtr.configDB.set_entry("SYSTEM_PORT", ("sonic", "Asic0", "Ethernet0"),
                                  {"switch_id": "0", "system_port_id": "1", "num_voq": "8"})
        dbmgtr.configDB.set_entry("QUEUE", ("sonic", "Asic0", "Ethernet0", "0-7"),
                                  {"scheduler": "scheduler.0"})
        dbmgtr.configDB.set_entry("BUFFER_QUEUE", ("sonic", "Asic0", "Ethernet0", "0-7"),
                                  {"profile": "q_lossy_profile"})
        dbmgtr.stateDB.delete(dbmgtr.stateDB.STATE_DB, 'WARM_RESTART_ENABLE_TABLE|system')
        dbmgtr.stateDB.delete(dbmgtr.stateDB.STATE_DB, 'WARM_RESTART_ENABLE_TABLE|swss')
        return dbmgtr

    @staticmethod
    def keys(dbmgtr):
        # key=str: a mixed table holds both bare strings and tuples, which do not compare
        return {table: sorted(dbmgtr.configDB.get_table(table), key=str)
                for table in ("SYSTEM_PORT", "QUEUE", "BUFFER_QUEUE")}

    def test_long_keys_are_rekeyed(self):
        dbmgtr = self.migrator()
        before = self.keys(dbmgtr)

        dbmgtr.migrate_voq_local_key_prefix()

        assert self.keys(dbmgtr) == {"SYSTEM_PORT": ["Ethernet0"],
                                     "QUEUE": [("Ethernet0", "0-7")],
                                     "BUFFER_QUEUE": [("Ethernet0", "0-7")]}
        assert before["SYSTEM_PORT"] == [("sonic", "Asic0", "Ethernet0")]
        # The rows travel unchanged.
        assert dbmgtr.configDB.get_entry("SYSTEM_PORT", "Ethernet0") == \
            {"switch_id": "0", "system_port_id": "1", "num_voq": "8"}
        assert dbmgtr.configDB.get_entry("QUEUE", ("Ethernet0", "0-7")) == {"scheduler": "scheduler.0"}
        assert dbmgtr.configDB.get_entry("BUFFER_QUEUE", ("Ethernet0", "0-7")) == {"profile": "q_lossy_profile"}

    def test_is_idempotent(self):
        dbmgtr = self.migrator()

        dbmgtr.migrate_voq_local_key_prefix()
        after_first = self.keys(dbmgtr)
        dbmgtr.migrate_voq_local_key_prefix()

        assert self.keys(dbmgtr) == after_first

    def test_not_a_voq_switch_is_a_noop(self):
        dbmgtr = self.migrator(switch_type="npu")
        before = self.keys(dbmgtr)

        dbmgtr.migrate_voq_local_key_prefix()

        assert self.keys(dbmgtr) == before

    def test_mixed_key_forms_are_rekeyed(self):
        """
        A table holding both forms is this migration's own halfway state, not a
        chassis: migrate_extra_system_ports adds its rows by interface name, so the
        boot after the first one finds a mix. Bailing out there left a switch on the
        long keys for good, since the saved config never changes back.
        """
        dbmgtr = self.migrator()
        dbmgtr.configDB.set_entry("SYSTEM_PORT", "Eventor1", {"switch_id": "0", "system_port_id": "2"})

        dbmgtr.migrate_voq_local_key_prefix()

        assert self.keys(dbmgtr) == {"SYSTEM_PORT": ["Ethernet0", "Eventor1"],
                                     "QUEUE": [("Ethernet0", "0-7")],
                                     "BUFFER_QUEUE": [("Ethernet0", "0-7")]}

    def test_two_hostnames_are_folded_into_bare(self):
        """
        A rename leaves rows under the former hostname, since nothing re-keys them.
        On a standalone switch they are this switch's rows all the same, so they fold
        in with the rest instead of stopping the migration.
        """
        dbmgtr = self.migrator()
        dbmgtr.configDB.set_entry("SYSTEM_PORT", ("lc2", "Asic0", "Ethernet4"),
                                  {"switch_id": "0", "system_port_id": "2"})

        dbmgtr.migrate_voq_local_key_prefix()

        assert self.keys(dbmgtr)["SYSTEM_PORT"] == ["Ethernet0", "Ethernet4"]

    def test_a_voq_chassis_is_left_alone(self):
        """
        A chassis keys system ports by host|asic on purpose: its rows name other
        linecards' ports. What decides it is CHASSIS_APP_DB in database_config.json,
        the same test orchagent uses, not the shape of the table.
        """
        import db_migrator
        dbmgtr = self.migrator()
        dbmgtr.configDB.set_entry("SYSTEM_PORT", ("lc2", "Asic0", "Ethernet4"),
                                  {"switch_id": "0", "system_port_id": "2"})
        before = self.keys(dbmgtr)

        with mock.patch.object(db_migrator, 'voq_chassis_state', return_value='chassis'):
            dbmgtr.migrate_voq_local_key_prefix()

        assert self.keys(dbmgtr) == before

    def test_the_chassis_test_reads_chassis_app_db(self):
        """orchagent decides from CHASSIS_APP_DB in database_config.json; so does this."""
        config = {"DATABASES": {"CONFIG_DB": {}, "APPL_DB": {}}}
        with mock.patch('builtins.open', mock.mock_open(read_data=json.dumps(config))):
            assert self.real_is_voq_chassis() is False
        config["DATABASES"]["CHASSIS_APP_DB"] = {}
        with mock.patch('builtins.open', mock.mock_open(read_data=json.dumps(config))):
            assert self.real_is_voq_chassis() is True

    def test_an_unreadable_database_config_is_treated_as_a_chassis(self):
        """
        Folding a real chassis's rows would collapse other linecards' ports onto this
        one's, so an unreadable database_config.json leaves the keys alone. orchagent
        reads the same file and treats it as "not a chassis"; the cost is not
        symmetric here, so this errs the other way.
        """
        from utilities_common import voq
        with mock.patch('builtins.open', side_effect=OSError("No such file")), \
                mock.patch.object(voq, 'log') as mock_log:
            assert self.real_is_voq_chassis() is True
        assert mock_log.log_error.call_args_list

    def test_version_202605_01_rekeys_then_drops_the_orphans_it_uncovers(self, tmp_path):
        """
        End to end, with the real steps: rows under two hostnames fold to bare keys,
        and a row under the former hostname on a removed port is dropped once it is
        bare. Cleaning orphans before the rekey skipped it and left QUEUE|Ethernet5|3,
        which fails the next validation. CONFIG_DB and the saved file end the same.
        """
        import db_migrator
        dbmgtr = self.migrator()
        for port in dbmgtr.configDB.get_table("PORT"):
            dbmgtr.configDB.set_entry("PORT", port, None)
        for port in ("Ethernet0", "Ethernet4"):
            dbmgtr.configDB.set_entry("PORT", port, {"lanes": "0", "admin_status": "up"})
        dbmgtr.configDB.set_entry("SYSTEM_PORT", ("oldname", "Asic0", "Ethernet4"),
                                  {"switch_id": "0", "system_port_id": "2", "num_voq": "8"})
        for table, row in (("QUEUE", {"scheduler": "scheduler.0"}), ("BUFFER_QUEUE", {"profile": "q_lossy_profile"})):
            dbmgtr.configDB.set_entry(table, ("oldname", "Asic0", "Ethernet4", "3"), row)
            dbmgtr.configDB.set_entry(table, ("oldname", "Asic0", "Ethernet5", "3"), row)
        config_db_file = tmp_path / "config_db.json"
        config_db_file.write_text(json.dumps({
            "DEVICE_METADATA": {"localhost": {"hostname": "sonic", "asic_name": "Asic0"}},
            "PORT": {"Ethernet0": {}, "Ethernet4": {}},
            "SYSTEM_PORT": {"sonic|Asic0|Ethernet0": {"switch_id": "0"}, "oldname|Asic0|Ethernet4": {"switch_id": "0"}},
            "QUEUE": {"sonic|Asic0|Ethernet0|0-7": {"scheduler": "scheduler.0"},
                      "oldname|Asic0|Ethernet4|3": {"scheduler": "scheduler.0"},
                      "oldname|Asic0|Ethernet5|3": {"scheduler": "scheduler.0"}},
            "BUFFER_QUEUE": {"oldname|Asic0|Ethernet5|3": {"profile": "q_lossy_profile"}}}))

        with mock.patch.object(db_migrator, 'CONFIG_DB_FILE', str(config_db_file)), \
                mock.patch.object(db_migrator, 'log') as mock_log:
            dbmgtr.version_202605_01()

        assert self.keys(dbmgtr) == {"SYSTEM_PORT": ["Ethernet0", "Ethernet4"],
                                     "QUEUE": [("Ethernet0", "0-7"), ("Ethernet4", "3")],
                                     "BUFFER_QUEUE": [("Ethernet0", "0-7"), ("Ethernet4", "3")]}
        saved = json.loads(config_db_file.read_text())
        assert sorted(saved["SYSTEM_PORT"]) == ["Ethernet0", "Ethernet4"]
        assert sorted(saved["QUEUE"]) == ["Ethernet0|0-7", "Ethernet4|3"]
        assert saved["BUFFER_QUEUE"] == {}
        notices = [c[0][0] for c in mock_log.log_notice.call_args_list]
        assert any(n.startswith("No hostname-keyed SYSTEM_PORT/QUEUE/BUFFER_QUEUE key left") for n in notices), notices

    def test_an_unreadable_database_config_leaves_the_keys_and_says_why(self):
        """The end-of-run line names the failed chassis check, not a quiet no-op."""
        import db_migrator
        from utilities_common import voq
        dbmgtr = self.migrator()
        with mock.patch.object(db_migrator, 'voq_chassis_state', voq.voq_chassis_state), \
                mock.patch.object(voq.SonicDBConfig, 'DEFAULT_SONIC_DB_CONFIG_FILE', '/nonexistent/database_config.json'), \
                mock.patch.object(voq, 'log') as voq_log, \
                mock.patch.object(db_migrator, 'log') as mock_log:
            dbmgtr.migrate_voq_local_key_prefix()

        assert self.keys(dbmgtr)["SYSTEM_PORT"] == [("sonic", "Asic0", "Ethernet0")]
        assert voq_log.log_error.call_args_list
        line = mock_log.log_error.call_args[0][0]
        assert line.startswith("Hostname-keyed VOQ keys left: CONFIG_DB BUFFER_QUEUE 1, CONFIG_DB QUEUE 1, "
                               "CONFIG_DB SYSTEM_PORT 1"), line
        assert "database_config.json could not be read" in line

    def test_an_unreadable_saved_file_is_named_in_the_last_line(self, tmp_path):
        import db_migrator
        dbmgtr = self.migrator()
        config_db_file = tmp_path / "config_db.json"
        config_db_file.write_text("{not json")
        with mock.patch.object(db_migrator, 'CONFIG_DB_FILE', str(config_db_file)), \
                mock.patch.object(db_migrator, 'log') as mock_log:
            dbmgtr.migrate_voq_local_key_prefix()
        assert self.keys(dbmgtr)["SYSTEM_PORT"] == ["Ethernet0"]
        line = mock_log.log_error.call_args[0][0]
        assert line.startswith("Hostname-keyed VOQ keys left: none in CONFIG_DB"), line
        assert "could not be read" in line

    def test_the_stale_factory_hostname_row_is_folded_in(self):
        """
        The NOS-23585 leftover, which is the shape fnch101 and fnch103 are in: the
        rows under the switch's own hostname plus one under the factory name 'sonic'.
        No long key may be left, and a port with a row under each name ends with one.
        """
        dbmgtr = self.migrator()
        dbmgtr.configDB.mod_entry("DEVICE_METADATA", "localhost", {"hostname": "fnch101"})
        dbmgtr.configDB.set_entry("SYSTEM_PORT", ("sonic", "Asic0", "Eventor0"),
                                  {"switch_id": "0", "system_port_id": "9"})
        dbmgtr.configDB.set_entry("SYSTEM_PORT", ("fnch101", "Asic0", "Eventor1"),
                                  {"switch_id": "0", "system_port_id": "10"})

        dbmgtr.migrate_voq_local_key_prefix()

        keys = self.keys(dbmgtr)
        assert keys["SYSTEM_PORT"] == ["Ethernet0", "Eventor0", "Eventor1"]
        assert keys["QUEUE"] == [("Ethernet0", "0-7")]
        assert keys["BUFFER_QUEUE"] == [("Ethernet0", "0-7")]
        assert not [k for v in keys.values() for k in v if isinstance(k, tuple) and len(k) > 2]

    def test_the_foreign_switch_id_skip_is_logged_as_an_error(self):
        """The same, for the other reason a table is left alone."""
        import db_migrator
        dbmgtr = self.migrator()
        dbmgtr.configDB.set_entry("SYSTEM_PORT", ("sonic", "Asic0", "Ethernet4"),
                                  {"switch_id": "8", "system_port_id": "2"})

        with mock.patch.object(db_migrator, 'log') as mock_log:
            dbmgtr.migrate_voq_local_key_prefix()

        errors = [c.args[0] for c in mock_log.log_error.call_args_list]
        assert any("8" in e and "'config reload'" in e for e in errors), errors
        assert not mock_log.log_info.call_args_list

    def test_the_saved_config_file_is_rekeyed(self, tmp_path):
        """
        CONFIG_DB and the saved file must not drift apart: nhcli refuses to commit
        while the two differ. ('config reload' does run this migration, so the file
        alone would not put the long keys back.)
        """
        import db_migrator
        dbmgtr = self.migrator()
        config_db_file = tmp_path / "config_db.json"
        config_db_file.write_text(json.dumps({
            "SYSTEM_PORT": {"sonic|Asic0|Ethernet0": {"switch_id": "0"}, "Eventor1": {"switch_id": "0"}},
            "QUEUE": {"sonic|Asic0|Ethernet0|0-7": {"scheduler": "scheduler.0"}},
            "BUFFER_QUEUE": {"sonic|Asic0|Ethernet0|0-7": {"profile": "q_lossy_profile"}},
            "DEVICE_METADATA": {"localhost": {"hostname": "sonic"}}}))

        with mock.patch.object(db_migrator, 'CONFIG_DB_FILE', str(config_db_file)):
            dbmgtr.migrate_voq_local_key_prefix()
            first = config_db_file.read_text()
            dbmgtr.migrate_voq_local_key_prefix()

        saved = json.loads(first)
        assert saved["SYSTEM_PORT"] == {"Ethernet0": {"switch_id": "0"}, "Eventor1": {"switch_id": "0"}}
        assert saved["QUEUE"] == {"Ethernet0|0-7": {"scheduler": "scheduler.0"}}
        assert saved["BUFFER_QUEUE"] == {"Ethernet0|0-7": {"profile": "q_lossy_profile"}}
        # Everything else is left as it was, and a second run rewrites nothing.
        assert saved["DEVICE_METADATA"] == {"localhost": {"hostname": "sonic"}}
        assert config_db_file.read_text() == first

    def test_the_saved_config_file_is_left_alone_in_a_namespace(self, tmp_path):
        """One file holds every asic's config, so a per-asic migration must not rewrite it."""
        import db_migrator
        dbmgtr = self.migrator()
        dbmgtr.namespace = "asic0"
        config_db_file = tmp_path / "config_db.json"
        before = json.dumps({"SYSTEM_PORT": {"sonic|Asic0|Ethernet0": {"switch_id": "0"}}})
        config_db_file.write_text(before)

        with mock.patch.object(db_migrator, 'CONFIG_DB_FILE', str(config_db_file)):
            dbmgtr.migrate_voq_local_key_prefix()

        assert self.keys(dbmgtr)["SYSTEM_PORT"] == ["Ethernet0"]
        assert config_db_file.read_text() == before

    def test_long_queue_rows_are_rekeyed_when_system_port_is_already_bare(self):
        """
        nhcli offers only the long queue form on a VOQ switch, so a 'set qos queue'
        after the first migration writes a long row onto an already-bare table.
        Deciding the key form from SYSTEM_PORT left that row long on every later
        boot, which is the orphaning this migration exists to prevent.
        """
        dbmgtr = self.migrator()
        dbmgtr.migrate_voq_local_key_prefix()
        dbmgtr.configDB.set_entry("QUEUE", ("sonic", "Asic0", "Ethernet216", "6"),
                                  {"scheduler": "scheduler.1"})
        dbmgtr.configDB.set_entry("BUFFER_QUEUE", ("sonic", "Asic0", "Ethernet216", "0-2"),
                                  {"profile": "q_lossy_profile"})

        dbmgtr.migrate_voq_local_key_prefix()

        assert self.keys(dbmgtr) == {"SYSTEM_PORT": ["Ethernet0"],
                                     "QUEUE": [("Ethernet0", "0-7"), ("Ethernet216", "6")],
                                     "BUFFER_QUEUE": [("Ethernet0", "0-7"), ("Ethernet216", "0-2")]}
        assert dbmgtr.configDB.get_entry("QUEUE", ("Ethernet216", "6")) == {"scheduler": "scheduler.1"}

    def test_the_bare_row_stays_over_a_long_one(self):
        """A standalone switch runs the bare form, so the long row beside it is dropped and the bare row kept."""
        dbmgtr = self.migrator()
        dbmgtr.configDB.set_entry("QUEUE", ("Ethernet0", "0-7"), {"scheduler": "scheduler.bare"})

        dbmgtr.migrate_voq_local_key_prefix()

        assert self.keys(dbmgtr)["QUEUE"] == [("Ethernet0", "0-7")]
        assert dbmgtr.configDB.get_entry("QUEUE", ("Ethernet0", "0-7")) == {"scheduler": "scheduler.bare"}

    def test_the_collision_warning_names_both_keys(self):
        """A row dropped under the operator's feet is only diagnosable if it is logged."""
        import db_migrator
        dbmgtr = self.migrator()
        dbmgtr.configDB.set_entry("QUEUE", ("Ethernet0", "0-7"), {"scheduler": "scheduler.bare"})

        with mock.patch.object(db_migrator, 'log') as mock_log:
            dbmgtr.migrate_voq_local_key_prefix()

        errors = [c.args[0] for c in mock_log.log_error.call_args_list]
        assert any("QUEUE|Ethernet0|0-7" in e and "sonic|Asic0|Ethernet0|0-7" in e
                   for e in errors), errors

    def test_two_long_rows_resolve_to_this_switchs_hostname(self, tmp_path):
        """
        A rename leaves a row under the old name beside one under the new, because
        nothing re-keys queue rows when SYSTEM_PORT is already bare. Both loops take
        the row this switch's hostname names, so CONFIG_DB and the file keep the same
        one: resolving them apart left the two disagreeing, which nhcli will not
        commit against.
        """
        import db_migrator
        dbmgtr = self.migrator()
        dbmgtr.configDB.set_entry("QUEUE", ("oldname", "Asic0", "Ethernet0", "0-7"),
                                  {"scheduler": "scheduler.old"})
        config_db_file = tmp_path / "config_db.json"
        config_db_file.write_text(json.dumps({
            "QUEUE": {"oldname|Asic0|Ethernet0|0-7": {"scheduler": "scheduler.old"},
                      "sonic|Asic0|Ethernet0|0-7": {"scheduler": "scheduler.0"}}}))

        with mock.patch.object(db_migrator, 'CONFIG_DB_FILE', str(config_db_file)):
            dbmgtr.migrate_voq_local_key_prefix()

        assert self.keys(dbmgtr)["QUEUE"] == [("Ethernet0", "0-7")]
        assert dbmgtr.configDB.get_entry("QUEUE", ("Ethernet0", "0-7")) == {"scheduler": "scheduler.0"}
        assert json.loads(config_db_file.read_text())["QUEUE"] == \
            {"Ethernet0|0-7": {"scheduler": "scheduler.0"}}

    def test_the_file_keeps_the_bare_row_over_a_long_one(self, tmp_path):
        """The file's collision path keeps the same row the database loop does."""
        import db_migrator
        dbmgtr = self.migrator()
        config_db_file = tmp_path / "config_db.json"
        config_db_file.write_text(json.dumps({
            "QUEUE": {"Ethernet0|0-7": {"scheduler": "scheduler.bare"},
                      "sonic|Asic0|Ethernet0|0-7": {"scheduler": "scheduler.0"}}}))

        with mock.patch.object(db_migrator, 'CONFIG_DB_FILE', str(config_db_file)):
            dbmgtr.migrate_voq_local_key_prefix()

        assert json.loads(config_db_file.read_text())["QUEUE"] == \
            {"Ethernet0|0-7": {"scheduler": "scheduler.bare"}}

    def test_a_failed_short_write_leaves_the_long_row(self):
        """
        The short row is written before the long one is deleted, so a failure between
        the two costs the operator a stale key rather than the row itself. Reversing
        the order passes every other case in this class.
        """
        dbmgtr = self.migrator()
        real_set_entry = dbmgtr.configDB.set_entry

        def failing_set_entry(table, key, value):
            if table == "QUEUE" and key == ("Ethernet0", "0-7"):
                raise RuntimeError("redis write failed")
            return real_set_entry(table, key, value)

        with mock.patch.object(dbmgtr.configDB, 'set_entry', side_effect=failing_set_entry):
            dbmgtr.migrate_voq_local_key_prefix()

        assert ("sonic", "Asic0", "Ethernet0", "0-7") in dbmgtr.configDB.get_table("QUEUE")

    def test_a_failed_file_write_leaves_the_saved_config_intact(self, tmp_path):
        """
        db_migrator runs at boot and on every config reload. An in-place rewrite of
        the startup config is a window in which a power loss or a full disk leaves the
        switch with a truncated file and nothing to boot from, so the replacement goes
        through a temp file and os.replace. A write that dies part way must leave the
        original file readable and no temp file behind.
        """
        import db_migrator
        dbmgtr = self.migrator()
        config_db_file = tmp_path / "config_db.json"
        original = {
            "SYSTEM_PORT": {"sonic|Asic0|Ethernet0": {"switch_id": "0"}},
            "QUEUE": {"sonic|Asic0|Ethernet0|0-7": {"scheduler": "scheduler.0"}},
            "DEVICE_METADATA": {"localhost": {"hostname": "sonic"}}}
        config_db_file.write_text(json.dumps(original))

        with mock.patch.object(db_migrator, 'CONFIG_DB_FILE', str(config_db_file)), \
                mock.patch.object(db_migrator.json, 'dump',
                                  side_effect=OSError("No space left on device")), \
                mock.patch.object(db_migrator, 'log') as mock_log:
            dbmgtr.migrate_voq_local_key_prefix()

        assert json.loads(config_db_file.read_text()) == original
        assert not (tmp_path / "config_db.json.tmp").exists()
        assert mock_log.log_error.call_args_list

    def test_the_saved_config_file_keeps_its_mode(self, tmp_path):
        """The replacement must not widen the startup config's permissions."""
        import db_migrator
        dbmgtr = self.migrator()
        config_db_file = tmp_path / "config_db.json"
        config_db_file.write_text(json.dumps({
            "SYSTEM_PORT": {"sonic|Asic0|Ethernet0": {"switch_id": "0"}},
            "DEVICE_METADATA": {"localhost": {"hostname": "sonic"}}}))
        os.chmod(str(config_db_file), 0o640)

        with mock.patch.object(db_migrator, 'CONFIG_DB_FILE', str(config_db_file)):
            dbmgtr.migrate_voq_local_key_prefix()

        assert oct(os.stat(str(config_db_file)).st_mode & 0o777) == '0o640'
        assert "Ethernet0" in json.loads(config_db_file.read_text())["SYSTEM_PORT"]
        assert not (tmp_path / "config_db.json.tmp").exists()

    def test_a_queue_row_under_another_hostname_is_rekeyed_in_the_file_too(self, tmp_path):
        """
        The database loop rekeys every four-token row whatever its host part, so the
        file must match on key shape as well. Matching the file on this switch's
        prefix left such a row long there, and the two then disagreed.
        """
        import db_migrator
        dbmgtr = self.migrator()
        config_db_file = tmp_path / "config_db.json"
        config_db_file.write_text(json.dumps({
            "SYSTEM_PORT": {"sonic|Asic0|Ethernet0": {"switch_id": "0"}},
            "QUEUE": {"oldname|Asic0|Ethernet8|6": {"scheduler": "scheduler.0"}}}))

        with mock.patch.object(db_migrator, 'CONFIG_DB_FILE', str(config_db_file)):
            dbmgtr.migrate_voq_local_key_prefix()

        assert json.loads(config_db_file.read_text())["QUEUE"] == \
            {"Ethernet8|6": {"scheduler": "scheduler.0"}}

    def test_another_switchs_rows_is_a_noop(self):
        """A chassis carries other linecards' rows, which need their prefix."""
        dbmgtr = self.migrator()
        dbmgtr.configDB.set_entry("SYSTEM_PORT", ("lc2", "Asic0", "Ethernet0"),
                                  {"switch_id": "2", "system_port_id": "1001"})
        before = self.keys(dbmgtr)

        dbmgtr.migrate_voq_local_key_prefix()

        assert self.keys(dbmgtr) == before

    def test_rows_of_another_switch_id_alone_is_a_noop(self):
        """One switch_id, but not ours: these rows are not this switch's to rekey."""
        dbmgtr = self.migrator(switch_id="4")
        before = self.keys(dbmgtr)

        dbmgtr.migrate_voq_local_key_prefix()

        assert self.keys(dbmgtr) == before

    @pytest.mark.parametrize("name", ["system", "swss"])
    def test_warm_start_is_a_noop(self, name):
        """The SAI keeps the system port list it was created with."""
        dbmgtr = self.migrator()
        dbmgtr.stateDB.set(dbmgtr.stateDB.STATE_DB, 'WARM_RESTART_ENABLE_TABLE|' + name, 'enable', 'true')
        before = self.keys(dbmgtr)

        dbmgtr.migrate_voq_local_key_prefix()

        dbmgtr.stateDB.delete(dbmgtr.stateDB.STATE_DB, 'WARM_RESTART_ENABLE_TABLE|' + name)
        assert self.keys(dbmgtr) == before

    def test_wired_into_version_202605_01(self):
        dbmgtr = self.migrator()
        import db_migrator

        with mock.patch.object(db_migrator.DBMigrator, 'migrate_voq_local_key_prefix') as mock_migrate:
            with mock.patch.object(db_migrator.DBMigrator, 'migrate_extra_system_ports'), \
                    mock.patch.object(db_migrator.DBMigrator, 'migrate_system_port_ids'), \
                    mock.patch.object(db_migrator.DBMigrator, 'migrate_route_performance_knobs'), \
                    mock.patch.object(db_migrator.DBMigrator, 'migrate_bgp_neighbor_peer_type_asn_conflict'), \
                    mock.patch.object(db_migrator.DBMigrator, 'migrate_dangling_interface_references'), \
                    mock.patch.object(db_migrator.DBMigrator, 'migrate_remove_switchport_mode'), \
                    mock.patch.object(db_migrator.DBMigrator, 'migrate_router_interface_vlan_conflicts'), \
                    mock.patch.object(db_migrator.DBMigrator, 'migrate_vlan_mtu_conflicts'), \
                    mock.patch.object(db_migrator.DBMigrator, 'migrate_orphaned_stp_rows'), \
                    mock.patch.object(db_migrator.DBMigrator, 'migrate_evpn_nvo_kernel_mode'):
                dbmgtr.version_202605_01()
            mock_migrate.assert_called_once()


class TestSystemPortIdsMigrator(object):
    """
    SYSTEM_PORT ids from a one-id-per-port config are renumbered to the
    platform.json numbering, where each front-panel port owns a block of ids.
    """

    PLATFORM_JSON = {"interfaces": {"Ethernet0": {
        "index": "1,1,1,1,2,2,2,2",
        "lanes": "144,145,146,147,148,149,150,151",
        "core_id": "2,2,2,2,2,2,2,2",
        "core_port_id": "17,18,19,20,21,22,23,24",
        "breakout_modes": {"2x400G": ["Port1", "Port2"],
                           "8x100G": ["Port1/1", "Port1/2", "Port1/3", "Port1/4",
                                      "Port2/1", "Port2/2", "Port2/3", "Port2/4"]}}}}
    EXTRA_INI = (
        "# name      speed    index   core_id   core_port_id   num_voq\n"
        "Eventor0    100000   554     0         223            8\n"
    )

    @classmethod
    def setup_class(cls):
        os.environ['UTILITIES_UNIT_TESTING'] = "2"

    @classmethod
    def teardown_class(cls):
        os.environ['UTILITIES_UNIT_TESTING'] = "0"
        dbconnector.dedicated_dbs['CONFIG_DB'] = None

    @staticmethod
    def port(index, subport, core_port_id, speed="400000"):
        return {"index": str(index), "subport": str(subport), "core_id": "2",
                "core_port_id": str(core_port_id), "num_voq": "8", "speed": speed}

    @staticmethod
    def sysport(system_port_id, core_port_index, speed="400000"):
        return {"switch_id": "0", "speed": speed, "core_index": "2", "core_port_index": str(core_port_index),
                "num_voq": "8", "system_port_id": str(system_port_id)}

    def migrator(self, switch_type="voq"):
        """Ethernet0 in 2x400G and Ethernet4 broken out to 4x100G, numbered one id per port."""
        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(
            mock_db_path, 'config_db', 'dns_nameserver_expected')
        import db_migrator
        with mock.patch.object(device_info, 'get_sonic_version_info', get_sonic_version_info_broadcom):
            dbmgtr = db_migrator.DBMigrator(None)
        dbmgtr.configDB.mod_entry("DEVICE_METADATA", "localhost",
                                  {"hostname": "sonic", "asic_name": "Asic0", "switch_type": switch_type})
        for table in ("PORT", "SYSTEM_PORT"):
            for key in dbmgtr.configDB.get_table(table):
                dbmgtr.configDB.set_entry(table, key, None)
        dbmgtr.configDB.set_entry("PORT", "Ethernet0", self.port(1, 0, 17))
        old = {"Cpu0": self.sysport(0, 0, "10000"), "Ethernet0": self.sysport(1, 17)}
        for sub in range(4):
            dbmgtr.configDB.set_entry("PORT", "Ethernet%d" % (4 + sub), self.port(2, sub + 1, 21 + sub, "100000"))
            old["Ethernet%d" % (4 + sub)] = self.sysport(2 + sub, 21 + sub, "100000")
        old["Eventor0"] = dict(self.sysport(6, 223, "100000"), core_index="0")
        for name, row in old.items():
            dbmgtr.configDB.set_entry("SYSTEM_PORT", ("sonic", "Asic0", name), row)
        dbmgtr.stateDB.delete(dbmgtr.stateDB.STATE_DB, 'WARM_RESTART_ENABLE_TABLE|system')
        dbmgtr.stateDB.delete(dbmgtr.stateDB.STATE_DB, 'WARM_RESTART_ENABLE_TABLE|swss')
        return dbmgtr

    def ids(self, dbmgtr):
        return {key[2]: row["system_port_id"] for key, row in dbmgtr.configDB.get_table("SYSTEM_PORT").items()}

    @contextlib.contextmanager
    def platform(self, tmp_path, platform_json=True):
        """A HWSKU dir with hwsku.json and extra_system_ports.ini, and port_config.ini only if asked."""
        import db_migrator
        pjson = tmp_path / "platform.json"
        pjson.write_text(json.dumps(self.PLATFORM_JSON))
        (tmp_path / "hwsku.json").write_text(json.dumps({"interfaces": {}}))
        (tmp_path / "extra_system_ports.ini").write_text(self.EXTRA_INI)
        port_config = tmp_path / "port_config.ini"
        if not platform_json:
            port_config.write_text("# name lanes alias index speed\nEthernet0 144,145,146,147 Port1 1 400000\n")
        with mock.patch.object(device_info, 'get_path_to_port_config_file',
                               return_value=str(pjson if platform_json else port_config)), \
                mock.patch.object(device_info, 'get_path_to_system_port_config_file',
                                  return_value=None if platform_json else str(port_config)), \
                mock.patch.object(db_migrator, 'get_hwsku_file_name', return_value=str(tmp_path / "hwsku.json")):
            yield

    def test_ids_follow_the_platform_json_numbering(self, tmp_path):
        dbmgtr = self.migrator()
        before = dbmgtr.configDB.get_table("SYSTEM_PORT")

        with self.platform(tmp_path):
            dbmgtr.migrate_system_port_ids()

        assert self.ids(dbmgtr) == {"Cpu0": "0", "Ethernet0": "1", "Ethernet4": "5", "Ethernet5": "6",
                                    "Ethernet6": "7", "Ethernet7": "8", "Eventor0": "554"}
        # Only system_port_id changes.
        after = dbmgtr.configDB.get_table("SYSTEM_PORT")
        assert {k: dict(v, system_port_id=None) for k, v in after.items()} == \
            {k: dict(v, system_port_id=None) for k, v in before.items()}

    def test_bare_keys_on_a_standalone_switch(self, tmp_path):
        """The same renumbering where SYSTEM_PORT is keyed by interface name alone."""
        dbmgtr = self.migrator()
        for key, row in list(dbmgtr.configDB.get_table("SYSTEM_PORT").items()):
            dbmgtr.configDB.set_entry("SYSTEM_PORT", key, None)
            dbmgtr.configDB.set_entry("SYSTEM_PORT", key[2], row)

        with self.platform(tmp_path):
            dbmgtr.migrate_system_port_ids()

        assert {key: row["system_port_id"]
                for key, row in dbmgtr.configDB.get_table("SYSTEM_PORT").items()} == \
            {"Cpu0": "0", "Ethernet0": "1", "Ethernet4": "5", "Ethernet5": "6",
             "Ethernet6": "7", "Ethernet7": "8", "Eventor0": "554"}

    def test_is_idempotent(self, tmp_path):
        dbmgtr = self.migrator()

        with self.platform(tmp_path):
            dbmgtr.migrate_system_port_ids()
            after_first = dbmgtr.configDB.get_table("SYSTEM_PORT")
            with mock.patch.object(dbmgtr.configDB, 'mod_entry') as mod_entry:
                dbmgtr.migrate_system_port_ids()

        mod_entry.assert_not_called()
        assert dbmgtr.configDB.get_table("SYSTEM_PORT") == after_first

    @pytest.mark.parametrize("name", ["system", "swss"])
    def test_warm_start_is_a_noop(self, tmp_path, name):
        dbmgtr = self.migrator()
        dbmgtr.stateDB.set(dbmgtr.stateDB.STATE_DB, 'WARM_RESTART_ENABLE_TABLE|' + name, 'enable', 'true')
        before = dbmgtr.configDB.get_table("SYSTEM_PORT")

        with self.platform(tmp_path):
            dbmgtr.migrate_system_port_ids()

        dbmgtr.stateDB.delete(dbmgtr.stateDB.STATE_DB, 'WARM_RESTART_ENABLE_TABLE|' + name)
        assert dbmgtr.configDB.get_table("SYSTEM_PORT") == before

    def test_other_switches_rows_is_a_noop(self, tmp_path):
        dbmgtr = self.migrator()
        dbmgtr.configDB.set_entry("SYSTEM_PORT", ("lc2", "Asic0", "Ethernet0"),
                                  dict(self.sysport(1001, 17), switch_id="2"))
        before = dbmgtr.configDB.get_table("SYSTEM_PORT")

        with self.platform(tmp_path):
            dbmgtr.migrate_system_port_ids()

        assert dbmgtr.configDB.get_table("SYSTEM_PORT") == before

    def test_not_a_voq_switch_is_a_noop(self, tmp_path):
        dbmgtr = self.migrator(switch_type="switch")
        before = dbmgtr.configDB.get_table("SYSTEM_PORT")

        with self.platform(tmp_path):
            dbmgtr.migrate_system_port_ids()

        assert dbmgtr.configDB.get_table("SYSTEM_PORT") == before

    def test_ports_from_port_config_ini_is_a_noop(self, tmp_path):
        dbmgtr = self.migrator()
        before = dbmgtr.configDB.get_table("SYSTEM_PORT")

        with self.platform(tmp_path, platform_json=False):
            dbmgtr.migrate_system_port_ids()

        assert dbmgtr.configDB.get_table("SYSTEM_PORT") == before

    def test_id_collision_writes_nothing(self, tmp_path):
        dbmgtr = self.migrator()
        # A row the numbering does not cover keeps id 5, which Ethernet4 would get.
        dbmgtr.configDB.set_entry("SYSTEM_PORT", ("sonic", "Asic0", "Other0"), self.sysport(5, 99))
        dbmgtr.configDB.mod_entry("SYSTEM_PORT", ("sonic", "Asic0", "Ethernet4"), {"system_port_id": "9"})
        before = dbmgtr.configDB.get_table("SYSTEM_PORT")
        import db_migrator

        with self.platform(tmp_path), mock.patch.object(db_migrator.log, 'log_error') as log_error:
            dbmgtr.migrate_system_port_ids()

        assert dbmgtr.configDB.get_table("SYSTEM_PORT") == before
        # The log names the rows that would share an id.
        assert "'5': ['Ethernet4', 'Other0']" in log_error.call_args[0][0]

    def test_port_without_voq_fields_writes_nothing(self, tmp_path):
        dbmgtr = self.migrator()
        dbmgtr.configDB.set_entry("PORT", "Ethernet8", {"index": "3", "lanes": "152"})
        before = dbmgtr.configDB.get_table("SYSTEM_PORT")

        with self.platform(tmp_path):
            dbmgtr.migrate_system_port_ids()

        assert dbmgtr.configDB.get_table("SYSTEM_PORT") == before

    def test_portconfig_without_the_helpers_writes_nothing(self, tmp_path):
        dbmgtr = self.migrator()
        before = dbmgtr.configDB.get_table("SYSTEM_PORT")
        import db_migrator
        # An older sonic-config-engine: portconfig without the platform.json numbering helpers
        old_portconfig = type(sys)('portconfig')

        with self.platform(tmp_path), mock.patch.dict(sys.modules, {'portconfig': old_portconfig}), \
                mock.patch.object(db_migrator.log, 'log_error') as log_error:
            dbmgtr.migrate_system_port_ids()

        assert dbmgtr.configDB.get_table("SYSTEM_PORT") == before
        assert log_error.call_args[0][0].startswith("Not renumbering SYSTEM_PORT")

    def test_failed_write_is_logged_and_the_others_are_written(self, tmp_path):
        dbmgtr = self.migrator()
        import db_migrator
        mod_entry = dbmgtr.configDB.mod_entry

        def fail_ethernet5(table, key, data):
            if key[2] == "Ethernet5":
                raise RuntimeError("redis down")
            mod_entry(table, key, data)

        with self.platform(tmp_path), mock.patch.object(dbmgtr.configDB, 'mod_entry', side_effect=fail_ethernet5), \
                mock.patch.object(db_migrator.log, 'log_error') as log_error:
            dbmgtr.migrate_system_port_ids()

        assert self.ids(dbmgtr) == {"Cpu0": "0", "Ethernet0": "1", "Ethernet4": "5", "Ethernet5": "3",
                                    "Ethernet6": "7", "Ethernet7": "8", "Eventor0": "554"}
        log_error.assert_called_once_with("Failed to renumber SYSTEM_PORT|sonic|Asic0|Ethernet5: redis down")

    def test_wired_into_version_202605_01(self):
        dbmgtr = self.migrator()

        with contextlib.ExitStack() as stack:
            stubs = {name: stack.enter_context(mock.patch.object(dbmgtr, name))
                     for name in dir(dbmgtr) if name.startswith('migrate_')}
            dbmgtr.version_202605_01()

        stubs['migrate_system_port_ids'].assert_called_once_with()


class TestOrphanedVxlanTunnelMapMigrator(object):
    """
    VXLAN_TUNNEL_MAP rows whose VLAN does not exist are dropped.
    """

    @classmethod
    def setup_class(cls):
        os.environ['UTILITIES_UNIT_TESTING'] = "2"

    @classmethod
    def teardown_class(cls):
        os.environ['UTILITIES_UNIT_TESTING'] = "0"
        dbconnector.dedicated_dbs['CONFIG_DB'] = None

    ORPHAN = ("vtep1", "map_11999_Vlan1999")
    ORPHAN_ROW = {"vlan": "Vlan1999", "vni": "11999"}
    MAPPED = ("vtep1", "map_11000_Vlan1000")
    MAPPED_ROW = {"vlan": "Vlan1000", "vni": "11000"}

    def migrator(self):
        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(
            mock_db_path, 'config_db', 'dns_nameserver_expected')
        import db_migrator
        dbmgtr = db_migrator.DBMigrator(None)
        for name in dbmgtr.configDB.get_table("VLAN"):
            dbmgtr.configDB.set_entry("VLAN", name, None)
        dbmgtr.configDB.set_entry("VLAN", "Vlan1000", {"vlanid": "1000"})
        dbmgtr.configDB.set_entry("VXLAN_TUNNEL", "vtep1", {"src_ip": "1.1.1.1"})
        dbmgtr.configDB.set_entry("VXLAN_TUNNEL_MAP", self.MAPPED, self.MAPPED_ROW)
        # The test environment has no YANG models to load.
        dbmgtr.yang_models_require_vxlan_map_vlan = mock.Mock(return_value=True)
        return dbmgtr

    def test_a_map_of_a_missing_vlan_is_removed(self):
        dbmgtr = self.migrator()
        dbmgtr.configDB.set_entry("VXLAN_TUNNEL_MAP", self.ORPHAN, self.ORPHAN_ROW)

        dbmgtr.migrate_orphaned_vxlan_tunnel_maps()

        assert dbmgtr.configDB.get_table("VXLAN_TUNNEL_MAP") == {self.MAPPED: self.MAPPED_ROW}

    def test_the_warning_says_why_each_map_was_removed(self):
        import db_migrator
        dbmgtr = self.migrator()
        dbmgtr.configDB.set_entry("VXLAN_TUNNEL_MAP", self.ORPHAN, self.ORPHAN_ROW)
        dbmgtr.configDB.set_entry("VXLAN_TUNNEL_MAP", ("vtep1", "map_11001"), {"vni": "11001"})

        with mock.patch.object(db_migrator.log, 'log_warning') as warning:
            dbmgtr.migrate_orphaned_vxlan_tunnel_maps()

        assert sorted(call.args[0] for call in warning.call_args_list) == [
            "Removed VXLAN_TUNNEL_MAP|vtep1|map_11001 (vni 11001): it names no VLAN",
            "Removed VXLAN_TUNNEL_MAP|vtep1|map_11999_Vlan1999 (vni 11999): Vlan1999 does not exist"]

    def test_every_map_is_removed_when_the_switch_has_no_vlan(self):
        dbmgtr = self.migrator()
        dbmgtr.configDB.set_entry("VLAN", "Vlan1000", None)

        dbmgtr.migrate_orphaned_vxlan_tunnel_maps()

        assert dbmgtr.configDB.get_table("VXLAN_TUNNEL_MAP") == {}

    def test_models_without_the_rule_leave_the_map_alone(self):
        dbmgtr = self.migrator()
        dbmgtr.configDB.set_entry("VXLAN_TUNNEL_MAP", self.ORPHAN, self.ORPHAN_ROW)
        dbmgtr.yang_models_require_vxlan_map_vlan.return_value = False

        dbmgtr.migrate_orphaned_vxlan_tunnel_maps()

        assert self.ORPHAN in dbmgtr.configDB.get_table("VXLAN_TUNNEL_MAP")

    def test_the_models_are_not_loaded_when_no_map_is_orphaned(self):
        dbmgtr = self.migrator()

        dbmgtr.migrate_orphaned_vxlan_tunnel_maps()

        assert dbmgtr.configDB.get_table("VXLAN_TUNNEL_MAP") == {self.MAPPED: self.MAPPED_ROW}
        dbmgtr.yang_models_require_vxlan_map_vlan.assert_not_called()

    def test_is_idempotent(self):
        dbmgtr = self.migrator()
        dbmgtr.configDB.set_entry("VXLAN_TUNNEL_MAP", self.ORPHAN, self.ORPHAN_ROW)

        dbmgtr.migrate_orphaned_vxlan_tunnel_maps()
        after_first = dbmgtr.configDB.get_table("VXLAN_TUNNEL_MAP")
        dbmgtr.migrate_orphaned_vxlan_tunnel_maps()

        assert dbmgtr.configDB.get_table("VXLAN_TUNNEL_MAP") == after_first

    def test_read_failure_changes_nothing(self):
        dbmgtr = self.migrator()
        dbmgtr.configDB.set_entry("VXLAN_TUNNEL_MAP", self.ORPHAN, self.ORPHAN_ROW)
        before = dbmgtr.configDB.get_table("VXLAN_TUNNEL_MAP")

        with mock.patch.object(dbmgtr.configDB, 'get_table', side_effect=RuntimeError("read failed")):
            dbmgtr.migrate_orphaned_vxlan_tunnel_maps()

        assert dbmgtr.configDB.get_table("VXLAN_TUNNEL_MAP") == before

    def test_a_failed_delete_does_not_stop_the_others(self):
        dbmgtr = self.migrator()
        other = ("vtep1", "map_11998_Vlan1998")
        dbmgtr.configDB.set_entry("VXLAN_TUNNEL_MAP", self.ORPHAN, self.ORPHAN_ROW)
        dbmgtr.configDB.set_entry("VXLAN_TUNNEL_MAP", other, {"vlan": "Vlan1998", "vni": "11998"})
        set_entry = dbmgtr.configDB.set_entry

        def failing_set_entry(table, key, data):
            if key == self.ORPHAN:
                raise RuntimeError("write failed")
            return set_entry(table, key, data)

        with mock.patch.object(dbmgtr.configDB, 'set_entry', side_effect=failing_set_entry):
            dbmgtr.migrate_orphaned_vxlan_tunnel_maps()

        maps = dbmgtr.configDB.get_table("VXLAN_TUNNEL_MAP")
        assert self.ORPHAN in maps and other not in maps

    def test_the_rule_is_read_from_the_loaded_models(self):
        import db_migrator
        dbmgtr = self.migrator()
        del dbmgtr.yang_models_require_vxlan_map_vlan
        sy = mock.Mock()
        with mock.patch.object(db_migrator.DBMigrator, 'load_yang_models', return_value=sy), \
                mock.patch.object(db_migrator, 'models_require_vxlan_map_vlan', return_value=True) as rule:
            assert dbmgtr.yang_models_require_vxlan_map_vlan() is True
            rule.assert_called_once_with(sy)
        with mock.patch.object(db_migrator.DBMigrator, 'load_yang_models', return_value=None):
            assert dbmgtr.yang_models_require_vxlan_map_vlan() is False

    def test_an_orphan_map_on_another_tunnel_does_not_pin_the_nvo(self):
        dbmgtr = self.migrator()
        import db_migrator
        dbmgtr.configDB.set_entry("VXLAN_TUNNEL", "vtep2", {"src_ip": "2.2.2.2"})
        dbmgtr.configDB.set_entry("VXLAN_EVPN_NVO", "nvo1", {"source_vtep": "vtep1"})
        dbmgtr.configDB.set_entry("VXLAN_TUNNEL_MAP", ("vtep2", "map_11999_Vlan1999"),
                                  self.ORPHAN_ROW)
        dbmgtr.yang_models_have_nvo_kernel_mode = mock.Mock(return_value=True)

        # The cleanup runs before the NVO step, which would count the orphan.
        with mock.patch.object(db_migrator.DBMigrator, 'migrate_route_performance_knobs'), \
                mock.patch.object(db_migrator.DBMigrator, 'migrate_bgp_neighbor_peer_type_asn_conflict'), \
                mock.patch.object(db_migrator.DBMigrator, 'migrate_dangling_interface_references'), \
                mock.patch.object(db_migrator.DBMigrator, 'migrate_remove_switchport_mode'), \
                mock.patch.object(db_migrator.DBMigrator, 'migrate_router_interface_vlan_conflicts'), \
                mock.patch.object(db_migrator.DBMigrator, 'migrate_vlan_mtu_conflicts'):
            dbmgtr.version_202605_01()

        assert dbmgtr.configDB.get_entry("VXLAN_EVPN_NVO", "nvo1") == {"source_vtep": "vtep1"}
        assert ("vtep2", "map_11999_Vlan1999") not in dbmgtr.configDB.get_table("VXLAN_TUNNEL_MAP")

    def test_wired_into_version_202605_01(self):
        dbmgtr = self.migrator()
        import db_migrator

        with mock.patch.object(db_migrator.DBMigrator, 'migrate_orphaned_vxlan_tunnel_maps') as mock_migrate:
            with mock.patch.object(db_migrator.DBMigrator, 'migrate_route_performance_knobs'), \
                    mock.patch.object(db_migrator.DBMigrator, 'migrate_bgp_neighbor_peer_type_asn_conflict'), \
                    mock.patch.object(db_migrator.DBMigrator, 'migrate_dangling_interface_references'), \
                    mock.patch.object(db_migrator.DBMigrator, 'migrate_remove_switchport_mode'), \
                    mock.patch.object(db_migrator.DBMigrator, 'migrate_router_interface_vlan_conflicts'), \
                    mock.patch.object(db_migrator.DBMigrator, 'migrate_vlan_mtu_conflicts'), \
                    mock.patch.object(db_migrator.DBMigrator, 'migrate_evpn_nvo_kernel_mode'):
                dbmgtr.version_202605_01()
            mock_migrate.assert_called_once()


class TestEvpnNvoKernelModeMigrator(object):
    """
    An EVPN NVO without kernel_mode whose VTEP can't have a single VXLAN
    device gets per_vni.
    """

    @classmethod
    def setup_class(cls):
        os.environ['UTILITIES_UNIT_TESTING'] = "2"

    @classmethod
    def teardown_class(cls):
        os.environ['UTILITIES_UNIT_TESTING'] = "0"
        dbconnector.dedicated_dbs['CONFIG_DB'] = None

    def migrator(self, mapped=("vtep1",)):
        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(
            mock_db_path, 'config_db', 'dns_nameserver_expected')
        import db_migrator
        dbmgtr = db_migrator.DBMigrator(None)
        dbmgtr.configDB.set_entry("VXLAN_TUNNEL", "vtep1", {"src_ip": "1.1.1.1"})
        dbmgtr.configDB.set_entry("VXLAN_EVPN_NVO", "nvo1", {"source_vtep": "vtep1"})
        for i, vtep in enumerate(mapped):
            vlan = 100 + i
            dbmgtr.configDB.set_entry("VXLAN_TUNNEL_MAP", (vtep, f"map_{vlan}0_Vlan{vlan}"),
                                      {"vlan": f"Vlan{vlan}", "vni": f"{vlan}0"})
        # The test environment has no YANG models to load.
        dbmgtr.yang_models_have_nvo_kernel_mode = mock.Mock(return_value=True)
        return dbmgtr

    def kernel_mode(self, dbmgtr):
        return dbmgtr.configDB.get_entry("VXLAN_EVPN_NVO", "nvo1").get("kernel_mode")

    def test_a_vnet_beside_the_maps_gets_per_vni(self):
        dbmgtr = self.migrator()
        dbmgtr.configDB.set_entry("VNET", "Vnet1", {"vxlan_tunnel": "vtep1", "vni": "10000"})

        dbmgtr.migrate_evpn_nvo_kernel_mode()

        assert dbmgtr.configDB.get_entry("VXLAN_EVPN_NVO", "nvo1") == {"source_vtep": "vtep1",
                                                                       "kernel_mode": "per_vni"}

    def test_models_without_kernel_mode_leave_the_nvo_alone(self):
        dbmgtr = self.migrator()
        dbmgtr.configDB.set_entry("VNET", "Vnet1", {"vxlan_tunnel": "vtep1", "vni": "10000"})
        dbmgtr.yang_models_have_nvo_kernel_mode.return_value = False

        dbmgtr.migrate_evpn_nvo_kernel_mode()

        assert self.kernel_mode(dbmgtr) is None

    def test_the_models_are_not_loaded_when_no_nvo_needs_per_vni(self):
        dbmgtr = self.migrator()

        dbmgtr.migrate_evpn_nvo_kernel_mode()

        assert self.kernel_mode(dbmgtr) is None
        dbmgtr.yang_models_have_nvo_kernel_mode.assert_not_called()

    def test_a_map_on_another_tunnel_gets_per_vni(self):
        dbmgtr = self.migrator(mapped=("vtep1", "vtep2"))
        dbmgtr.configDB.set_entry("VXLAN_TUNNEL", "vtep2", {"src_ip": "2.2.2.2"})

        dbmgtr.migrate_evpn_nvo_kernel_mode()

        assert self.kernel_mode(dbmgtr) == "per_vni"

    def test_a_dst_ip_on_the_source_vtep_gets_per_vni(self):
        dbmgtr = self.migrator(mapped=())
        dbmgtr.configDB.set_entry("VXLAN_TUNNEL", "vtep1", {"src_ip": "1.1.1.1", "dst_ip": "3.3.3.3"})

        dbmgtr.migrate_evpn_nvo_kernel_mode()

        assert self.kernel_mode(dbmgtr) == "per_vni"

    def test_maps_alone_stay_svd(self):
        dbmgtr = self.migrator()

        dbmgtr.migrate_evpn_nvo_kernel_mode()

        assert self.kernel_mode(dbmgtr) is None

    def test_a_vnet_without_maps_stays_svd(self):
        dbmgtr = self.migrator(mapped=())
        dbmgtr.configDB.set_entry("VNET", "Vnet1", {"vxlan_tunnel": "vtep1", "vni": "10000"})

        dbmgtr.migrate_evpn_nvo_kernel_mode()

        assert self.kernel_mode(dbmgtr) is None

    def test_a_set_kernel_mode_is_left_alone(self):
        dbmgtr = self.migrator()
        dbmgtr.configDB.mod_entry("VXLAN_EVPN_NVO", "nvo1", {"kernel_mode": "svd"})
        dbmgtr.configDB.set_entry("VNET", "Vnet1", {"vxlan_tunnel": "vtep1", "vni": "10000"})

        dbmgtr.migrate_evpn_nvo_kernel_mode()

        assert self.kernel_mode(dbmgtr) == "svd"

    def test_wired_into_version_202605_01(self):
        dbmgtr = self.migrator()
        import db_migrator

        with mock.patch.object(db_migrator.DBMigrator, 'migrate_evpn_nvo_kernel_mode') as mock_migrate, \
                mock.patch.object(db_migrator.DBMigrator, 'migrate_route_performance_knobs'), \
                mock.patch.object(db_migrator.DBMigrator, 'migrate_bgp_neighbor_peer_type_asn_conflict'), \
                mock.patch.object(db_migrator.DBMigrator, 'migrate_dangling_interface_references'), \
                mock.patch.object(db_migrator.DBMigrator, 'migrate_remove_switchport_mode'), \
                mock.patch.object(db_migrator.DBMigrator, 'migrate_router_interface_vlan_conflicts'), \
                mock.patch.object(db_migrator.DBMigrator, 'migrate_vlan_mtu_conflicts'), \
                mock.patch.object(db_migrator.DBMigrator, 'migrate_switch_trimming_fixed_size'), \
                mock.patch.object(db_migrator.DBMigrator, 'migrate_orphaned_stp_rows'):
            dbmgtr.version_202605_01()
        mock_migrate.assert_called_once()


class TestSwitchTrimmingFixedSizeMigrator(object):
    """
    SWITCH_TRIMMING|GLOBAL size is dropped on platforms that declare a fixed trim size.
    """

    @classmethod
    def setup_class(cls):
        os.environ['UTILITIES_UNIT_TESTING'] = "2"
        device_info.get_sonic_version_info = get_sonic_version_info_broadcom

    @classmethod
    def teardown_class(cls):
        os.environ['UTILITIES_UNIT_TESTING'] = "0"
        dbconnector.dedicated_dbs['CONFIG_DB'] = None

    def migrator(self):
        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(
            mock_db_path, 'config_db', 'dns_nameserver_expected')
        import db_migrator
        return db_migrator.DBMigrator(None)

    @staticmethod
    def platform_dir(tmp_path, capabilities):
        with open(os.path.join(str(tmp_path), "feature_capabilities.json"), "w") as f:
            json.dump(capabilities, f)
        return mock.patch.object(device_info, 'get_path_to_platform_dir', return_value=str(tmp_path))

    def test_size_is_removed_and_other_fields_survive(self, tmp_path):
        dbmgtr = self.migrator()
        dbmgtr.configDB.set_entry("SWITCH_TRIMMING", "GLOBAL", {"size": "206", "dscp_value": "20", "queue_index": "7"})

        with self.platform_dir(tmp_path, {"trimming_capabilities": {"trim_size_fixed": 206}}):
            dbmgtr.migrate_switch_trimming_fixed_size()

        assert dbmgtr.configDB.get_entry("SWITCH_TRIMMING", "GLOBAL") == {"dscp_value": "20", "queue_index": "7"}

    def test_row_with_only_size_is_removed(self, tmp_path):
        dbmgtr = self.migrator()
        dbmgtr.configDB.set_entry("SWITCH_TRIMMING", "GLOBAL", {"size": "392"})

        with self.platform_dir(tmp_path, {"trimming_capabilities": {"trim_size_fixed": 392}}):
            dbmgtr.migrate_switch_trimming_fixed_size()

        assert dbmgtr.configDB.get_entry("SWITCH_TRIMMING", "GLOBAL") == {}

    @pytest.mark.parametrize("capabilities", [{}, {"trimming_capabilities": {}}], ids=["no-block", "no-fixed-size"])
    def test_size_is_kept_without_a_fixed_size(self, tmp_path, capabilities):
        dbmgtr = self.migrator()
        dbmgtr.configDB.set_entry("SWITCH_TRIMMING", "GLOBAL", {"size": "128", "dscp_value": "20"})

        with self.platform_dir(tmp_path, capabilities):
            dbmgtr.migrate_switch_trimming_fixed_size()

        assert dbmgtr.configDB.get_entry("SWITCH_TRIMMING", "GLOBAL") == {"size": "128", "dscp_value": "20"}

    def test_size_is_kept_without_a_platform_dir(self):
        dbmgtr = self.migrator()
        dbmgtr.configDB.set_entry("SWITCH_TRIMMING", "GLOBAL", {"size": "128"})

        with mock.patch.object(device_info, 'get_path_to_platform_dir',
                               side_effect=OSError("Failed to locate platform directory")):
            dbmgtr.migrate_switch_trimming_fixed_size()

        assert dbmgtr.configDB.get_entry("SWITCH_TRIMMING", "GLOBAL") == {"size": "128"}

    def test_wired_into_version_202605_01(self):
        dbmgtr = self.migrator()
        import db_migrator

        with mock.patch.object(db_migrator.DBMigrator, 'migrate_switch_trimming_fixed_size') as mock_migrate, \
                mock.patch.object(db_migrator.DBMigrator, 'migrate_route_performance_knobs'), \
                mock.patch.object(db_migrator.DBMigrator, 'migrate_bgp_neighbor_peer_type_asn_conflict'), \
                mock.patch.object(db_migrator.DBMigrator, 'migrate_dangling_interface_references'), \
                mock.patch.object(db_migrator.DBMigrator, 'migrate_remove_switchport_mode'), \
                mock.patch.object(db_migrator.DBMigrator, 'migrate_router_interface_vlan_conflicts'), \
                mock.patch.object(db_migrator.DBMigrator, 'migrate_vlan_mtu_conflicts'), \
                mock.patch.object(db_migrator.DBMigrator, 'migrate_evpn_nvo_kernel_mode'), \
                mock.patch.object(db_migrator.DBMigrator, 'migrate_orphaned_stp_rows'):
            assert dbmgtr.version_202605_01() is None
        mock_migrate.assert_called_once()


class TestFrrMgmtFrameworkSeparatedPairMigrator(object):
    """
    Separated routing mode with frr_mgmt_framework_config on leaves the bgp
    container without a loaded frr.conf, so the flag is turned off, unless
    minigraph or golden config set it explicitly.
    """

    @classmethod
    def setup_class(cls):
        os.environ['UTILITIES_UNIT_TESTING'] = "2"

    @classmethod
    def teardown_class(cls):
        os.environ['UTILITIES_UNIT_TESTING'] = "0"
        dbconnector.dedicated_dbs['CONFIG_DB'] = None

    def migrator(self, metadata, source=None):
        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(
            mock_db_path, 'config_db', 'dns_nameserver_expected')
        import db_migrator
        dbmgtr = db_migrator.DBMigrator(None)
        dbmgtr.configDB.set_entry('DEVICE_METADATA', 'localhost', dict(metadata, hostname='dut'))
        dbmgtr.config_src_data = source
        return dbmgtr

    def flag(self, dbmgtr):
        return dbmgtr.configDB.get_entry('DEVICE_METADATA', 'localhost').get('frr_mgmt_framework_config')

    @pytest.mark.parametrize('metadata', [
        {'docker_routing_config_mode': 'separated', 'frr_mgmt_framework_config': 'true'},
        {'frr_mgmt_framework_config': 'true'},
    ], ids=['separated', 'mode_unset'])
    def test_separated_with_the_flag_on_turns_it_off(self, metadata):
        dbmgtr = self.migrator(metadata)

        dbmgtr.migrate_frr_mgmt_framework_separated_pair()

        assert self.flag(dbmgtr) == 'false'
        # Nothing else in the row changes.
        row = dbmgtr.configDB.get_entry('DEVICE_METADATA', 'localhost')
        assert row.get('hostname') == 'dut'
        assert row.get('docker_routing_config_mode') == metadata.get('docker_routing_config_mode')

    @pytest.mark.parametrize('metadata,flag', [
        ({'docker_routing_config_mode': 'unified', 'frr_mgmt_framework_config': 'true'}, 'true'),
        ({'docker_routing_config_mode': 'split-unified', 'frr_mgmt_framework_config': 'true'}, 'true'),
        ({'docker_routing_config_mode': 'split', 'frr_mgmt_framework_config': 'true'}, 'true'),
        ({'docker_routing_config_mode': 'separated', 'frr_mgmt_framework_config': 'false'}, 'false'),
        ({'docker_routing_config_mode': 'separated'}, None),
    ], ids=['unified', 'split_unified', 'split', 'separated_off', 'separated_unset'])
    def test_other_pairs_are_left_alone(self, metadata, flag):
        dbmgtr = self.migrator(metadata)

        dbmgtr.migrate_frr_mgmt_framework_separated_pair()

        assert self.flag(dbmgtr) == flag

    def test_an_explicit_flag_from_minigraph_is_kept_with_a_warning(self):
        import db_migrator
        dbmgtr = self.migrator(
            {'docker_routing_config_mode': 'separated', 'frr_mgmt_framework_config': 'true'},
            source={'DEVICE_METADATA': {'localhost': {'docker_routing_config_mode': 'separated',
                                                      'frr_mgmt_framework_config': 'true'}}})

        with mock.patch.object(db_migrator.log, 'log_warning') as warn:
            dbmgtr.migrate_frr_mgmt_framework_separated_pair()

        assert self.flag(dbmgtr) == 'true'
        warn.assert_called_once()
        assert 'frr.conf' in warn.call_args[0][0]

    def test_a_source_without_the_flag_does_not_count_as_explicit(self):
        dbmgtr = self.migrator(
            {'docker_routing_config_mode': 'separated', 'frr_mgmt_framework_config': 'true'},
            source={'DEVICE_METADATA': {'localhost': {'docker_routing_config_mode': 'separated'}}})

        dbmgtr.migrate_frr_mgmt_framework_separated_pair()

        assert self.flag(dbmgtr) == 'false'

    def test_upgrade_path_init_cfg_default_is_undone(self, tmp_path):
        """The upgrade itself: a saved separated config with no flag, an init_cfg
        that turns the flag on, and common_migration_ops merging the two."""
        import db_migrator
        init_cfg = tmp_path / 'init_cfg.json'
        init_cfg.write_text(json.dumps({'DEVICE_METADATA': {'localhost': {
            'docker_routing_config_mode': 'unified', 'frr_mgmt_framework_config': 'true'}}}))
        dbmgtr = self.migrator({'docker_routing_config_mode': 'separated'})

        with mock.patch.object(db_migrator, 'INIT_CFG_FILE', str(init_cfg)):
            dbmgtr.common_migration_ops()

        row = dbmgtr.configDB.get_entry('DEVICE_METADATA', 'localhost')
        # The merge kept the saved mode and added the default flag; the pair is then undone.
        assert row.get('docker_routing_config_mode') == 'separated'
        assert row.get('frr_mgmt_framework_config') == 'false'


class TestPortQosMapGlobalUnsupportedMigrator(object):
    """
    PORT_QOS_MAP|global dscp_to_tc_map is neither created nor kept when this image's
    models refuse a switch-level binding.
    """

    REFUSES = 'db_migrator.models_refuse_global_dscp_to_tc_map'

    @classmethod
    def setup_class(cls):
        os.environ['UTILITIES_UNIT_TESTING'] = "2"
        # Restored in teardown: later classes in this file construct a DBMigrator against
        # whichever stub is in place, and one of them needs the mellanox one.
        cls.saved_version_info = device_info.get_sonic_version_info
        device_info.get_sonic_version_info = get_sonic_version_info_broadcom

    @classmethod
    def teardown_class(cls):
        device_info.get_sonic_version_info = cls.saved_version_info
        os.environ['UTILITIES_UNIT_TESTING'] = "0"
        dbconnector.dedicated_dbs['CONFIG_DB'] = None

    def migrator(self, filename='port_qos_map_global_unsupported_input'):
        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(mock_db_path, 'config_db', filename)
        import db_migrator
        dbmgtr = db_migrator.DBMigrator(None)
        dbmgtr.asic_type = "broadcom"
        dbmgtr.load_yang_models = mock.Mock()
        # The platform gate reads feature_capabilities.json, which the test env has no
        # platform dir for; the model check is what the cases below vary.
        dbmgtr._platform_binds_dscp_to_tc_map_per_port = mock.Mock(return_value=True)
        return dbmgtr

    # The row a switch already carries

    def test_the_map_is_removed_and_other_fields_survive(self):
        dbmgtr = self.migrator()

        with mock.patch(self.REFUSES, return_value=True):
            dbmgtr.migrate_port_qos_map_global_unsupported()

        assert dbmgtr.configDB.get_entry("PORT_QOS_MAP", "global") == {"tc_to_dscp_map": "AZURE"}

    def test_per_port_rows_are_untouched(self):
        dbmgtr = self.migrator()

        with mock.patch(self.REFUSES, return_value=True):
            dbmgtr.migrate_port_qos_map_global_unsupported()

        assert dbmgtr.configDB.get_entry("PORT_QOS_MAP", "Ethernet0") == {
            "dscp_to_tc_map": "AZURE", "pfc_enable": "3,4"}
        assert dbmgtr.configDB.get_entry("PORT_QOS_MAP", "Ethernet4") == {"pfc_enable": "3,4"}

    def test_row_with_only_the_map_is_removed(self):
        dbmgtr = self.migrator()
        dbmgtr.configDB.set_entry("PORT_QOS_MAP", "global", {"dscp_to_tc_map": "AZURE"})

        with mock.patch(self.REFUSES, return_value=True):
            dbmgtr.migrate_port_qos_map_global_unsupported()

        assert dbmgtr.configDB.get_entry("PORT_QOS_MAP", "global") == {}

    def test_running_again_changes_nothing(self):
        dbmgtr = self.migrator()

        with mock.patch(self.REFUSES, return_value=True):
            dbmgtr.migrate_port_qos_map_global_unsupported()
            with mock.patch.object(dbmgtr.configDB, 'set_entry') as mock_set:
                dbmgtr.migrate_port_qos_map_global_unsupported()

        mock_set.assert_not_called()
        dbmgtr.load_yang_models.assert_called_once_with()
        assert dbmgtr.configDB.get_entry("PORT_QOS_MAP", "global") == {"tc_to_dscp_map": "AZURE"}

    def test_the_map_is_kept_when_the_models_accept_it(self):
        dbmgtr = self.migrator()

        with mock.patch(self.REFUSES, return_value=False):
            dbmgtr.migrate_port_qos_map_global_unsupported()

        assert dbmgtr.configDB.get_entry("PORT_QOS_MAP", "global") == {
            "dscp_to_tc_map": "AZURE", "tc_to_dscp_map": "AZURE"}

    def test_the_map_is_kept_when_the_models_fail_to_load(self):
        dbmgtr = self.migrator()
        dbmgtr.load_yang_models = mock.Mock(return_value=None)

        dbmgtr.migrate_port_qos_map_global_unsupported()

        assert dbmgtr.configDB.get_entry("PORT_QOS_MAP", "global") == {
            "dscp_to_tc_map": "AZURE", "tc_to_dscp_map": "AZURE"}

    def test_wired_into_version_202605_01(self):
        dbmgtr = self.migrator()
        # Stub every migration, so ones added to the handler later cannot fail this test.
        with contextlib.ExitStack() as stack:
            stubs = {name: stack.enter_context(mock.patch.object(dbmgtr, name))
                     for name in dir(dbmgtr) if name.startswith('migrate_')}
            assert dbmgtr.version_202605_01() is None
        stubs['migrate_port_qos_map_global_unsupported'].assert_called_once_with()

    # The saved file, which nhcli seeds from

    def test_the_saved_file_is_repaired_when_config_db_is_already_clean(self, tmp_path):
        dbmgtr = self.migrator()
        dbmgtr.configDB.set_entry("PORT_QOS_MAP", "global", {"tc_to_dscp_map": "AZURE"})
        saved = tmp_path / "config_db.json"
        saved.write_text(json.dumps(
            {"PORT_QOS_MAP": {"global": {"dscp_to_tc_map": "AZURE", "tc_to_dscp_map": "AZURE"}}}))

        with mock.patch("db_migrator.CONFIG_DB_FILE", str(saved)), \
                mock.patch(self.REFUSES, return_value=True):
            dbmgtr.migrate_port_qos_map_global_unsupported()

        assert json.loads(saved.read_text())["PORT_QOS_MAP"]["global"] == {"tc_to_dscp_map": "AZURE"}

    def test_the_saved_file_is_not_rewritten_without_the_row(self, tmp_path):
        dbmgtr = self.migrator()
        dbmgtr.configDB.set_entry("PORT_QOS_MAP", "global", {"tc_to_dscp_map": "AZURE"})
        saved = tmp_path / "config_db.json"
        saved.write_text(json.dumps({"PORT_QOS_MAP": {"global": {"tc_to_dscp_map": "AZURE"}}}))
        before = saved.read_text()

        with mock.patch("db_migrator.CONFIG_DB_FILE", str(saved)), \
                mock.patch(self.REFUSES, return_value=True) as refuses:
            dbmgtr.migrate_port_qos_map_global_unsupported()

        assert saved.read_text() == before
        refuses.assert_not_called()

    def test_the_models_are_not_loaded_on_a_platform_that_binds_switch_wide(self):
        dbmgtr = self.migrator()
        dbmgtr._platform_binds_dscp_to_tc_map_per_port = mock.Mock(return_value=False)

        with mock.patch(self.REFUSES) as refuses:
            dbmgtr.migrate_port_qos_map_global_unsupported()

        refuses.assert_not_called()
        dbmgtr.load_yang_models.assert_not_called()
        assert dbmgtr.configDB.get_entry("PORT_QOS_MAP", "global") == {
            "dscp_to_tc_map": "AZURE", "tc_to_dscp_map": "AZURE"}

    # The platform gate, read from a real feature_capabilities.json

    @staticmethod
    def platform_dir(tmp_path, capabilities):
        platform = tmp_path / "platform"
        platform.mkdir(exist_ok=True)
        capabilities_file = platform / "feature_capabilities.json"
        if capabilities is None:
            capabilities_file.unlink(missing_ok=True)
        else:
            capabilities_file.write_text(json.dumps(capabilities))
        return platform

    def gate(self, dbmgtr, tmp_path, capabilities):
        import db_migrator
        platform = self.platform_dir(tmp_path, capabilities)
        with mock.patch.object(db_migrator.device_info, 'get_path_to_platform_dir',
                               return_value=str(platform)):
            return db_migrator.DBMigrator._platform_binds_dscp_to_tc_map_per_port(dbmgtr)

    def test_the_gate_is_on_when_the_platform_binds_per_port(self, tmp_path):
        dbmgtr = self.migrator()

        assert self.gate(dbmgtr, tmp_path, {
            "qos_capabilities": {"max_tc": 7, "dscp_to_tc_map_requires_port_binding": True}}) is True

    def test_the_gate_is_off_when_the_platform_binds_switch_wide(self, tmp_path):
        dbmgtr = self.migrator()

        assert self.gate(dbmgtr, tmp_path, {
            "qos_capabilities": {"dscp_to_tc_map_requires_port_binding": False}}) is False

    def test_the_gate_is_off_when_the_capability_is_absent(self, tmp_path):
        dbmgtr = self.migrator()

        assert self.gate(dbmgtr, tmp_path, {"qos_capabilities": {"max_tc": 7}}) is False
        assert self.gate(dbmgtr, tmp_path, {}) is False

    def test_the_gate_is_off_without_a_capabilities_file(self, tmp_path):
        dbmgtr = self.migrator()

        assert self.gate(dbmgtr, tmp_path, None) is False

    # A saved file that cannot be read or written is logged, never raised: this runs at boot

    def test_a_file_that_cannot_be_read_is_logged(self, tmp_path):
        # A directory where the file belongs. The repair runs after the peek, so the
        # saved file can change underneath it.
        import db_migrator
        dbmgtr = self.migrator()
        gone = tmp_path / "config_db.json"
        gone.mkdir()

        with mock.patch("db_migrator.CONFIG_DB_FILE", str(gone)), \
                mock.patch.object(db_migrator.log, 'log_error') as log_error:
            dbmgtr._drop_global_dscp_to_tc_map_from_saved_file()

        assert log_error.call_count == 1

    def test_a_file_the_row_has_already_left_is_not_rewritten(self, tmp_path):
        # The repair runs after the peek, so the row can leave the file in between.
        dbmgtr = self.migrator()
        saved = tmp_path / "config_db.json"
        saved.write_text(json.dumps({"PORT_QOS_MAP": {"global": {"tc_to_dscp_map": "AZURE"}}}))
        before = saved.read_text()

        with mock.patch("db_migrator.CONFIG_DB_FILE", str(saved)):
            dbmgtr._drop_global_dscp_to_tc_map_from_saved_file()

        assert saved.read_text() == before

    def test_the_saved_file_survives_a_failed_write(self, tmp_path):
        import db_migrator
        dbmgtr = self.migrator()
        saved = tmp_path / "config_db.json"
        saved.write_text(json.dumps({"PORT_QOS_MAP": {"global": {"dscp_to_tc_map": "AZURE"}}}))
        before = saved.read_text()

        with mock.patch("db_migrator.CONFIG_DB_FILE", str(saved)), \
                mock.patch("db_migrator.json.dump", side_effect=OSError("no space left")), \
                mock.patch.object(db_migrator.log, 'log_error') as log_error:
            dbmgtr._drop_global_dscp_to_tc_map_from_saved_file()

        assert log_error.call_count == 1
        assert saved.read_text() == before
        assert list(tmp_path.iterdir()) == [saved]

    def test_a_temp_file_that_cannot_be_created_is_logged(self, tmp_path):
        # A directory where the temp file belongs: the write fails before there is a
        # temp file to remove, and the cleanup must not raise over its absence.
        import db_migrator
        dbmgtr = self.migrator()
        saved = tmp_path / "config_db.json"
        saved.write_text(json.dumps({"PORT_QOS_MAP": {"global": {"dscp_to_tc_map": "AZURE"}}}))
        before = saved.read_text()
        (tmp_path / "config_db.json.tmp").mkdir()

        with mock.patch("db_migrator.CONFIG_DB_FILE", str(saved)), \
                mock.patch.object(db_migrator.log, 'log_error') as log_error:
            dbmgtr._drop_global_dscp_to_tc_map_from_saved_file()

        assert log_error.call_count == 1
        assert saved.read_text() == before

    def test_the_saved_file_keeps_its_mode(self, tmp_path):
        dbmgtr = self.migrator()
        saved = tmp_path / "config_db.json"
        saved.write_text(json.dumps({"PORT_QOS_MAP": {"global": {"dscp_to_tc_map": "AZURE"}}}))
        saved.chmod(0o640)

        with mock.patch("db_migrator.CONFIG_DB_FILE", str(saved)):
            dbmgtr._drop_global_dscp_to_tc_map_from_saved_file()

        assert saved.stat().st_mode & 0o777 == 0o640
        assert json.loads(saved.read_text()) == {}

    def test_the_saved_file_is_left_alone_outside_the_default_namespace(self, tmp_path):
        dbmgtr = self.migrator()
        dbmgtr.namespace = "asic0"
        saved = tmp_path / "config_db.json"
        saved.write_text(json.dumps({"PORT_QOS_MAP": {"global": {"dscp_to_tc_map": "AZURE"}}}))
        before = saved.read_text()

        with mock.patch("db_migrator.CONFIG_DB_FILE", str(saved)), \
                mock.patch(self.REFUSES, return_value=True):
            dbmgtr.migrate_port_qos_map_global_unsupported()

        assert saved.read_text() == before

    def test_the_saved_file_is_repaired_even_when_the_config_db_write_fails(self, tmp_path):
        import db_migrator
        dbmgtr = self.migrator()
        saved = tmp_path / "config_db.json"
        saved.write_text(json.dumps({"PORT_QOS_MAP": {"global": {"dscp_to_tc_map": "AZURE"}}}))

        with mock.patch("db_migrator.CONFIG_DB_FILE", str(saved)), \
                mock.patch.object(dbmgtr.configDB, 'set_entry', side_effect=RuntimeError("redis down")), \
                mock.patch.object(db_migrator.log, 'log_error') as log_error, \
                mock.patch(self.REFUSES, return_value=True):
            dbmgtr.migrate_port_qos_map_global_unsupported()

        assert log_error.call_count == 1
        assert json.loads(saved.read_text()) == {}

    # The row version_2_0_0 would otherwise create

    def test_the_row_is_not_created_when_the_models_refuse_it(self):
        dbmgtr = self.migrator('qos_map_table_global_input')
        assert dbmgtr.configDB.get_keys("DSCP_TO_TC_MAP") == ["AZURE"]

        with mock.patch(self.REFUSES, return_value=True):
            dbmgtr.migrate_port_qos_map_global()

        assert dbmgtr.configDB.get_table("PORT_QOS_MAP") == {}

    def test_the_row_is_still_created_when_the_models_accept_it(self):
        dbmgtr = self.migrator('qos_map_table_global_input')

        with mock.patch(self.REFUSES, return_value=False):
            dbmgtr.migrate_port_qos_map_global()

        assert dbmgtr.configDB.get_entry("PORT_QOS_MAP", "global") == {"dscp_to_tc_map": "AZURE"}

    def test_the_models_are_not_loaded_when_there_is_no_row_to_create(self):
        # load_yang_models takes a while, so the guard runs only once there is a write to gate.
        dbmgtr = self.migrator()

        dbmgtr.migrate_port_qos_map_global()

        dbmgtr.load_yang_models.assert_not_called()


class TestPfcAsymUnsupportedMigrator(object):
    """
    PORT pfc_asym "on" is set back to "off": asymmetric PFC is unsupported.
    """

    @classmethod
    def setup_class(cls):
        os.environ['UTILITIES_UNIT_TESTING'] = "2"

    @classmethod
    def teardown_class(cls):
        os.environ['UTILITIES_UNIT_TESTING'] = "0"
        dbconnector.dedicated_dbs['CONFIG_DB'] = None

    def migrator(self):
        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(
            mock_db_path, 'config_db', 'pfc_asym_unsupported_input')
        import db_migrator
        return db_migrator.DBMigrator(None)

    def test_on_is_set_to_off_and_other_ports_are_kept(self):
        dbmgtr = self.migrator()
        assert dbmgtr.configDB.get_entry("PORT", "Ethernet0")["pfc_asym"] == "on"

        dbmgtr.migrate_pfc_asym_unsupported()

        assert dbmgtr.configDB.get_entry("PORT", "Ethernet0") == {"lanes": "0,1", "mtu": "9100", "pfc_asym": "off"}
        assert dbmgtr.configDB.get_entry("PORT", "Ethernet4") == {"lanes": "2,3", "pfc_asym": "off"}
        assert dbmgtr.configDB.get_entry("PORT", "Ethernet8") == {"lanes": "4,5"}

    def test_running_again_changes_nothing(self):
        dbmgtr = self.migrator()
        assert dbmgtr.configDB.get_entry("PORT", "Ethernet0")["pfc_asym"] == "on"

        dbmgtr.migrate_pfc_asym_unsupported()
        with mock.patch.object(dbmgtr.configDB, 'mod_entry') as mock_mod:
            dbmgtr.migrate_pfc_asym_unsupported()

        mock_mod.assert_not_called()
        assert dbmgtr.configDB.get_entry("PORT", "Ethernet0")["pfc_asym"] == "off"

    def test_wired_into_version_202605_01(self):
        dbmgtr = self.migrator()
        # Stub every migration, so ones added to the handler later cannot fail this test.
        with contextlib.ExitStack() as stack:
            stubs = {name: stack.enter_context(mock.patch.object(dbmgtr, name))
                     for name in dir(dbmgtr) if name.startswith('migrate_')}
            assert dbmgtr.version_202605_01() is None
        stubs['migrate_pfc_asym_unsupported'].assert_called_once_with()


class TestHeadroomTypeOutsideDynamicModelMigrator(object):
    """
    A BUFFER_PROFILE headroom_type other than static is dropped outside the dynamic buffer model.
    """

    @classmethod
    def setup_class(cls):
        os.environ['UTILITIES_UNIT_TESTING'] = "2"

    @classmethod
    def teardown_class(cls):
        os.environ['UTILITIES_UNIT_TESTING'] = "0"
        dbconnector.dedicated_dbs['CONFIG_DB'] = None

    def migrator(self):
        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(
            mock_db_path, 'config_db', 'headroom_type_outside_dynamic_model_input')
        import db_migrator
        return db_migrator.DBMigrator(None)

    def test_dynamic_is_dropped_and_other_profiles_are_kept(self):
        dbmgtr = self.migrator()
        assert dbmgtr.configDB.get_entry("BUFFER_PROFILE", "pg_lossless_profile")["headroom_type"] == "dynamic"

        dbmgtr.migrate_headroom_type_outside_dynamic_model()

        assert dbmgtr.configDB.get_entry("BUFFER_PROFILE", "pg_lossless_profile") == {
            "pool": "ingress_lossless_pool", "xon": "18432", "xoff": "32768", "size": "18432", "dynamic_th": "0"}
        assert dbmgtr.configDB.get_entry("BUFFER_PROFILE", "static_profile") == {
            "pool": "ingress_lossless_pool", "size": "0", "headroom_type": "static"}
        assert dbmgtr.configDB.get_entry("BUFFER_PROFILE", "egress_lossy_profile") == {
            "pool": "egress_lossy_pool", "size": "0", "dynamic_th": "3"}
        assert "bare_profile" not in dbmgtr.configDB.get_keys("BUFFER_PROFILE")

    def test_dynamic_model_is_untouched(self):
        dbmgtr = self.migrator()
        dbmgtr.configDB.mod_entry("DEVICE_METADATA", "localhost", {"buffer_model": "dynamic"})

        with mock.patch.object(dbmgtr.configDB, 'set_entry') as mock_set:
            dbmgtr.migrate_headroom_type_outside_dynamic_model()

        mock_set.assert_not_called()
        assert dbmgtr.configDB.get_entry("BUFFER_PROFILE", "pg_lossless_profile")["headroom_type"] == "dynamic"

    def test_running_again_changes_nothing(self):
        dbmgtr = self.migrator()
        assert dbmgtr.configDB.get_entry("BUFFER_PROFILE", "pg_lossless_profile")["headroom_type"] == "dynamic"

        dbmgtr.migrate_headroom_type_outside_dynamic_model()
        with mock.patch.object(dbmgtr.configDB, 'set_entry') as mock_set:
            dbmgtr.migrate_headroom_type_outside_dynamic_model()

        mock_set.assert_not_called()

    def test_a_failed_write_is_logged_and_the_rest_continue(self):
        dbmgtr = self.migrator()
        real_set_entry = dbmgtr.configDB.set_entry

        def set_entry(table, key, data):
            if key == "bare_profile":
                raise RuntimeError("redis is gone")
            real_set_entry(table, key, data)

        with mock.patch.object(dbmgtr.configDB, 'set_entry', side_effect=set_entry), \
                mock.patch('db_migrator.log') as mock_log:
            dbmgtr.migrate_headroom_type_outside_dynamic_model()

        mock_log.log_error.assert_called_once_with(
            "Failed to drop headroom_type from BUFFER_PROFILE|bare_profile: redis is gone")
        assert "headroom_type" not in dbmgtr.configDB.get_entry("BUFFER_PROFILE", "pg_lossless_profile")

    def test_wired_into_version_202605_01(self):
        dbmgtr = self.migrator()
        # Stub every migration, so ones added to the handler later cannot fail this test.
        with contextlib.ExitStack() as stack:
            stubs = {name: stack.enter_context(mock.patch.object(dbmgtr, name))
                     for name in dir(dbmgtr) if name.startswith('migrate_')}
            assert dbmgtr.version_202605_01() is None
        stubs['migrate_headroom_type_outside_dynamic_model'].assert_called_once_with()


class TestEmptyBgpAuthPasswordMigrator(object):
    """
    An empty BGP auth_password is dropped from the tables whose models refuse it.
    """

    @classmethod
    def setup_class(cls):
        os.environ['UTILITIES_UNIT_TESTING'] = "2"

    @classmethod
    def teardown_class(cls):
        os.environ['UTILITIES_UNIT_TESTING'] = "0"
        dbconnector.dedicated_dbs['CONFIG_DB'] = None

    def migrator(self):
        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(
            mock_db_path, 'config_db', 'empty_bgp_auth_password_input')
        import db_migrator
        dbmgtr = db_migrator.DBMigrator(None)
        dbmgtr.load_yang_models = mock.Mock()
        return dbmgtr

    def test_empty_password_is_dropped_and_other_fields_are_kept(self):
        dbmgtr = self.migrator()
        assert dbmgtr.configDB.get_entry("BGP_NEIGHBOR", ("default", "10.0.0.1"))["auth_password"] == ""

        with mock.patch('db_migrator.tables_refusing_empty_bgp_auth_password',
                        return_value=['BGP_NEIGHBOR', 'BGP_PEER_GROUP']):
            dbmgtr.migrate_empty_bgp_auth_password()

        assert dbmgtr.configDB.get_entry("BGP_NEIGHBOR", ("default", "10.0.0.1")) == {"asn": "65001"}
        assert dbmgtr.configDB.get_entry("BGP_NEIGHBOR", "10.0.0.3") == {"asn": "65002", "auth_password": "secret"}
        assert dbmgtr.configDB.get_entry("BGP_PEER_GROUP", ("default", "PG")) == {"admin_status": "up"}
        assert ("default", "PG2") not in dbmgtr.configDB.get_table("BGP_PEER_GROUP")

    def test_empty_password_is_kept_when_the_models_accept_it(self):
        dbmgtr = self.migrator()
        with mock.patch('db_migrator.tables_refusing_empty_bgp_auth_password', return_value=['BGP_PEER_GROUP']):
            dbmgtr.migrate_empty_bgp_auth_password()

        assert dbmgtr.configDB.get_entry("BGP_NEIGHBOR", ("default", "10.0.0.1")) == \
            {"asn": "65001", "auth_password": ""}
        assert dbmgtr.configDB.get_entry("BGP_PEER_GROUP", ("default", "PG")) == {"admin_status": "up"}

    def test_running_again_changes_nothing(self):
        dbmgtr = self.migrator()
        with mock.patch('db_migrator.tables_refusing_empty_bgp_auth_password',
                        return_value=['BGP_NEIGHBOR', 'BGP_PEER_GROUP']):
            dbmgtr.migrate_empty_bgp_auth_password()
            with mock.patch.object(dbmgtr.configDB, 'set_entry') as mock_set:
                dbmgtr.migrate_empty_bgp_auth_password()

        mock_set.assert_not_called()
        dbmgtr.load_yang_models.assert_called_once_with()

    def test_wired_into_version_202605_01(self):
        dbmgtr = self.migrator()
        # Stub every migration, so ones added to the handler later cannot fail this test.
        with contextlib.ExitStack() as stack:
            stubs = {name: stack.enter_context(mock.patch.object(dbmgtr, name))
                     for name in dir(dbmgtr) if name.startswith('migrate_')}
            assert dbmgtr.version_202605_01() is None
        stubs['migrate_empty_bgp_auth_password'].assert_called_once_with()


class TestLoggerRequireManualRefreshMigrator(object):
    """
    require_manual_refresh is process state and is dropped from LOGGER rows.
    """

    @classmethod
    def setup_class(cls):
        os.environ['UTILITIES_UNIT_TESTING'] = "2"

    @classmethod
    def teardown_class(cls):
        os.environ['UTILITIES_UNIT_TESTING'] = "0"
        dbconnector.dedicated_dbs['CONFIG_DB'] = None

    def migrator(self):
        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(
            mock_db_path, 'config_db', 'logger_require_manual_refresh_input')
        import db_migrator
        with mock.patch.object(device_info, 'get_sonic_version_info', return_value={'asic_type': 'vs'}):
            return db_migrator.DBMigrator(None)

    def test_field_is_dropped_and_other_fields_are_kept(self):
        dbmgtr = self.migrator()
        dbmgtr.migrate_logger_require_manual_refresh()

        logger = dbmgtr.configDB.get_table('LOGGER')
        assert logger['xcvrd'] == {'LOGLEVEL': 'NOTICE'}
        assert logger['orchagent'] == {'LOGLEVEL': 'INFO', 'LOGOUTPUT': 'SYSLOG'}
        assert 'only_refresh' not in logger

    def test_running_again_changes_nothing(self):
        dbmgtr = self.migrator()
        dbmgtr.migrate_logger_require_manual_refresh()
        with mock.patch.object(dbmgtr.configDB, 'set_entry') as mock_set:
            dbmgtr.migrate_logger_require_manual_refresh()
        mock_set.assert_not_called()

    def test_read_failure_is_logged_and_does_not_raise(self):
        dbmgtr = self.migrator()
        with mock.patch.object(dbmgtr.configDB, 'get_table', side_effect=RuntimeError('boom')), \
                mock.patch.object(dbmgtr.configDB, 'set_entry') as mock_set, \
                mock.patch('db_migrator.log') as mock_log:
            dbmgtr.migrate_logger_require_manual_refresh()
        mock_set.assert_not_called()
        mock_log.log_error.assert_called_once()

    def test_row_write_failure_does_not_stop_other_rows(self):
        dbmgtr = self.migrator()
        real_set = dbmgtr.configDB.set_entry

        def set_entry(table, key, value):
            if key == 'xcvrd':
                raise RuntimeError('boom')
            return real_set(table, key, value)

        with mock.patch.object(dbmgtr.configDB, 'set_entry', side_effect=set_entry), \
                mock.patch('db_migrator.log') as mock_log:
            dbmgtr.migrate_logger_require_manual_refresh()
        mock_log.log_error.assert_called_once()
        logger = dbmgtr.configDB.get_table('LOGGER')
        assert logger['xcvrd'] == {'LOGLEVEL': 'NOTICE', 'require_manual_refresh': 'true'}
        assert 'only_refresh' not in logger

    def test_wired_into_version_202605_01(self):
        dbmgtr = self.migrator()
        with contextlib.ExitStack() as stack:
            stubs = {name: stack.enter_context(mock.patch.object(dbmgtr, name))
                     for name in dir(dbmgtr) if name.startswith('migrate_')}
            assert dbmgtr.version_202605_01() is None
        stubs['migrate_logger_require_manual_refresh'].assert_called_once_with()


class TestPortShaperBurstMigrator(object):
    LIMIT = 2097151

    @classmethod
    def setup_class(cls):
        os.environ['UTILITIES_UNIT_TESTING'] = "2"

    @classmethod
    def teardown_class(cls):
        os.environ['UTILITIES_UNIT_TESTING'] = "0"
        dbconnector.dedicated_dbs['CONFIG_DB'] = None

    def make_migrator(self, hwsku="NH-5010-F-O64", asic_type="broadcom"):
        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(mock_db_path, 'config_db', 'empty-config-input')
        import db_migrator
        with mock.patch.object(device_info, "get_sonic_version_info", get_sonic_version_info_broadcom):
            dbmgtr = db_migrator.DBMigrator(None)
        dbmgtr.asic_type = asic_type
        dbmgtr.hwsku = hwsku
        return dbmgtr

    def add_scheduler(self, dbmgtr, name, pbs, meter_type=None, port=None):
        entry = {"cir": "1", "pir": "262500000", "pbs": str(pbs)}
        if meter_type:
            entry["meter_type"] = meter_type
        dbmgtr.configDB.set_entry("SCHEDULER", name, entry)
        if port:
            dbmgtr.configDB.mod_entry("PORT_QOS_MAP", port, {"scheduler": name})

    def pbs(self, dbmgtr, name):
        return dbmgtr.configDB.get_entry("SCHEDULER", name).get("pbs")

    @pytest.mark.parametrize("hwsku", ["NH-5010-F-O64", "NH-5210"])
    @pytest.mark.parametrize("meter_type", [None, "bytes", "packets"])
    def test_over_limit_port_burst_is_capped(self, hwsku, meter_type):
        dbmgtr = self.make_migrator(hwsku)
        self.add_scheduler(dbmgtr, "over", 2625000, meter_type, port="Ethernet0")
        self.add_scheduler(dbmgtr, "at_limit", self.LIMIT, meter_type, port="Ethernet4")
        dbmgtr.migrate_port_shaper_burst()
        assert self.pbs(dbmgtr, "over") == str(self.LIMIT)
        assert self.pbs(dbmgtr, "at_limit") == str(self.LIMIT)
        # the other fields are left as they were
        assert dbmgtr.configDB.get_entry("SCHEDULER", "over")["pir"] == "262500000"

    def test_queue_bound_and_unbound_schedulers_left_alone(self):
        dbmgtr = self.make_migrator()
        self.add_scheduler(dbmgtr, "queue_only", 2625000)
        dbmgtr.configDB.set_entry("QUEUE", "Ethernet0|3", {"scheduler": "queue_only"})
        self.add_scheduler(dbmgtr, "unbound", 2625000)
        dbmgtr.migrate_port_shaper_burst()
        assert self.pbs(dbmgtr, "queue_only") == "2625000"
        assert self.pbs(dbmgtr, "unbound") == "2625000"

    @pytest.mark.parametrize("hwsku,asic_type", [("NH-4010-F", "broadcom"), ("NH-5010-F-O64", "mellanox"),
                                                 ("unknown-sku", "broadcom")])
    def test_other_asics_not_limited(self, hwsku, asic_type):
        dbmgtr = self.make_migrator(hwsku, asic_type)
        self.add_scheduler(dbmgtr, "over", 2625000, port="Ethernet0")
        dbmgtr.migrate_port_shaper_burst()
        assert self.pbs(dbmgtr, "over") == "2625000"

    def test_missing_gcu_conf_not_limited(self):
        dbmgtr = self.make_migrator()
        self.add_scheduler(dbmgtr, "over", 2625000, port="Ethernet0")
        with mock.patch("importlib.util.find_spec", return_value=None):
            dbmgtr.migrate_port_shaper_burst()
        assert self.pbs(dbmgtr, "over") == "2625000"

    def test_is_idempotent(self):
        dbmgtr = self.make_migrator()
        self.add_scheduler(dbmgtr, "over", 2625000, port="Ethernet0")
        dbmgtr.migrate_port_shaper_burst()
        with mock.patch.object(dbmgtr.configDB, "mod_entry", wraps=dbmgtr.configDB.mod_entry) as mod_entry:
            dbmgtr.migrate_port_shaper_burst()
        mod_entry.assert_not_called()
        assert self.pbs(dbmgtr, "over") == str(self.LIMIT)

    def test_db_error_is_logged_not_raised(self):
        dbmgtr = self.make_migrator()
        import db_migrator
        with mock.patch.object(dbmgtr.configDB, "get_table", side_effect=RuntimeError("redis down")), \
             mock.patch.object(db_migrator.log, "log_error") as log_error:
            dbmgtr.migrate_port_shaper_burst()
        log_error.assert_called_once()

    def test_wired_into_common_migration_ops(self):
        dbmgtr = self.make_migrator()
        import db_migrator

        with patch_common_migration_ops_except(db_migrator, 'migrate_port_shaper_burst') as mock_migrate:
            dbmgtr.common_migration_ops()

        mock_migrate.assert_called_once()


class TestHwSflowCollectorsMigrator(object):
    """
    HW sFlow is turned off when two collectors are in the default VRF, or one
    is outside it, and the models refuse that.
    """

    @classmethod
    def setup_class(cls):
        os.environ['UTILITIES_UNIT_TESTING'] = "2"

    @classmethod
    def teardown_class(cls):
        os.environ['UTILITIES_UNIT_TESTING'] = "0"
        dbconnector.dedicated_dbs['CONFIG_DB'] = None

    def migrator(self):
        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(
            mock_db_path, 'config_db', 'hw_sflow_collectors_input')
        import db_migrator
        dbmgtr = db_migrator.DBMigrator(None)
        dbmgtr.load_yang_models = mock.Mock()
        return dbmgtr

    def test_hw_mode_is_disabled_and_collectors_kept(self):
        dbmgtr = self.migrator()
        with mock.patch('db_migrator.models_limit_hw_sflow_collectors', return_value=True):
            dbmgtr.migrate_hw_sflow_collectors()

        assert dbmgtr.configDB.get_entry("SFLOW", "global") == {
            "admin_state": "up", "hardware_accelerated": "disable"}
        assert set(dbmgtr.configDB.get_table("SFLOW_COLLECTOR")) == {"col1", "col2", "col3"}

    def test_hw_mode_is_kept_when_the_models_accept_it(self):
        dbmgtr = self.migrator()
        with mock.patch('db_migrator.models_limit_hw_sflow_collectors', return_value=False), \
                mock.patch('db_migrator.models_limit_hw_sflow_collector_vrf', return_value=False):
            dbmgtr.migrate_hw_sflow_collectors()

        assert dbmgtr.configDB.get_entry("SFLOW", "global")["hardware_accelerated"] == "enable"

    def test_one_default_vrf_collector_loads_no_models(self):
        dbmgtr = self.migrator()
        dbmgtr.configDB.set_entry("SFLOW_COLLECTOR", "col2", None)
        dbmgtr.configDB.set_entry("SFLOW_COLLECTOR", "col3", None)
        with mock.patch('db_migrator.models_limit_hw_sflow_collectors', return_value=True), \
                mock.patch('db_migrator.models_limit_hw_sflow_collector_vrf', return_value=True):
            dbmgtr.migrate_hw_sflow_collectors()

        assert dbmgtr.configDB.get_entry("SFLOW", "global")["hardware_accelerated"] == "enable"
        dbmgtr.load_yang_models.assert_not_called()

    @pytest.mark.parametrize('extra_default', [False, True], ids=['mgmt-only', 'default-and-mgmt'])
    def test_mgmt_vrf_collector_disables_hw_mode(self, extra_default):
        dbmgtr = self.migrator()
        dbmgtr.configDB.set_entry("SFLOW_COLLECTOR", "col2", None)
        if not extra_default:
            dbmgtr.configDB.set_entry("SFLOW_COLLECTOR", "col1", None)
        with mock.patch('db_migrator.models_limit_hw_sflow_collectors', return_value=True), \
                mock.patch('db_migrator.models_limit_hw_sflow_collector_vrf', return_value=True), \
                mock.patch('db_migrator.log.log_notice') as notice:
            dbmgtr.migrate_hw_sflow_collectors()

        assert dbmgtr.configDB.get_entry("SFLOW", "global") == {
            "admin_state": "up", "hardware_accelerated": "disable"}
        assert "col3" in dbmgtr.configDB.get_table("SFLOW_COLLECTOR")
        notice.assert_called_once_with("SFLOW|global hardware_accelerated set to disable because HW sFlow "
                                       "sends to the default VRF only and col3 is in another VRF")

    def test_mgmt_vrf_collector_is_kept_by_models_without_the_vrf_must(self):
        dbmgtr = self.migrator()
        dbmgtr.configDB.set_entry("SFLOW_COLLECTOR", "col2", None)
        with mock.patch('db_migrator.models_limit_hw_sflow_collectors', return_value=True), \
                mock.patch('db_migrator.models_limit_hw_sflow_collector_vrf', return_value=False):
            dbmgtr.migrate_hw_sflow_collectors()

        assert dbmgtr.configDB.get_entry("SFLOW", "global")["hardware_accelerated"] == "enable"

    def test_running_again_changes_nothing(self):
        dbmgtr = self.migrator()
        with mock.patch('db_migrator.models_limit_hw_sflow_collectors', return_value=True), \
                mock.patch('db_migrator.models_limit_hw_sflow_collector_vrf', return_value=True):
            dbmgtr.migrate_hw_sflow_collectors()
            with mock.patch.object(dbmgtr.configDB, 'mod_entry') as mock_mod:
                dbmgtr.migrate_hw_sflow_collectors()

        mock_mod.assert_not_called()
        dbmgtr.load_yang_models.assert_called_once_with()

    def test_config_breaking_both_rules_is_turned_off_and_logged_once(self):
        # The input has two default-VRF collectors (col1, col2) and one in mgmt (col3).
        dbmgtr = self.migrator()
        with mock.patch('db_migrator.models_limit_hw_sflow_collectors', return_value=True), \
                mock.patch('db_migrator.models_limit_hw_sflow_collector_vrf', return_value=True), \
                mock.patch('db_migrator.log.log_notice') as notice, \
                mock.patch.object(dbmgtr.configDB, 'mod_entry', wraps=dbmgtr.configDB.mod_entry) as mod_entry:
            dbmgtr.migrate_hw_sflow_collectors()

        mod_entry.assert_called_once_with("SFLOW", "global", {'hardware_accelerated': 'disable'})
        notice.assert_called_once_with("SFLOW|global hardware_accelerated set to disable because HW sFlow uses "
                                       "one collector and the default VRF has 2 (col1, col2)")

    def test_wired_into_version_202605_01(self):
        dbmgtr = self.migrator()
        # Stub every migration, so ones added to the handler later cannot fail this test.
        with contextlib.ExitStack() as stack:
            stubs = {name: stack.enter_context(mock.patch.object(dbmgtr, name))
                     for name in dir(dbmgtr) if name.startswith('migrate_')}
            assert dbmgtr.version_202605_01() is None
        stubs['migrate_hw_sflow_collectors'].assert_called_once_with()


class TestSnmpVrfConflictsMigrator(object):
    """
    An SNMP agent or trap row whose VRF the models refuse is repaired or dropped.
    """

    @classmethod
    def setup_class(cls):
        os.environ['UTILITIES_UNIT_TESTING'] = "2"

    @classmethod
    def teardown_class(cls):
        os.environ['UTILITIES_UNIT_TESTING'] = "0"
        dbconnector.dedicated_dbs['CONFIG_DB'] = None

    AGENTS = {
        ("10.0.0.1", "161", "mgmt"), ("10.0.0.2", "161", "Vrf_gone"), ("10.0.0.3", "161", "Vrf_data"),
        ("10.0.0.4", "", "default"), ("10.0.0.4", "161", "default"),
    }

    def migrator(self):
        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(mock_db_path, 'config_db', 'snmp_vrf_conflicts_input')
        import db_migrator
        dbmgtr = db_migrator.DBMigrator(None)
        dbmgtr.load_yang_models = mock.Mock()
        return dbmgtr

    def test_refused_rows_are_repaired_or_dropped_and_the_others_kept(self):
        dbmgtr = self.migrator()
        assert set(dbmgtr.configDB.get_table("SNMP_AGENT_ADDRESS_CONFIG")) == self.AGENTS

        with mock.patch('db_migrator.models_refuse_snmp_vrf_conflicts', return_value=True), \
                mock.patch('db_migrator.log') as mock_log:
            dbmgtr.migrate_snmp_vrf_conflicts()

        assert set(dbmgtr.configDB.get_table("SNMP_AGENT_ADDRESS_CONFIG")) == {
            ("10.0.0.1", "161", "default"), ("10.0.0.3", "161", "Vrf_data"), ("10.0.0.4", "161", "default"),
        }
        traps = dbmgtr.configDB.get_table("SNMP_TRAP_CONFIG")
        assert set(traps) == {"v2TrapDest", "v3TrapDest"}
        assert traps["v2TrapDest"] == {"DestIp": "10.2.0.2", "DestPort": "162", "vrf": "None", "Community": "public"}
        assert traps["v3TrapDest"]["vrf"] == "Vrf_data"
        logged = " ".join(str(c) for c in mock_log.log_notice.call_args_list)
        assert "SNMP_TRAP_CONFIG|v1TrapDest" in logged and "10.2.0.1" in logged
        assert "secret" not in logged

    def test_rows_are_kept_when_the_models_accept_them(self):
        dbmgtr = self.migrator()
        with mock.patch('db_migrator.models_refuse_snmp_vrf_conflicts', return_value=False):
            dbmgtr.migrate_snmp_vrf_conflicts()

        assert set(dbmgtr.configDB.get_table("SNMP_AGENT_ADDRESS_CONFIG")) == self.AGENTS
        assert dbmgtr.configDB.get_entry("SNMP_TRAP_CONFIG", "v2TrapDest")["vrf"] == "mgmt"

    def test_running_again_changes_nothing(self):
        dbmgtr = self.migrator()
        with mock.patch('db_migrator.models_refuse_snmp_vrf_conflicts', return_value=True):
            dbmgtr.migrate_snmp_vrf_conflicts()
            with mock.patch.object(dbmgtr.configDB, 'set_entry') as mock_set:
                dbmgtr.migrate_snmp_vrf_conflicts()

        mock_set.assert_not_called()
        dbmgtr.load_yang_models.assert_called_once_with()

    def test_mgmt_rows_are_kept_while_the_management_vrf_is_enabled(self):
        dbmgtr = self.migrator()
        dbmgtr.configDB.set_entry("MGMT_VRF_CONFIG", "vrf_global", {"mgmtVrfEnabled": "true"})

        with mock.patch('db_migrator.models_refuse_snmp_vrf_conflicts', return_value=True):
            dbmgtr.migrate_snmp_vrf_conflicts()

        assert set(dbmgtr.configDB.get_table("SNMP_AGENT_ADDRESS_CONFIG")) == {
            ("10.0.0.1", "161", "mgmt"), ("10.0.0.3", "161", "Vrf_data"), ("10.0.0.4", "161", "default"),
        }
        traps = dbmgtr.configDB.get_table("SNMP_TRAP_CONFIG")
        assert set(traps) == {"v2TrapDest", "v3TrapDest"}
        assert traps["v2TrapDest"]["vrf"] == "mgmt"

    def test_a_moved_row_is_written_before_its_old_key_is_deleted(self):
        dbmgtr = self.migrator()
        with mock.patch('db_migrator.models_refuse_snmp_vrf_conflicts', return_value=True), \
                mock.patch.object(dbmgtr.configDB, 'set_entry', wraps=dbmgtr.configDB.set_entry) as mock_set:
            dbmgtr.migrate_snmp_vrf_conflicts()

        calls = [c.args for c in mock_set.call_args_list]
        written = calls.index(("SNMP_AGENT_ADDRESS_CONFIG", ("10.0.0.1", "161", "default"), {}))
        deleted = calls.index(("SNMP_AGENT_ADDRESS_CONFIG", ("10.0.0.1", "161", "mgmt"), None))
        assert written < deleted

    def test_a_repair_whose_write_fails_is_not_logged_as_done(self):
        dbmgtr = self.migrator()
        set_entry = dbmgtr.configDB.set_entry

        def fail_the_old_key(table, key, data):
            if key == ("10.0.0.1", "161", "mgmt"):
                raise RuntimeError("connection reset")
            return set_entry(table, key, data)

        with mock.patch('db_migrator.models_refuse_snmp_vrf_conflicts', return_value=True), \
                mock.patch.object(dbmgtr.configDB, 'set_entry', side_effect=fail_the_old_key), \
                mock.patch('db_migrator.log') as mock_log:
            dbmgtr.migrate_snmp_vrf_conflicts()

        agents = set(dbmgtr.configDB.get_table("SNMP_AGENT_ADDRESS_CONFIG"))
        assert {("10.0.0.1", "161", "mgmt"), ("10.0.0.1", "161", "default")} <= agents
        logged = [c.args[0] for c in mock_log.log_notice.call_args_list]
        assert not any("10.0.0.1|161|mgmt" in line for line in logged)
        assert "SNMP_AGENT_ADDRESS_CONFIG|10.0.0.2|161|Vrf_gone dropped: VRF Vrf_gone is not in the VRF table" \
            in logged
        mock_log.log_error.assert_called_once_with(
            "Failed to update SNMP_AGENT_ADDRESS_CONFIG|10.0.0.1|161|mgmt: connection reset")

    def test_wired_into_version_202605_01(self):
        dbmgtr = self.migrator()
        # Stub every migration, so ones added to the handler later cannot fail this test.
        with contextlib.ExitStack() as stack:
            stubs = {name: stack.enter_context(mock.patch.object(dbmgtr, name))
                     for name in dir(dbmgtr) if name.startswith('migrate_')}
            assert dbmgtr.version_202605_01() is None
        stubs['migrate_snmp_vrf_conflicts'].assert_called_once_with()


class TestPfcWdHwDetectionTimeMigrator(object):
    HWSKU = "NH-4210-F-O256"

    @classmethod
    def setup_class(cls):
        os.environ['UTILITIES_UNIT_TESTING'] = "2"

    @classmethod
    def teardown_class(cls):
        os.environ['UTILITIES_UNIT_TESTING'] = "0"
        dbconnector.dedicated_dbs['CONFIG_DB'] = None

    def make_platform(self, root, files):
        """A platform directory holding the given {relative path: content}; the hwsku dir has a port_config.ini."""
        files = dict(files)
        files.setdefault(os.path.join(self.HWSKU, "port_config.ini"), "# name lanes\n")
        for rel, content in files.items():
            path = root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content)
        return str(root)

    def make_migrator(self, asic_type="broadcom"):
        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(mock_db_path, 'config_db', 'empty-config-input')
        import db_migrator
        with mock.patch.object(device_info, "get_sonic_version_info", get_sonic_version_info_broadcom):
            dbmgtr = db_migrator.DBMigrator(None)
        dbmgtr.asic_type = asic_type
        dbmgtr.hwsku = self.HWSKU
        return dbmgtr

    def migrate(self, dbmgtr, platform_dir):
        with mock.patch.object(device_info, "get_path_to_platform_dir", return_value=platform_dir):
            dbmgtr.migrate_pfc_wd_hw_detection_time()

    def add_pfc_wd(self, dbmgtr, port, detection_time):
        dbmgtr.configDB.set_entry("PFC_WD", port, {"action": "drop", "detection_time": str(detection_time),
                                                   "restoration_time": "400"})

    def detection_time(self, dbmgtr, port):
        return dbmgtr.configDB.get_entry("PFC_WD", port).get("detection_time")

    @pytest.mark.parametrize("rel", ["th6/th6.yaml.j2", os.path.join(HWSKU, "chip_configuration.yaml.j2"),
                                     os.path.join(HWSKU, "nh4005-32x800.yaml")])
    def test_1401_to_1500_lowered_to_1400(self, tmp_path, rel):
        platform = self.make_platform(tmp_path, {rel: "bcm_device:\n    0:\n        sai_pfc_dld_gran_auto_config: 1\n"})
        dbmgtr = self.make_migrator()
        times = {"Ethernet0": 1500, "Ethernet4": 1401, "Ethernet8": 1400, "Ethernet12": 200, "Ethernet16": 1501}
        for port, detection_time in times.items():
            self.add_pfc_wd(dbmgtr, port, detection_time)
        dbmgtr.configDB.set_entry("PFC_WD", "GLOBAL", {"POLL_INTERVAL": "200"})
        dbmgtr.configDB.set_entry("PFC_WD", "Ethernet20", {"action": "drop", "detection_time": "n/a"})
        self.migrate(dbmgtr, platform)
        assert self.detection_time(dbmgtr, "Ethernet0") == "1400"
        assert self.detection_time(dbmgtr, "Ethernet4") == "1400"
        # at the limit, below it, never accepted by the hardware watchdog, or malformed: left as they were
        assert self.detection_time(dbmgtr, "Ethernet8") == "1400"
        assert self.detection_time(dbmgtr, "Ethernet12") == "200"
        assert self.detection_time(dbmgtr, "Ethernet16") == "1501"
        assert self.detection_time(dbmgtr, "Ethernet20") == "n/a"
        assert dbmgtr.configDB.get_entry("PFC_WD", "Ethernet0")["restoration_time"] == "400"
        assert dbmgtr.configDB.get_entry("PFC_WD", "GLOBAL") == {"POLL_INTERVAL": "200"}

    def test_detection_time_read_as_orchagent(self, tmp_path):
        """A leading 0 is octal and 0x hex, as orchagent reads the row."""
        platform = self.make_platform(tmp_path, {"th6/th6.yaml.j2": "sai_pfc_dld_gran_auto_config: 1\n"})
        dbmgtr = self.make_migrator()
        # 1500 in octal and in hex, then 1024 (octal), which the hardware programs, and 1500 with a
        # trailing space, which orchagent does not read as a number
        times = {"Ethernet0": "02734", "Ethernet4": "0x5dc", "Ethernet8": "02000", "Ethernet12": "1500 "}
        for port, detection_time in times.items():
            self.add_pfc_wd(dbmgtr, port, detection_time)
        self.migrate(dbmgtr, platform)
        assert self.detection_time(dbmgtr, "Ethernet0") == "1400"
        assert self.detection_time(dbmgtr, "Ethernet4") == "1400"
        assert self.detection_time(dbmgtr, "Ethernet8") == "02000"
        assert self.detection_time(dbmgtr, "Ethernet12") == "1500 "

    @pytest.mark.parametrize("files", [
        {"th6/th6.yaml.j2": "sai_pfc_dld_gran_auto_config: 0\n"},
        {"th6/th6.yaml.j2": "sai_pfc_dldr_recovery_mode_pfc_state: 1\n"},
        # hardware PFC deadlock detection off: the software watchdog keeps 1401-1500
        {"th6/th6.yaml.j2": "sai_pfc_dld_gran_auto_config: 1\nsai_pfc_dldr_capability: 0\n"},
        # another hwsku's config is not this switch's
        {"NH-4210-F-P128/port_config.ini": "", "NH-4210-F-P128/p128.yaml": "sai_pfc_dld_gran_auto_config: 1\n"},
        # not a SAI config file
        {"th6/notes.txt": "sai_pfc_dld_gran_auto_config: 1\n"},
    ])
    def test_other_sai_configs_not_lowered(self, tmp_path, files):
        platform = self.make_platform(tmp_path, files)
        dbmgtr = self.make_migrator()
        self.add_pfc_wd(dbmgtr, "Ethernet0", 1500)
        self.migrate(dbmgtr, platform)
        assert self.detection_time(dbmgtr, "Ethernet0") == "1500"

    def migrate_with_record(self, tmp_path, configured, record, warm_flag=None):
        platform = self.make_platform(tmp_path / "platform",
                                      {"th6/th6.yaml.j2": "sai_pfc_dld_gran_auto_config: 1\n"})
        record_path = tmp_path / "pfcwd_recovery_mode"
        if record is not None:
            record_path.write_text(record)
        dbmgtr = self.make_migrator()
        dbmgtr.configDB.mod_entry("DEVICE_METADATA", "localhost", {"pfcwd_recovery_mode": configured})
        self.add_pfc_wd(dbmgtr, "Ethernet0", 1500)
        import db_migrator
        warm_key = "WARM_RESTART_ENABLE_TABLE|" + warm_flag if warm_flag else None
        if warm_key:
            dbmgtr.stateDB.set(dbmgtr.stateDB.STATE_DB, warm_key, "enable", "true")
        try:
            with mock.patch.object(db_migrator, "PFCWD_RECOVERY_MODE_RECORD", str(record_path)):
                self.migrate(dbmgtr, platform)
        finally:
            if warm_key:
                dbmgtr.stateDB.delete(dbmgtr.stateDB.STATE_DB, warm_key)
        return self.detection_time(dbmgtr, "Ethernet0")

    @pytest.mark.parametrize("configured, record, expected", [
        ("software", "software\n", "1500"),
        ("software", "hardware\n", "1400"),  # first cold start after the switch, or syncd could not apply it
        ("software", None, "1400"),           # no record: syncd may not apply software at all
        ("hardware", "software\n", "1400"),  # switched back: this cold start runs hardware
    ])
    def test_pfcwd_recovery_mode_on_cold_start_needs_syncd_record(self, tmp_path, configured, record, expected):
        """The software watchdog keeps 1401-1500 only when it is configured and syncd's last cold start ran it."""
        assert self.migrate_with_record(tmp_path, configured, record) == expected

    @pytest.mark.parametrize("warm_flag", ["system", "syncd"])
    @pytest.mark.parametrize("configured, record, expected", [
        ("software", "hardware\n", "1400"),  # staged, not applied: the hardware watchdog keeps running
        ("hardware", "software\n", "1500"),
        ("software", None, "1400"),           # no record: syncd starts on hardware
    ])
    def test_pfcwd_recovery_mode_on_warm_boot_follows_syncd_record(self, tmp_path, warm_flag, configured, record,
                                                                   expected):
        assert self.migrate_with_record(tmp_path, configured, record, warm_flag) == expected

    def test_other_asic_types_not_lowered(self, tmp_path):
        platform = self.make_platform(tmp_path, {"th6/th6.yaml.j2": "sai_pfc_dld_gran_auto_config: 1\n"})
        dbmgtr = self.make_migrator(asic_type="mellanox")
        self.add_pfc_wd(dbmgtr, "Ethernet0", 1500)
        self.migrate(dbmgtr, platform)
        assert self.detection_time(dbmgtr, "Ethernet0") == "1500"

    def test_missing_platform_dir_not_lowered(self):
        dbmgtr = self.make_migrator()
        self.add_pfc_wd(dbmgtr, "Ethernet0", 1500)
        with mock.patch.object(device_info, "get_path_to_platform_dir", side_effect=OSError("no platform dir")):
            dbmgtr.migrate_pfc_wd_hw_detection_time()
        assert self.detection_time(dbmgtr, "Ethernet0") == "1500"

    def test_is_idempotent_and_logs_once(self, tmp_path):
        platform = self.make_platform(tmp_path, {"th6/th6.yaml.j2": "sai_pfc_dld_gran_auto_config: 1\n"})
        dbmgtr = self.make_migrator()
        self.add_pfc_wd(dbmgtr, "Ethernet0", 1500)
        self.add_pfc_wd(dbmgtr, "Ethernet4", 1450)
        import db_migrator
        with mock.patch.object(db_migrator.log, "log_warning") as log_warning:
            self.migrate(dbmgtr, platform)
        log_warning.assert_called_once_with(
            "PFC_WD detection_time set to 1400 ms on Ethernet0 (was 1500 ms), Ethernet4 (was 1450 ms): with PFC DLD "
            "auto granularity the hardware watchdog counts at most 15 ticks of 100 ms, which 1400 ms already "
            "programs; run 'config save' to keep it")
        with mock.patch.object(dbmgtr.configDB, "mod_entry", wraps=dbmgtr.configDB.mod_entry) as mod_entry:
            self.migrate(dbmgtr, platform)
        mod_entry.assert_not_called()
        assert self.detection_time(dbmgtr, "Ethernet0") == "1400"
        assert self.detection_time(dbmgtr, "Ethernet4") == "1400"

    def test_db_error_is_logged_not_raised(self, tmp_path):
        platform = self.make_platform(tmp_path, {"th6/th6.yaml.j2": "sai_pfc_dld_gran_auto_config: 1\n"})
        dbmgtr = self.make_migrator()
        import db_migrator
        with mock.patch.object(dbmgtr.configDB, "get_table", side_effect=RuntimeError("redis down")), \
             mock.patch.object(db_migrator.log, "log_error") as log_error:
            self.migrate(dbmgtr, platform)
        log_error.assert_called_once()

    def test_wired_into_common_migration_ops(self):
        dbmgtr = self.make_migrator()
        import db_migrator

        with patch_common_migration_ops_except(db_migrator, 'migrate_pfc_wd_hw_detection_time') as mock_migrate:
            dbmgtr.common_migration_ops()

        mock_migrate.assert_called_once()


class TestLoadYangModels(object):
    """
    The YANG models load once per DBMigrator, and the migrations share the result.
    """

    @classmethod
    def setup_class(cls):
        os.environ['UTILITIES_UNIT_TESTING'] = "2"

    @classmethod
    def teardown_class(cls):
        os.environ['UTILITIES_UNIT_TESTING'] = "0"
        dbconnector.dedicated_dbs['CONFIG_DB'] = None

    def migrator(self):
        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(mock_db_path, 'config_db', 'snmp_vrf_conflicts_input')
        import db_migrator
        return db_migrator.DBMigrator(None)

    def test_the_models_load_once(self):
        dbmgtr = self.migrator()
        fake = mock.Mock()
        with mock.patch.dict(sys.modules, {'sonic_yang': fake}):
            first = dbmgtr.load_yang_models()
            assert dbmgtr.load_yang_models() is first

        assert first is fake.SonicYang.return_value
        fake.SonicYang.assert_called_once()
        first.loadYangModel.assert_called_once_with()

    def test_a_failed_load_is_not_retried(self):
        dbmgtr = self.migrator()
        fake = mock.Mock()
        fake.SonicYang.side_effect = RuntimeError("bad model")
        with mock.patch.dict(sys.modules, {'sonic_yang': fake}), mock.patch('db_migrator.log') as mock_log:
            assert dbmgtr.load_yang_models() is None
            assert dbmgtr.load_yang_models() is None

        fake.SonicYang.assert_called_once()
        mock_log.log_error.assert_called_once_with("Failed to load the YANG models: bad model")

    def test_each_migrator_loads_its_own(self):
        fake = mock.Mock()
        fake.SonicYang.side_effect = lambda path: mock.Mock()
        with mock.patch.dict(sys.modules, {'sonic_yang': fake}):
            assert self.migrator().load_yang_models() is not self.migrator().load_yang_models()


class TestMalformedPrefixMasklengthRangeMigrator(object):
    """
    A PREFIX row whose masklength_range the models refuse is dropped.
    """

    @classmethod
    def setup_class(cls):
        os.environ['UTILITIES_UNIT_TESTING'] = "2"

    @classmethod
    def teardown_class(cls):
        os.environ['UTILITIES_UNIT_TESTING'] = "0"
        dbconnector.dedicated_dbs['CONFIG_DB'] = None

    KEPT = [
        ("PL_S3_LO_V4", "20", "10.2.0.0/16", "16..24"),
        ("PL_S3_LO_V4", "30", "10.3.0.0/16", "exact"),
        ("PL_V6", "2001:db8::/32", "48..64"),
    ]
    REFUSED = [
        ("PL_S3_LO_V4", "10", "10.8.13.1/32", ""),
        ("PL_S3_LO_V4", "10.0.0.0/8", "24..8"),
    ]

    def migrator(self):
        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(
            mock_db_path, 'config_db', 'malformed_prefix_masklength_range_input')
        import db_migrator
        dbmgtr = db_migrator.DBMigrator(None)
        dbmgtr.load_yang_models = mock.Mock()
        return dbmgtr

    def test_refused_rows_are_dropped_and_the_others_kept(self):
        dbmgtr = self.migrator()
        assert set(dbmgtr.configDB.get_table("PREFIX")) == set(self.KEPT + self.REFUSED)

        with mock.patch('db_migrator.models_refuse_malformed_masklength_range', return_value=True):
            dbmgtr.migrate_malformed_prefix_masklength_range()

        assert set(dbmgtr.configDB.get_table("PREFIX")) == set(self.KEPT)
        assert dbmgtr.configDB.get_entry("PREFIX_SET", "PL_S3_LO_V4") == {"mode": "IPv4"}

    def test_rows_are_kept_when_the_models_accept_them(self):
        dbmgtr = self.migrator()
        with mock.patch('db_migrator.models_refuse_malformed_masklength_range', return_value=False):
            dbmgtr.migrate_malformed_prefix_masklength_range()

        assert set(dbmgtr.configDB.get_table("PREFIX")) == set(self.KEPT + self.REFUSED)

    def test_running_again_changes_nothing(self):
        dbmgtr = self.migrator()
        with mock.patch('db_migrator.models_refuse_malformed_masklength_range', return_value=True):
            dbmgtr.migrate_malformed_prefix_masklength_range()
            with mock.patch.object(dbmgtr.configDB, 'set_entry') as mock_set:
                dbmgtr.migrate_malformed_prefix_masklength_range()

        mock_set.assert_not_called()
        dbmgtr.load_yang_models.assert_called_once_with()

    def test_wired_into_version_202605_01(self):
        dbmgtr = self.migrator()
        # Stub every migration, so ones added to the handler later cannot fail this test.
        with contextlib.ExitStack() as stack:
            stubs = {name: stack.enter_context(mock.patch.object(dbmgtr, name))
                     for name in dir(dbmgtr) if name.startswith('migrate_')}
            assert dbmgtr.version_202605_01() is None
        stubs['migrate_malformed_prefix_masklength_range'].assert_called_once_with()


class TestSubInterfaceIpv6UseLinkLocalOnlyMigrator(object):
    """
    ipv6_use_link_local_only of a VLAN sub-interface moves from INTERFACE /
    PORTCHANNEL_INTERFACE to VLAN_SUB_INTERFACE.
    """

    @classmethod
    def setup_class(cls):
        os.environ['UTILITIES_UNIT_TESTING'] = "2"

    @classmethod
    def teardown_class(cls):
        os.environ['UTILITIES_UNIT_TESTING'] = "0"
        dbconnector.dedicated_dbs['CONFIG_DB'] = None

    def migrator(self):
        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(
            mock_db_path, 'config_db', 'sub_interface_ipv6_use_link_local_only_input')
        import db_migrator
        with mock.patch.object(device_info, 'get_sonic_version_info', return_value={'asic_type': 'vs'}):
            dbmgtr = db_migrator.DBMigrator(None)
        dbmgtr.yang_models_have_sub_interface_link_local = mock.Mock(return_value=True)
        return dbmgtr

    def expected(self):
        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(
            mock_db_path, 'config_db', 'sub_interface_ipv6_use_link_local_only_expected')
        expected_db = Db()
        return expected_db.cfgdb

    def check(self, result):
        expected = self.expected()
        for table in ('INTERFACE', 'PORTCHANNEL_INTERFACE', 'VLAN_SUB_INTERFACE', 'VLAN_INTERFACE', 'PORT',
                      'PORTCHANNEL'):
            diff = DeepDiff(result.get_table(table), expected.get_table(table), ignore_order=True)
            assert not diff, table

    def test_field_moves_to_vlan_sub_interface(self):
        dbmgtr = self.migrator()
        dbmgtr.migrate_sub_interface_ipv6_use_link_local_only()

        self.check(dbmgtr.configDB)
        # Only the field was in these rows, so the rows are gone.
        assert dbmgtr.configDB.get_entry('INTERFACE', 'Ethernet0.10') == {}
        assert dbmgtr.configDB.get_entry('PORTCHANNEL_INTERFACE', 'PortChannel1.10') == {}
        # Another field was there, so the row stays without the moved one.
        assert dbmgtr.configDB.get_entry('INTERFACE', 'Ethernet0.20') == {'vrf_name': 'Vrf1'}
        # VLAN_SUB_INTERFACE already set it: its value is kept.
        assert dbmgtr.configDB.get_entry('VLAN_SUB_INTERFACE', 'Ethernet0.30')['ipv6_use_link_local_only'] == 'disable'
        # A sub-interface row without fields still counts as configured.
        assert dbmgtr.configDB.get_entry('VLAN_SUB_INTERFACE', 'Ethernet0.50') == {'ipv6_use_link_local_only': 'enable'}
        # The sub-interface is not configured: nothing creates it.
        assert dbmgtr.configDB.get_entry('VLAN_SUB_INTERFACE', 'Ethernet0.40') == {}
        assert dbmgtr.configDB.get_entry('INTERFACE', 'Ethernet0.40') == {}
        # The old row holds other fields, so it configures the sub-interface: the row is created.
        assert dbmgtr.configDB.get_entry('VLAN_SUB_INTERFACE', 'Ethernet0.41') == {
            'ipv6_use_link_local_only': 'enable', 'vrf_name': 'Vrf1'}
        assert dbmgtr.configDB.get_entry('INTERFACE', 'Ethernet0.41') == {'vrf_name': 'Vrf1'}
        # ... even when none of them is modelled there.
        assert dbmgtr.configDB.get_entry('VLAN_SUB_INTERFACE', 'Ethernet0.42') == {'ipv6_use_link_local_only': 'enable'}
        assert dbmgtr.configDB.get_entry('INTERFACE', 'Ethernet0.42') == {'mpls': 'enable'}
        # Only address rows configure it: the moved field creates its row.
        assert dbmgtr.configDB.get_entry('VLAN_SUB_INTERFACE', 'Ethernet0.60') == {'ipv6_use_link_local_only': 'enable'}
        assert dbmgtr.configDB.get_entry('INTERFACE', 'Ethernet0.60') == {}
        # The old table has an address row for it, so the old row stays.
        assert dbmgtr.configDB.get_keys('INTERFACE').count('Ethernet0.70') == 1
        # No row, but address rows: the row is created with the old row's modelled fields.
        assert dbmgtr.configDB.get_entry('VLAN_SUB_INTERFACE', 'Ethernet0.80') == {
            'ipv6_use_link_local_only': 'enable', 'vrf_name': 'Vrf1'}
        # ... each of them, and the old row keeps them all.
        modelled = {'admin_status': 'up', 'vnet_name': 'Vnet1', 'loopback_action': 'drop', 'vlan': '81'}
        assert dbmgtr.configDB.get_entry('VLAN_SUB_INTERFACE', 'Ethernet0.81') == dict(
            modelled, ipv6_use_link_local_only='enable')
        assert dbmgtr.configDB.get_entry('INTERFACE', 'Ethernet0.81') == modelled
        assert dbmgtr.configDB.get_entry('VLAN_SUB_INTERFACE', 'Ethernet0.90') == {'ipv6_use_link_local_only': 'enable'}
        # A value the model refuses is dropped.
        assert dbmgtr.configDB.get_entry('VLAN_SUB_INTERFACE', 'Ethernet0.91') == {'admin_status': 'up'}
        assert dbmgtr.configDB.get_entry('INTERFACE', 'Ethernet0.91') == {}
        # ... but a missing row is still created, and only modelled fields go there.
        assert dbmgtr.configDB.get_keys('VLAN_SUB_INTERFACE').count('Ethernet0.92') == 1
        assert dbmgtr.configDB.get_entry('VLAN_SUB_INTERFACE', 'Ethernet0.94') == {'ipv6_use_link_local_only': 'enable'}
        # The value moved from INTERFACE wins over a second copy in PORTCHANNEL_INTERFACE.
        assert dbmgtr.configDB.get_entry('PORTCHANNEL_INTERFACE', 'Ethernet0.10') == {}
        assert dbmgtr.configDB.get_entry('VLAN_SUB_INTERFACE', 'Ethernet0.10')['ipv6_use_link_local_only'] == 'enable'
        assert dbmgtr.configDB.get_entry('PORTCHANNEL_INTERFACE', 'Ethernet0.95') == {}
        assert dbmgtr.configDB.get_entry('VLAN_SUB_INTERFACE', 'Ethernet0.95') == {'ipv6_use_link_local_only': 'enable'}
        # A short name moves the same way.
        assert dbmgtr.configDB.get_entry('VLAN_SUB_INTERFACE', 'Eth4.60')['ipv6_use_link_local_only'] == 'enable'

    def test_running_again_changes_nothing(self):
        dbmgtr = self.migrator()
        dbmgtr.migrate_sub_interface_ipv6_use_link_local_only()
        with mock.patch.object(dbmgtr.configDB, 'set_entry') as mock_set, \
                mock.patch.object(dbmgtr.configDB, 'mod_entry') as mock_mod:
            dbmgtr.migrate_sub_interface_ipv6_use_link_local_only()

        mock_set.assert_not_called()
        mock_mod.assert_not_called()
        self.check(dbmgtr.configDB)
        # Nothing to move: the models are not loaded.
        dbmgtr.yang_models_have_sub_interface_link_local.assert_called_once_with()

    def test_nothing_written_without_the_model_leaf(self):
        dbmgtr = self.migrator()
        dbmgtr.yang_models_have_sub_interface_link_local.return_value = False
        with mock.patch.object(dbmgtr.configDB, 'set_entry') as mock_set, \
                mock.patch.object(dbmgtr.configDB, 'mod_entry') as mock_mod:
            dbmgtr.migrate_sub_interface_ipv6_use_link_local_only()

        mock_set.assert_not_called()
        mock_mod.assert_not_called()

    @pytest.mark.parametrize('leaves,loaded,expected', [
        (('name', 'admin_status', 'ipv6_use_link_local_only'), True, True),
        (('name', 'admin_status'), True, False),
        # The models load but have no VLAN_SUB_INTERFACE table.
        (None, True, False),
        ((), False, False),
    ])
    def test_model_gate(self, leaves, loaded, expected):
        def node(keyword, name, children=()):
            n = mock.Mock()
            n.keyword.return_value = keyword
            n.name.return_value = name
            n.children.return_value = list(children)
            return n

        dbmgtr = self.migrator()
        del dbmgtr.yang_models_have_sub_interface_link_local
        sy = mock.Mock()
        sy.confDbYangMap = {} if leaves is None else {'VLAN_SUB_INTERFACE': {'container': node(
            'container', 'VLAN_SUB_INTERFACE', [
                node('list', 'VLAN_SUB_INTERFACE_LIST', [node('leaf', leaf) for leaf in leaves])])}}
        dbmgtr.load_yang_models = mock.Mock(return_value=sy if loaded else None)
        assert dbmgtr.yang_models_have_sub_interface_link_local() is expected

    def test_model_gate_unexpected_shape_is_false(self):
        dbmgtr = self.migrator()
        del dbmgtr.yang_models_have_sub_interface_link_local
        sy = mock.Mock()
        sy.confDbYangMap = {'VLAN_SUB_INTERFACE': {}}
        dbmgtr.load_yang_models = mock.Mock(return_value=sy)
        import db_migrator
        with mock.patch.object(db_migrator.log, 'log_error') as log_error:
            assert dbmgtr.yang_models_have_sub_interface_link_local() is False
        log_error.assert_called_once()

    def test_new_row_written_before_old_row(self):
        # Writing the old row first would lose the field outright if the new write then failed.
        dbmgtr = self.migrator()
        manager = mock.Mock()
        manager.attach_mock(mock.Mock(wraps=dbmgtr.configDB.set_entry), 'set_entry')
        manager.attach_mock(mock.Mock(wraps=dbmgtr.configDB.mod_entry), 'mod_entry')
        with mock.patch.object(dbmgtr.configDB, 'set_entry', manager.set_entry), \
                mock.patch.object(dbmgtr.configDB, 'mod_entry', manager.mod_entry):
            dbmgtr.migrate_sub_interface_ipv6_use_link_local_only()

        writes = [(table, key) for _, (table, key, _), _ in manager.mock_calls]
        # Moved to an existing row, and created a row before deleting the old one.
        for key in ('Ethernet0.20', 'Ethernet0.60'):
            assert writes.index(('VLAN_SUB_INTERFACE', key)) < writes.index(('INTERFACE', key))
        self.check(dbmgtr.configDB)

    def test_read_error_is_logged_not_raised(self):
        dbmgtr = self.migrator()
        import db_migrator
        with mock.patch.object(dbmgtr.configDB, 'get_table', side_effect=RuntimeError('redis down')), \
                mock.patch.object(dbmgtr.configDB, 'set_entry') as mock_set, \
                mock.patch.object(db_migrator.log, 'log_error') as log_error:
            dbmgtr.migrate_sub_interface_ipv6_use_link_local_only()

        log_error.assert_called_once()
        mock_set.assert_not_called()

    def test_write_error_is_logged_and_other_rows_still_move(self):
        dbmgtr = self.migrator()
        import db_migrator
        set_entry = dbmgtr.configDB.set_entry

        def failing_set_entry(table, key, data):
            if (table, key) == ('INTERFACE', 'Ethernet0.20'):
                raise RuntimeError('redis down')
            return set_entry(table, key, data)

        with mock.patch.object(dbmgtr.configDB, 'set_entry', side_effect=failing_set_entry), \
                mock.patch.object(db_migrator.log, 'log_error') as log_error:
            dbmgtr.migrate_sub_interface_ipv6_use_link_local_only()

        log_error.assert_called_once()
        # The failed row keeps the field, which the next boot drops as VLAN_SUB_INTERFACE now sets it.
        assert dbmgtr.configDB.get_entry('INTERFACE', 'Ethernet0.20') == {
            'ipv6_use_link_local_only': 'enable', 'vrf_name': 'Vrf1'}
        # The other rows still moved.
        assert dbmgtr.configDB.get_entry('INTERFACE', 'Ethernet0.30') == {}
        assert dbmgtr.configDB.get_entry('INTERFACE', 'Ethernet0.81') == {
            'admin_status': 'up', 'vnet_name': 'Vnet1', 'loopback_action': 'drop', 'vlan': '81'}
        assert dbmgtr.configDB.get_entry('VLAN_SUB_INTERFACE', 'PortChannel1.10')['ipv6_use_link_local_only'] == 'enable'
        assert dbmgtr.configDB.get_entry('PORTCHANNEL_INTERFACE', 'PortChannel1.10') == {}

        # The next run finishes the failed row.
        dbmgtr.migrate_sub_interface_ipv6_use_link_local_only()
        self.check(dbmgtr.configDB)

    def test_wired_into_version_202605_01(self):
        dbmgtr = self.migrator()
        # Stub every migration, so ones added to the handler later cannot fail this test.
        with contextlib.ExitStack() as stack:
            stubs = {name: stack.enter_context(mock.patch.object(dbmgtr, name))
                     for name in dir(dbmgtr) if name.startswith('migrate_')}
            manager = mock.Mock()
            for name, stub in stubs.items():
                manager.attach_mock(stub, name)
            assert dbmgtr.version_202605_01() is None
        stubs['migrate_sub_interface_ipv6_use_link_local_only'].assert_called_once_with()
        # The repair does not take an old INTERFACE row as naming the sub-interface, so a reference to one
        # that has only that row would be dropped if the repair ran before the row moved.
        order = [name for name, _, _ in manager.mock_calls]
        assert order.index('migrate_sub_interface_ipv6_use_link_local_only') < order.index(
            'migrate_dangling_interface_references')


class TestBannerLoginDefaultMigrator(object):
    """
    A login banner that is exactly "Debian GNU/Linux <N>" gets this image's
    init_cfg login; any other text is kept.
    """

    @classmethod
    def setup_class(cls):
        os.environ['UTILITIES_UNIT_TESTING'] = "2"

    @classmethod
    def teardown_class(cls):
        os.environ['UTILITIES_UNIT_TESTING'] = "0"
        dbconnector.dedicated_dbs['CONFIG_DB'] = None

    def migrator(self, login=None):
        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(mock_db_path, 'config_db', 'empty-config-input')
        import db_migrator
        with mock.patch.object(device_info, "get_sonic_version_info", get_sonic_version_info_broadcom):
            dbmgtr = db_migrator.DBMigrator(None)
        if login is not None:
            dbmgtr.configDB.set_entry("BANNER_MESSAGE", "global", {"state": "enabled", "login": login})
        return dbmgtr

    @staticmethod
    def init_cfg(tmp_path, init_db):
        """Point db_migrator at an init_cfg holding init_db."""
        import db_migrator
        path = tmp_path / "init_cfg.json"
        path.write_text(json.dumps(init_db))
        return mock.patch.object(db_migrator, 'INIT_CFG_FILE', str(path))

    @staticmethod
    def init_cfg_login(tmp_path, login):
        return TestBannerLoginDefaultMigrator.init_cfg(
            tmp_path, {"BANNER_MESSAGE": {"global": {"state": "disabled", "login": login}}})

    @pytest.mark.parametrize("login", ["Debian GNU/Linux 11", "Debian GNU/Linux 12"])
    def test_default_login_gets_this_image_default(self, tmp_path, login):
        dbmgtr = self.migrator(login)

        with self.init_cfg_login(tmp_path, "Debian GNU/Linux 13"):
            dbmgtr.migrate_banner_login_default()

        assert dbmgtr.configDB.get_entry("BANNER_MESSAGE", "global") == \
            {"state": "enabled", "login": "Debian GNU/Linux 13"}

    @pytest.mark.parametrize("login", [
        "Authorized access only",
        "",
        "Debian GNU/Linux 11 - authorized access only",
        "Welcome to Debian GNU/Linux 11",
        "Debian GNU/Linux 11\\n",
    ], ids=["custom", "empty", "default-with-suffix", "default-with-prefix", "default-with-newline"])
    def test_other_text_is_kept(self, tmp_path, login):
        dbmgtr = self.migrator(login)

        with self.init_cfg_login(tmp_path, "Debian GNU/Linux 13"):
            dbmgtr.migrate_banner_login_default()

        assert dbmgtr.configDB.get_entry("BANNER_MESSAGE", "global")["login"] == login

    def test_running_again_changes_nothing(self, tmp_path):
        dbmgtr = self.migrator("Debian GNU/Linux 11")

        with self.init_cfg_login(tmp_path, "Debian GNU/Linux 13"):
            dbmgtr.migrate_banner_login_default()
            with mock.patch.object(dbmgtr.configDB, 'mod_entry') as mock_mod:
                dbmgtr.migrate_banner_login_default()

        mock_mod.assert_not_called()

    def test_no_banner_row_is_left_alone(self, tmp_path):
        dbmgtr = self.migrator()

        with self.init_cfg_login(tmp_path, "Debian GNU/Linux 13"):
            dbmgtr.migrate_banner_login_default()

        assert dbmgtr.configDB.get_entry("BANNER_MESSAGE", "global") == {}

    @pytest.mark.parametrize("init_db", [{}, {"BANNER_MESSAGE": {"global": {"state": "disabled"}}}],
                             ids=["no-banner-table", "no-login"])
    def test_login_is_kept_without_an_init_cfg_login(self, tmp_path, init_db):
        dbmgtr = self.migrator("Debian GNU/Linux 11")

        with self.init_cfg(tmp_path, init_db):
            dbmgtr.migrate_banner_login_default()

        assert dbmgtr.configDB.get_entry("BANNER_MESSAGE", "global")["login"] == "Debian GNU/Linux 11"

    def test_login_is_kept_without_an_init_cfg_file(self, tmp_path):
        import db_migrator
        dbmgtr = self.migrator("Debian GNU/Linux 11")

        with mock.patch.object(db_migrator, 'INIT_CFG_FILE', str(tmp_path / "missing.json")):
            dbmgtr.migrate_banner_login_default()

        assert dbmgtr.configDB.get_entry("BANNER_MESSAGE", "global")["login"] == "Debian GNU/Linux 11"

    def test_custom_init_cfg_login_is_not_applied(self, tmp_path):
        dbmgtr = self.migrator("Debian GNU/Linux 11")

        with self.init_cfg_login(tmp_path, "Authorized access only"):
            dbmgtr.migrate_banner_login_default()

        assert dbmgtr.configDB.get_entry("BANNER_MESSAGE", "global")["login"] == "Debian GNU/Linux 11"

    def test_wired_into_version_202605_01(self):
        dbmgtr = self.migrator()
        # Stub every migration, so ones added to the handler later cannot fail this test.
        with contextlib.ExitStack() as stack:
            stubs = {name: stack.enter_context(mock.patch.object(dbmgtr, name))
                     for name in dir(dbmgtr) if name.startswith('migrate_')}
            assert dbmgtr.version_202605_01() is None
        stubs['migrate_banner_login_default'].assert_called_once_with()


class TestCtrlplaneAclDuplicatePriorityMigrator(object):
    """
    The rules of a CTRLPLANE ACL table that share a PRIORITY get one each,
    ACCEPT rules first, and the rules after them move to keep the table's
    order; a table with more rules than the PRIORITY range has values is left
    unchanged and logged.
    """

    INPUT = 'ctrlplane_acl_duplicate_priority_input'
    EXPECTED = 'ctrlplane_acl_duplicate_priority_expected'

    @classmethod
    def setup_class(cls):
        os.environ['UTILITIES_UNIT_TESTING'] = "2"
        # DBMigrator reads the asic type; set it here so the class also runs on its own.
        cls.saved_version_info = device_info.get_sonic_version_info
        device_info.get_sonic_version_info = get_sonic_version_info_broadcom

    @classmethod
    def teardown_class(cls):
        os.environ['UTILITIES_UNIT_TESTING'] = "0"
        device_info.get_sonic_version_info = cls.saved_version_info
        dbconnector.dedicated_dbs['CONFIG_DB'] = None

    def migrator(self, fixture=INPUT):
        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(mock_db_path, 'config_db', fixture)
        import db_migrator
        dbmgtr = db_migrator.DBMigrator(None)
        dbmgtr.load_yang_models = mock.Mock()
        return dbmgtr

    def assert_tables_match(self, dbmgtr, fixture):
        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(mock_db_path, 'config_db', fixture)
        expected_db = Db()
        for table in ('ACL_TABLE', 'ACL_RULE'):
            diff = DeepDiff(dbmgtr.configDB.get_table(table), expected_db.cfgdb.get_table(table),
                            ignore_order=True)
            assert not diff, "{} mismatch: {}".format(table, diff)

    def test_shared_priorities_are_renumbered_and_the_rules_after_them_shift(self):
        dbmgtr = self.migrator()
        with mock.patch('db_migrator.models_refuse_duplicate_ctrlplane_priority', return_value=True), \
                mock.patch('db_migrator.log') as log:
            dbmgtr.migrate_ctrlplane_acl_duplicate_priority()

        self.assert_tables_match(dbmgtr, self.EXPECTED)
        warnings = [c.args[0] for c in log.log_warning.call_args_list]
        assert "ACL_RULE|SSH_ONLY|RULE_B PRIORITY changed from 10000 to 9999: rules RULE_A and RULE_B of CTRLPLANE " \
               "table SSH_ONLY shared PRIORITY 10000, and only one rule of a CTRLPLANE table may use a PRIORITY; " \
               "in name order: RULE_A keeps PRIORITY 10000; RULE_B moved to 9999" in warnings
        assert "ACL_RULE|SSH_ONLY|TIGHT_BELOW PRIORITY changed from 499 to 498: moved to keep its place among the " \
               "rules of CTRLPLANE table SSH_ONLY after rules that shared a PRIORITY got one each" in warnings
        assert any(w.startswith("ACL_RULE|SSH_ONLY|DEFAULT_DROP PRIORITY changed from 100 to 99:")
                   and w.endswith("MGMT_ALLOW (ACCEPT) keeps PRIORITY 100; DEFAULT_DROP (DROP) moved to 99")
                   for w in warnings)
        log.log_error.assert_not_called()

    def test_a_table_with_more_rules_than_the_range_has_values_is_left_unchanged_and_logged(self):
        dbmgtr = self.migrator(self.EXPECTED)
        # A second CTRLPLANE table with three rules in a range of two values. The SSH_ONLY rules are outside that
        # range, so they take no part.
        dbmgtr.configDB.set_entry('ACL_TABLE', 'NTP_ACL', {'type': 'CTRLPLANE', 'stage': 'ingress'})
        for rule, priority in (('A', '1'), ('B', '1'), ('C', '0')):
            dbmgtr.configDB.set_entry('ACL_RULE', ('NTP_ACL', rule), {'PACKET_ACTION': 'ACCEPT', 'PRIORITY': priority})
        before = dbmgtr.configDB.get_table('ACL_RULE')

        with mock.patch('db_migrator.models_refuse_duplicate_ctrlplane_priority', return_value=True), \
                mock.patch('utilities_common.ctrlplane_acl_priority.PRIORITY_MAX', 1), \
                mock.patch('db_migrator.log') as log:
            dbmgtr.migrate_ctrlplane_acl_duplicate_priority()

        assert dbmgtr.configDB.get_table('ACL_RULE') == before
        assert [c.args[0] for c in log.log_warning.call_args_list] == [
            "CTRLPLANE table NTP_ACL left unchanged: it has 3 rules with a PRIORITY in 0..1, more than the range has "
            "values, so they cannot each have their own"]
        log.log_error.assert_not_called()

    def test_rules_are_kept_when_the_models_accept_them(self):
        dbmgtr = self.migrator()
        with mock.patch('db_migrator.models_refuse_duplicate_ctrlplane_priority', return_value=False):
            dbmgtr.migrate_ctrlplane_acl_duplicate_priority()

        self.assert_tables_match(dbmgtr, self.INPUT)

    def test_running_again_changes_nothing(self):
        dbmgtr = self.migrator()
        with mock.patch('db_migrator.models_refuse_duplicate_ctrlplane_priority', return_value=True):
            dbmgtr.migrate_ctrlplane_acl_duplicate_priority()
            with mock.patch.object(dbmgtr.configDB, 'set_entry') as mock_set, \
                    mock.patch.object(dbmgtr.configDB, 'mod_entry') as mock_mod:
                dbmgtr.migrate_ctrlplane_acl_duplicate_priority()

        mock_set.assert_not_called()
        mock_mod.assert_not_called()
        dbmgtr.load_yang_models.assert_called_once_with()

    def test_models_are_not_loaded_when_no_priority_is_shared(self):
        dbmgtr = self.migrator(self.EXPECTED)
        dbmgtr.migrate_ctrlplane_acl_duplicate_priority()

        dbmgtr.load_yang_models.assert_not_called()
        self.assert_tables_match(dbmgtr, self.EXPECTED)

    def recorded_writes(self, dbmgtr):
        """Patch mod_entry and set_entry to record each written key in order and still write it."""
        writes = []
        mod_entry, set_entry = dbmgtr.configDB.mod_entry, dbmgtr.configDB.set_entry

        def mod(table, key, data):
            writes.append(('mod', key, data.get('PRIORITY')))
            return mod_entry(table, key, data)

        def put(table, key, data):
            writes.append(('set', key, data))
            return set_entry(table, key, data)
        return writes, mock.patch.object(dbmgtr.configDB, 'mod_entry', side_effect=mod), \
            mock.patch.object(dbmgtr.configDB, 'set_entry', side_effect=put)

    def test_moves_down_are_written_from_the_lowest_rule_up(self):
        dbmgtr = self.migrator()
        writes, mod, put = self.recorded_writes(dbmgtr)
        with mock.patch('db_migrator.models_refuse_duplicate_ctrlplane_priority', return_value=True), mod, put:
            dbmgtr.migrate_ctrlplane_acl_duplicate_priority()

        # Each rule moves onto the value the rule written before it left, so no two rules share a PRIORITY in between.
        assert writes == [('mod', ('SSH_ONLY', 'DEFAULT_DROP'), '99'), ('mod', ('SSH_ONLY', 'TIGHT_BELOW'), '498'),
                          ('mod', ('SSH_ONLY', 'TIGHT_B'), '499'), ('mod', ('SSH_ONLY', 'RULE_B'), '9999')]

    def test_moves_up_are_written_from_the_highest_rule_down(self):
        dbmgtr = self.migrator(self.EXPECTED)
        dbmgtr.configDB.set_entry('ACL_TABLE', 'NTP_ACL', {'type': 'CTRLPLANE', 'stage': 'ingress'})
        for rule, priority in (('R1', '1'), ('A', '0'), ('B', '0')):
            dbmgtr.configDB.set_entry('ACL_RULE', ('NTP_ACL', rule), {'PACKET_ACTION': 'ACCEPT', 'PRIORITY': priority})
        writes, mod, put = self.recorded_writes(dbmgtr)
        with mock.patch('db_migrator.models_refuse_duplicate_ctrlplane_priority', return_value=True), mod, put:
            dbmgtr.migrate_ctrlplane_acl_duplicate_priority()

        # At the bottom of the range the rules move up: R1 1 -> 2 first, then A 0 -> 1; B keeps 0.
        assert writes == [('mod', ('NTP_ACL', 'R1'), '2'), ('mod', ('NTP_ACL', 'A'), '1')]

    def test_a_failed_write_stops_the_writes_and_the_next_run_finishes_them(self):
        dbmgtr = self.migrator()
        mod_entry = dbmgtr.configDB.mod_entry

        def mod(table, key, data):
            if key == ('SSH_ONLY', 'TIGHT_BELOW'):
                raise RuntimeError('redis is gone')
            return mod_entry(table, key, data)
        with mock.patch('db_migrator.models_refuse_duplicate_ctrlplane_priority', return_value=True), \
                mock.patch.object(dbmgtr.configDB, 'mod_entry', side_effect=mod), \
                mock.patch('db_migrator.log') as log:
            dbmgtr.migrate_ctrlplane_acl_duplicate_priority()

        # DEFAULT_DROP was written before the failure. TIGHT_BELOW failed, so TIGHT_B is not moved onto its 499, and
        # nothing after it is written.
        log.log_error.assert_called_once()
        error = log.log_error.call_args.args[0]
        assert error.startswith('Failed to update ACL_RULE|SSH_ONLY|TIGHT_BELOW: redis is gone')
        assert error.endswith('The remaining 3 change(s) are left for the next run')
        rules = dbmgtr.configDB.get_table('ACL_RULE')
        assert rules[('SSH_ONLY', 'DEFAULT_DROP')]['PRIORITY'] == '99'
        assert rules[('SSH_ONLY', 'TIGHT_BELOW')]['PRIORITY'] == '499'
        assert rules[('SSH_ONLY', 'TIGHT_B')]['PRIORITY'] == '500'
        assert rules[('SSH_ONLY', 'RULE_B')]['PRIORITY'] == '10000'
        # Only the change that was written is logged as made.
        warnings = [c.args[0] for c in log.log_warning.call_args_list]
        assert [w.split(' ')[0] for w in warnings] == ['ACL_RULE|SSH_ONLY|DEFAULT_DROP']

        with mock.patch('db_migrator.models_refuse_duplicate_ctrlplane_priority', return_value=True), \
                mock.patch('db_migrator.log') as log:
            dbmgtr.migrate_ctrlplane_acl_duplicate_priority()

        log.log_error.assert_not_called()
        self.assert_tables_match(dbmgtr, self.EXPECTED)

    def test_nothing_is_written_when_the_models_fail_to_load(self):
        dbmgtr = self.migrator()
        dbmgtr.load_yang_models.return_value = None
        with mock.patch('db_migrator.models_refuse_duplicate_ctrlplane_priority', return_value=True), \
                mock.patch.object(dbmgtr.configDB, 'set_entry') as mock_set, \
                mock.patch.object(dbmgtr.configDB, 'mod_entry') as mock_mod:
            dbmgtr.migrate_ctrlplane_acl_duplicate_priority()

        mock_set.assert_not_called()
        mock_mod.assert_not_called()
        dbmgtr.load_yang_models.assert_called_once_with()

    def test_an_error_in_the_check_is_logged_and_the_tables_are_left_alone(self):
        dbmgtr = self.migrator()
        with mock.patch('db_migrator.renumber_duplicate_ctrlplane_priorities', side_effect=ValueError('bad')), \
                mock.patch('db_migrator.log') as log:
            dbmgtr.migrate_ctrlplane_acl_duplicate_priority()

        log.log_error.assert_called_once()
        assert 'bad' in log.log_error.call_args.args[0]
        self.assert_tables_match(dbmgtr, self.INPUT)

    def test_wired_into_version_202605_01(self):
        dbmgtr = self.migrator()
        # Stub every migration, so ones added to the handler later cannot fail this test.
        with contextlib.ExitStack() as stack:
            stubs = {name: stack.enter_context(mock.patch.object(dbmgtr, name))
                     for name in dir(dbmgtr) if name.startswith('migrate_')}
            assert dbmgtr.version_202605_01() is None
        stubs['migrate_ctrlplane_acl_duplicate_priority'].assert_called_once_with()


class TestRadvOffInFrrMgmtMode(object):
    """In FRR Management mode the radv feature is disabled on every boot; in other modes it is left alone."""

    FRR_MGMT = {'docker_routing_config_mode': 'unified', 'frr_mgmt_framework_config': 'true'}
    RADV = {'state': 'enabled', 'auto_restart': 'enabled', 'has_per_asic_scope': 'False'}
    TEMPLATE = ("{% if DEVICE_METADATA is defined and DEVICE_METADATA['localhost'] is defined and "
                "DEVICE_METADATA['localhost']['frr_mgmt_framework_config'] == 'true' %}disabled"
                "{% else %}enabled{% endif %}")

    @classmethod
    def setup_class(cls):
        os.environ['UTILITIES_UNIT_TESTING'] = "2"

    @classmethod
    def teardown_class(cls):
        os.environ['UTILITIES_UNIT_TESTING'] = "0"
        dbconnector.dedicated_dbs['CONFIG_DB'] = None

    def migrator(self, metadata, radv=None):
        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(mock_db_path, 'config_db', 'empty-config-input')
        import db_migrator
        with mock.patch.object(device_info, "get_sonic_version_info", get_sonic_version_info_broadcom):
            dbmgtr = db_migrator.DBMigrator(None)
        dbmgtr.configDB.set_entry('DEVICE_METADATA', 'localhost', metadata)
        dbmgtr.config_src_data = None
        if radv is not None:
            dbmgtr.configDB.set_entry('FEATURE', 'radv', radv)
        return dbmgtr

    @pytest.mark.parametrize('state', ['enabled', 'always_enabled', TEMPLATE])
    def test_frr_mgmt_mode_disables_radv(self, state):
        dbmgtr = self.migrator(self.FRR_MGMT, dict(self.RADV, state=state))

        dbmgtr.migrate_radv_off_in_frr_mgmt_mode()

        assert dbmgtr.configDB.get_entry('FEATURE', 'radv') == dict(self.RADV, state='disabled')

    # The other users of the flag compare with the exact word true.
    # A separated or unset routing mode loads no frrcfgd config, so FRR sends no RAs there either.
    @pytest.mark.parametrize('metadata', [{'docker_routing_config_mode': 'unified', 'frr_mgmt_framework_config': 'false'},
                                          {'docker_routing_config_mode': 'unified', 'frr_mgmt_framework_config': 'True'},
                                          {'docker_routing_config_mode': 'unified'},
                                          {'docker_routing_config_mode': 'separated', 'frr_mgmt_framework_config': 'true'},
                                          {'frr_mgmt_framework_config': 'true'}])
    def test_other_modes_keep_radv(self, metadata):
        dbmgtr = self.migrator(metadata, self.RADV)

        dbmgtr.migrate_radv_off_in_frr_mgmt_mode()

        assert dbmgtr.configDB.get_entry('FEATURE', 'radv') == self.RADV

    def test_no_radv_row_is_not_created(self):
        dbmgtr = self.migrator(self.FRR_MGMT)

        dbmgtr.migrate_radv_off_in_frr_mgmt_mode()

        assert dbmgtr.configDB.get_entry('FEATURE', 'radv') == {}

    @pytest.mark.parametrize('state', ['disabled', 'always_disabled'])
    def test_radv_already_off_is_not_written(self, state):
        import db_migrator
        dbmgtr = self.migrator(self.FRR_MGMT, dict(self.RADV, state=state))

        with mock.patch.object(dbmgtr.configDB, 'mod_entry') as mod_entry, \
                mock.patch.object(db_migrator.log, 'log_notice') as notice:
            dbmgtr.migrate_radv_off_in_frr_mgmt_mode()

        mod_entry.assert_not_called()
        notice.assert_not_called()

    def run_common_migration_ops(self, dbmgtr, tmp_path, init_db, real_steps):
        import db_migrator
        init_cfg = tmp_path / 'init_cfg.json'
        init_cfg.write_text(json.dumps(init_db))
        steps = re.findall(r"self\.(\w+)\(", inspect.getsource(db_migrator.DBMigrator.common_migration_ops))
        assert set(real_steps) <= set(steps)
        with contextlib.ExitStack() as stack:
            for step in set(steps) - set(real_steps):
                stack.enter_context(mock.patch.object(db_migrator.DBMigrator, step))
            stack.enter_context(mock.patch.object(db_migrator, 'INIT_CFG_FILE', str(init_cfg)))
            dbmgtr.common_migration_ops()

    def test_row_from_the_init_cfg_merge_is_disabled(self, tmp_path):
        # A saved config with no radv row gets the init_cfg row in the merge; the step runs after it.
        dbmgtr = self.migrator(self.FRR_MGMT)

        self.run_common_migration_ops(dbmgtr, tmp_path, {'FEATURE': {'radv': self.RADV}},
                                      ['migrate_radv_off_in_frr_mgmt_mode'])

        assert dbmgtr.configDB.get_entry('FEATURE', 'radv') == dict(self.RADV, state='disabled')

    def test_separated_pair_keeps_radv(self, tmp_path):
        # The separated-pair fix turns the flag off first, so the device is not in FRR Management mode.
        dbmgtr = self.migrator({'docker_routing_config_mode': 'separated', 'frr_mgmt_framework_config': 'true'},
                               self.RADV)

        self.run_common_migration_ops(
            dbmgtr, tmp_path, {}, ['migrate_frr_mgmt_framework_separated_pair', 'migrate_radv_off_in_frr_mgmt_mode'])

        assert dbmgtr.configDB.get_entry('DEVICE_METADATA', 'localhost')['frr_mgmt_framework_config'] == 'false'
        assert dbmgtr.configDB.get_entry('FEATURE', 'radv') == self.RADV

    def test_explicit_separated_pair_keeps_radv(self, tmp_path):
        # An explicit flag from minigraph or golden config stays on a separated device; FRR sends no RAs there.
        dbmgtr = self.migrator({'docker_routing_config_mode': 'separated', 'frr_mgmt_framework_config': 'true'},
                               self.RADV)
        dbmgtr.config_src_data = {'DEVICE_METADATA': {'localhost': {'frr_mgmt_framework_config': 'true'}}}

        self.run_common_migration_ops(
            dbmgtr, tmp_path, {}, ['migrate_frr_mgmt_framework_separated_pair', 'migrate_radv_off_in_frr_mgmt_mode'])

        assert dbmgtr.configDB.get_entry('DEVICE_METADATA', 'localhost')['frr_mgmt_framework_config'] == 'true'
        assert dbmgtr.configDB.get_entry('FEATURE', 'radv') == self.RADV


class TestRadvdRasMoveToFrr(object):
    """When the migrator disables a radv that ran, radvd's RAs move to the nd_* fields of its VLANs."""

    FRR_MGMT = TestRadvOffInFrrMgmtMode.FRR_MGMT
    RADV = TestRadvOffInFrrMgmtMode.RADV
    TEMPLATE = TestRadvOffInFrrMgmtMode.TEMPLATE
    TOR = dict(FRR_MGMT, type='ToRRouter')
    migrator = TestRadvOffInFrrMgmtMode.migrator
    setup_class = TestRadvOffInFrrMgmtMode.setup_class
    teardown_class = TestRadvOffInFrrMgmtMode.teardown_class
    V6 = ('Vlan1000', 'fc02:1000::1/64')
    V4 = ('Vlan1000', '192.168.0.1/21')
    RADVD_ND = {'nd_managed_config_flag': 'true', 'nd_ra_interval': '180', 'nd_ra_min_interval': '60',
                'nd_suppress_ra': 'false', 'nd_mtu': '9100'}

    def tor(self, metadata=None, radv=None, rows=(V6, V4), vlan=None):
        dbmgtr = self.migrator(metadata or self.TOR, radv or self.RADV)
        for key in rows:
            dbmgtr.configDB.set_entry('VLAN_INTERFACE', key, {})
        dbmgtr.configDB.set_entry('VLAN', 'Vlan1000', vlan or {'vlanid': '1000'})
        return dbmgtr

    def vlan_row(self, dbmgtr, vlan='Vlan1000'):
        return dbmgtr.configDB.get_entry('VLAN_INTERFACE', vlan)

    @pytest.mark.parametrize('state', ['enabled', 'always_enabled'])
    def test_radvd_vlan_gets_radvd_settings(self, state):
        dbmgtr = self.tor(radv=dict(self.RADV, state=state))
        dbmgtr.configDB.set_entry('VLAN_INTERFACE', 'Vlan1000', {})

        dbmgtr.migrate_radv_off_in_frr_mgmt_mode()

        assert self.vlan_row(dbmgtr) == self.RADVD_ND
        assert dbmgtr.configDB.get_entry('FEATURE', 'radv') == dict(self.RADV, state='disabled')

    def test_missing_base_row_is_created(self):
        dbmgtr = self.tor()

        dbmgtr.migrate_radv_off_in_frr_mgmt_mode()

        assert self.vlan_row(dbmgtr) == self.RADVD_ND

    def test_vlan_with_only_ipv4_gets_nothing(self):
        dbmgtr = self.tor(rows=[self.V4])

        dbmgtr.migrate_radv_off_in_frr_mgmt_mode()

        assert self.vlan_row(dbmgtr) == {}
        assert dbmgtr.configDB.get_entry('FEATURE', 'radv')['state'] == 'disabled'

    def test_vlan_with_nd_fields_is_kept(self):
        dbmgtr = self.tor()
        dbmgtr.configDB.set_entry('VLAN_INTERFACE', 'Vlan1000', {'nd_auto_ra': 'false'})

        dbmgtr.migrate_radv_off_in_frr_mgmt_mode()

        assert self.vlan_row(dbmgtr) == {'nd_auto_ra': 'false'}
        assert dbmgtr.configDB.get_entry('FEATURE', 'radv')['state'] == 'disabled'

    def test_template_state_copies_nothing(self):
        # A template state comes from init_cfg; radvd never ran on this config.
        dbmgtr = self.tor(radv=dict(self.RADV, state=self.TEMPLATE))

        dbmgtr.migrate_radv_off_in_frr_mgmt_mode()

        assert self.vlan_row(dbmgtr) == {}
        assert dbmgtr.configDB.get_entry('FEATURE', 'radv')['state'] == 'disabled'

    # The device rule of the radvd supervisord template.
    @pytest.mark.parametrize('dev_type,copied', [('ToRRouter', True), ('BackEndToRRouter', True), ('EPMS', True),
                                                 ('MgmtTsToR', True), (None, True), ('LeafRouter', False),
                                                 ('SpineRouter', False), ('MgmtToRRouter', True)])
    def test_device_type(self, dev_type, copied):
        metadata = dict(self.FRR_MGMT, **({'type': dev_type} if dev_type else {}))
        dbmgtr = self.tor(metadata=metadata)

        dbmgtr.migrate_radv_off_in_frr_mgmt_mode()

        assert self.vlan_row(dbmgtr) == (self.RADVD_ND if copied else {})
        assert dbmgtr.configDB.get_entry('FEATURE', 'radv')['state'] == 'disabled'

    # nd_mtu accepts 1280 to 9216, and must not exceed the VLAN MTU.
    @pytest.mark.parametrize('mtu,nd_mtu', [('1500', '1500'), ('9216', '9216'), ('1280', '1280'), ('1000', None)])
    def test_nd_mtu_follows_the_vlan_mtu(self, mtu, nd_mtu):
        dbmgtr = self.tor(vlan={'vlanid': '1000', 'mtu': mtu})

        dbmgtr.migrate_radv_off_in_frr_mgmt_mode()

        expected = {k: v for k, v in dict(self.RADVD_ND, nd_mtu=nd_mtu).items() if v is not None}
        assert self.vlan_row(dbmgtr) == expected

    def test_unparsable_prefix_is_skipped(self):
        dbmgtr = self.tor(rows=[('Vlan2000', 'not-a-prefix'), self.V6])

        dbmgtr.migrate_radv_off_in_frr_mgmt_mode()

        assert self.vlan_row(dbmgtr, 'Vlan2000') == {}
        assert self.vlan_row(dbmgtr) == self.RADVD_ND

    def test_ra_global_disabled_still_gets_the_settings(self):
        # The template renders no 'no ipv6 nd suppress-ra' while RA|GLOBAL is disabled, as radvd did not start.
        dbmgtr = self.tor()
        dbmgtr.configDB.set_entry('RA', 'GLOBAL', {'state': 'disabled'})

        dbmgtr.migrate_radv_off_in_frr_mgmt_mode()

        assert self.vlan_row(dbmgtr) == self.RADVD_ND

    def test_other_modes_copy_nothing(self):
        dbmgtr = self.tor(metadata=dict(self.TOR, frr_mgmt_framework_config='false'))

        dbmgtr.migrate_radv_off_in_frr_mgmt_mode()

        assert self.vlan_row(dbmgtr) == {}
        assert dbmgtr.configDB.get_entry('FEATURE', 'radv') == self.RADV

    def test_second_run_writes_nothing(self):
        # The first run disables radv, so later boots keep any change a user makes to the nd_* fields.
        dbmgtr = self.tor()
        dbmgtr.migrate_radv_off_in_frr_mgmt_mode()
        dbmgtr.configDB.mod_entry('VLAN_INTERFACE', 'Vlan1000', {'nd_suppress_ra': 'true'})

        with mock.patch.object(dbmgtr.configDB, 'mod_entry') as mod_entry:
            dbmgtr.migrate_radv_off_in_frr_mgmt_mode()

        mod_entry.assert_not_called()
        assert self.vlan_row(dbmgtr)['nd_suppress_ra'] == 'true'


class TestCrmIpmcFreeThresholdMigrator(object):
    """
    A saved CRM ipmc_entry threshold that is exactly the old percentage 70/85
    default becomes the free default of this image's init_cfg; others are kept.
    """

    STOCK = {"ipmc_entry_threshold_type": "percentage",
             "ipmc_entry_low_threshold": "70", "ipmc_entry_high_threshold": "85"}
    FREE = {"ipmc_entry_threshold_type": "free",
            "ipmc_entry_low_threshold": "32", "ipmc_entry_high_threshold": "64"}
    OTHER = {"polling_interval": "300", "fdb_entry_threshold_type": "percentage",
             "fdb_entry_low_threshold": "70", "fdb_entry_high_threshold": "85"}

    @classmethod
    def setup_class(cls):
        os.environ['UTILITIES_UNIT_TESTING'] = "2"

    @classmethod
    def teardown_class(cls):
        os.environ['UTILITIES_UNIT_TESTING'] = "0"
        dbconnector.dedicated_dbs['CONFIG_DB'] = None

    def migrator(self, crm=None):
        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(mock_db_path, 'config_db', 'empty-config-input')
        import db_migrator
        with mock.patch.object(device_info, "get_sonic_version_info", get_sonic_version_info_broadcom):
            dbmgtr = db_migrator.DBMigrator(None)
        if crm is not None:
            dbmgtr.configDB.set_entry("CRM", "Config", crm)
        return dbmgtr

    @staticmethod
    def init_cfg(tmp_path, crm):
        """Point db_migrator at an init_cfg whose CRM|Config is crm."""
        import db_migrator
        path = tmp_path / "init_cfg.json"
        path.write_text(json.dumps({"CRM": {"Config": crm}}))
        return mock.patch.object(db_migrator, 'INIT_CFG_FILE', str(path))

    @pytest.mark.parametrize("type_", ["percentage", "PERCENTAGE"])
    def test_stock_default_becomes_free(self, tmp_path, type_):
        dbmgtr = self.migrator({**self.OTHER, **self.STOCK, "ipmc_entry_threshold_type": type_})

        with self.init_cfg(tmp_path, {**self.OTHER, **self.FREE}):
            dbmgtr.migrate_crm_ipmc_free_threshold()

        assert dbmgtr.configDB.get_entry("CRM", "Config") == {**self.OTHER, **self.FREE}

    @pytest.mark.parametrize("change", [
        {"ipmc_entry_low_threshold": "60"},
        {"ipmc_entry_high_threshold": "90"},
        {"ipmc_entry_threshold_type": "used"},
        {"ipmc_entry_threshold_type": "free", "ipmc_entry_low_threshold": "10", "ipmc_entry_high_threshold": "20"},
    ], ids=["low", "high", "used", "free"])
    def test_custom_threshold_is_kept(self, tmp_path, change):
        crm = {**self.OTHER, **self.STOCK, **change}
        dbmgtr = self.migrator(crm)

        with self.init_cfg(tmp_path, {**self.OTHER, **self.FREE}):
            dbmgtr.migrate_crm_ipmc_free_threshold()

        assert dbmgtr.configDB.get_entry("CRM", "Config") == crm

    @pytest.mark.parametrize("init_crm", [
        STOCK, {}, {"ipmc_entry_threshold_type": "free"},
        {"ipmc_entry_threshold_type": "used",
         "ipmc_entry_low_threshold": "100", "ipmc_entry_high_threshold": "200"},
    ], ids=["percentage-platform", "no-ipmc", "type-only", "used-platform"])
    def test_kept_without_a_free_platform_default(self, tmp_path, init_crm):
        dbmgtr = self.migrator(self.STOCK)

        with self.init_cfg(tmp_path, init_crm):
            dbmgtr.migrate_crm_ipmc_free_threshold()

        assert dbmgtr.configDB.get_entry("CRM", "Config") == self.STOCK

    def test_kept_without_an_init_cfg_file(self, tmp_path):
        import db_migrator
        dbmgtr = self.migrator(self.STOCK)

        with mock.patch.object(db_migrator, 'INIT_CFG_FILE', str(tmp_path / "missing.json")):
            dbmgtr.migrate_crm_ipmc_free_threshold()

        assert dbmgtr.configDB.get_entry("CRM", "Config") == self.STOCK

    def test_no_crm_row_is_left_alone(self, tmp_path):
        dbmgtr = self.migrator()

        with self.init_cfg(tmp_path, self.FREE):
            dbmgtr.migrate_crm_ipmc_free_threshold()

        assert dbmgtr.configDB.get_entry("CRM", "Config") == {}

    def test_running_again_changes_nothing(self, tmp_path):
        dbmgtr = self.migrator(self.STOCK)

        with self.init_cfg(tmp_path, self.FREE):
            dbmgtr.migrate_crm_ipmc_free_threshold()
            with mock.patch.object(dbmgtr.configDB, 'mod_entry') as mock_mod:
                dbmgtr.migrate_crm_ipmc_free_threshold()

        mock_mod.assert_not_called()

    def test_full_migrate_gives_the_free_default(self, tmp_path):
        dbmgtr = self.migrator({**self.OTHER, **self.STOCK})
        dbmgtr.set_version('version_202605_01')

        with self.init_cfg(tmp_path, {**self.OTHER, **self.FREE}):
            dbmgtr.migrate()

        assert dbmgtr.configDB.get_entry("CRM", "Config") == {**self.OTHER, **self.FREE}


class TestBmpCollectorRefusalsMigrator(object):
    """
    A BMP collector with port 0 is dropped and a min-retry above max-retry is lowered to it.
    """

    @classmethod
    def setup_class(cls):
        os.environ['UTILITIES_UNIT_TESTING'] = "2"

    @classmethod
    def teardown_class(cls):
        os.environ['UTILITIES_UNIT_TESTING'] = "0"
        dbconnector.dedicated_dbs['CONFIG_DB'] = None

    BEFORE = {
        ("t5", "192.0.2.9", "0"): {"min-retry": "1000", "max-retry": "5000"},
        ("t5", "192.0.2.9", "5000"): {"min-retry": "5000", "max-retry": "1000", "source-interface": "Loopback0"},
        ("t5", "192.0.2.10", "5000"): {"max-retry": "1000"},
        ("t5", "192.0.2.11", "5000"): {"min-retry": "1000", "max-retry": "5000"},
    }
    AFTER = {
        ("t5", "192.0.2.9", "5000"): {"min-retry": "1000", "max-retry": "1000", "source-interface": "Loopback0"},
        ("t5", "192.0.2.10", "5000"): {"min-retry": "1000", "max-retry": "1000"},
        ("t5", "192.0.2.11", "5000"): {"min-retry": "1000", "max-retry": "5000"},
    }

    def migrator(self):
        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(
            mock_db_path, 'config_db', 'bmp_collector_refusals_input')
        import db_migrator
        dbmgtr = db_migrator.DBMigrator(None)
        dbmgtr.load_yang_models = mock.Mock()
        return dbmgtr

    def gates(self, port_zero, retry_inversion):
        stack = contextlib.ExitStack()
        stack.enter_context(mock.patch('db_migrator.models_refuse_bmp_collector_port_zero', return_value=port_zero))
        stack.enter_context(mock.patch('db_migrator.models_refuse_bmp_collector_retry_inversion',
                                       return_value=retry_inversion))
        return stack

    def test_port_zero_dropped_and_retries_lowered(self):
        dbmgtr = self.migrator()
        assert dbmgtr.configDB.get_table("BMP_TARGET_COLLECTOR") == self.BEFORE

        with self.gates(True, True):
            dbmgtr.migrate_bmp_collector_refusals()

        assert dbmgtr.configDB.get_table("BMP_TARGET_COLLECTOR") == self.AFTER
        assert dbmgtr.configDB.get_entry("BMP_TARGET", "t5") == {"mirror": "false"}

    def test_rows_are_kept_when_the_models_accept_them(self):
        dbmgtr = self.migrator()
        with self.gates(False, False):
            dbmgtr.migrate_bmp_collector_refusals()

        assert dbmgtr.configDB.get_table("BMP_TARGET_COLLECTOR") == self.BEFORE

    def test_models_are_not_loaded_when_nothing_is_refused(self):
        dbmgtr = self.migrator()
        dbmgtr.configDB.set_entry("BMP_TARGET_COLLECTOR", ("t5", "192.0.2.9", "0"), None)
        dbmgtr.configDB.mod_entry("BMP_TARGET_COLLECTOR", ("t5", "192.0.2.9", "5000"), {"min-retry": "1000"})
        dbmgtr.configDB.mod_entry("BMP_TARGET_COLLECTOR", ("t5", "192.0.2.10", "5000"), {"max-retry": "30000"})

        dbmgtr.migrate_bmp_collector_refusals()

        dbmgtr.load_yang_models.assert_not_called()

    def test_running_again_changes_nothing(self):
        dbmgtr = self.migrator()
        with self.gates(True, True):
            dbmgtr.migrate_bmp_collector_refusals()
            with mock.patch.object(dbmgtr.configDB, 'set_entry') as mock_set, \
                    mock.patch.object(dbmgtr.configDB, 'mod_entry') as mock_mod:
                dbmgtr.migrate_bmp_collector_refusals()

        mock_set.assert_not_called()
        mock_mod.assert_not_called()
        dbmgtr.load_yang_models.assert_called_once_with()

    def test_wired_into_version_202605_01(self):
        dbmgtr = self.migrator()
        # Stub every migration, so ones added to the handler later cannot fail this test.
        with contextlib.ExitStack() as stack:
            stubs = {name: stack.enter_context(mock.patch.object(dbmgtr, name))
                     for name in dir(dbmgtr) if name.startswith('migrate_')}
            assert dbmgtr.version_202605_01() is None
        stubs['migrate_bmp_collector_refusals'].assert_called_once_with()


class TestPrefixLowBoundMigrator(object):
    """
    A PREFIX row whose masklength_range low bound is below the prefix length
    moves to the key with the bound raised, or goes where that key is taken.
    """

    @classmethod
    def setup_class(cls):
        os.environ['UTILITIES_UNIT_TESTING'] = "2"

    @classmethod
    def teardown_class(cls):
        os.environ['UTILITIES_UNIT_TESTING'] = "0"
        dbconnector.dedicated_dbs['CONFIG_DB'] = None

    UNCHANGED = {
        ("PL_V4", "20", "10.2.0.0/16", "16..24"): {"action": "permit"},
        ("PL_V4", "30", "10.3.0.0/16", "exact"): {"action": "permit"},
        ("PL_V4", "10.4.0.0/16", "16..32"): {"action": "permit"},
        ("PL_V6", "2001:db8::/48", "48..128"): {"action": "permit"},
    }
    LOW = {
        ("PL_V4", "10", "10.1.0.0/16", "8..24"): {"action": "deny"},
        ("PL_V4", "10.4.0.0/16", "0..32"): {"action": "deny"},
        ("PL_V6", "2001:db8::/48", "32..64"): {"action": "permit"},
        ("PL_V6", "2001:db8::/48", "16..128"): {"action": "permit"},
    }
    RAISED = {
        ("PL_V4", "10", "10.1.0.0/16", "16..24"): {"action": "deny"},
        ("PL_V6", "2001:db8::/48", "48..64"): {"action": "permit"},
    }

    def migrator(self):
        dbconnector.dedicated_dbs['CONFIG_DB'] = os.path.join(
            mock_db_path, 'config_db', 'prefix_low_bound_input')
        import db_migrator
        dbmgtr = db_migrator.DBMigrator(None)
        dbmgtr.load_yang_models = mock.Mock()
        return dbmgtr

    def test_rows_move_and_a_taken_key_drops_its_row(self):
        dbmgtr = self.migrator()
        assert dbmgtr.configDB.get_table("PREFIX") == {**self.UNCHANGED, **self.LOW}

        with mock.patch('db_migrator.models_refuse_low_bound_below_prefix_length', return_value=True), \
                mock.patch('db_migrator.log') as log:
            dbmgtr.migrate_prefix_low_bound_below_prefix_length()

        assert dbmgtr.configDB.get_table("PREFIX") == {**self.UNCHANGED, **self.RAISED}
        notices = [c.args[0] for c in log.log_notice.call_args_list]
        assert ("PREFIX|PL_V6|2001:db8::/48|16..128 dropped: with its low bound raised to the prefix length it is "
                "PREFIX|PL_V6|2001:db8::/48|48..128, which the config already holds; its fields were "
                "{'action': 'permit'}") in notices
        assert ("PREFIX|PL_V4|10|10.1.0.0/16|8..24 moved to PREFIX|PL_V4|10|10.1.0.0/16|16..24: a masklength_range "
                "low bound below the prefix length matches nothing more") in notices
        assert len(notices) == 3
        log.log_warning.assert_called_once_with(
            "PREFIX|PL_V4|10.4.0.0/16|0..32 dropped: with its low bound raised to the prefix length it is "
            "PREFIX|PL_V4|10.4.0.0/16|16..32, which the config already holds with action permit rather than deny; "
            "its fields were {'action': 'deny'}")

    def test_the_old_row_goes_before_the_new_one_is_written(self):
        dbmgtr = self.migrator()
        with mock.patch('db_migrator.models_refuse_low_bound_below_prefix_length', return_value=True), \
                mock.patch.object(dbmgtr.configDB, 'set_entry') as mock_set:
            dbmgtr.migrate_prefix_low_bound_below_prefix_length()

        calls = [c.args for c in mock_set.call_args_list]
        old = ("PREFIX", ("PL_V4", "10", "10.1.0.0/16", "8..24"), None)
        new = ("PREFIX", ("PL_V4", "10", "10.1.0.0/16", "16..24"), {"action": "deny"})
        assert calls.index(old) < calls.index(new)

    def test_rows_are_kept_when_the_models_accept_them(self):
        dbmgtr = self.migrator()
        with mock.patch('db_migrator.models_refuse_low_bound_below_prefix_length', return_value=False):
            dbmgtr.migrate_prefix_low_bound_below_prefix_length()

        assert dbmgtr.configDB.get_table("PREFIX") == {**self.UNCHANGED, **self.LOW}

    def test_rows_are_kept_when_the_models_fail_to_load(self):
        dbmgtr = self.migrator()
        dbmgtr.load_yang_models.return_value = None
        with mock.patch('db_migrator.models_refuse_low_bound_below_prefix_length', return_value=True) as gate:
            dbmgtr.migrate_prefix_low_bound_below_prefix_length()

        gate.assert_not_called()
        assert dbmgtr.configDB.get_table("PREFIX") == {**self.UNCHANGED, **self.LOW}

    def test_a_moved_rows_masklength_range_field_takes_the_raised_range(self):
        dbmgtr = self.migrator()
        row = {'name': 'PL_V4', 'sequence_number': '40', 'ip_prefix': '10.5.0.0/16', 'masklength_range': '8..24',
               'action': 'permit'}
        dbmgtr.configDB.set_entry("PREFIX", ("PL_V4", "40", "10.5.0.0/16", "8..24"), row)
        with mock.patch('db_migrator.models_refuse_low_bound_below_prefix_length', return_value=True):
            dbmgtr.migrate_prefix_low_bound_below_prefix_length()

        table = dbmgtr.configDB.get_table("PREFIX")
        assert ("PL_V4", "40", "10.5.0.0/16", "8..24") not in table
        assert table[("PL_V4", "40", "10.5.0.0/16", "16..24")] == dict(row, masklength_range='16..24')

    def test_a_failed_move_logs_the_rows_fields_and_the_others_still_move(self):
        dbmgtr = self.migrator()
        set_entry = dbmgtr.configDB.set_entry

        def failing_set_entry(table, key, data):
            if key == ("PL_V4", "10", "10.1.0.0/16", "16..24"):
                raise RuntimeError("write failed")
            return set_entry(table, key, data)

        with mock.patch('db_migrator.models_refuse_low_bound_below_prefix_length', return_value=True), \
                mock.patch.object(dbmgtr.configDB, 'set_entry', side_effect=failing_set_entry), \
                mock.patch('db_migrator.log') as log:
            dbmgtr.migrate_prefix_low_bound_below_prefix_length()

        log.log_error.assert_called_once_with(
            "Failed to move PREFIX|PL_V4|10|10.1.0.0/16|8..24: write failed; its fields were {'action': 'deny'}")
        assert dbmgtr.configDB.get_table("PREFIX") == {
            **self.UNCHANGED,
            ("PL_V6", "2001:db8::/48", "48..64"): {"action": "permit"},
        }

    def test_running_again_changes_nothing(self):
        dbmgtr = self.migrator()
        with mock.patch('db_migrator.models_refuse_low_bound_below_prefix_length', return_value=True):
            dbmgtr.migrate_prefix_low_bound_below_prefix_length()
            with mock.patch.object(dbmgtr.configDB, 'set_entry') as mock_set:
                dbmgtr.migrate_prefix_low_bound_below_prefix_length()

        mock_set.assert_not_called()
        dbmgtr.load_yang_models.assert_called_once_with()

    def test_wired_into_version_202605_01(self):
        dbmgtr = self.migrator()
        # Stub every migration, so ones added to the handler later cannot fail this test.
        with contextlib.ExitStack() as stack:
            stubs = {name: stack.enter_context(mock.patch.object(dbmgtr, name))
                     for name in dir(dbmgtr) if name.startswith('migrate_')}
            assert dbmgtr.version_202605_01() is None
        stubs['migrate_prefix_low_bound_below_prefix_length'].assert_called_once_with()
>>>>>>> 6e675517 (NOS-24280: [db_migrator] Raise a prefix-set masklength range low bound to the prefix length (#1523))
