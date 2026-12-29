#!/usr/bin/env python3

import os
import argparse
import json
import sys
import traceback
import re

from sonic_py_common import device_info, logger
from swsscommon.swsscommon import SonicV2Connector, ConfigDBConnector, SonicDBConfig
from minigraph import parse_xml
<<<<<<< HEAD
from utilities_common.helper import update_config
=======
from portconfig import get_extra_system_ports, get_hwsku_file_name
from utilities_common.helper import update_config, snmp_agent_address_key
# Written by 'config reload' when it drops configuration this image has no
# YANG model for. A migration needing an old value reads it from there,
# because on a cold upgrade boot the field is gone from CONFIG_DB by now.
from utilities_common.constants import CONFIG_DB_QUARANTINE_SUFFIX, SNMP_AGENT_LEGACY_DEFAULT_VRF
from utilities_common.dhcp_relay_util import is_sonic_dhcpv4_relay
from utilities_common.router_interface_conflicts import find_router_interface_vlan_conflicts, key_parts
from utilities_common.orphaned_queue_rows import ORPHANABLE_TABLES, orphaned_queue_rows
from utilities_common.voq import (NO_FIELD_ROW_TABLES, VOQ_REKEY_TABLES, system_port_key_name, voq_chassis_state,
                                  voq_long_keys, voq_rekey_survivor)
from utilities_common.evpn_nvo_kernel_mode import nvos_needing_per_vni, yang_models_have_nvo_kernel_mode
from utilities_common.orphaned_vxlan_tunnel_maps import (models_require_vxlan_map_vlan, orphan_reason,
                                                         orphaned_vxlan_tunnel_maps)
from utilities_common.telemetry_client_conflicts import split_telemetry_client_dst_group_conflicts
from utilities_common.vlan_mtu_conflicts import split_vlan_mtu_conflicts
from utilities_common.bgp import is_frr_mgmt_mode_active
from utilities_common.bgp_auth_password import BGP_AUTH_PASSWORD_TABLES, tables_refusing_empty_bgp_auth_password
from utilities_common.global_dscp_to_tc_map import (DSCP_TO_TC_MAP_FIELD, GLOBAL_KEY, PORT_QOS_MAP_TABLE,
                                                    drop_global_dscp_to_tc_map,
                                                    models_refuse_global_dscp_to_tc_map)
from utilities_common.prefix_masklength_range import (PREFIX_TABLE, models_refuse_low_bound_below_prefix_length,
                                                      models_refuse_malformed_masklength_range,
                                                      plan_prefix_low_bound_raises, prefix_row_refusal)
from utilities_common.sflow_hw_collector import (COLLECTOR_TABLE as SFLOW_COLLECTOR_TABLE,
                                                 GLOBAL_KEY as SFLOW_GLOBAL_KEY, SFLOW_TABLE,
                                                 models_limit_hw_sflow_collector_vrf, models_limit_hw_sflow_collectors,
                                                 turn_off_hw_sflow_over_collector_vrf,
                                                 turn_off_hw_sflow_over_collectors)
from utilities_common.dangling_interface_references import (KNOWN_TARGETS, REFERENCE_TABLES,
                                                            STATIC_ROUTE_NEXTHOP_TABLE, STATIC_ROUTE_TABLE,
                                                            interface_reference_rules, may_dangle, ports_missing,
                                                            orphaned_route_reason, orphaned_static_routes,
                                                            plan_dangling_interface_repairs, target_tables)
from utilities_common.legacy_static_routes import split_legacy_static_routes
from utilities_common.headroom_type import BUFFER_PROFILE_TABLE, drop_headroom_type_outside_dynamic_model
from utilities_common.snmp_vrf_conflicts import (AGENT_TABLE as SNMP_AGENT_TABLE, TRAP_TABLE as SNMP_TRAP_TABLE,
                                                 models_refuse_snmp_vrf_conflicts, plan_snmp_vrf_repairs)
from utilities_common.ctrlplane_acl_priority import (ACL_RULE, ACL_TABLE, models_refuse_duplicate_ctrlplane_priority,
                                                     renumber_duplicate_ctrlplane_priorities, rule_priority)
from utilities_common.bmp_collector import (BMP_TARGET_COLLECTOR, models_refuse_bmp_collector_port_zero,
                                            models_refuse_bmp_collector_retry_inversion, repair_bmp_collectors)
>>>>>>> 6e675517 (NOS-24280: [db_migrator] Raise a prefix-set masklength range low bound to the prefix length (#1523))

INIT_CFG_FILE = '/etc/sonic/init_cfg.json'
MINIGRAPH_FILE = '/etc/sonic/minigraph.xml'
GOLDEN_CFG_FILE = '/etc/sonic/golden_config_db.json'

# mock the redis for unit test purposes #
try:
    if os.environ["UTILITIES_UNIT_TESTING"] == "2":
        modules_path = os.path.join(os.path.dirname(__file__), "..")
        tests_path = os.path.join(modules_path, "tests")
        mocked_db_path = os.path.join(tests_path, "db_migrator_input")
        sys.path.insert(0, modules_path)
        sys.path.insert(0, tests_path)
        INIT_CFG_FILE = os.path.join(mocked_db_path, "init_cfg.json")
        MINIGRAPH_FILE = os.path.join(mocked_db_path, "minigraph.xml")
        GOLDEN_CFG_FILE = os.path.join(mocked_db_path, "golden_config_db.json")
except KeyError:
    pass

SYSLOG_IDENTIFIER = 'db_migrator'
DEFAULT_NAMESPACE = ''


# Global logger instance
log = logger.Logger(SYSLOG_IDENTIFIER)


class DBMigrator():
    def __init__(self, namespace, socket=None):
        """
        Version string format (202305 and above):
            version_<branch>_<build>
              branch: master, 202311, 202305, etc.
              build:  sequentially increase with leading 0 to make it 2 digits.
                      because the minor number has been removed to make it different
                      from the old format, adding a leading 0 to make sure that we
                      have double digit version number spaces.
        Version string format (before 202305):
           version_<major>_<minor>_<build>
              major: starting from 1, sequentially incrementing in master
                     branch.
              minor: in github branches, minor version stays in 0. This minor
                     version creates space for private branches derived from
                     github public branches. These private branches shall use
                     none-zero values.
              build: sequentially increase within a minor version domain.
        """
        self.CURRENT_VERSION = 'version_202605_01'

        self.TABLE_NAME      = 'VERSIONS'
        self.TABLE_KEY       = 'DATABASE'
        self.TABLE_FIELD     = 'VERSION'

        self.platform = device_info.get_platform_info().get('platform')

        # Generate config_src_data from minigraph and golden config
        self.generate_config_src(namespace)

        db_kwargs = {'use_unix_socket_path': True, 'authenticate': True}
        if socket:
            db_kwargs['unix_socket_path'] = socket

        if namespace is None:
            self.configDB = ConfigDBConnector(**db_kwargs)
        else:
            self.configDB = ConfigDBConnector(namespace=namespace, **db_kwargs)
        self.configDB.db_connect('CONFIG_DB')

        if namespace is None:
            self.appDB = ConfigDBConnector(**db_kwargs)
        else:
            self.appDB = ConfigDBConnector(namespace=namespace, **db_kwargs)
        self.appDB.db_connect('APPL_DB')

        self.stateDB = SonicV2Connector(use_unix_socket_path=True, authenticate=True, host='127.0.0.1')
        if self.stateDB is not None:
            self.stateDB.connect(self.stateDB.STATE_DB)

        self.loglevelDB = SonicV2Connector(use_unix_socket_path=True, authenticate=True, host='127.0.0.1')
        if self.loglevelDB is not None:
            self.loglevelDB.connect(self.loglevelDB.LOGLEVEL_DB)

        version_info = device_info.get_sonic_version_info()
        self.asic_type = version_info.get('asic_type')
        if not self.asic_type:
            log.log_error("ASIC type information not obtained. DB migration will not be reliable")

        self.hwsku = device_info.get_localhost_info('hwsku', self.configDB)
        if not self.hwsku:
            log.log_error("HWSKU information not obtained. DB migration will not be reliable")

        if self.asic_type == "mellanox":
            from mellanox_buffer_migrator import MellanoxBufferMigrator
            self.mellanox_buffer_migrator = MellanoxBufferMigrator(self.configDB, self.appDB, self.stateDB)

    def generate_config_src(self, ns):
        '''
        Generate config_src_data from minigraph and golden config
        This method uses golden_config_data and minigraph_data as local variables,
        which means they are not accessible or modifiable from outside this method.
        This way, this method ensures that these variables are not changed unintentionally.
        Args:
            ns: namespace
        Returns:
        '''
        # load config data from golden_config_db.json
        golden_config_data = None
        try:
            if os.path.isfile(GOLDEN_CFG_FILE):
                with open(GOLDEN_CFG_FILE) as f:
                    golden_data = json.load(f)
                    if ns is None:
                        golden_config_data = golden_data
                    else:
                        if ns == DEFAULT_NAMESPACE:
                            config_namespace = "localhost"
                        else:
                            config_namespace = ns
                        golden_config_data = golden_data.get(config_namespace, None)
        except Exception as e:
            log.log_error('Caught exception while trying to load golden config: ' + str(e))
            pass
        # load config data from minigraph to get the default/hardcoded values from minigraph.py
        minigraph_data = None
        try:
            if os.path.isfile(MINIGRAPH_FILE):
                minigraph_data = parse_xml(MINIGRAPH_FILE, platform=self.platform)
        except Exception as e:
            log.log_error('Caught exception while trying to parse minigraph: ' + str(e))
            pass
        # When both golden config and minigraph exists, override minigraph config with golden config
        # config_src_data is the source of truth for config data
        # this is to avoid duplicating the hardcoded these values in db_migrator
        self.config_src_data = None
        if minigraph_data:
            # Shallow copy for better performance
            self.config_src_data = minigraph_data
            if golden_config_data:
                # Shallow copy for better performance
                self.config_src_data = update_config(minigraph_data, golden_config_data, False)
        elif golden_config_data:
            # Shallow copy for better performance
            self.config_src_data = golden_config_data

    def migrate_pfc_wd_table(self):
        '''
        Migrate all data entries from table PFC_WD_TABLE to PFC_WD
        '''
        data = self.configDB.get_table('PFC_WD_TABLE')
        for key in data:
            self.configDB.set_entry('PFC_WD', key, data[key])
        self.configDB.delete_table('PFC_WD_TABLE')

    def is_ip_prefix_in_key(self, key):
        '''
        Function to check if IP address is present in the key. If it
        is present, then the key would be a tuple or else, it shall be
        be string
        '''
        return (isinstance(key, tuple))

    def migrate_interface_table(self):
        '''
        Migrate all data from existing INTERFACE table with IP Prefix
        to have an additional ONE entry without IP Prefix. For. e.g, for an entry
        "Vlan1000|192.168.0.1/21": {}", this function shall add an entry without
        IP prefix as ""Vlan1000": {}". This is for VRF compatibility.
        '''
        if_db = []
        if_tables = {
                     'INTERFACE',
                     'PORTCHANNEL_INTERFACE',
                     'VLAN_INTERFACE',
                     'LOOPBACK_INTERFACE'
                    }
        for table in if_tables:
            data = self.configDB.get_table(table)
            for key in data:
                if not self.is_ip_prefix_in_key(key):
                    if_db.append(key)
                    continue

        for table in if_tables:
            data = self.configDB.get_table(table)
            for key in data:
                if not self.is_ip_prefix_in_key(key) or key[0] in if_db:
                    continue
                log.log_info('Migrating interface table for ' + key[0])
                self.configDB.set_entry(table, key[0], data[key])
                if_db.append(key[0])

    def migrate_mgmt_ports_on_s6100(self):
        '''
        During warm-reboot, add back two 10G management ports which got removed from 6100
        to ensure no change in bcm.config from older image
        '''
        if not device_info.is_warm_restart_enabled('swss', use_tcp=False):
            log.log_notice("Skip migration on {}, warm-reboot flag not set".format(self.hwsku))
            return True

        entries = {}
        entries['Ethernet64'] = {'alias': 'tenGigE1/1', 'description': 'tenGigE1/1', 'index': '64', 'lanes': '129', 'mtu': '9100', 'pfc_asym': 'off', 'speed': '10000'}
        entries['Ethernet65'] = {'alias': 'tenGigE1/2', 'description': 'tenGigE1/2', 'index': '65', 'lanes': '131', 'mtu': '9100', 'pfc_asym': 'off', 'speed': '10000'}
        added_ports = 0
        for portName in entries.keys():
            if self.configDB.get_entry('PORT', portName):
                log.log_notice("Skipping migration for port {} - entry exists".format(portName))
                continue

            log.log_notice("Migrating port {} to configDB for warm-reboot on {}".format(portName, self.hwsku))
            self.configDB.set_entry('PORT', portName, entries[portName])

            #Copy port to APPL_DB
            key = 'PORT_TABLE:' + portName
            for field, value in entries[portName].items():
                self.appDB.set(self.appDB.APPL_DB, key, field, value)
            self.appDB.set(self.appDB.APPL_DB, key, 'admin_status', 'down')
            log.log_notice("Copied port {} to appdb".format(key))
            added_ports += 1

        #Update port count in APPL_DB
        portCount = self.appDB.get(self.appDB.APPL_DB, 'PORT_TABLE:PortConfigDone', 'count')
        if portCount != '':
            total_count = int(portCount) + added_ports
            self.appDB.set(self.appDB.APPL_DB, 'PORT_TABLE:PortConfigDone', 'count', str(total_count))
            log.log_notice("Port count updated from {} to : {}".format(portCount, self.appDB.get(self.appDB.APPL_DB, 'PORT_TABLE:PortConfigDone', 'count')))
        return True

    def migrate_intf_table(self):
        '''
        Migrate all data from existing INTF table in APP DB during warmboot with IP Prefix
        to have an additional ONE entry without IP Prefix. For. e.g, for an entry
        "Vlan1000:192.168.0.1/21": {}", this function shall add an entry without
        IP prefix as ""Vlan1000": {}". This also migrates 'lo' to 'Loopback0' interface
        '''
        if self.appDB is None:
            return

        # Get Lo interface corresponding to IP(v4/v6) address from CONFIG_DB.
        configdb_data = self.configDB.get_keys('LOOPBACK_INTERFACE')
        lo_addr_to_int = dict()
        for int_data in configdb_data:
            if type(int_data) == tuple and len(int_data) > 1:
                intf_name = int_data[0]
                intf_addr = int_data[1]
                lo_addr_to_int.update({intf_addr: intf_name})

        lo_data = self.appDB.keys(self.appDB.APPL_DB, "INTF_TABLE:*")
        if lo_data is None:
            return

        if_db = []
        for lo_row in lo_data:
            # Example of lo_row: 'INTF_TABLE:lo:10.1.0.32/32'
            # Delete the old row with name as 'lo'. A new row with name as Loopback will be added
            lo_name_appdb = lo_row.split(":")[1]
            if lo_name_appdb == "lo":
                self.appDB.delete(self.appDB.APPL_DB, lo_row)
                lo_addr = lo_row.split('INTF_TABLE:lo:')[1]
                lo_name_configdb = lo_addr_to_int.get(lo_addr)
                if lo_name_configdb is None or lo_name_configdb == '':
                    # an unlikely case where a Loopback address is present in APPLDB, but
                    # there is no corresponding interface for this address in CONFIGDB:
                    # Default to legacy implementation: hardcode interface name as Loopback0
                    lo_new_row = lo_row.replace(lo_name_appdb, "Loopback0")
                else:
                    lo_new_row = lo_row.replace(lo_name_appdb, lo_name_configdb)
                self.appDB.set(self.appDB.APPL_DB, lo_new_row, 'NULL', 'NULL')

            if '/' not in lo_row:
                if_db.append(lo_row.split(":")[1])
                continue

        data = self.appDB.keys(self.appDB.APPL_DB, "INTF_TABLE:*")
        for key in data:
            if_name = key.split(":")[1]
            if if_name in if_db:
                continue
            log.log_info('Migrating intf table for ' + if_name)
            table = "INTF_TABLE:" + if_name
            self.appDB.set(self.appDB.APPL_DB, table, 'NULL', 'NULL')
            if_db.append(if_name)

    def migrate_copp_table(self):
        '''
        Delete the existing COPP table
        '''
        if self.appDB is None:
            return

        keys = self.appDB.keys(self.appDB.APPL_DB, "COPP_TABLE:*")
        if keys is None:
            return
        for copp_key in keys:
            self.appDB.delete(self.appDB.APPL_DB, copp_key)

    def migrate_feature_table(self):
        '''
        Combine CONTAINER_FEATURE and FEATURE tables into FEATURE table.
        '''
        feature_table = self.configDB.get_table('FEATURE')
        for feature, config in feature_table.items():
            state = config.get('status')
            if state is not None:
                config['state'] = state
                config.pop('status')
                self.configDB.set_entry('FEATURE', feature, config)

        container_feature_table = self.configDB.get_table('CONTAINER_FEATURE')
        for feature, config in container_feature_table.items():
            self.configDB.mod_entry('FEATURE', feature, config)
            self.configDB.set_entry('CONTAINER_FEATURE', feature, None)

    def migrate_config_db_buffer_tables_for_dynamic_calculation(self, speed_list, cable_len_list, default_dynamic_th, abandon_method, append_item_method):
        '''
        Migrate buffer tables to dynamic calculation mode
        parameters
        @speed_list - list of speed supported
        @cable_len_list - list of cable length supported
        @default_dynamic_th - default dynamic th
        @abandon_method - a function which is called to abandon the migration and keep the current configuration
                          if the current one doesn't match the default one
        @append_item_method - a function which is called to append an item to the list of pending commit items
                              any update to buffer configuration will be pended and won't be applied until
                              all configuration is checked and aligns with the default one
        1. Buffer profiles for lossless PGs in BUFFER_PROFILE table will be removed
           if their names have the convention of pg_lossless_<speed>_<cable_length>_profile
           where the speed and cable_length belongs speed_list and cable_len_list respectively
           and the dynamic_th is equal to default_dynamic_th
        2. Insert tables required for dynamic buffer calculation
           - DEFAULT_LOSSLESS_BUFFER_PARAMETER|AZURE: {'default_dynamic_th': default_dynamic_th}
           - LOSSLESS_TRAFFIC_PATTERN|AZURE: {'mtu': '1024', 'small_packet_percentage': '100'}
        3. For lossless dynamic PGs, remove the explicit referencing buffer profiles
           Before: BUFFER_PG|<port>|3-4: {'profile': 'BUFFER_PROFILE|pg_lossless_<speed>_<cable_length>_profile'}
           After:  BUFFER_PG|<port>|3-4: {'profile': 'NULL'}
        '''
        # Migrate BUFFER_PROFILEs, removing dynamically generated profiles
        dynamic_profile = self.configDB.get_table('BUFFER_PROFILE')
        profile_pattern = 'pg_lossless_([1-9][0-9]*000)_([1-9][0-9]*m)_profile'
        for name, info in dynamic_profile.items():
            m = re.search(profile_pattern, name)
            if not m:
                continue
            speed = m.group(1)
            cable_length = m.group(2)
            if speed in speed_list and cable_length in cable_len_list:
                append_item_method(('BUFFER_PROFILE', name, None))
                log.log_info("Lossless profile {} has been removed".format(name))

        # Migrate BUFFER_PGs, removing the explicit designated profiles
        buffer_pgs = self.configDB.get_table('BUFFER_PG')
        ports = self.configDB.get_table('PORT')
        all_cable_lengths = self.configDB.get_table('CABLE_LENGTH')
        if not buffer_pgs or not ports or not all_cable_lengths:
            log.log_notice("At lease one of tables BUFFER_PG, PORT and CABLE_LENGTH hasn't been defined, skip following migration")
            abandon_method()
            return True

        cable_lengths = all_cable_lengths[list(all_cable_lengths.keys())[0]]
        for name, profile in buffer_pgs.items():
            # do the db migration
            try:
                port, pg = name
                profile_name = profile['profile'][1:-1].split('|')[1]
                if pg == '0':
                    if profile_name != 'ingress_lossy_profile':
                        log.log_notice("BUFFER_PG table entry {} has non default profile {} configured".format(name, profile_name))
                        abandon_method()
                        return True
                    else:
                        continue
                elif pg != '3-4':
                    log.log_notice("BUFFER_PG table entry {} isn't default PG(0 or 3-4)".format(name))
                    abandon_method()
                    return True
                m = re.search(profile_pattern, profile_name)
                if not m:
                    log.log_notice("BUFFER_PG table entry {} has non-default profile name {}".format(name, profile_name))
                    abandon_method()
                    return True
                speed = m.group(1)
                cable_length = m.group(2)

                if speed == ports[port]['speed'] and cable_length == cable_lengths[port]:
                    append_item_method(('BUFFER_PG', name, {'profile': 'NULL'}))
                else:
                    log.log_notice("Lossless PG profile {} for port {} doesn't match its speed {} or cable length {}, keep using traditional buffer calculation mode".format(
                        profile_name, port, speed, cable_length))
                    abandon_method()
                    return True
            except Exception:
                log.log_notice("Exception occurred during parsing the profiles")
                abandon_method()
                return True

        # Insert other tables required for dynamic buffer calculation
        metadata = self.configDB.get_entry('DEVICE_METADATA', 'localhost')
        metadata['buffer_model'] = 'dynamic'
        append_item_method(('DEVICE_METADATA', 'localhost', metadata))
        append_item_method(('DEFAULT_LOSSLESS_BUFFER_PARAMETER', 'AZURE', {'default_dynamic_th': default_dynamic_th}))
        append_item_method(('LOSSLESS_TRAFFIC_PATTERN', 'AZURE', {'mtu': '1024', 'small_packet_percentage': '100'}))

        return True

    def prepare_dynamic_buffer_for_warm_reboot(self, buffer_pools=None, buffer_profiles=None, buffer_pgs=None):
        '''
        This is the very first warm reboot of buffermgrd (dynamic) if the system reboot from old image by warm-reboot
        In this case steps need to be taken to get buffermgrd prepared (for warm reboot)
        During warm reboot, buffer tables should be installed in the first place.
        However, it isn't able to achieve that when system is warm-rebooted from an old image
        without dynamic buffer supported, because the buffer info wasn't in the APPL_DB in the old image.
        The solution is to copy that info from CONFIG_DB into APPL_DB in db_migrator.
        During warm-reboot, db_migrator adjusts buffer info in CONFIG_DB by removing some fields
        according to requirement from dynamic buffer calculation.
        The buffer info before that adjustment needs to be copied to APPL_DB.
        1. set WARM_RESTART_TABLE|buffermgrd as {restore_count: 0}
        2. Copy the following tables from CONFIG_DB into APPL_DB in case of warm reboot
           The separator in fields that reference objects in other table needs to be updated from '|' to ':'
           - BUFFER_POOL
           - BUFFER_PROFILE, separator updated for field 'pool'
           - BUFFER_PG, separator updated for field 'profile'
           - BUFFER_QUEUE, separator updated for field 'profile
           - BUFFER_PORT_INGRESS_PROFILE_LIST, separator updated for field 'profile_list'
           - BUFFER_PORT_EGRESS_PROFILE_LIST, separator updated for field 'profile_list'
        '''
        warmreboot_state = self.stateDB.get(self.stateDB.STATE_DB, 'WARM_RESTART_ENABLE_TABLE|system', 'enable')
        mmu_size = self.stateDB.get(self.stateDB.STATE_DB, 'BUFFER_MAX_PARAM_TABLE|global', 'mmu_size')
        if warmreboot_state == 'true' and not mmu_size:
            log.log_notice("This is the very first run of buffermgrd (dynamic), prepare info required from warm reboot")
        else:
            return True

        buffer_table_list = [
            ('BUFFER_POOL', buffer_pools, None),
            ('BUFFER_PROFILE', buffer_profiles, 'pool'),
            ('BUFFER_PG', buffer_pgs, 'profile'),
            ('BUFFER_QUEUE', None, 'profile'),
            ('BUFFER_PORT_INGRESS_PROFILE_LIST', None, 'profile_list'),
            ('BUFFER_PORT_EGRESS_PROFILE_LIST', None, 'profile_list')
        ]

        for pair in buffer_table_list:
            keys_copied = []
            keys_ignored = []
            table_name, entries, reference_field_name = pair
            app_table_name = table_name + "_TABLE"
            if not entries:
                entries = self.configDB.get_table(table_name)
            for key, items in entries.items():
                # copy items to appl db
                if reference_field_name:
                    confdb_ref = items.get(reference_field_name)
                    if not confdb_ref or confdb_ref == "NULL":
                        keys_ignored.append(key)
                        continue
                    items_referenced = confdb_ref.split(',')
                    appdb_ref = ""
                    first_item = True
                    for item in items_referenced:
                        if first_item:
                            first_item = False
                        else:
                            appdb_ref += ','
                        subitems = item.split('|')
                        first_key = True
                        for subitem in subitems:
                            if first_key:
                                appdb_ref += subitem + '_TABLE'
                                first_key = False
                            else:
                                appdb_ref += ':' + subitem

                    items[reference_field_name] = appdb_ref
                keys_copied.append(key)
                if type(key) is tuple:
                    appl_db_key = app_table_name + ':' + ':'.join(key)
                else:
                    appl_db_key = app_table_name + ':' + key
                for field, data in items.items():
                    self.appDB.set(self.appDB.APPL_DB, appl_db_key, field, data)

            if keys_copied:
                log.log_info("The following items in table {} in CONFIG_DB have been copied to APPL_DB: {}".format(table_name, keys_copied))
            if keys_ignored:
                log.log_info("The following items in table {} in CONFIG_DB have been ignored: {}".format(table_name, keys_copied))

        return True

    def migrate_config_db_port_table_for_auto_neg(self):
        table_name = 'PORT'
        port_table = self.configDB.get_table(table_name)
        for key, value in port_table.items():
            if 'autoneg' in value:
                if value['autoneg'] == '1':
                    self.configDB.set(self.configDB.CONFIG_DB, '{}|{}'.format(table_name, key), 'autoneg', 'on')
                    if 'speed' in value and 'adv_speeds' not in value:
                        self.configDB.set(self.configDB.CONFIG_DB, '{}|{}'.format(table_name, key), 'adv_speeds', value['speed'])
                elif value['autoneg'] == '0':
                    self.configDB.set(self.configDB.CONFIG_DB, '{}|{}'.format(table_name, key), 'autoneg', 'off')

    def migrate_config_db_port_table_for_dhcp_rate_limit(self):
        port_table_name = 'PORT'
        port_table = self.configDB.get_table(port_table_name)

        for p_key, p_value in port_table.items():
            if 'dhcp_rate_limit' in p_value:
                self.configDB.set(self.configDB.CONFIG_DB, '{}|{}'.format(port_table_name, p_key),
                                  'dhcp_rate_limit', p_value['dhcp_rate_limit'])
            else:
                self.configDB.set(self.configDB.CONFIG_DB, '{}|{}'.format(port_table_name, p_key),
                                  'dhcp_rate_limit', '300')

    def migrate_qos_db_fieldval_reference_remove(self, table_list, db, db_num, db_delimeter):
        for pair in table_list:
            table_name, fields_list = pair
            qos_table = db.get_table(table_name)
            for key, value in qos_table.items():
                if type(key) is tuple:
                    db_key = table_name + db_delimeter + db_delimeter.join(key)
                else:
                    db_key = table_name + db_delimeter + key

                for field in fields_list:
                    if field in value:
                        fieldVal = value.get(field)
                        if not fieldVal or fieldVal == "NULL":
                            continue
                        newFiledVal = ""
                        # Check for ABNF format presence and convert ABNF to string
                        if "[" in fieldVal and db_delimeter in fieldVal and "]" in fieldVal:
                            log.log_info("Found ABNF format field value in table {} key {} field {} val {}".format(table_name, db_key, field, fieldVal))
                            value_list = fieldVal.split(",")
                            for item in value_list:
                                if "[" != item[0] or db_delimeter not in item or "]" != item[-1]:
                                    continue
                                newFiledVal = newFiledVal + item[1:-1].split(db_delimeter)[1] + ','
                            newFiledVal = newFiledVal[:-1]
                            db.set(db_num, db_key, field, newFiledVal)
                            log.log_info("Modified ABNF format field value to string in table {} key {} field {} val {}".format(table_name, db_key, field, newFiledVal))
        return True

    def migrate_qos_fieldval_reference_format(self):
        '''
        This is to change for first time to remove field references of ABNF format
        in APPL DB for warm boot.
        i.e "[Tabale_name:name]" to string in APPL_DB. Reasons for doing this
         - To consistent with all other SoNIC CONFIG_DB/APPL_DB tables and fields
         - References in DB is not required, this will be taken care by YANG model leafref.
        '''
        qos_app_table_list = [
            ('BUFFER_PG_TABLE', ['profile']),
            ('BUFFER_QUEUE_TABLE', ['profile']),
            ('BUFFER_PROFILE_TABLE', ['pool']),
            ('BUFFER_PORT_INGRESS_PROFILE_LIST_TABLE', ['profile_list']),
            ('BUFFER_PORT_EGRESS_PROFILE_LIST_TABLE', ['profile_list'])
        ]

        log.log_info("Remove APPL_DB QOS tables field reference ABNF format")
        self.migrate_qos_db_fieldval_reference_remove(qos_app_table_list, self.appDB, self.appDB.APPL_DB, ':')

        qos_table_list = [
            ('QUEUE', ['scheduler', 'wred_profile']),
            ('PORT_QOS_MAP', ['dscp_to_tc_map', 'dot1p_to_tc_map',
                              'pfc_to_queue_map', 'tc_to_pg_map',
                              'tc_to_queue_map', 'pfc_to_pg_map']),
            ('BUFFER_PG', ['profile']),
            ('BUFFER_QUEUE', ['profile']),
            ('BUFFER_PROFILE', ['pool']),
            ('BUFFER_PORT_INGRESS_PROFILE_LIST', ['profile_list']),
            ('BUFFER_PORT_EGRESS_PROFILE_LIST', ['profile_list'])
        ]
        log.log_info("Remove CONFIG_DB QOS tables field reference ABNF format")
        self.migrate_qos_db_fieldval_reference_remove(qos_table_list, self.configDB, self.configDB.CONFIG_DB, '|')
        return True

    def migrate_vxlan_config(self):
        log.log_notice('Migrate VXLAN table config')
        # Collect VXLAN data from config DB
        vxlan_data = self.configDB.keys(self.configDB.CONFIG_DB, "VXLAN_TUNNEL*")
        if not vxlan_data:
            # do nothing if vxlan entries are not present in configdb
            return
        for vxlan_table in vxlan_data:
            vxlan_map_mapping = self.configDB.get_all(self.configDB.CONFIG_DB, vxlan_table)
            tunnel_keys = vxlan_table.split(self.configDB.KEY_SEPARATOR)
            tunnel_keys[0] = tunnel_keys[0] + "_TABLE"
            vxlan_table = self.appDB.get_db_separator(self.appDB.APPL_DB).join(tunnel_keys)
            for field, value in vxlan_map_mapping.items():
                # add entries from configdb to appdb only when they are missing
                if not self.appDB.hexists(self.appDB.APPL_DB, vxlan_table, field):
                    log.log_notice('Copying vxlan entries from configdb to appdb: updated {} with {}:{}'.format(
                        vxlan_table, field, value))
                    self.appDB.set(self.appDB.APPL_DB, vxlan_table, field, value)

    def migrate_restapi(self):
        # RESTAPI - add missing key
        if not self.config_src_data or 'RESTAPI' not in self.config_src_data:
            return
        restapi_data = self.config_src_data['RESTAPI']
        log.log_notice('Migrate RESTAPI configuration')
        config = self.configDB.get_entry('RESTAPI', 'config')
        if not config:
            self.configDB.set_entry("RESTAPI", "config", restapi_data.get("config"))
        certs = self.configDB.get_entry('RESTAPI', 'certs')
        if not certs:
            self.configDB.set_entry("RESTAPI", "certs", restapi_data.get("certs"))

    def migrate_gnmi(self):
        # If there's GNMI table in CONFIG_DB, no need to migrate
        gnmi = self.configDB.get_entry('GNMI', 'gnmi')
        certs = self.configDB.get_entry('GNMI', 'certs')
        if gnmi and certs:
            return
        if self.config_src_data:
            if 'GNMI' in self.config_src_data:
                # If there's GNMI in minigraph or golden config, copy configuration from config_src_data
                gnmi_data = self.config_src_data['GNMI']
                log.log_notice('Migrate GNMI configuration')
                if 'gnmi' in gnmi_data:
                    self.configDB.set_entry("GNMI", "gnmi", gnmi_data.get('gnmi'))
                if 'certs' in gnmi_data:
                    self.configDB.set_entry("GNMI", "certs", gnmi_data.get('certs'))

    def migrate_telemetry_to_gnmi(self):
        # The telemetry container is gone; carry its TELEMETRY config over to GNMI
        # so gnmi keeps serving TLS with client auth, then remove the stale entries.
        telemetry = self.configDB.get_table('TELEMETRY')
        if telemetry.get('gnmi'):
            # Merge per field: the gnmi sidecar can create GNMI|gnmi with only
            # user_auth, which must not drop the port and client_auth in TELEMETRY.
            gnmi_existing = self.configDB.get_entry('GNMI', 'gnmi')
            merged = {**telemetry['gnmi'], **gnmi_existing}
            if merged != gnmi_existing:
                log.log_notice('Merge TELEMETRY|gnmi into GNMI|gnmi')
                self.configDB.set_entry('GNMI', 'gnmi', merged)
        # Cert, key and CA paths must come from one source, so copy certs whole.
        if telemetry.get('certs') and not self.configDB.get_entry('GNMI', 'certs'):
            log.log_notice('Migrate TELEMETRY|certs to GNMI|certs')
            self.configDB.set_entry('GNMI', 'certs', telemetry['certs'])
        self.configDB.delete_table('TELEMETRY')
        if self.configDB.get_entry('FEATURE', 'telemetry'):
            log.log_notice('Remove FEATURE|telemetry')
            self.configDB.set_entry('FEATURE', 'telemetry', None)

    def migrate_console_switch(self):
        # CONSOLE_SWITCH - add missing key
        if not self.config_src_data or 'CONSOLE_SWITCH' not in self.config_src_data:
            return
        console_switch_data = self.config_src_data['CONSOLE_SWITCH']
        log.log_notice('Migrate CONSOLE_SWITCH configuration')
        console_mgmt = self.configDB.get_entry('CONSOLE_SWITCH', 'console_mgmt')
        if not console_mgmt:
            self.configDB.set_entry("CONSOLE_SWITCH", "console_mgmt",
                console_switch_data.get("console_mgmt"))

    def migrate_device_metadata(self):
        # DEVICE_METADATA - synchronous_mode entry
        if not self.config_src_data or 'DEVICE_METADATA' not in self.config_src_data:
            return
        log.log_notice('Migrate DEVICE_METADATA missing configuration')
        metadata = self.configDB.get_entry('DEVICE_METADATA', 'localhost')
        device_metadata_data = self.config_src_data["DEVICE_METADATA"]["localhost"]
        if 'synchronous_mode' not in metadata:
            metadata['synchronous_mode'] = device_metadata_data.get("synchronous_mode")
            self.configDB.set_entry('DEVICE_METADATA', 'localhost', metadata)

    def migrate_ipinip_tunnel(self):
        """Migrate TUNNEL_DECAP_TABLE to add decap terms with TUNNEL_DECAP_TERM_TABLE."""
        tunnel_decap_table = self.appDB.get_table('TUNNEL_DECAP_TABLE')
        app_db_separator = self.appDB.get_db_separator(self.appDB.APPL_DB)
        for key, attrs in tunnel_decap_table.items():
            dst_ip = attrs.pop("dst_ip", None)
            src_ip = attrs.pop("src_ip", None)
            if dst_ip:
                dst_ips = dst_ip.split(",")
                for dip in dst_ips:
                    decap_term_table_key = app_db_separator.join(["TUNNEL_DECAP_TERM_TABLE", key, dip])
                    if src_ip:
                        self.appDB.set(self.appDB.APPL_DB, decap_term_table_key, "src_ip", src_ip)
                        self.appDB.set(self.appDB.APPL_DB, decap_term_table_key, "term_type", "P2P")
                    else:
                        self.appDB.set(self.appDB.APPL_DB, decap_term_table_key, "term_type", "P2MP")

            if dst_ip or src_ip:
                self.appDB.set_entry("TUNNEL_DECAP_TABLE", key, attrs)

    def migrate_port_qos_map_global(self):
        """
        Generate dscp_to_tc_map for switch.
        """
        asics_require_global_dscp_to_tc_map = ["broadcom"]
        if self.asic_type not in asics_require_global_dscp_to_tc_map:
            return
        dscp_to_tc_map_table_names = self.configDB.get_keys('DSCP_TO_TC_MAP')
        if len(dscp_to_tc_map_table_names) == 0:
            return

        qos_maps = self.configDB.get_table('PORT_QOS_MAP')
        if 'global' not in qos_maps.keys():
            # We are unlikely to have more than 1 DSCP_TO_TC_MAP in previous versions
            self.configDB.set_entry('PORT_QOS_MAP', 'global', {"dscp_to_tc_map": dscp_to_tc_map_table_names[0]})
            log.log_info("Created entry for global DSCP_TO_TC_MAP {}".format(dscp_to_tc_map_table_names[0]))

    def migrate_feature_timer(self):
        '''
        Migrate feature 'has_timer' field to 'delayed'
        '''
        feature_table = self.configDB.get_table('FEATURE')
        for feature, config in feature_table.items():
            state = config.get('has_timer')
            if state is not None:
                config['delayed'] = state
                config.pop('has_timer')
                self.configDB.set_entry('FEATURE', feature, config)


    def migrate_dns_nameserver(self):
        """
        Handle DNS_NAMESERVER table migration. Migrations handled:
        If there's no DNS_NAMESERVER in config_DB, load DNS_NAMESERVER from minigraph
        """
        if not self.config_src_data or 'DNS_NAMESERVER' not in self.config_src_data:
            return
        dns_table = self.configDB.get_table('DNS_NAMESERVER')
        if not dns_table:
            for addr, config in self.config_src_data['DNS_NAMESERVER'].items():
                self.configDB.set_entry('DNS_NAMESERVER', addr, config)

    def migrate_routing_config_mode(self):
        # DEVICE_METADATA - synchronous_mode entry
        if not self.config_src_data or 'DEVICE_METADATA' not in self.config_src_data:
            return
        device_metadata_old = self.configDB.get_entry('DEVICE_METADATA', 'localhost')
        device_metadata_new = self.config_src_data['DEVICE_METADATA']['localhost']
        # overwrite the routing-config-mode as per minigraph parser
        # Criteria for update:
        # if config mode is missing in base OS or if base and target modes are not same
        #  Eg. in 201811 mode is "unified", and in newer branches mode is "separated"
        if ('docker_routing_config_mode' not in device_metadata_old and 'docker_routing_config_mode' in device_metadata_new) or \
        (device_metadata_old.get('docker_routing_config_mode') != device_metadata_new.get('docker_routing_config_mode')):
            device_metadata_old['docker_routing_config_mode'] = device_metadata_new.get('docker_routing_config_mode')
            self.configDB.set_entry('DEVICE_METADATA', 'localhost', device_metadata_old)

    def update_edgezone_aggregator_config(self):
        """
        Update cable length configuration in ConfigDB for T0 neighbor interfaces
        connected to EdgeZone Aggregator devices, while resetting the port values to trigger a buffer change
        1. Find a list of all interfaces connected to an EdgeZone Aggregator device.
        2. If all the cable lengths are the same, do nothing and return.
        3. If there are different cable lengths, update CABLE_LENGTH values for these interfaces with a constant value of 40m.
        """
        device_neighbor_metadata = self.configDB.get_table("DEVICE_NEIGHBOR_METADATA")
        device_neighbors = self.configDB.get_table("DEVICE_NEIGHBOR")
        cable_length = self.configDB.get_table("CABLE_LENGTH")
        port_table = self.configDB.get_table("PORT")
        edgezone_aggregator_devs = []
        edgezone_aggregator_intfs = []
        EDGEZONE_AGG_CABLE_LENGTH = "40m"
        for k, v in device_neighbor_metadata.items():
            if v.get("type") == "EdgeZoneAggregator":
                    edgezone_aggregator_devs.append(k)

        if len(edgezone_aggregator_devs) == 0:
            return

        for intf, intf_info in device_neighbors.items():
            if intf_info.get("name") in edgezone_aggregator_devs:
                edgezone_aggregator_intfs.append(intf)

        cable_length_table = self.configDB.get_entry("CABLE_LENGTH", "AZURE")
        first_cable_intf = next(iter(cable_length_table))
        first_cable_length = cable_length_table[first_cable_intf]
        index = 0

        for intf, length in cable_length_table.items():
            index += 1
            if first_cable_length != length:
                break
            elif index == len(cable_length_table):
                # All cable lengths are the same, nothing to modify
                return

        for intf, length in cable_length_table.items():
            if intf in edgezone_aggregator_intfs:
                # Set new cable length values
                self.configDB.set(self.configDB.CONFIG_DB, "CABLE_LENGTH|AZURE", intf, EDGEZONE_AGG_CABLE_LENGTH)

    def migrate_config_db_flex_counter_delay_status(self):
        """
        Migrate "FLEX_COUNTER_TABLE|*": { "value": { "FLEX_COUNTER_DELAY_STATUS": "false" } }
        Set FLEX_COUNTER_DELAY_STATUS true in case of fast-reboot
        """

        flex_counter_objects = self.configDB.get_keys('FLEX_COUNTER_TABLE')
        for obj in flex_counter_objects:
            flex_counter = self.configDB.get_entry('FLEX_COUNTER_TABLE', obj)
            delay_status = flex_counter.get('FLEX_COUNTER_DELAY_STATUS')
            if delay_status is None or delay_status == 'false':
                flex_counter['FLEX_COUNTER_DELAY_STATUS'] = 'true'
                self.configDB.mod_entry('FLEX_COUNTER_TABLE', obj, flex_counter)

    def migrate_flex_counter_delay_status_removal(self):
        """
        Remove FLEX_COUNTER_DELAY_STATUS field.
        """

        flex_counter_objects = self.configDB.get_keys('FLEX_COUNTER_TABLE')
        for obj in flex_counter_objects:
            flex_counter = self.configDB.get_entry('FLEX_COUNTER_TABLE', obj)
            flex_counter.pop('FLEX_COUNTER_DELAY_STATUS', None)
            self.configDB.set_entry('FLEX_COUNTER_TABLE', obj, flex_counter)


    def migrate_sflow_table(self):
        """
        Migrate "SFLOW_TABLE" and "SFLOW_SESSION_TABLE" to update default sample_direction
        """

        sflow_tbl = self.configDB.get_table('SFLOW')
        for k, v in sflow_tbl.items():
            if 'sample_direction' not in v:
                v['sample_direction'] = 'rx'
                self.configDB.set_entry('SFLOW', k, v)

        sflow_sess_tbl = self.configDB.get_table('SFLOW_SESSION')
        for k, v in sflow_sess_tbl.items():
            if 'sample_direction' not in v:
                v['sample_direction'] = 'rx'
                self.configDB.set_entry('SFLOW_SESSION', k, v)

        sflow_table = self.appDB.get_table("SFLOW_TABLE")
        for key, value in sflow_table.items():
            if 'sample_direction' not in value:
                sflow_key = "SFLOW_TABLE:{}".format(key)
                self.appDB.set(self.appDB.APPL_DB, sflow_key, 'sample_direction','rx')

        sflow_sess_table = self.appDB.get_table("SFLOW_SESSION_TABLE")
        for key, value in sflow_sess_table.items():
            if 'sample_direction' not in value:
                sflow_key = "SFLOW_SESSION_TABLE:{}".format(key)
                self.appDB.set(self.appDB.APPL_DB, sflow_key, 'sample_direction','rx')

    def migrate_tacplus(self):
        if not self.config_src_data or 'TACPLUS' not in self.config_src_data:
            return

        tacplus_new = self.config_src_data['TACPLUS']
        log.log_notice('Migrate TACPLUS configuration')

        global_old = self.configDB.get_entry('TACPLUS', 'global')
        if not global_old:
            global_new = tacplus_new.get("global")
            self.configDB.set_entry("TACPLUS", "global", global_new)
            log.log_info('Migrate TACPLUS global: {}'.format(global_new))

    def migrate_aaa(self):
        if not self.config_src_data or 'AAA' not in self.config_src_data:
            return

        aaa_new = self.config_src_data['AAA']
        log.log_notice('Migrate AAA configuration')

        authentication = self.configDB.get_entry('AAA', 'authentication')
        if not authentication:
            authentication_new = aaa_new.get("authentication")
            self.configDB.set_entry("AAA", "authentication", authentication_new)
            log.log_info('Migrate AAA authentication: {}'.format(authentication_new))

        # setup per-command accounting
        accounting = self.configDB.get_entry('AAA', 'accounting')
        if not accounting:
            accounting_new = aaa_new.get("accounting")
            self.configDB.set_entry("AAA", "accounting", accounting_new)
            log.log_info('Migrate AAA accounting: {}'.format(accounting_new))

        # setup per-command authorization
        tacplus_config = self.configDB.get_entry('TACPLUS', 'global')
        if 'passkey' in tacplus_config and '' != tacplus_config.get('passkey'):
            authorization = self.configDB.get_entry('AAA', 'authorization')
            if not authorization:
                authorization_new = aaa_new.get("authorization")
                self.configDB.set_entry("AAA", "authorization", authorization_new)
                log.log_info('Migrate AAA authorization: {}'.format(authorization_new))
        else:
            # If no passkey, setup per-command authorization will block remote user command
            log.log_info('TACACS passkey does not exist, disable per-command authorization.')
            authorization_key = "AAA|authorization"
            keys = self.configDB.keys(self.configDB.CONFIG_DB, authorization_key)
            if keys:
                self.configDB.delete(self.configDB.CONFIG_DB, authorization_key)

    def migrate_dhcp_servers_to_dhcpv4_relay(self):
        try:
            vlan_table = self.configDB.get_table("VLAN")
        except Exception as e:
            log.log_error(f"Failed to read VLAN table: {str(e)}")
            return

        for vlan_key, vlan_data in vlan_table.items():
            if "dhcp_servers" not in vlan_data:
                continue
            try:
                dhcp_servers = vlan_data.get("dhcp_servers")
                relay_data = self.configDB.get_entry("DHCPV4_RELAY", vlan_key) or {}
                if "dhcpv4_servers" not in relay_data:
                    relay_data["dhcpv4_servers"] = dhcp_servers
                    self.configDB.set_entry("DHCPV4_RELAY", vlan_key, relay_data)
                    migrated_entry = self.configDB.get_entry("DHCPV4_RELAY", vlan_key)
                    if migrated_entry.get("dhcpv4_servers") == dhcp_servers:
                        log.log_notice(f"Migrated DHCP servers for {vlan_key} to DHCPV4_RELAY table")
                    else:
                        log.log_error(f"Verification failed for {vlan_key}: Migration did not persist correctly")
                        continue
                else:
                    log.log_notice(f"Skipping migration for {vlan_key}: dhcpv4_servers already present in DHCPV4_RELAY")
                updated_vlan_data = vlan_data.copy()
                del updated_vlan_data["dhcp_servers"]
                self.configDB.set_entry("VLAN", vlan_key, updated_vlan_data)

                log.log_notice(f"Migrated DHCP servers for {vlan_key} to DHCPV4_RELAY table")

            except Exception as e:
                log.log_error(f"Failed to migrate DHCP servers for {vlan_key}: {str(e)}")

    def migrate_ipinip_tunnel_ecn_mode_mellanox(self):
        """
        Migrate IPINIP_TUNNEL ecn mode to copy_from_outer.

        Prior to 202511, on Mellanox platform, the ecn mode of IPINIP tunnel was set to standard.
        """

        table_name = 'TUNNEL_DECAP_TABLE'
        keys_to_migrate = [
            'IPINIP_SUBNET',
            'IPINIP_TUNNEL',
            'IPINIP_SUBNET_V6',
            'IPINIP_V6_TUNNEL'
        ]

        for k, v in self.appDB.get_table(table_name).items():
            if k in keys_to_migrate:
                log.log_info(f"Migrating APPL_DB {k}, ecn mode: {v.get('ecn_mode')} -> copy_from_outer")
                v['ecn_mode'] = 'copy_from_outer'
                self.appDB.set_entry(table_name, k, v)

        state_db_keys = self.stateDB.keys(self.stateDB.STATE_DB, f"{table_name}|*")
        if not state_db_keys:
            return
        for key in keys_to_migrate:
            state_db_key = f"{table_name}|{key}"
            if state_db_key in state_db_keys:
                ecn_mode = self.stateDB.get(self.stateDB.STATE_DB, state_db_key, 'ecn_mode')
                log.log_info(f"Migrating STATE_DB {state_db_key}, ecn mode: {ecn_mode} -> copy_from_outer")
                self.stateDB.set(self.stateDB.STATE_DB, state_db_key, 'ecn_mode', 'copy_from_outer')

<<<<<<< HEAD
=======
    def config_file_path(self, suffix=''):
        """The saved config file for this migrator's namespace."""
        if not self.namespace:
            return CONFIG_DB_FILE + suffix
        asic_id = self.namespace[len(NAMESPACE_PREFIX):]
        root, ext = os.path.splitext(CONFIG_DB_FILE)
        return '{}{}{}{}'.format(root, asic_id, ext, suffix)

    def read_config_file(self, path):
        """Load a ConfigDB-shaped file, unwrapping the host scope if present."""
        if not os.path.isfile(path):
            return {}
        try:
            with open(path) as f:
                config = json.load(f)
        except Exception as e:
            log.log_error('Failed to read {}: {}'.format(path, str(e)))
            return {}
        if not isinstance(config, dict):
            return {}
        # Multi-asic files are keyed by scope; a namespaced migrator was already
        # handed its own file, so only the host scope needs unwrapping.
        if not self.namespace and HOST_NAMESPACE in config:
            host = config.get(HOST_NAMESPACE)
            return host if isinstance(host, dict) else {}
        return config

    def quarantine_config(self):
        """
        Load the configuration 'config reload' dropped because this image's
        YANG models reject it, for this migrator's namespace. Returns an empty dict when
        there is none, which is the normal case.
        """
        return self.read_config_file(
            self.config_file_path(CONFIG_DB_QUARANTINE_SUFFIX))

    def saved_config(self):
        """
        The config file on disk, which is where a value somebody chose lives.

        CONFIG_DB is no substitute: 'config reload' loads this image's init_cfg
        into it before db_migrator runs, so an entry there may be nothing more
        than the image default.
        """
        return self.read_config_file(self.config_file_path())

    def migrate_remove_switchport_mode(self):
        """
        Drop the mode field from PORT and PORTCHANNEL rows. Nothing reads it: the
        switchport mode is derived from VLAN membership.
        """
        for table in ("PORT", "PORTCHANNEL"):
            try:
                entries = self.configDB.get_table(table)
            except Exception as e:
                log.log_error(f"Failed to read {table} table: {str(e)}")
                continue

            for name, data in entries.items():
                if "mode" not in data:
                    continue
                mode = data["mode"]
                updated = {field: value for field, value in data.items() if field != "mode"}
                try:
                    self.configDB.set_entry(table, name, updated)
                    log.log_notice(f"Removed mode {mode} from {table} {name}")
                except Exception as e:
                    log.log_error(f"Failed to remove mode from {table} {name}: {str(e)}")

    def migrate_switch_trimming_fixed_size(self):
        """
        Drop size from SWITCH_TRIMMING|GLOBAL on platforms whose packet trim size
        is fixed (trimming_capabilities.trim_size_fixed in feature_capabilities.json).
        The platform model marks the field not-supported there, so a saved size
        fails every validation on the switch; the ASIC keeps its fixed size.
        """
        entry = self.configDB.get_entry("SWITCH_TRIMMING", "GLOBAL")
        if "size" not in entry:
            return

        try:
            path = os.path.join(device_info.get_path_to_platform_dir(), "feature_capabilities.json")
            with open(path) as f:
                fixed = json.load(f).get("trimming_capabilities", {}).get("trim_size_fixed")
        except Exception as e:
            log.log_info(f"No fixed packet trim size for this platform: {str(e)}")
            return
        if fixed is None:
            return

        size = entry["size"]
        updated = {field: value for field, value in entry.items() if field != "size"}
        try:
            # A row left without fields is removed: the ASIC defaults apply, as for an absent row
            self.configDB.set_entry("SWITCH_TRIMMING", "GLOBAL", updated or None)
            log.log_notice(f"Removed size {size} from SWITCH_TRIMMING|GLOBAL: "
                           f"the packet trim size is fixed at {fixed} bytes on this platform")
        except Exception as e:
            log.log_error(f"Failed to remove size from SWITCH_TRIMMING|GLOBAL: {str(e)}")

    def _platform_binds_dscp_to_tc_map_per_port(self):
        """
        Whether this platform binds the DSCP to TC map per interface
        (qos_capabilities.dscp_to_tc_map_requires_port_binding in
        feature_capabilities.json). Cheap, so it runs before the models are loaded.
        """
        try:
            path = os.path.join(device_info.get_path_to_platform_dir(), "feature_capabilities.json")
            with open(path) as f:
                requires = json.load(f).get("qos_capabilities", {}).get("dscp_to_tc_map_requires_port_binding")
        except Exception as e:
            log.log_info(f"No per-port DSCP to TC map binding for this platform: {str(e)}")
            return False
        return bool(requires)

    def _saved_file_has_global_dscp_to_tc_map(self):
        """
        Whether the saved /etc/sonic/config_db.json carries the field. Peeked before
        the models are loaded: an upgraded switch has a clean CONFIG_DB and a stale
        saved file, so the CONFIG_DB entry alone cannot say whether there is work to
        do. One scope only, as in _add_system_ports_to_config_file.
        """
        if self.namespace:
            return False
        try:
            with open(CONFIG_DB_FILE) as f:
                entry = json.load(f).get(PORT_QOS_MAP_TABLE, {}).get(GLOBAL_KEY, {})
        except Exception:
            return False
        return isinstance(entry, dict) and DSCP_TO_TC_MAP_FIELD in entry

    def _drop_global_dscp_to_tc_map_from_saved_file(self):
        """
        Drop the field from the saved /etc/sonic/config_db.json, through a temp file
        as 'config reload' writes the same file: this runs during config-setup boot,
        where a write cut short by a full disk would truncate the live configuration.
        """
        try:
            with open(CONFIG_DB_FILE) as f:
                file_cfg = json.load(f)
        except Exception as e:
            log.log_error("Failed to read {}: {}".format(CONFIG_DB_FILE, str(e)))
            return

        kept, removed, reasons = drop_global_dscp_to_tc_map(file_cfg)
        if not removed:
            return
        if not _write_config_db_file(kept):
            return
        for reason in reasons:
            log.log_notice("{}: {}".format(CONFIG_DB_FILE, reason))

    def migrate_port_qos_map_global_unsupported(self):
        """
        Drop dscp_to_tc_map from PORT_QOS_MAP|global when this image's models refuse a
        switch-level binding (see models_refuse_global_dscp_to_tc_map): a saved one
        fails every validation of the config, which blocks every GCU patch on the
        switch and aborts every nhcli commit. The entry is removed when the field was
        all it held.

        Both stores are repaired. A row dropped only from CONFIG_DB survives in the
        saved file, which nhcli seeds its candidate from, and the repair in config
        reload is not reached by a boot that never reloads that file.
        """
        if not self._platform_binds_dscp_to_tc_map_per_port():
            return
        entry = self.configDB.get_entry(PORT_QOS_MAP_TABLE, GLOBAL_KEY)
        in_config_db = DSCP_TO_TC_MAP_FIELD in entry
        in_saved_file = self._saved_file_has_global_dscp_to_tc_map()
        # The models are loaded only when a store carries the field
        if not in_config_db and not in_saved_file:
            return
        if not self.models_refuse_global_dscp_to_tc_map():
            return

        if in_config_db:
            kept, removed, _ = drop_global_dscp_to_tc_map({PORT_QOS_MAP_TABLE: {GLOBAL_KEY: entry}})
            name = removed[PORT_QOS_MAP_TABLE][GLOBAL_KEY][DSCP_TO_TC_MAP_FIELD]
            try:
                self.configDB.set_entry(PORT_QOS_MAP_TABLE, GLOBAL_KEY,
                                        kept.get(PORT_QOS_MAP_TABLE, {}).get(GLOBAL_KEY))
                log.log_notice(f"Dropped {DSCP_TO_TC_MAP_FIELD} {name} from {PORT_QOS_MAP_TABLE}|{GLOBAL_KEY}: "
                               "this platform binds the map per interface")
            except Exception as e:
                log.log_error(f"Failed to drop {DSCP_TO_TC_MAP_FIELD} from "
                              f"{PORT_QOS_MAP_TABLE}|{GLOBAL_KEY}: {str(e)}")

        if in_saved_file:
            self._drop_global_dscp_to_tc_map_from_saved_file()

    def migrate_pfc_asym_unsupported(self):
        """
        Set PORT pfc_asym "on" back to "off". Asymmetric PFC is unsupported and
        sonic-port.yang accepts only "off", so a saved "on" fails every validation
        of the config, which blocks every GCU patch on the switch.
        """
        for port, entry in self.configDB.get_table("PORT").items():
            if entry.get("pfc_asym") != "on":
                continue
            try:
                self.configDB.mod_entry("PORT", port, {"pfc_asym": "off"})
                log.log_notice(f"Set pfc_asym to off on {port}: asymmetric PFC is not supported")
            except Exception as e:
                log.log_error(f"Failed to set pfc_asym to off on {port}: {str(e)}")

    def migrate_headroom_type_outside_dynamic_model(self):
        """
        Drop a BUFFER_PROFILE headroom_type other than "static" when the buffer
        model is not dynamic (see drop_headroom_type_outside_dynamic_model):
        sonic-buffer-profile.yang refuses headroom_type dynamic there, so a saved
        one would fail every validation of the config, which blocks every GCU
        patch on the switch. An entry left without fields is removed.
        """
        config = {'DEVICE_METADATA': {'localhost': self.configDB.get_entry('DEVICE_METADATA', 'localhost')},
                  BUFFER_PROFILE_TABLE: self.configDB.get_table(BUFFER_PROFILE_TABLE)}
        kept, removed, _ = drop_headroom_type_outside_dynamic_model(config)
        for name, dropped in sorted(removed.get(BUFFER_PROFILE_TABLE, {}).items()):
            try:
                self.configDB.set_entry(BUFFER_PROFILE_TABLE, name, kept[BUFFER_PROFILE_TABLE].get(name))
                log.log_notice(f"Dropped headroom_type {dropped['headroom_type']} from {BUFFER_PROFILE_TABLE}|{name}: "
                               "only the dynamic buffer model calculates headroom")
            except Exception as e:
                log.log_error(f"Failed to drop headroom_type from {BUFFER_PROFILE_TABLE}|{name}: {str(e)}")

    def migrate_empty_bgp_auth_password(self):
        """
        Drop an empty auth_password from BGP_NEIGHBOR and BGP_PEER_GROUP when
        this image's models refuse it (see tables_refusing_empty_bgp_auth_password):
        a saved empty one would then fail every validation of the config, which
        blocks every GCU patch on the switch. An entry left without fields is removed.
        """
        empty = [(table, key, entry) for table in BGP_AUTH_PASSWORD_TABLES
                 for key, entry in self.configDB.get_table(table).items() if entry.get("auth_password") == ""]
        if not empty:
            return
        sy = self.load_yang_models()
        tables = tables_refusing_empty_bgp_auth_password(sy) if sy is not None else []
        for table, key, entry in empty:
            if table not in tables:
                continue
            name = "|".join(key) if isinstance(key, tuple) else key
            try:
                self.configDB.set_entry(table, key, {f: v for f, v in entry.items() if f != "auth_password"} or None)
                log.log_notice(f"Dropped the empty auth_password from {table}|{name}")
            except Exception as e:
                log.log_error(f"Failed to drop the empty auth_password from {table}|{name}: {str(e)}")

    def migrate_malformed_prefix_masklength_range(self):
        """
        Drop each PREFIX row whose masklength_range this image's models refuse
        (see models_refuse_malformed_masklength_range): a saved one would then
        fail every validation of the config, which blocks every GCU patch on the
        switch. The range is part of the row's key, so no corrected row can take
        its place, and FRR never held the entry.
        """
        refused = [(key, reason) for key in self.configDB.get_table(PREFIX_TABLE)
                   for reason in [prefix_row_refusal(key)] if reason]
        if not refused:
            return
        sy = self.load_yang_models()
        if sy is None or not models_refuse_malformed_masklength_range(sy):
            return
        for key, reason in refused:
            name = "|".join(key)
            try:
                self.configDB.set_entry(PREFIX_TABLE, key, None)
                log.log_notice(f"Dropped {PREFIX_TABLE}|{name}: its masklength_range {reason}")
            except Exception as e:
                log.log_error(f"Failed to drop {PREFIX_TABLE}|{name}: {str(e)}")

    def migrate_prefix_low_bound_below_prefix_length(self):
        """
        Move each PREFIX row whose masklength_range low bound is below the
        prefix length to the key with that bound raised, or drop it where that
        key is taken (see plan_prefix_low_bound_raises), when this image's
        models refuse the lower bound (see
        models_refuse_low_bound_below_prefix_length): a saved one would then
        fail every validation of the config. The raised row matches the same
        prefixes, and frrcfgd renders both as the same le. The old row goes
        before the new one is written, so a running frrcfgd removes the entry
        and then adds it back, rather than removing it last.
        """
        table = self.configDB.get_table(PREFIX_TABLE)
        plan = plan_prefix_low_bound_raises(table)
        if not plan:
            return
        sy = self.load_yang_models()
        if sy is None or not models_refuse_low_bound_below_prefix_length(sy):
            return
        for repair in plan:
            key = repair.key
            try:
                self.configDB.set_entry(PREFIX_TABLE, key, None)
                if repair.raised_key is not None:
                    self.configDB.set_entry(PREFIX_TABLE, repair.raised_key, repair.raised_entry)
                    log.log_notice(repair.reason)
                else:
                    log_drop = log.log_warning if repair.conflicts else log.log_notice
                    log_drop("{}; its fields were {}".format(repair.reason, table[key]))
            except Exception as e:
                log.log_error("Failed to move {}|{}: {}; its fields were {}".format(
                    PREFIX_TABLE, '|'.join(key), e, table[key]))

    def migrate_bmp_collector_refusals(self):
        """
        Drop each BMP_TARGET_COLLECTOR row with port 0 and lower a min-retry
        above max-retry to max-retry, each only when this image's models refuse
        it (see models_refuse_bmp_collector_port_zero and
        models_refuse_bmp_collector_retry_inversion): a saved one would then
        fail every validation of the config, which blocks every GCU patch on
        the switch. bgpd never held a port 0 collector and already waited
        max-retry between attempts, so neither repair changes what it does.
        """
        try:
            collectors = {BMP_TARGET_COLLECTOR: self.configDB.get_table(BMP_TARGET_COLLECTOR)}
        except Exception as e:
            log.log_error(f"Failed to read {BMP_TARGET_COLLECTOR} table: {str(e)}")
            return
        if not repair_bmp_collectors(collectors, True, True)[2]:
            return
        sy = self.load_yang_models()
        if sy is None:
            return
        kept, removed, reasons = repair_bmp_collectors(collectors, models_refuse_bmp_collector_port_zero(sy),
                                                       models_refuse_bmp_collector_retry_inversion(sy))
        for key, reason in zip(removed.get(BMP_TARGET_COLLECTOR, {}), reasons):
            try:
                if key in kept[BMP_TARGET_COLLECTOR]:
                    self.configDB.mod_entry(BMP_TARGET_COLLECTOR, key,
                                            {'min-retry': kept[BMP_TARGET_COLLECTOR][key]['min-retry']})
                else:
                    self.configDB.set_entry(BMP_TARGET_COLLECTOR, key, None)
                log.log_notice(reason)
            except Exception as e:
                log.log_error(f"Failed to repair {BMP_TARGET_COLLECTOR}|{'|'.join(key)}: {str(e)}")

    def migrate_hw_sflow_collectors(self):
        """
        Set SFLOW|global hardware_accelerated back to "disable" when more than
        one SFLOW_COLLECTOR is in the default VRF, or one is outside the
        default VRF, and this image's models refuse that (see
        models_limit_hw_sflow_collectors and
        models_limit_hw_sflow_collector_vrf), as 'config reload' does for the
        saved file. This covers a warm upgrade, which loads CONFIG_DB as it
        was; the config would otherwise fail every validation, which blocks
        every GCU patch on the switch.
        """
        config = {SFLOW_TABLE: self.configDB.get_table(SFLOW_TABLE),
                  SFLOW_COLLECTOR_TABLE: self.configDB.get_table(SFLOW_COLLECTOR_TABLE)}
        broken = []
        for turn_off, models_refuse in ((turn_off_hw_sflow_over_collectors, models_limit_hw_sflow_collectors),
                                        (turn_off_hw_sflow_over_collector_vrf, models_limit_hw_sflow_collector_vrf)):
            _, removed, reasons = turn_off(config)
            if removed:
                broken.append((reasons, models_refuse))
        if not broken:
            return
        sy = self.load_yang_models()
        if sy is None:
            return
        reasons = next((reasons for reasons, models_refuse in broken if models_refuse(sy)), None)
        if reasons is None:
            return
        try:
            self.configDB.mod_entry(SFLOW_TABLE, SFLOW_GLOBAL_KEY, {'hardware_accelerated': 'disable'})
            log.log_notice(reasons[0])
        except Exception as e:
            log.log_error(f"Failed to set SFLOW|global hardware_accelerated to disable: {str(e)}")

    def migrate_legacy_static_routes(self):
        """
        Move the nexthops of each STATIC_ROUTE row that still holds them in
        comma-separated lists to STATIC_ROUTE_NEXTHOP, as 'config reload' does
        for the saved file; this covers a warm upgrade, which loads CONFIG_DB
        as it was. split_legacy_static_routes decides each row.
        """
        config = {}
        for table in (STATIC_ROUTE_TABLE, STATIC_ROUTE_NEXTHOP_TABLE):
            try:
                rows = self.configDB.get_table(table)
            except Exception as e:
                log.log_error(f"Failed to read {table} table: {str(e)}")
                return
            config[table] = {'|'.join(key) if isinstance(key, tuple) else key: row for key, row in rows.items()}

        kept, removed, reasons = split_legacy_static_routes(config)
        added = {}
        for key, row in kept.get(STATIC_ROUTE_NEXTHOP_TABLE, {}).items():
            if key not in config[STATIC_ROUTE_NEXTHOP_TABLE]:
                added.setdefault(key.rsplit('|', 2)[0], []).append((key, row))
        for route in removed.get(STATIC_ROUTE_TABLE, {}):
            try:
                for key, row in added.get(route, []):
                    self.configDB.set_entry(STATIC_ROUTE_NEXTHOP_TABLE, key, row)
                entry = kept[STATIC_ROUTE_TABLE].get(route)
                self.configDB.set_entry(STATIC_ROUTE_TABLE, route,
                                        None if entry is None else entry or {"NULL": "NULL"})
            except Exception as e:
                log.log_error(f"Failed to convert {STATIC_ROUTE_TABLE}|{route}: {str(e)}")
                # A nexthop row left behind would make the next run drop the old fields.
                for key, _ in added.get(route, []):
                    try:
                        self.configDB.set_entry(STATIC_ROUTE_NEXTHOP_TABLE, key, None)
                    except Exception as undo_error:
                        log.log_error(f"Failed to remove {STATIC_ROUTE_NEXTHOP_TABLE}|{key}: {str(undo_error)}")
        for reason in reasons:
            log.log_warning(reason)

    def migrate_dangling_interface_references(self):
        """
        Repair each reference to an interface that this image's models refuse
        because the row it names does not exist (see INTERFACE_REFERENCES and
        plan_dangling_interface_repairs): the row, the field or the leaf-list
        element goes, a row keyed off a dropped row (BGP_NEIGHBOR_AF under its
        BGP_NEIGHBOR) goes with it, and so does a STATIC_ROUTE left without a
        nexthop.
        Breakouts on older images left such references behind, and one of them
        fails every validation of the config, which blocks every GCU patch on
        the switch.
        """
        config = {}

        def read(tables):
            for table in tables:
                if table in config:
                    continue
                try:
                    config[table] = self.configDB.get_table(table)
                except Exception as e:
                    log.log_error(f"Failed to read {table} table: {str(e)}")
                    return False
            return True

        if not read(REFERENCE_TABLES + KNOWN_TARGETS) or not may_dangle(config):
            return
        sy = self.load_yang_models()
        if sy is None:
            return
        try:
            rules = interface_reference_rules(sy)
        except Exception as e:
            # A boot step: a model this code cannot read must not stop the migrations after it.
            log.log_error(f"Could not derive interface reference rules from the YANG models: {str(e)}. "
                          "References left unchanged")
            return
        targets = target_tables(rules)
        if not read(targets + [STATIC_ROUTE_TABLE]):
            return
        if targets and not any(config[table] for table in targets):
            # A switch always has ports, and an empty read is a broken database,
            # not a reason to drop every reference.
            log.log_warning(f"No rows in any of {', '.join(targets)}, so the interface references are left alone")
            return
        if any(ports_missing(config, rule) for rule in rules.values()):
            # plan_dangling_interface_repairs skips each spec that targets PORT.
            log.log_warning("No rows in PORT, so the references that may name a port are left alone")

        dropped_nexthops = []
        written = set()
        unwritable = set()
        replan = True
        while replan:
            # A row whose repair cannot be written stays, so the plan is made
            # again keeping it, and the rows under it (BGP_NEIGHBOR_AF under
            # its BGP_NEIGHBOR) stay too.
            replan = False
            for repair in plan_dangling_interface_repairs(config, rules, unwritable):
                row = (repair.table, repair.key)
                if row in written:
                    continue
                name = "|".join(repair.key) if isinstance(repair.key, tuple) else repair.key
                try:
                    if repair.entry is None:
                        self.configDB.set_entry(repair.table, repair.key, None)
                    else:
                        self.configDB.set_entry(repair.table, repair.key, repair.entry or {"NULL": "NULL"})
                except Exception as e:
                    log.log_error(f"Failed to repair {repair.table}|{name}: {str(e)}")
                    unwritable.add(row)
                    replan = True
                    break
                written.add(row)
                for reason in repair.reasons:
                    log.log_warning(reason)
                if repair.table == STATIC_ROUTE_NEXTHOP_TABLE and repair.entry is None:
                    dropped_nexthops.append(repair.key)

        left = {
            STATIC_ROUTE_TABLE: config[STATIC_ROUTE_TABLE],
            STATIC_ROUTE_NEXTHOP_TABLE: {key: entry for key, entry in config[STATIC_ROUTE_NEXTHOP_TABLE].items()
                                         if key not in dropped_nexthops},
        }
        for route in orphaned_static_routes(left, dropped_nexthops):
            name = "|".join(route) if isinstance(route, tuple) else route
            try:
                self.configDB.set_entry(STATIC_ROUTE_TABLE, route, None)
                log.log_warning(orphaned_route_reason(route))
            except Exception as e:
                log.log_error(f"Failed to remove {STATIC_ROUTE_TABLE}|{name}: {str(e)}")

    def migrate_snmp_vrf_conflicts(self):
        """
        Repair or drop each SNMP agent and trap row this image's models refuse
        for its VRF, or for an empty port beside a port-161 row on the same
        address (see models_refuse_snmp_vrf_conflicts), as 'config reload'
        does for the saved file: a saved one would fail every validation of
        the config, which blocks every GCU patch on the switch. This covers a
        warm upgrade, which loads CONFIG_DB as it was, and any reload on a
        branch that has no such split. plan_snmp_vrf_repairs decides each row,
        and each repair is logged once its writes succeed.
        """
        tables = {}
        for table in (SNMP_AGENT_TABLE, SNMP_TRAP_TABLE, 'VRF', 'MGMT_VRF_CONFIG'):
            try:
                tables[table] = self.configDB.get_table(table)
            except Exception as e:
                log.log_error(f"Failed to read {table} table: {str(e)}")
                return

        repairs = plan_snmp_vrf_repairs(tables)
        if not repairs:
            return
        sy = self.load_yang_models()
        if sy is None or not models_refuse_snmp_vrf_conflicts(sy):
            return
        for repair in repairs:
            name = "|".join(repair.key) if isinstance(repair.key, tuple) else repair.key
            try:
                # The new row first, so a failed delete leaves the row twice rather than not at all.
                if repair.new_key is not None:
                    self.configDB.set_entry(repair.table, repair.new_key, repair.new_entry)
                if repair.new_key != repair.key:
                    self.configDB.set_entry(repair.table, repair.key, None)
            except Exception as e:
                log.log_error(f"Failed to update {repair.table}|{name}: {str(e)}")
                continue
            if repair.new_key is None:
                # A trap's Community is a credential, so it stays out of the log.
                fields = {f: v for f, v in tables[repair.table][repair.key].items() if f != 'Community'}
                log.log_notice(f"Removed {repair.table}|{name} {fields}")
            log.log_notice(repair.reason)

    def migrate_banner_login_default(self):
        """
        Give an upgraded switch the default login banner a fresh install gets.

        init_cfg seeds BANNER_MESSAGE|global login with "Debian GNU/Linux <N>"
        and 'config save' writes it out, so after an upgrade the saved banner
        names the old image's release. A login that is exactly that text, for
        any N, is taken as the old image's default and gets this image's
        init_cfg login; any other text was written by somebody and is kept.
        """
        login = self.configDB.get_entry("BANNER_MESSAGE", "global").get("login")
        if login is None or not DEFAULT_BANNER_LOGIN.fullmatch(login):
            return
        default = self.read_config_file(INIT_CFG_FILE).get("BANNER_MESSAGE", {}).get("global", {}).get("login")
        if default is None:
            log.log_warning(f"No BANNER_MESSAGE|global login in {INIT_CFG_FILE}, keeping the login banner")
            return
        # An init_cfg with other text would put that text over a banner somebody may have chosen
        if login == default or not DEFAULT_BANNER_LOGIN.fullmatch(default):
            return
        try:
            self.configDB.mod_entry("BANNER_MESSAGE", "global", {"login": default})
            log.log_notice(f"Set the default login banner from '{login}' to '{default}'")
        except Exception as e:
            log.log_error(f"Failed to set the default login banner to '{default}': {str(e)}")

    def migrate_crm_ipmc_free_threshold(self):
        """
        Give an upgraded switch the free CRM ipmc_entry threshold a fresh install gets.

        On a platform whose init_cfg defaults ipmc_entry to free, the used count
        stays 0 while the multicast group table fills, so a percentage threshold
        never alarms. 'config save' writes out the old percentage 70/85, which
        overrides init_cfg after an upgrade. Only exactly that default is
        replaced; any other threshold was set by somebody and is kept.
        """
        saved = self.configDB.get_entry("CRM", "Config")
        if {field: str(saved.get(field)).lower() for field in STOCK_CRM_IPMC_THRESHOLD} != STOCK_CRM_IPMC_THRESHOLD:
            return
        init_crm = self.read_config_file(INIT_CFG_FILE).get("CRM", {}).get("Config", {})
        default = {field: init_crm[field] for field in STOCK_CRM_IPMC_THRESHOLD if field in init_crm}
        if len(default) != len(STOCK_CRM_IPMC_THRESHOLD) or default['ipmc_entry_threshold_type'] != 'free':
            return
        try:
            self.configDB.mod_entry("CRM", "Config", default)
            log.log_notice(f"Set the default CRM ipmc_entry threshold from percentage 70/85 to {default}")
        except Exception as e:
            log.log_error(f"Failed to set the default CRM ipmc_entry threshold to {default}: {str(e)}")

    def migrate_ctrlplane_acl_duplicate_priority(self):
        """
        Give the rules of a CTRLPLANE ACL table that share a PRIORITY one each,
        moving the rules after them to keep the table's order, as 'config
        reload' does for the saved file; this covers a warm upgrade, which loads
        CONFIG_DB as it was. It acts only when this image's models refuse the
        shared PRIORITY (see models_refuse_duplicate_ctrlplane_priority): a saved
        one would then fail every validation of the config, which blocks every
        GCU patch on the switch. renumber_duplicate_ctrlplane_priorities decides
        the new values. Only PRIORITY is written, in an order that never makes
        two rules share a PRIORITY that did not share one before. It stops at
        the first write that fails, which leaves CONFIG_DB as a run cut off at
        that point would; the next run finishes the repair. Each change written
        is logged, and so is a table left unchanged because it has more rules
        than the range has values; no file is written.
        """
        config = {}
        for table in (ACL_TABLE, ACL_RULE):
            try:
                config[table] = self.configDB.get_table(table)
            except Exception as e:
                log.log_error(f"Failed to read {table} table: {str(e)}")
                return

        try:
            kept, removed, reasons = renumber_duplicate_ctrlplane_priorities(config)
            if not reasons:
                return
            sy = self.load_yang_models()
            if sy is None or not models_refuse_duplicate_ctrlplane_priority(sy):
                return

            def write_order(key):
                # A move down is written after the rule below it has moved down, and a move up after the rule above it
                # has moved up, so stopping after any write leaves no new shared PRIORITY.
                new = int(kept[ACL_RULE][key]['PRIORITY'])
                return (0, new) if new < rule_priority(removed[ACL_RULE][key]) else (1, -new)
            writes = sorted(removed.get(ACL_RULE, {}), key=write_order)
        except Exception as e:
            log.log_error(f"Failed to check {ACL_RULE} for CTRLPLANE rules that share a PRIORITY: {str(e)}")
            return
        done = 0
        for key in writes:
            try:
                self.configDB.mod_entry(ACL_RULE, key, {'PRIORITY': kept[ACL_RULE][key]['PRIORITY']})
            except Exception as e:
                # Writing on would move the rule after this one onto the value this rule still has. Stopping here
                # leaves a state that the next run repairs as an uninterrupted run would have.
                name = '|'.join(key) if isinstance(key, tuple) else key
                log.log_error(f"Failed to update {ACL_RULE}|{name}: {str(e)}. The remaining "
                              f"{len(writes) - done} change(s) are left for the next run")
                break
            done += 1
        left = set(writes[done:])
        for key, reason in reasons:
            if key not in left:
                log.log_warning(reason)

    def migrate_router_interface_vlan_conflicts(self):
        """
        Drop one side of each port or PortChannel that is both a VLAN member and
        a router interface, which the models reject but older images could
        save. find_router_interface_vlan_conflicts decides which side goes.

        This covers what reached CONFIG_DB without the split in 'config reload':
        a warm upgrade, which loads CONFIG_DB as it was, and any reload on a
        branch that has no such split. The saved config file is left alone: it
        still holds what was dropped until the next save.
        """
        tables = {}
        for table in ('VLAN_MEMBER', 'INTERFACE', 'PORTCHANNEL_INTERFACE'):
            try:
                tables[table] = self.configDB.get_table(table)
            except Exception as e:
                log.log_error(f"Failed to read {table} table: {str(e)}")
                return

        for table, keys in find_router_interface_vlan_conflicts(tables).items():
            for key in keys:
                name = '|'.join(key) if isinstance(key, tuple) else key
                try:
                    self.configDB.set_entry(table, key, None)
                    log.log_warning(f"Removed {table}|{name} {tables[table][key]}: its port was both a "
                                    f"VLAN member and a router interface")
                except Exception as e:
                    log.log_error(f"Failed to remove {table}|{name}: {str(e)}")

    def migrate_vlan_mtu_conflicts(self):
        """
        Lower each VLAN's mtu to its smallest member's where a member is below
        it, as 'config reload' does for the saved file; this covers a warm
        upgrade, which loads CONFIG_DB as it was. split_vlan_mtu_conflicts
        decides the new value.
        """
        config = {}
        for table in ('VLAN', 'VLAN_MEMBER', 'PORT', 'PORTCHANNEL'):
            try:
                config[table] = self.configDB.get_table(table)
            except Exception as e:
                log.log_error(f"Failed to read {table} table: {str(e)}")
                return

        kept, removed, reasons = split_vlan_mtu_conflicts(config)
        for vlan in removed.get('VLAN', {}):
            try:
                self.configDB.mod_entry('VLAN', vlan, {'mtu': kept['VLAN'][vlan]['mtu']})
            except Exception as e:
                log.log_error(f"Failed to lower the mtu of VLAN|{vlan}: {str(e)}")
        for reason in reasons:
            log.log_warning(reason)

    def migrate_orphaned_stp_rows(self):
        """
        Drop spanning-tree rows for interfaces that no longer exist. Breakout
        and PortChannel deletion on older images left STP_PORT, STP_VLAN_PORT
        and STP_MST_PORT rows behind, and the model now requires the interface
        to exist, so one leftover row fails every validation on the switch.
        """
        try:
            interfaces = set(self.configDB.get_table("PORT")) | set(self.configDB.get_table("PORTCHANNEL"))
        except Exception as e:
            log.log_error(f"Failed to read PORT or PORTCHANNEL: {str(e)}")
            return
        if not interfaces:
            # A switch always has ports; an empty read is a broken database,
            # not a reason to drop every spanning-tree row.
            log.log_warning("No PORT or PORTCHANNEL rows; leaving the spanning-tree tables alone")
            return

        # STP_PORT|<ifname>, STP_VLAN_PORT|<vlan>|<ifname>, STP_MST_PORT|<instance>|<ifname>
        for table, position in (("STP_PORT", None), ("STP_VLAN_PORT", 1), ("STP_MST_PORT", 1)):
            try:
                rows = self.configDB.get_table(table)
            except Exception as e:
                log.log_error(f"Failed to read {table} table: {str(e)}")
                continue

            for key in rows:
                if position is None:
                    ifname = key
                elif isinstance(key, tuple) and len(key) > position:
                    ifname = key[position]
                else:
                    continue
                if ifname in interfaces:
                    continue
                name = '|'.join(key) if isinstance(key, tuple) else key
                try:
                    self.configDB.set_entry(table, key, None)
                    log.log_warning(f"Removed {table}|{name}: {ifname} is neither a port nor a port channel")
                except Exception as e:
                    log.log_error(f"Failed to remove {table}|{name}: {str(e)}")

    def migrate_orphaned_queue_rows(self):
        """
        Drop the QUEUE and BUFFER_QUEUE rows orphaned_queue_rows finds: rows
        naming a local port that no longer exists, which fail every validation
        of the config.

        Both tables, not QUEUE alone. `config reload` splits orphans out of
        both (split_orphaned_queue_rows), and the two paths have to agree: a
        BUFFER_QUEUE orphan left here aborts YANG validation before
        migrate_db_to_lastest() is reached, so the switch never gets this
        migration at all and the VOQ key re-keying never runs.

        Runs after migrate_voq_local_key_prefix: a row under a former hostname
        is not local until it is rekeyed, so before that it was skipped here.
        """
        try:
            config = {table: self.configDB.get_table(table) for table in ('PORT',) + ORPHANABLE_TABLES}
            config['DEVICE_METADATA'] = {'localhost': self.configDB.get_entry("DEVICE_METADATA", "localhost")}
        except Exception as e:
            log.log_error(f"Failed to read PORT, DEVICE_METADATA or {'/'.join(ORPHANABLE_TABLES)}: {str(e)}")
            return
        for table in ORPHANABLE_TABLES:
            for key, port in orphaned_queue_rows(config, table):
                name = '|'.join(key_parts(key))
                try:
                    self.configDB.set_entry(table, key, None)
                    log.log_warning(f"Removed {table}|{name}: {port} is not a port")
                except Exception as e:
                    log.log_error(f"Failed to remove {table}|{name}: {str(e)}")

    def migrate_empty_queue_rows(self):
        """
        Drop the QUEUE and BUFFER_QUEUE rows that hold no field, from CONFIG_DB and the
        saved file (hostname-keyed rows included). nhcli before NOS-27319 left such a row when it deleted the last
        field of a queue. An empty BUFFER_QUEUE row keeps the old buffer profile
        bound, while deleting the row makes orchagent unbind the queue.

        Runs before migrate_voq_local_key_prefix: when a queue has rows of both key
        forms, the rekey keeps the bare one, which may be the empty one. 'config reload'
        settles the forms before this runs, and drops these rows first for the same reason
        (prepare_voq_keys with fold).
        """
        for table in NO_FIELD_ROW_TABLES:
            try:
                rows = self.configDB.get_table(table)
            except Exception as e:
                log.log_error(f"Failed to read {table} table: {str(e)}")
                continue
            for key, row in rows.items():
                if row:
                    continue
                name = '|'.join(key_parts(key))
                try:
                    self.configDB.set_entry(table, key, None)
                    log.log_warning(f"Removed {table}|{name}: it has no field")
                except Exception as e:
                    log.log_error(f"Failed to remove {table}|{name}: {str(e)}")

        if self.namespace or not os.path.exists(CONFIG_DB_FILE):
            return
        try:
            with open(CONFIG_DB_FILE) as f:
                file_cfg = json.load(f)
        except Exception as e:
            log.log_error("Failed to read {}: {}".format(CONFIG_DB_FILE, str(e)))
            return
        removed = []
        for table in NO_FIELD_ROW_TABLES:
            rows = file_cfg.get(table)
            if not isinstance(rows, dict):
                continue
            for key in [k for k, row in rows.items() if not row]:
                del rows[key]
                removed.append('{}|{}'.format(table, key))
        if removed and _write_config_db_file(file_cfg):
            log.log_notice("Removed {} from {}: no field".format(', '.join(removed), CONFIG_DB_FILE))

    def migrate_orphaned_vxlan_tunnel_maps(self):
        """
        Drop the VXLAN_TUNNEL_MAP rows orphaned_vxlan_tunnel_maps finds: maps
        of a VLAN that does not exist, which fail every validation of the
        config. config reload drops the same rows from the file before
        validating it (reconcile_config_file_with_yang_models). Nothing is
        removed while this image's models do not require the VLAN.
        """
        try:
            maps = self.configDB.get_table('VXLAN_TUNNEL_MAP')
            if not maps:
                return
            config = {'VXLAN_TUNNEL_MAP': maps, 'VLAN': self.configDB.get_table('VLAN')}
        except Exception as e:
            log.log_error(f"Failed to read VLAN or VXLAN_TUNNEL_MAP: {str(e)}")
            return
        orphans = orphaned_vxlan_tunnel_maps(config)
        if not orphans or not self.yang_models_require_vxlan_map_vlan():
            return
        for key, vlan in orphans:
            name = '|'.join(key_parts(key))
            try:
                self.configDB.set_entry("VXLAN_TUNNEL_MAP", key, None)
                log.log_warning(f"Removed VXLAN_TUNNEL_MAP|{name} (vni {maps[key].get('vni')}): {orphan_reason(vlan)}")
            except Exception as e:
                log.log_error(f"Failed to remove VXLAN_TUNNEL_MAP|{name}: {str(e)}")

    def migrate_evpn_nvo_kernel_mode(self):
        """
        Write kernel_mode per_vni on each EVPN NVO that nvos_needing_per_vni
        names. An unset kernel_mode is svd, which the models refuse there, and
        vxlanmgrd would hold back the maps. config reload pins the same NVOs in
        the file before validating it (reconcile_config_file_with_yang_models).
        Nothing is written while this image's models have no kernel_mode.
        """
        tables = {}
        for table in ('VXLAN_EVPN_NVO', 'VXLAN_TUNNEL', 'VXLAN_TUNNEL_MAP', 'VNET'):
            try:
                tables[table] = self.configDB.get_table(table)
            except Exception as e:
                log.log_error(f"Failed to read {table} table: {str(e)}")
                return

        mapped = {key_parts(key)[0] for key in tables['VXLAN_TUNNEL_MAP']}
        needing = nvos_needing_per_vni(tables['VXLAN_EVPN_NVO'], tables['VXLAN_TUNNEL'],
                                       mapped, bool(tables['VNET']))
        if not needing or not self.yang_models_have_nvo_kernel_mode():
            return
        for name, reason in needing:
            try:
                self.configDB.mod_entry('VXLAN_EVPN_NVO', name, {'kernel_mode': 'per_vni'})
                log.log_notice(f"Set VXLAN_EVPN_NVO|{name} kernel_mode per_vni: {reason}")
            except Exception as e:
                log.log_error(f"Failed to set kernel_mode on VXLAN_EVPN_NVO|{name}: {str(e)}")

    def load_yang_models(self):
        """
        Load this image's YANG models as a SonicYang, or None when they fail to
        load. Loading them takes a while, so only call this when there is
        something to write. The first call's result, None included, is kept
        for the migrations after it.
        """
        if not self.yang_models_loaded:
            self.yang_models_loaded = True
            try:
                import sonic_yang
                sy = sonic_yang.SonicYang(YANG_DIR)
                sy.loadYangModel()
                self.yang_models = sy
            except Exception as e:
                log.log_error(f"Failed to load the YANG models: {str(e)}")
        return self.yang_models

    def models_refuse_global_dscp_to_tc_map(self):
        """Say whether this image's PORT_QOS_MAP model refuses a switch-level DSCP to TC map."""
        sy = self.load_yang_models()
        return sy is not None and models_refuse_global_dscp_to_tc_map(sy)

    def yang_models_have_nvo_kernel_mode(self):
        """Say whether this image's VXLAN_EVPN_NVO model has kernel_mode."""
        sy = self.load_yang_models()
        return sy is not None and yang_models_have_nvo_kernel_mode(sy)

    def migrate_voq_local_key_prefix(self):
        """
        Drop the hostname|asic_name prefix from SYSTEM_PORT, QUEUE and
        BUFFER_QUEUE on a standalone VOQ switch.

        The prefix is there to name another linecard's ports, which a standalone
        switch has none of, and it ties the config to the hostname: 'config
        hostname' rekeys nothing, so after a rename every row names a switch that
        no longer exists and the ports lose their buffer, WRED and scheduler
        bindings.

        Only on a standalone switch, which is what CHASSIS_APP_DB in
        database_config.json tells us, the same test orchagent uses, and only when
        every prefixed row carries this switch's switch_id. Once that is
        established every host|asic scope is folded in, including a row left under
        a former hostname. QUEUE and BUFFER_QUEUE are then rekeyed on key
        shape alone, whatever form SYSTEM_PORT is in: nhcli offers only the long
        queue form on a VOQ switch, so a long queue row can be written at any time
        after the first migration, and deciding from SYSTEM_PORT's form would
        leave it long for good. Rows already keyed by interface alone are left
        alone, so this is idempotent.

        Not on a warm start. The key never reaches the SAI -- orchagent pairs a
        system port to hardware by (switch_id, core_index, core_port_index) -- but
        APPL_DB survives a warm start holding rows under their old key names, and
        rekeying CONFIG_DB underneath them would leave the two disagreeing with
        no one to reconcile them.

        There is no reverse step: an image older than this conversion, 202605.1 GA
        included, gets the bare keys on a downgrade. Ends with one line saying
        whether any long key is left, and why.
        """
        metadata = self.configDB.get_entry('DEVICE_METADATA', 'localhost')
        if metadata.get('switch_type') != 'voq':
            return
        reason = self._rekey_voq_local_keys(metadata)
        self._log_voq_long_keys_left(reason)

    def _rekey_voq_local_keys(self, metadata):
        """The body of migrate_voq_local_key_prefix. Returns why it stopped short, if it did."""
        sys_ports = self.configDB.get_table('SYSTEM_PORT')
        if not sys_ports:
            return "SYSTEM_PORT is empty"
        prefixed = {key: row for key, row in sys_ports.items() if isinstance(key, tuple)}
        if any(len(key) != 3 for key in prefixed):
            log.log_error("SYSTEM_PORT has a key that is neither an interface name nor "
                          "host|asic|interface, not rekeying; this switch is left on the long keys. "
                          "Correct or remove that key, then run 'config reload'")
            return "SYSTEM_PORT has a key that is neither form"

        # What makes a chassis is CHASSIS_APP_DB, not the shape of this table, and
        # orchagent decides the same way. Reading the table instead cannot tell a
        # chassis from a standalone switch carrying a row under a former hostname.
        chassis = voq_chassis_state()
        if chassis == 'unknown':
            log.log_error("database_config.json could not be read, so this switch cannot be told "
                          "from a chassis and is left on the long keys. Restore it, then run 'config reload'")
            return ("database_config.json could not be read, so this switch was treated as a "
                    "chassis; restore it and run 'config reload'")
        if chassis == 'chassis':
            log.log_notice("VOQ chassis, leaving SYSTEM_PORT keyed by host|asic")
            return "VOQ chassis, where the long keys are correct"

        # Past here the switch is standalone, so every row is its own whatever host
        # part the key carries, and a row under a former hostname is folded in with
        # the rest. That state is common -- the NOS-23585 leftover leaves one
        # 'sonic|Asic0|...' row beside the rows under the switch's own name -- and
        # refusing it left exactly those switches on the long keys for good.
        # A foreign switch_id is different: those rows are not this switch's to
        # rekey, and a skip there is not a quiet no-op, so say what was found.
        switch_ids = {row.get('switch_id') for row in prefixed.values()}
        own_switch_id = metadata.get('switch_id')
        if len(switch_ids) > 1 or (switch_ids and next(iter(switch_ids)) != own_switch_id):
            log.log_error(
                "SYSTEM_PORT holds rows whose switch_id is not only this switch's ({}), "
                "not rekeying: found {}. This switch is left on the long keys, and the other "
                "commands refuse VOQ-table writes until it is converted. Correct the switch_id "
                "or remove the other switches' rows, then run 'config reload'.".format(
                    own_switch_id, ", ".join(sorted(str(s) for s in switch_ids))))
            return "SYSTEM_PORT holds another switch_id"

        scopes = {key[:2] for key in prefixed}
        if len(scopes) > 1:
            log.log_notice(
                "SYSTEM_PORT holds rows under more than one host|asic: {}. This is a "
                "standalone switch, so all of them are folded into bare keys.".format(
                    ", ".join(sorted("|".join(scope) for scope in scopes))))

        if any(self.stateDB.get(self.stateDB.STATE_DB, 'WARM_RESTART_ENABLE_TABLE|' + name,
                                'enable') == 'true'
               for name in ('system', 'swss')):
            log.log_notice("Warm start, not rekeying SYSTEM_PORT")
            return "warm start; the next cold start converts them"

        hostname = metadata.get('hostname')
        rekeyed = 0
        for table, tokens in VOQ_REKEY_TABLES:
            rows = self.configDB.get_table(table)
            prefixed_by_short = {}
            for key in rows:
                if not isinstance(key, tuple) or len(key) != tokens:
                    continue
                short = key[2:]
                short = short[0] if len(short) == 1 else short
                prefixed_by_short.setdefault(short, []).append(key)

            for short, prefixed in prefixed_by_short.items():
                # The bare row is the form a standalone switch runs, so it stays as it is
                keep = None if short in rows else voq_rekey_survivor(prefixed, hostname)
                kept = short if keep is None else keep
                for key in prefixed:
                    if key == keep:
                        continue
                    # Both forms of one row should never exist, so that case is an error
                    log_drop = log.log_error if keep is None else log.log_warning
                    log_drop("{}|{} is kept, dropping {}|{}".format(
                        table, system_port_key_name(kept), table, system_port_key_name(key)))
                    try:
                        self.configDB.set_entry(table, key, None)
                    except Exception as e:
                        log.log_error("Failed to drop {}|{}: {}".format(
                            table, system_port_key_name(key), str(e)))
                if keep is None:
                    continue
                try:
                    # Write before deleting, so a failure between the two leaves the
                    # prefixed row in place rather than losing the row altogether.
                    self.configDB.set_entry(table, short, rows[keep])
                    self.configDB.set_entry(table, keep, None)
                    rekeyed += 1
                except Exception as e:
                    log.log_error(f"Failed to rekey {table}|{system_port_key_name(keep)}: {str(e)}")
        if rekeyed:
            log.log_notice(f"Rekeyed {rekeyed} VOQ rows to the bare interface name")

        self._rekey_voq_rows_in_config_file(hostname)
        return None

    def _log_voq_long_keys_left(self, reason):
        """One line on what is left keyed by hostname, in CONFIG_DB and the saved file."""
        left = {}
        for table, tokens in VOQ_REKEY_TABLES:
            count = sum(1 for key in self.configDB.get_table(table)
                        if isinstance(key, tuple) and len(key) == tokens)
            if count:
                left['CONFIG_DB ' + table] = count
        checked = 'CONFIG_DB'
        file_error = None
        if not self.namespace and os.path.exists(CONFIG_DB_FILE):
            checked += ' or ' + CONFIG_DB_FILE
            try:
                with open(CONFIG_DB_FILE) as f:
                    file_left = voq_long_keys(json.load(f))
            except Exception as e:
                file_left = {}
                file_error = "{} could not be read: {}".format(CONFIG_DB_FILE, str(e))
            for table, keys in file_left.items():
                left['{} {}'.format(CONFIG_DB_FILE, table)] = len(keys)
        if not left and not file_error:
            log.log_notice("No hostname-keyed SYSTEM_PORT/QUEUE/BUFFER_QUEUE key left in {}. "
                           "Nothing converts them back on a downgrade.".format(checked))
            return
        why = [reason or ("a write failed, see the errors above" if left else None), file_error]
        text = "Hostname-keyed VOQ keys left: {} ({})".format(
            ", ".join("{} {}".format(name, count) for name, count in sorted(left.items())) or "none in CONFIG_DB",
            "; ".join(filter(None, why)))
        if reason and reason.startswith("VOQ chassis") and not file_error:
            log.log_notice(text)
        elif reason and reason.startswith("warm start") and not file_error:
            log.log_warning(text)
        else:
            if left and any(name.startswith('CONFIG_DB') for name in left) \
                    and not (reason or '').startswith('database_config.json'):
                text += ". The other commands refuse VOQ-table writes until this is fixed and 'config reload' is run"
            else:
                text += ". Fix the cause, then run 'config reload'"
            log.log_error(text)

    def _rekey_voq_rows_in_config_file(self, hostname):
        """
        Drop the same prefix from the saved /etc/sonic/config_db.json.

        'config reload' does run this migration (config/main.py calls
        migrate_db_to_lastest after loading the file), so the file alone would not
        put the long keys back. It is rewritten because CONFIG_DB and the file
        otherwise differ every time in between, and nhcli refuses to commit while
        the two differ.

        Matched on key shape, the same rule the database loop uses, rather than on
        this switch's prefix: a queue row under another hostname is rekeyed in
        CONFIG_DB, and matching the file on a prefix would leave it long there and
        put the two back out of step. A row already keyed by interface alone stays,
        and among long rows the survivor is [`voq_rekey_survivor`], for the same reason.
        """
        if self.namespace or not os.path.exists(CONFIG_DB_FILE):
            return
        try:
            with open(CONFIG_DB_FILE) as f:
                file_cfg = json.load(f)
        except Exception as e:
            log.log_error("Failed to read {}: {}".format(CONFIG_DB_FILE, str(e)))
            return

        rekeyed = 0
        for table, tokens in VOQ_REKEY_TABLES:
            rows = file_cfg.get(table)
            if not rows:
                continue
            prefixed_by_short = {}
            for key in rows:
                if len(key.split('|')) == tokens:
                    prefixed_by_short.setdefault('|'.join(key.split('|')[2:]), []).append(key)

            short_rows = {}
            for key, row in rows.items():
                if len(key.split('|')) != tokens:
                    short_rows.setdefault(key, row)
            for short, prefixed in prefixed_by_short.items():
                keep = None if short in short_rows else voq_rekey_survivor(prefixed, hostname)
                for key in prefixed:
                    if key != keep:
                        log_drop = log.log_error if keep is None else log.log_warning
                        log_drop("{}|{} is kept in {}, dropping {}|{}".format(
                            table, short if keep is None else keep, CONFIG_DB_FILE, table, key))
                        rekeyed += 1
                if keep is not None:
                    short_rows[short] = rows[keep]
                    rekeyed += 1
            file_cfg[table] = short_rows
            # A row folded in from a former hostname is now checked as local, so
            # one on a removed port fails validation; drop it as CONFIG_DB does.
            if table in ORPHANABLE_TABLES:
                view = {'PORT': file_cfg.get('PORT'), 'DEVICE_METADATA': file_cfg.get('DEVICE_METADATA'),
                        table: short_rows}
                for key, port in orphaned_queue_rows(view, table):
                    if key in prefixed_by_short:
                        del short_rows[key]
                        log.log_warning("Removed {}|{} from {}: {} is not a port".format(
                            table, key, CONFIG_DB_FILE, port))
        if not rekeyed:
            return

        if _write_config_db_file(file_cfg):
            log.log_notice("Rekeyed {} VOQ rows in {}".format(rekeyed, CONFIG_DB_FILE))

    def migrate_missing_recycle_ports(self):
        """
        Add the HWSKU's recycle and inband ports (role Rec or Inb) to PORT when
        the carried-over config does not have them.

        A config_db.json saved by an image whose port list predates such a port
        has no PORT row for it. orchagent then removes the port the SAI created,
        syncd cannot collect its objects and stops, and swss restarts until
        systemd gives up. Front-panel ports are left alone: one can be missing
        on purpose after a breakout. Each added port gets the row sonic-cfggen
        builds from the HWSKU, and an INTERFACE row when the other recycle ports
        have one, as minigraph makes every recycle port a routed interface. On
        a standalone switch each recycle port in PORT also gets the SYSTEM_PORT
        row sonic-cfggen builds for it, if it has none: that is
        migrate_missing_recycle_system_ports, which runs after
        migrate_system_port_ids, so the ids it checks against are renumbered.
        """
        metadata = self.configDB.get_entry('DEVICE_METADATA', 'localhost')
        if metadata.get('switch_type') != 'voq':
            return
        ports = self.configDB.get_table('PORT')
        if not ports:
            return
        asic = None
        if self.namespace and self.namespace.startswith('asic'):
            asic = self.namespace[len('asic'):]
        try:
            platform_ports = self._hwsku_ports(asic)
        except Exception as e:
            log.log_error(f"Not adding recycle ports: {str(e)}")
            return

        used_lanes = {lane.strip() for row in ports.values() for lane in row.get('lanes', '').split(',')}
        added = {}
        for name, data in sorted(platform_ports.items()):
            if data.get('role') not in RECYCLE_PORT_ROLES or name in ports:
                continue
            lanes = {lane.strip() for lane in data.get('lanes', '').split(',')}
            if lanes & used_lanes:
                log.log_warning(f"Not adding PORT|{name}: lanes {data.get('lanes')} are in use by another port")
                continue
            row = {field: str(value) for field, value in data.items()}
            # minigraph brings every recycle port up
            if row['role'] == 'Rec':
                row['admin_status'] = 'up'
            # The fields the config generator adds beyond the HWSKU's columns (mtu, and from
            # minigraph tpid, pfc_asym and the alias as description), taken from a port of
            # the same role already in the config, so the added port matches it.
            sibling = next((r for r in ports.values() if r.get('role') == row['role']), {})
            for field in ('mtu', 'tpid', 'pfc_asym'):
                if field in sibling and field not in row:
                    row[field] = sibling[field]
            row.setdefault('mtu', '9100')
            if sibling.get('description') and sibling.get('description') == sibling.get('alias'):
                row.setdefault('description', row.get('alias', name))
            try:
                self.configDB.set_entry('PORT', name, row)
            except Exception as e:
                log.log_error(f"Failed to add PORT|{name}: {str(e)}")
                continue
            used_lanes |= lanes
            added[name] = row
            log.log_notice(f"Added PORT|{name} from the HWSKU's port list")

        rows = {'PORT': added, 'INTERFACE': {}}
        interfaces = set(self.configDB.get_keys('INTERFACE'))
        if any(name in interfaces for name, row in ports.items() if row.get('role') == 'Rec'):
            for name, row in added.items():
                if row['role'] == 'Rec':
                    self.configDB.set_entry('INTERFACE', name, {})
                    rows['INTERFACE'][name] = {}
                    log.log_notice(f"Added INTERFACE|{name}, as the other recycle ports are routed")
        self._add_rows_to_config_file(rows)

    def migrate_missing_recycle_system_ports(self):
        """Add the SYSTEM_PORT row of each recycle port in PORT that has none; see migrate_missing_recycle_ports."""
        metadata = self.configDB.get_entry('DEVICE_METADATA', 'localhost')
        if metadata.get('switch_type') != 'voq':
            return
        recycle = {name: row for name, row in self.configDB.get_table('PORT').items()
                   if row.get('role') in RECYCLE_PORT_ROLES}
        if not recycle:
            return
        asic = None
        if self.namespace and self.namespace.startswith('asic'):
            asic = self.namespace[len('asic'):]
        self._add_rows_to_config_file({'SYSTEM_PORT': self._add_system_ports_for(recycle, metadata, asic)})

    def _hwsku_ports(self, asic):
        """The HWSKU's ports as sonic-cfggen reads them, from platform.json or port_config.ini."""
        port_config_file = device_info.get_path_to_port_config_file(self.hwsku, asic)
        if not port_config_file:
            return {}
        # Imported here, as in migrate_system_port_ids: an older sonic-config-engine lacks them
        from portconfig import parse_port_config_file, parse_platform_json_file
        if not port_config_file.endswith('.json'):
            return parse_port_config_file(port_config_file)[0]
        # With port_config_fallback, platform.json lists only the breakout ports and
        # port_config.ini supplies the rest, the recycle ports among them.
        hwsku_json = get_hwsku_file_name(self.hwsku, device_info.get_platform())
        if not hwsku_json:
            return {}
        return parse_platform_json_file(hwsku_json, port_config_file)[0]

    def _add_system_ports_for(self, ports, metadata, asic):
        """Add the SYSTEM_PORT row sonic-cfggen builds for each of ports that has none. Returns the rows added."""
        from utilities_common import voq
        if voq.is_voq_chassis():
            # A chassis's system ports come from its minigraph and name the other linecards' ports
            return {}
        if any(self.stateDB.get(self.stateDB.STATE_DB, 'WARM_RESTART_ENABLE_TABLE|' + name, 'enable') == 'true'
               for name in ('system', 'swss')):
            # The SAI's system port list is fixed at create_switch, which a warm start replays
            log.log_notice("Warm start, not adding system ports for recycle ports")
            return {}
        sys_ports = self.configDB.get_table('SYSTEM_PORT')
        if not sys_ports:
            return {}
        named = {key[-1] if isinstance(key, tuple) else key.rsplit('|', 1)[-1] for key in sys_ports}
        missing = sorted(name for name in ports if name not in named)
        if not missing:
            return {}
        if any(isinstance(key, tuple) or '|' in key for key in sys_ports):
            log.log_error(f"SYSTEM_PORT is still keyed by host|asic after the re-key, so no system port is added "
                          f"for {missing}. Fix the cause the re-key logged, then run 'config reload'")
            return {}
        try:
            # The rows sonic-cfggen builds: numbered by platform.json's largest breakout when the
            # port file is platform.json, by port_config.ini otherwise.
            from portconfig import get_system_port_config
            port_config_file = device_info.get_path_to_port_config_file(self.hwsku, asic)
            if not port_config_file:
                return {}
            hwsku_json = None
            if port_config_file.endswith('.json'):
                hwsku_json = get_hwsku_file_name(self.hwsku, device_info.get_platform())
            generated = get_system_port_config(self.hwsku, metadata.get('hostname', ''), None,
                                               port_config_file, hwsku_json)
        except Exception as e:
            log.log_error(f"Not adding system ports for {missing}: {str(e)}")
            return {}
        switch_id = next(iter(sys_ports.values())).get('switch_id')
        generated = {key.rsplit('|', 1)[-1]: dict(row, switch_id=switch_id) for key, row in generated.items()}
        used_ids = {str(row.get('system_port_id')) for row in sys_ports.values()}
        used_locations = {self._system_port_location(row) for row in sys_ports.values()}
        added = {}
        for name in missing:
            if name not in generated:
                log.log_warning(f"Not adding SYSTEM_PORT|{name}: {port_config_file} gives no row for it")
                continue
            row = {field: str(value) for field, value in generated[name].items()}
            if self._system_port_location(row) in used_locations or row['system_port_id'] in used_ids:
                log.log_error(f"Not adding SYSTEM_PORT|{name}: its core port or system_port_id "
                              f"{row['system_port_id']} already has a system port")
                continue
            try:
                self.configDB.set_entry('SYSTEM_PORT', name, row)
            except Exception as e:
                log.log_error(f"Failed to add SYSTEM_PORT|{name}: {str(e)}")
                continue
            used_ids.add(row['system_port_id'])
            used_locations.add(self._system_port_location(row))
            added[name] = row
            log.log_notice(f"Added SYSTEM_PORT|{name} for the recycle port")
        return added

    def _add_rows_to_config_file(self, rows):
        """
        Mirror rows ({table: {key: row}}) this migration added onto the saved
        /etc/sonic/config_db.json, leaving any key it already has alone. The
        next boot then loads them and nhcli sees the file match CONFIG_DB.
        """
        rows = {table: entries for table, entries in rows.items() if entries}
        if self.namespace or not rows or not os.path.exists(CONFIG_DB_FILE):
            return
        try:
            with open(CONFIG_DB_FILE) as f:
                file_cfg = json.load(f)
        except Exception as e:
            log.log_error("Failed to read {}: {}".format(CONFIG_DB_FILE, str(e)))
            return
        written = []
        for table, entries in rows.items():
            current = file_cfg.setdefault(table, {})
            for key, row in entries.items():
                # migrate_system_port_ids renumbers CONFIG_DB only, so the file can still give
                # this id to another row; the next boot adds the row again after the renumber
                if table == 'SYSTEM_PORT' and any(str(r.get('system_port_id')) == row['system_port_id']
                                                  for r in current.values() if isinstance(r, dict)):
                    log.log_notice("Not adding SYSTEM_PORT|{} to {}: system_port_id {} is another row's there"
                                   .format(key, CONFIG_DB_FILE, row['system_port_id']))
                    continue
                if key not in current:
                    current[key] = row
                    written.append(table + '|' + key)
        if written and _write_config_db_file(file_cfg):
            log.log_notice("Added {} to {}".format(', '.join(sorted(written)), CONFIG_DB_FILE))

    def yang_models_require_vxlan_map_vlan(self):
        """Say whether this image's models require the VLAN of a VXLAN_TUNNEL_MAP to exist."""
        sy = self.load_yang_models()
        return sy is not None and models_require_vxlan_map_vlan(sy)

    def migrate_extra_system_ports(self):
        """
        Add the HWSKU's extra system ports (extra_system_ports.ini, e.g. the DNX
        Eventor) to SYSTEM_PORT when the carried-over config does not have them.

        sonic-cfggen merges those rows only when it generates SYSTEM_PORT from
        minigraph or the factory config. A config_db.json saved by an image that
        predates the file keeps its old table, and the SAI then fails
        create_switch on a port that has no system port, which takes swss and
        syncd down. Rows already present, by name or by system_port_id, are left
        alone, so this is idempotent.
        """
        metadata = self.configDB.get_entry('DEVICE_METADATA', 'localhost')
        if metadata.get('switch_type') != 'voq':
            return
        hostname = metadata.get('hostname')
        if not hostname:
            return

        try:
            sys_ports = self.configDB.get_table('SYSTEM_PORT')
        except Exception as e:
            log.log_error(f"Failed to read SYSTEM_PORT table: {str(e)}")
            return
        sys_ports = {'|'.join(key) if isinstance(key, tuple) else key: row
                     for key, row in sys_ports.items()}

        # Same selection as minigraph.py: on a VOQ chassis SYSTEM_PORT carries
        # every linecard's rows, so take this host's ASIC and read its spelling
        # and switch_id off a row already keyed to it.
        # A standalone VOQ switch keys its rows by interface name alone, so every
        # row is this switch's and the host and ASIC come from DEVICE_METADATA.
        chassis = any('|' in key for key in sys_ports)
        if not chassis:
            key_host = hostname
            key_asic = metadata.get('asic_name') or 'Asic0'
            local_row = next(iter(sys_ports.values()))
        else:
            local_prefix = hostname.lower() + '|'
            if metadata.get('asic_name'):
                local_prefix += metadata['asic_name'].lower() + '|'
            local = sorted((key, row) for key, row in sys_ports.items()
                           if key.count('|') == 2 and key.lower().startswith(local_prefix))
            if not local:
                log.log_info(f"No SYSTEM_PORT rows for {local_prefix!r}, not adding extra system ports")
                return
            local_key, local_row = local[0]
            key_host, key_asic, _ = local_key.split('|')

        asic = None
        if self.namespace and self.namespace.startswith('asic'):
            asic = self.namespace[len('asic'):]
        try:
            port_config_file = device_info.get_path_to_system_port_config_file(self.hwsku, asic)
            if not port_config_file:
                return
            extra = get_extra_system_ports(self.hwsku, key_host, key_asic,
                                           local_row.get('switch_id'), port_config_file)
        except Exception as e:
            log.log_error(f"Failed to read the extra system ports: {str(e)}")
            return
        # portconfig keys its rows for a chassis. Drop the prefix here rather than
        # ask it for bare keys, so this runs against any sonic-config-engine.
        if not chassis:
            extra = {name.rsplit('|', 1)[-1]: row for name, row in extra.items()}

        # system_port_id is chassis-wide, so check it against every row.
        used_ids = {str(row.get('system_port_id')) for row in sys_ports.values()}
        # A row left under an earlier hostname is still this port: the SAI
        # matches a system port to a local port by switch, core and core port.
        used_locations = {self._system_port_location(row) for row in sys_ports.values()}
        present = {}
        for name, data in sorted(extra.items()):
            if name in sys_ports:
                present[name] = sys_ports[name]
                continue
            row = {field: str(value) for field, value in data.items()}
            if self._system_port_location(row) in used_locations:
                log.log_info(f"Not adding SYSTEM_PORT|{name}: its core port already has a system port")
                continue
            if row.get('system_port_id') in used_ids:
                log.log_error(f"Not adding SYSTEM_PORT|{name}: system_port_id "
                              f"{row['system_port_id']} is already in use")
                continue
            try:
                self.configDB.set_entry('SYSTEM_PORT',
                                        tuple(name.split('|')) if '|' in name else name, row)
                used_ids.add(row.get('system_port_id'))
                used_locations.add(self._system_port_location(row))
                present[name] = row
                log.log_notice(f"Added SYSTEM_PORT|{name} from the HWSKU's extra system ports")
            except Exception as e:
                log.log_error(f"Failed to add SYSTEM_PORT|{name}: {str(e)}")

        self._add_system_ports_to_config_file(present)

    @staticmethod
    def _system_port_location(row):
        return tuple(str(row.get(field)) for field in ('switch_id', 'core_index', 'core_port_index'))

    def _add_system_ports_to_config_file(self, rows):
        """
        Mirror the extra system ports onto the saved /etc/sonic/config_db.json.

        This migration runs on every boot and config reload. A row that exists
        only in CONFIG_DB differs from the saved file each time, and nhcli
        refuses to commit while the two differ.
        """
        if self.namespace or not rows or not os.path.exists(CONFIG_DB_FILE):
            return
        try:
            with open(CONFIG_DB_FILE) as f:
                file_cfg = json.load(f)
        except Exception as e:
            log.log_error("Failed to read {}: {}".format(CONFIG_DB_FILE, str(e)))
            return
        table = file_cfg.get('SYSTEM_PORT')
        if not table:
            return
        locations = {self._system_port_location(row) for row in table.values()}
        missing = {name: row for name, row in rows.items()
                   if name not in table and self._system_port_location(row) not in locations}
        if not missing:
            return
        table.update(missing)
        try:
            with open(CONFIG_DB_FILE, 'w') as f:
                json.dump(file_cfg, f, indent=4)
            log.log_notice("Added {} to {}".format(
                ', '.join('SYSTEM_PORT|' + name for name in sorted(missing)), CONFIG_DB_FILE))
        except Exception as e:
            log.log_error("Failed to write {}: {}".format(CONFIG_DB_FILE, str(e)))

    def migrate_system_port_ids(self):
        """
        Renumber SYSTEM_PORT ids to the numbering that sonic-cfggen and 'config
        interface breakout' use when the ports come from platform.json: each
        front-panel port owns a block of ids, so an id holds across breakout
        modes. A config made with one id per port (by an older image or from a
        minigraph) makes a breakout stop on an id clash.

        Only on a VOQ switch whose SYSTEM_PORT holds no other switch's rows, since
        ids are chassis-wide, and not on a warm start: the SAI keeps the ids it
        was created with, and a changed list fails the warm start. Rows whose
        port is not in PORT or the extra system ports (Cpu0) keep their ids.
        Nothing is written if two rows would end up with the same id.
        """
        metadata = self.configDB.get_entry('DEVICE_METADATA', 'localhost')
        if metadata.get('switch_type') != 'voq' or not metadata.get('hostname'):
            return
        sys_ports = self.configDB.get_table('SYSTEM_PORT')
        if not sys_ports:
            return
        # A standalone VOQ switch keys its rows by interface name alone.
        chassis = any(isinstance(key, tuple) for key in sys_ports)
        if chassis:
            local = (metadata['hostname'].lower(), metadata.get('asic_name', '').lower())
            if any(not isinstance(key, tuple) or len(key) != 3 or key[0].lower() != local[0] or
                   (local[1] and key[1].lower() != local[1]) for key in sys_ports):
                return
        if any(self.stateDB.get(self.stateDB.STATE_DB, 'WARM_RESTART_ENABLE_TABLE|' + name, 'enable') == 'true'
               for name in ('system', 'swss')):
            log.log_notice("Warm start, not renumbering SYSTEM_PORT")
            return

        asic = None
        if self.namespace and self.namespace.startswith('asic'):
            asic = self.namespace[len('asic'):]
        if chassis:
            key_host, key_asic, _ = next(iter(sys_ports))
        else:
            key_host = metadata['hostname']
            key_asic = metadata.get('asic_name') or 'Asic0'
        switch_id = next(iter(sys_ports.values())).get('switch_id')
        try:
            platform_json = device_info.get_path_to_port_config_file(self.hwsku, asic)
            if not platform_json or not platform_json.endswith('.json'):
                return
            # Imported here, as config/main.py does: an older sonic-config-engine lacks them, and a
            # module-level import would stop every migration
            from portconfig import get_platform_subports_per_port, get_system_ports_from_ports
            target = get_system_ports_from_ports(self.configDB.get_table('PORT'), key_host, key_asic, switch_id,
                                                 get_platform_subports_per_port(platform_json))
            if target is None:
                return
            # extra_system_ports.ini sits next to hwsku.json, as sonic-cfggen reads it
            hwsku_json = get_hwsku_file_name(self.hwsku, device_info.get_platform())
            if hwsku_json:
                for name, row in get_extra_system_ports(self.hwsku, key_host, key_asic, switch_id,
                                                        hwsku_json).items():
                    target.setdefault(name, row)
        except Exception as e:
            log.log_error(f"Not renumbering SYSTEM_PORT: {str(e)}")
            return

        target_ids = {name.split('|')[-1]: str(row['system_port_id']) for name, row in target.items()}
        ids = {key: target_ids.get(_system_port_ifname(key), str(row.get('system_port_id')))
               for key, row in sys_ports.items()}
        holders = {}
        for key, port_id in sorted(ids.items()):
            holders.setdefault(port_id, []).append(_system_port_ifname(key))
        clashes = {port_id: names for port_id, names in holders.items() if len(names) > 1}
        if clashes:
            log.log_error(f"Not renumbering SYSTEM_PORT: the platform.json numbering would give these system "
                          f"ports one id: {clashes}")
            return
        changed = sorted(key for key, port_id in ids.items() if port_id != str(sys_ports[key].get('system_port_id')))
        renumbered = 0
        for key in changed:
            try:
                self.configDB.mod_entry('SYSTEM_PORT', key, {'system_port_id': ids[key]})
                renumbered += 1
            except Exception as e:
                log.log_error(f"Failed to renumber SYSTEM_PORT|{system_port_key_name(key)}: {str(e)}")
        if renumbered:
            log.log_notice(f"Renumbered {renumbered} SYSTEM_PORT ids to the platform.json numbering")

    def migrate_route_performance_knobs(self):
        """
        Move the route performance knobs out of DEVICE_METADATA|localhost.

        The four DEVICE_METADATA leaves were removed in the
        sonic-device_metadata 2026-06-02 revision and replaced by the
        SYSTEM_DEFAULTS entries swss_zmq and async_rec. swss_zmq covers both
        the northbound and the southbound path, so the two ZMQ knobs collapse
        into one that stays enabled only if every knob present was true. A
        202511 source carries only the northbound knob, since southbound ZMQ
        does not exist there, and its value then stands on its own.

        async_rec comes from async_swss_rec alone. route_state_async_publish
        was removed alongside it but nothing ever read it from CONFIG_DB, since
        orchagent derives gRouteStateAsyncPublish from -A, so folding it in
        could only switch off a recorder somebody had on.

        The two groups do not share a value vocabulary: the ZMQ leaves are YANG
        booleans and async_swss_rec is an enabled/disabled enumeration.

        On a cold upgrade boot 'config reload' has already stripped the fields
        from the config file, so the old values come from the quarantine file.
        On a warm boot no reload runs and they are still in CONFIG_DB.

        That same reload loads this image's init_cfg before the config file,
        and init_cfg seeds both SYSTEM_DEFAULTS entries, so an entry is always
        present in CONFIG_DB by the time this runs and cannot be used to tell
        an image default from somebody's choice. The saved config file can:
        an entry there was written by an operator running 'config save', so it
        is left alone, and anything else is replaced.

        This handler is terminal and re-runs every boot, so the replacement
        keeps reapplying until the value is saved, which is how SONiC expects
        a migration to behave. Comparing against init_cfg instead would make
        an operator value that happens to equal the image default impossible
        to keep.
        """
        zmq_fields = ('orch_northbond_route_zmq_enabled', 'orch_southbound_zmq_enabled')
        async_rec_fields = ('async_swss_rec',)
        # Removed with the rest, collected only so it is cleared out of
        # DEVICE_METADATA. It feeds no SYSTEM_DEFAULTS entry.
        unread_fields = ('route_state_async_publish',)

        metadata = self.configDB.get_entry('DEVICE_METADATA', 'localhost')
        quarantined = self.quarantine_config().get('DEVICE_METADATA', {}).get('localhost', {})

        old_values = {}
        for field in zmq_fields + async_rec_fields + unread_fields:
            if field in metadata:
                old_values[field] = metadata[field]
            elif field in quarantined:
                old_values[field] = quarantined[field]
        if not old_values:
            return

        chosen = self.saved_config().get('SYSTEM_DEFAULTS', {})
        if not isinstance(chosen, dict):
            chosen = {}
        migrated = {}

        for name, fields in (('swss_zmq', zmq_fields), ('async_rec', async_rec_fields)):
            values = [old_values[f] for f in fields if f in old_values]
            if not values:
                continue
            if name in chosen:
                log.log_notice('SYSTEM_DEFAULTS|{} is set in the saved config, '
                               'not overriding'.format(name))
                continue
            current = self.configDB.get_entry('SYSTEM_DEFAULTS', name)
            # AND over the knobs actually present, and off is the safer
            # collapse. An absent knob is not taken as its model default: on
            # 202511 southbound ZMQ does not exist at all, so defaulting it to
            # false there would switch off a northbound path that was on.
            # 'true' for the boolean leaves, 'enabled' for the enum one.
            status = ('enabled'
                      if all(str(v).lower() in ('true', 'enabled') for v in values)
                      else 'disabled')
            if current == {'status': status}:
                continue
            self.configDB.set_entry('SYSTEM_DEFAULTS', name, {'status': status})
            migrated[name] = status

        removed = [f for f in old_values if f in metadata]
        if removed:
            for field in removed:
                del metadata[field]
            self.configDB.set_entry('DEVICE_METADATA', 'localhost', metadata)

        # This handler is terminal and runs every boot, so stay quiet unless
        # something actually changed.
        if migrated or removed:
            # Reported separately: not every field collected has a
            # SYSTEM_DEFAULTS destination, route_state_async_publish least of all.
            log.log_notice(
                'Route performance knobs: cleared {} from DEVICE_METADATA, set {}'.format(
                    ', '.join(sorted(removed)) or 'nothing',
                    ', '.join('SYSTEM_DEFAULTS|{}={}'.format(k, v)
                              for k, v in sorted(migrated.items())) or 'nothing'))

    def _drop_bgp_peer_type_from_config_file(self, table, file_key):
        """
        Mirror a peer_type drop onto the saved /etc/sonic/config_db.json.

        A plain 'config reload' YANG-validates that file (config_file_yang_validation()
        in config/main.py) before db_migrator ever runs, so a row this migration
        hasn't also fixed on disk aborts the reload on the new asn/peer_type
        mutual-exclusivity constraint every time -- fixing CONFIG_DB alone
        doesn't help, since the very next reload reads the file again.
        """
        if not os.path.exists(CONFIG_DB_FILE):
            return
        try:
            with open(CONFIG_DB_FILE) as f:
                file_cfg = json.load(f)
        except Exception as e:
            log.log_error("Failed to read {}: {}".format(CONFIG_DB_FILE, str(e)))
            return
        row = file_cfg.get(table, {}).get(file_key)
        if row and 'peer_type' in row and 'asn' in row:
            del row['peer_type']
            try:
                with open(CONFIG_DB_FILE, 'w') as f:
                    json.dump(file_cfg, f, indent=4)
            except Exception as e:
                log.log_error("Failed to write {}: {}".format(CONFIG_DB_FILE, str(e)))

    def migrate_bgp_neighbor_peer_type_asn_conflict(self):
        """
        asn and peer_type on a BGP_NEIGHBOR/BGP_PEER_GROUP row are mutually
        exclusive -- both feed FRR's single-valued 'neighbor remote-as'
        command. A row carrying both is left over from before that
        constraint existed and won't validate going forward, so one of the
        two has to go. asn is kept because it is the value an operator
        typed explicitly; peer_type ('internal'/'external') is a looser,
        dynamic-AS declaration.

        This is not guaranteed to preserve the live session's remote-as:
        frrcfgd's incremental path prefers asn, but the bgpd.conf template
        (rendered on every bgp container start) prefers peer_type, so which
        one was actually driving a given session depends on the box's
        history. See the per-row warning below.
        """
        for table in ('BGP_NEIGHBOR', 'BGP_PEER_GROUP'):
            for key, fields in self.configDB.get_table(table).items():
                if not isinstance(key, tuple) or len(key) != 2:
                    continue
                if 'asn' in fields and 'peer_type' in fields:
                    log.log_warning(
                        "{}|{}: dropped peer_type '{}', kept asn '{}' -- verify "
                        "this neighbor's remote-as after this boot.".format(
                            table, '|'.join(key), fields['peer_type'], fields['asn']))
                    updated = fields.copy()
                    del updated['peer_type']
                    self.configDB.set_entry(table, key, updated)
                    self._drop_bgp_peer_type_from_config_file(table, '|'.join(key))

    def migrate_sub_interface_ipv6_use_link_local_only(self):
        """
        Move ipv6_use_link_local_only of a VLAN sub-interface to VLAN_SUB_INTERFACE.

        Older CLIs wrote it to INTERFACE|<subintf> or PORTCHANNEL_INTERFACE|<subintf>.
        A row keyed by the sub-interface in any of these tables configures it, even
        one without fields, so a leftover old row would bring a deleted
        sub-interface back.

        The field is removed from the old row and goes to VLAN_SUB_INTERFACE:
        - the sub-interface's row there already sets it: that value is kept;
        - the row exists: the field is added to it;
        - there is no row, but the old row holds other fields or the
          sub-interface has address rows in VLAN_SUB_INTERFACE or the old row's
          table, so it is configured: the row is created with the old row's
          fields that VLAN_SUB_INTERFACE models;
        - otherwise the old row held only the field and is all that is left of
          a deleted sub-interface: no row is created, as it would configure it
          again.
        A value other than enable or disable is dropped, as the model refuses
        it, but a configured sub-interface still gets its row. Nothing is
        written while this image's VLAN_SUB_INTERFACE model has no such field.

        The old row is deleted only when the field was all it held and its table
        has no address rows for the sub-interface; otherwise it stays without the
        field. IP address rows are not touched.

        Deleting a sub-interface's row tears down its netdev, so this is meant
        to run before swss starts: at boot, and on config reload, which stops
        swss first. Under config reload -n a deleted old row takes the netdev
        down until swss restarts.
        """
        field = 'ipv6_use_link_local_only'
        sub_intf_table = 'VLAN_SUB_INTERFACE'
        old_tables = ('INTERFACE', 'PORTCHANNEL_INTERFACE')
        modelled = {field, 'admin_status', 'vrf_name', 'vnet_name', 'loopback_action', 'vlan'}
        tables = {}
        for table in (sub_intf_table,) + old_tables:
            try:
                tables[table] = self.configDB.get_table(table)
            except Exception as e:
                log.log_error(f"Failed to read {table} table: {str(e)}")
                return
        if not any(not isinstance(key, tuple) and '.' in key and field in entry
                   for table in old_tables for key, entry in tables[table].items()):
            return
        if not self.yang_models_have_sub_interface_link_local():
            return

        sub_intfs = tables[sub_intf_table]
        addressed = {key[0] for key in sub_intfs if isinstance(key, tuple)}
        for table in old_tables:
            rows = tables[table]
            table_addressed = {key[0] for key in rows if isinstance(key, tuple)}
            for key, entry in rows.items():
                if isinstance(key, tuple) or '.' not in key or field not in entry:
                    continue
                value = entry[field]
                rest = {f: v for f, v in entry.items() if f != field}
                try:
                    valid = value in ('enable', 'disable')
                    if not valid:
                        log.log_warning("{}|{}: dropped {} '{}', not enable or disable".format(
                            table, key, field, value))
                    # A row without fields still configures the sub-interface, as does an old row with others
                    sub_intf = sub_intfs.get(key)
                    if sub_intf is None and (rest or key in addressed or key in table_addressed):
                        row = {f: v for f, v in entry.items() if f in modelled and (valid or f != field)}
                        self.configDB.set_entry(sub_intf_table, key, row)
                        sub_intfs[key] = row
                        log.log_notice("Created {}|{} {} from {}|{}".format(sub_intf_table, key, row, table, key))
                    elif not valid:
                        pass
                    elif sub_intf is None:
                        log.log_warning("{}|{}: dropped {} '{}', the sub-interface is not configured".format(
                            table, key, field, value))
                    elif field in sub_intf:
                        log.log_notice("{}|{}: dropped {} '{}', {}|{} sets it to '{}'".format(
                            table, key, field, value, sub_intf_table, key, sub_intf[field]))
                    else:
                        self.configDB.mod_entry(sub_intf_table, key, {field: value})
                        sub_intf[field] = value
                        log.log_notice("Moved {} '{}' from {}|{} to {}|{}".format(
                            field, value, table, key, sub_intf_table, key))
                    self.configDB.set_entry(table, key, rest if rest or key in table_addressed else None)
                except Exception as e:
                    log.log_error("Failed to migrate {} of {}|{}: {}".format(field, table, key, str(e)))

    def yang_models_have_sub_interface_link_local(self):
        """Say whether this image's VLAN_SUB_INTERFACE model has ipv6_use_link_local_only."""
        sy = self.load_yang_models()
        try:
            model = sy.confDbYangMap.get('VLAN_SUB_INTERFACE') if sy is not None else None
            return model is not None and any(
                leaf.keyword() == 'leaf' and leaf.name() == 'ipv6_use_link_local_only'
                for entry in model['container'].children() for leaf in entry.children())
        except Exception as e:
            log.log_error(f"Failed to read the VLAN_SUB_INTERFACE model: {str(e)}")
            return False

>>>>>>> 6e675517 (NOS-24280: [db_migrator] Raise a prefix-set masklength range low bound to the prefix length (#1523))
    def version_unknown(self):
        """
        version_unknown tracks all SONiC versions that doesn't have a version
        string defined in config_DB.
        Nothing can be assumped when migrating from this version to the next
        version.
        Any migration operation needs to test if the DB is in expected format
        before migrating date to the next version.
        """

        log.log_info('Handling version_unknown')

        # NOTE: Uncomment next 3 lines of code when the migration code is in
        #       place. Note that returning specific string is intentional,
        #       here we only intended to migrade to DB version 1.0.1.
        #       If new DB version is added in the future, the incremental
        #       upgrade will take care of the subsequent migrations.
        self.migrate_pfc_wd_table()
        self.migrate_interface_table()
        self.migrate_intf_table()
        self.set_version('version_1_0_2')
        return 'version_1_0_2'

    def version_1_0_1(self):
        """
        Version 1_0_1.
        """
        log.log_info('Handling version_1_0_1')

        self.migrate_interface_table()
        self.migrate_intf_table()
        self.set_version('version_1_0_2')
        return 'version_1_0_2'

    def version_1_0_2(self):
        """
        Version 1_0_2.
        """
        log.log_info('Handling version_1_0_2')
        # Check ASIC type, if Mellanox platform then need DB migration
        if self.asic_type == "mellanox":
            if self.mellanox_buffer_migrator.mlnx_migrate_buffer_pool_size('version_1_0_2', 'version_1_0_3') \
               and self.mellanox_buffer_migrator.mlnx_flush_new_buffer_configuration():
                self.set_version('version_1_0_3')
        else:
            self.set_version('version_1_0_3')
        return 'version_1_0_3'

    def version_1_0_3(self):
        """
        Version 1_0_3.
        """
        log.log_info('Handling version_1_0_3')

        self.migrate_feature_table()

        # Check ASIC type, if Mellanox platform then need DB migration
        if self.asic_type == "mellanox":
            if self.mellanox_buffer_migrator.mlnx_migrate_buffer_pool_size('version_1_0_3', 'version_1_0_4') \
               and self.mellanox_buffer_migrator.mlnx_migrate_buffer_profile('version_1_0_3', 'version_1_0_4') \
               and self.mellanox_buffer_migrator.mlnx_flush_new_buffer_configuration():
                self.set_version('version_1_0_4')
        else:
            self.set_version('version_1_0_4')

        return 'version_1_0_4'

    def version_1_0_4(self):
        """
        Version 1_0_4.
        """
        log.log_info('Handling version_1_0_4')

        # Check ASIC type, if Mellanox platform then need DB migration
        if self.asic_type == "mellanox":
            if self.mellanox_buffer_migrator.mlnx_migrate_buffer_pool_size('version_1_0_4', 'version_1_0_5') \
               and self.mellanox_buffer_migrator.mlnx_migrate_buffer_profile('version_1_0_4', 'version_1_0_5') \
               and self.mellanox_buffer_migrator.mlnx_flush_new_buffer_configuration():
                self.set_version('version_1_0_5')
        else:
            self.set_version('version_1_0_5')

        return 'version_1_0_5'

    def version_1_0_5(self):
        """
        Version 1_0_5.
        """
        log.log_info('Handling version_1_0_5')

        # Check ASIC type, if Mellanox platform then need DB migration
        if self.asic_type == "mellanox":
            if self.mellanox_buffer_migrator.mlnx_migrate_buffer_pool_size('version_1_0_5', 'version_1_0_6') \
               and self.mellanox_buffer_migrator.mlnx_migrate_buffer_profile('version_1_0_5', 'version_1_0_6') \
               and self.mellanox_buffer_migrator.mlnx_flush_new_buffer_configuration():
                self.set_version('version_1_0_6')
        else:
            self.set_version('version_1_0_6')

        return 'version_1_0_6'

    def version_1_0_6(self):
        """
        Version 1_0_6.
        """
        log.log_info('Handling version_1_0_6')
        if self.asic_type == "mellanox":
            speed_list = self.mellanox_buffer_migrator.default_speed_list
            cable_len_list = self.mellanox_buffer_migrator.default_cable_len_list
            buffer_pools = self.configDB.get_table('BUFFER_POOL')
            buffer_profiles = self.configDB.get_table('BUFFER_PROFILE')
            buffer_pgs = self.configDB.get_table('BUFFER_PG')
            abandon_method = self.mellanox_buffer_migrator.mlnx_abandon_pending_buffer_configuration
            append_method = self.mellanox_buffer_migrator.mlnx_append_item_on_pending_configuration_list

            if self.mellanox_buffer_migrator.mlnx_migrate_buffer_pool_size('version_1_0_6', 'version_2_0_0') \
               and self.mellanox_buffer_migrator.mlnx_migrate_buffer_profile('version_1_0_6', 'version_2_0_0') \
               and (not self.mellanox_buffer_migrator.mlnx_is_buffer_model_dynamic() or \
                    self.migrate_config_db_buffer_tables_for_dynamic_calculation(speed_list, cable_len_list, '0', abandon_method, append_method)) \
               and self.mellanox_buffer_migrator.mlnx_flush_new_buffer_configuration() \
               and self.prepare_dynamic_buffer_for_warm_reboot(buffer_pools, buffer_profiles, buffer_pgs):
                self.set_version('version_2_0_0')
        else:
            self.prepare_dynamic_buffer_for_warm_reboot()

            metadata = self.configDB.get_entry('DEVICE_METADATA', 'localhost')
            metadata['buffer_model'] = 'traditional'
            self.configDB.set_entry('DEVICE_METADATA', 'localhost', metadata)
            log.log_notice('Setting buffer_model to traditional')

            self.set_version('version_2_0_0')

        return 'version_2_0_0'

    def version_2_0_0(self):
        """
        Version 2_0_0
        """
        log.log_info('Handling version_2_0_0')
        self.migrate_port_qos_map_global()
        self.set_version('version_2_0_1')
        return 'version_2_0_1'

    def version_2_0_1(self):
        """
        Handle and migrate missing config that results from cross branch upgrade to
        202012 as target.
        """
        log.log_info('Handling version_2_0_1')
        self.migrate_vxlan_config()
        self.migrate_restapi()
        self.migrate_console_switch()
        self.migrate_device_metadata()

        self.set_version('version_2_0_2')
        return 'version_2_0_2'

    def version_2_0_2(self):
        """
        Version 2_0_2
        This is the latest version for 202012 branch
        """
        log.log_info('Handling version_2_0_2')
        self.set_version('version_3_0_0')
        return 'version_3_0_0'

    def version_3_0_0(self):
        """
        Version 3_0_0.
        """
        log.log_info('Handling version_3_0_0')
        self.migrate_config_db_port_table_for_auto_neg()
        self.migrate_config_db_port_table_for_dhcp_rate_limit()
        self.set_version('version_3_0_1')
        return 'version_3_0_1'

    def version_3_0_1(self):
        """
        Version 3_0_1.
        """
        log.log_info('Handling version_3_0_1')
        warmreboot_state = self.stateDB.get(self.stateDB.STATE_DB, 'WARM_RESTART_ENABLE_TABLE|system', 'enable')

        if warmreboot_state != 'true':
            portchannel_table = self.configDB.get_table('PORTCHANNEL')
            for name, data in portchannel_table.items():
                data['lacp_key'] = 'auto'
                self.configDB.set_entry('PORTCHANNEL', name, data)
        self.set_version('version_3_0_2')
        return 'version_3_0_2'

    def version_3_0_2(self):
        """
        Version 3_0_2.
        """
        log.log_info('Handling version_3_0_2')
        self.migrate_qos_fieldval_reference_format()
        self.set_version('version_3_0_3')
        return 'version_3_0_3'


    def version_3_0_3(self):
        """
        Version 3_0_3
        """
        log.log_info('Handling version_3_0_3')
        if self.asic_type == "mellanox":
            self.mellanox_buffer_migrator.mlnx_reclaiming_unused_buffer()
        self.set_version('version_3_0_4')
        return 'version_3_0_4'

    def version_3_0_4(self):
        """
        Version 3_0_4
        """
        log.log_info('Handling version_3_0_4')
        # Migrate "pfc_enable" to "pfc_enable" and "pfcwd_sw_enable"
        # 1. pfc_enable means enable pfc on certain queues
        # 2. pfcwd_sw_enable means enable PFC software watchdog on certain queues
        # By default, PFC software watchdog is enabled on all pfc enabled queues.
        qos_maps = self.configDB.get_table('PORT_QOS_MAP')
        for k, v in qos_maps.items():
            if 'pfc_enable' in v:
                v['pfcwd_sw_enable'] = v['pfc_enable']
                self.configDB.set_entry('PORT_QOS_MAP', k, v)
        self.set_version('version_3_0_5')
        return 'version_3_0_5'

    def version_3_0_5(self):
        """
        Version 3_0_5
        """
        log.log_info('Handling version_3_0_5')
        # Removing LOGLEVEL DB and moving it's content to CONFIG DB
        # Removing Jinja2_cache
        warmreboot_state = self.stateDB.get(self.stateDB.STATE_DB, 'WARM_RESTART_ENABLE_TABLE|system', 'enable')
        if warmreboot_state == 'true':
            table_name = "LOGGER"
            loglevel_field = "LOGLEVEL"
            logoutput_field = "LOGOUTPUT"
            keys = self.loglevelDB.keys(self.loglevelDB.LOGLEVEL_DB, "*")
            if keys is not None:
                for key in keys:
                    try:
                        if key != "JINJA2_CACHE":
                            fvs = self.loglevelDB.get_all(self.loglevelDB.LOGLEVEL_DB, key)
                            component = key.split(":")[1]
                            loglevel = fvs[loglevel_field]
                            logoutput = fvs[logoutput_field]
                            self.configDB.set(self.configDB.CONFIG_DB, '{}|{}'.format(table_name, component), loglevel_field, loglevel)
                            self.configDB.set(self.configDB.CONFIG_DB, '{}|{}'.format(table_name, component), logoutput_field, logoutput)
                    except Exception as err:
                        log.log_warning(
                            'Error occurred during LOGLEVEL_DB migration for {}. '
                            'Ignoring key {}'.format(err, key))
                    finally:
                        self.loglevelDB.delete(self.loglevelDB.LOGLEVEL_DB, key)
        self.set_version('version_3_0_6')
        return 'version_3_0_6'

    def version_3_0_6(self):
        """
        Version 3_0_6
        """

        log.log_info('Handling version_3_0_6')
        self.set_version('version_3_0_7')
        return 'version_3_0_7'

    def version_3_0_7(self):
        """
        Version 3_0_7
        This is the latest version for 202205 branch
        """

        log.log_info('Handling version_3_0_7')
        self.set_version('version_4_0_0')
        return 'version_4_0_0'

    def version_4_0_0(self):
        """
        Version 4_0_0.
        """
        log.log_info('Handling version_4_0_0')
        # Update state-db fast-reboot entry to enable if set to enable fast-reboot finalizer when using upgrade with fast-reboot
        # since upgrading from previous version FAST_REBOOT table will be deleted when the timer will expire.
        # reading FAST_REBOOT table can't be done with stateDB.get as it uses hget behind the scenes and the table structure is
        # not using hash and won't work.
        # FAST_REBOOT table exists only if fast-reboot was triggered.
        keys = self.stateDB.keys(self.stateDB.STATE_DB, "FAST_RESTART_ENABLE_TABLE|system")
        if not keys:
            keys = self.stateDB.keys(self.stateDB.STATE_DB, "FAST_REBOOT|system")
            if keys:
                enable_state = 'true'
            else:
                enable_state = 'false'
            self.stateDB.set(self.stateDB.STATE_DB, 'FAST_RESTART_ENABLE_TABLE|system', 'enable', enable_state)
        self.set_version('version_4_0_1')
        return 'version_4_0_1'

    def version_4_0_1(self):
        """
        Version 4_0_1.
        """
        log.log_info('Handling version_4_0_1')

        self.migrate_feature_timer()
        self.set_version('version_4_0_2')
        return 'version_4_0_2'

    def version_4_0_2(self):
        """
        Version 4_0_2.
        """
        log.log_info('Handling version_4_0_2')
        if self.stateDB.keys(self.stateDB.STATE_DB, "FAST_REBOOT|system"):
            self.migrate_config_db_flex_counter_delay_status()

        self.set_version('version_4_0_3')
        return 'version_4_0_3'

    def version_4_0_3(self):
        """
        Version 4_0_3.
        """
        log.log_info('Handling version_4_0_3')

        self.set_version('version_202305_01')
        return 'version_202305_01'

    def check_has_sonic_dhcpv4_relay_flag(self):
        device_metadata_table = self.configDB.get_table("DEVICE_METADATA")
        dhcp_relay_feature = device_metadata_table.get("localhost", {})
        if dhcp_relay_feature.get("has_sonic_dhcpv4_relay") == "True":
            return True
        return False

    def version_202305_01(self):
        """
        Version 202305_01.
        This is current last erversion for 202305 branch
        """
        log.log_info('Handling version_202305_01')
        if self.check_has_sonic_dhcpv4_relay_flag():
            log.log_info("Triggering migrate_dhcp_servers_to_dhcpv4_relay()")
            self.migrate_dhcp_servers_to_dhcpv4_relay()

        self.set_version('version_202311_01')
        return 'version_202311_01'

    def version_202311_01(self):
        """
        Version 202311_01.
        """
        log.log_info('Handling version_202311_01')

        # Updating DNS nameserver
        self.migrate_dns_nameserver()

        self.migrate_sflow_table()
        if self.check_has_sonic_dhcpv4_relay_flag():
            log.log_info("Triggering migrate_dhcp_servers_to_dhcpv4_relay()")
            self.migrate_dhcp_servers_to_dhcpv4_relay()

        self.set_version('version_202311_02')
        return 'version_202311_02'

    def version_202311_02(self):
        """
        Version 202311_02.
        """
        log.log_info('Handling version_202311_02')
        # Update GNMI table
        self.migrate_gnmi()
        if self.check_has_sonic_dhcpv4_relay_flag():
            log.log_info("Triggering migrate_dhcp_servers_to_dhcpv4_relay()")
            self.migrate_dhcp_servers_to_dhcpv4_relay()

        self.set_version('version_202311_03')
        return 'version_202311_03'

    def version_202311_03(self):
        """
        Version 202311_03.
        This is current last erversion for 202311 branch
        """
        log.log_info('Handling version_202311_03')
        if self.check_has_sonic_dhcpv4_relay_flag():
            log.log_info("Triggering migrate_dhcp_servers_to_dhcpv4_relay()")
            self.migrate_dhcp_servers_to_dhcpv4_relay()

        self.set_version('version_202405_01')
        return 'version_202405_01'

    def version_202405_01(self):
        """
        Version 202405_01.
        """
        log.log_info('Handling version_202405_01')
        if self.check_has_sonic_dhcpv4_relay_flag():
            log.log_info("Triggering migrate_dhcp_servers_to_dhcpv4_relay()")
            self.migrate_dhcp_servers_to_dhcpv4_relay()

        self.set_version('version_202405_02')
        return 'version_202405_02'

    def version_202405_02(self):
        """
        Version 202405_02.
        """
        log.log_info('Handling version_202405_02')
        if self.check_has_sonic_dhcpv4_relay_flag():
            log.log_info("Triggering migrate_dhcp_servers_to_dhcpv4_relay()")
            self.migrate_dhcp_servers_to_dhcpv4_relay()

        self.migrate_ipinip_tunnel()
        self.set_version('version_202411_01')
        return 'version_202411_01'

    def version_202411_01(self):
        """
        Version 202411_01.
        """
        log.log_info('Handling version_202411_01')
        if self.check_has_sonic_dhcpv4_relay_flag():
            log.log_info("Triggering migrate_dhcp_servers_to_dhcpv4_relay()")
            self.migrate_dhcp_servers_to_dhcpv4_relay()

        self.set_version('version_202411_02')
        return 'version_202411_02'

    def version_202411_02(self):
        """
        Version 202411_02.
        """
        log.log_info('Handling version_202411_02')
        if self.check_has_sonic_dhcpv4_relay_flag():
            log.log_info("Triggering migrate_dhcp_servers_to_dhcpv4_relay()")
            self.migrate_dhcp_servers_to_dhcpv4_relay()

        self.set_version('version_202505_01')
        return 'version_202505_01'

    def version_202505_01(self):
        """
        Version 202505_01
        """
        log.log_info('Handling version_202505_01')
        if self.check_has_sonic_dhcpv4_relay_flag():
            log.log_info("Triggering migrate_dhcp_servers_to_dhcpv4_relay()")
            self.migrate_dhcp_servers_to_dhcpv4_relay()

        self.migrate_flex_counter_delay_status_removal()
        self.set_version('version_202511_01')
        return 'version_202511_01'

    def version_202511_01(self):
        """
        Version 202511_01
        """
        log.log_info('Handling version_202511_01')
        if self.asic_type == "mellanox":
            self.migrate_ipinip_tunnel_ecn_mode_mellanox()
        self.set_version('version_202605_01')
        return 'version_202605_01'

    def version_202605_01(self):
        """
        Version 202605_01
<<<<<<< HEAD
        """
        log.log_info('Handling version_202605_01')
=======

        Terminal handler, so this runs on every boot and
        migrate_route_performance_knobs, migrate_bgp_neighbor_peer_type_asn_conflict,
        migrate_remove_switchport_mode, migrate_router_interface_vlan_conflicts,
        migrate_vlan_mtu_conflicts, migrate_orphaned_stp_rows,
        migrate_orphaned_vxlan_tunnel_maps, migrate_evpn_nvo_kernel_mode,
        migrate_empty_queue_rows,
        migrate_voq_local_key_prefix, migrate_missing_recycle_ports, migrate_orphaned_queue_rows,
        migrate_extra_system_ports, migrate_system_port_ids, migrate_missing_recycle_system_ports,
        migrate_switch_trimming_fixed_size,
        migrate_port_qos_map_global_unsupported, migrate_pfc_asym_unsupported,
        migrate_empty_bgp_auth_password,
        migrate_malformed_prefix_masklength_range,
        migrate_sub_interface_ipv6_use_link_local_only,
        migrate_prefix_low_bound_below_prefix_length,
        migrate_legacy_static_routes, migrate_dangling_interface_references,
        migrate_bmp_collector_refusals,
        migrate_logger_require_manual_refresh, migrate_snmp_vrf_conflicts,
        migrate_headroom_type_outside_dynamic_model,
        migrate_banner_login_default,
        migrate_crm_ipmc_free_threshold,
        migrate_ctrlplane_acl_duplicate_priority and
        migrate_hw_sflow_collectors have to stay idempotent.

        No version bump, because there is nothing to gain from one. The stamp
        only reaches disk through 'config save', so a bumped chain would keep
        re-running until saved exactly as this does, and leaving it alone keeps
        master and 202605 on the same stamp.
        """
        log.log_info('Handling version_202605_01')
        self.migrate_route_performance_knobs()
        self.migrate_bgp_neighbor_peer_type_asn_conflict()
        self.migrate_remove_switchport_mode()
        self.migrate_router_interface_vlan_conflicts()
        self.migrate_vlan_mtu_conflicts()
        self.migrate_orphaned_stp_rows()
        # Before the NVO step, which counts a map on another tunnel.
        self.migrate_orphaned_vxlan_tunnel_maps()
        self.migrate_evpn_nvo_kernel_mode()
        self.migrate_empty_queue_rows()
        # Rekey first: a queue row under a former hostname is only checked
        # against PORT once it is bare.
        self.migrate_voq_local_key_prefix()
        self.migrate_missing_recycle_ports()
        self.migrate_orphaned_queue_rows()
        self.migrate_extra_system_ports()
        self.migrate_system_port_ids()
        self.migrate_missing_recycle_system_ports()
        self.migrate_switch_trimming_fixed_size()
        self.migrate_port_qos_map_global_unsupported()
        self.migrate_pfc_asym_unsupported()
        self.migrate_empty_bgp_auth_password()
        self.migrate_malformed_prefix_masklength_range()
        self.migrate_sub_interface_ipv6_use_link_local_only()
        self.migrate_prefix_low_bound_below_prefix_length()
        # Before the dangling step, which checks the interface of each nexthop row.
        self.migrate_legacy_static_routes()
        self.migrate_dangling_interface_references()
        self.migrate_bmp_collector_refusals()
        self.migrate_logger_require_manual_refresh()
        self.migrate_snmp_vrf_conflicts()
        self.migrate_headroom_type_outside_dynamic_model()
        self.migrate_banner_login_default()
        self.migrate_crm_ipmc_free_threshold()
        self.migrate_ctrlplane_acl_duplicate_priority()
        self.migrate_hw_sflow_collectors()
>>>>>>> 6e675517 (NOS-24280: [db_migrator] Raise a prefix-set masklength range low bound to the prefix length (#1523))
        return None

    def get_version(self):
        version = self.configDB.get_entry(self.TABLE_NAME, self.TABLE_KEY)
        if version and version[self.TABLE_FIELD]:
            return version[self.TABLE_FIELD]

        return 'version_unknown'

    def set_version(self, version=None):
        if not version:
            version = self.CURRENT_VERSION
        log.log_info('Setting version to ' + version)
        entry = { self.TABLE_FIELD : version }
        self.configDB.set_entry(self.TABLE_NAME, self.TABLE_KEY, entry)

    def common_migration_ops(self):
        try:
            with open(INIT_CFG_FILE) as f:
                init_db = json.load(f)
        except Exception as e:
            raise Exception(str(e))

        for init_cfg_table, table_val in init_db.items():
            log.log_info("Migrating table {} from INIT_CFG to config_db".format(init_cfg_table))
            for key in table_val:
                curr_cfg = self.configDB.get_entry(init_cfg_table, key)
                init_cfg = table_val[key]

                # Override init config with current config.
                # This will leave new fields from init_config
                # in new_config, but not override existing configuration.
                new_cfg = {**init_cfg, **curr_cfg}
                self.configDB.set_entry(init_cfg_table, key, new_cfg)

        # init_cfg.json lists FEATURE|telemetry only on images that still ship the telemetry container
        if 'telemetry' not in init_db.get('FEATURE', {}):
            self.migrate_telemetry_to_gnmi()

        # Avoiding copp table migration is platform specific at the moment as I understood this might cause issues for some
        # vendors, probably Broadcom. This change can be checked with any specific vendor and if this works fine the platform
        # condition can be modified and extend. If no vendor has an issue with not clearing copp tables the condition can be
        # removed together with calling to migrate_copp_table function.
        if self.asic_type != "mellanox":
            self.migrate_copp_table()
        if self.asic_type == "broadcom" and 'Force10-S6100' in str(self.hwsku):
            self.migrate_mgmt_ports_on_s6100()
        else:
            log.log_notice("Asic Type: {}, Hwsku: {}".format(self.asic_type, self.hwsku))

        # Updating edgezone aggregator cable length config for T0 devices
        self.update_edgezone_aggregator_config()
        # update FRR config mode based on minigraph parser on target image
        self.migrate_routing_config_mode()

        self.migrate_tacplus()
        self.migrate_aaa()

    def migrate(self):
        version = self.get_version()
        log.log_info('Upgrading from version ' + version)
        while version:
            next_version = getattr(self, version)()
            if next_version == version:
                raise Exception('Version migrate from %s stuck in same version' % version)
            version = next_version
        # Perform common migration ops
        self.common_migration_ops()

def main():
    try:
        parser = argparse.ArgumentParser()

        parser.add_argument('-o',
                            dest='operation',
                            metavar='operation (migrate, set_version, get_version)',
                            type = str,
                            required = False,
                            choices=['migrate', 'set_version', 'get_version'],
                            help = 'operation to perform [default: get_version]',
                            default='get_version')
        parser.add_argument('-s',
                        dest='socket',
                        metavar='unix socket',
                        type = str,
                        required = False,
                        help = 'the unix socket that the desired database listens on',
                        default = None )
        parser.add_argument('-n',
                        dest='namespace',
                        metavar='asic namespace',
                        type = str,
                        required = False,
                        help = 'The asic namespace whose DB instance we need to connect',
                        default = None )
        args = parser.parse_args()
        operation = args.operation
        socket_path = args.socket
        namespace = args.namespace

        # Can't load global config base on the result of is_multi_asic(), because on multi-asic device, when db_migrate.py
        # run on the local database, ASIC instance will have not created the /var/run/redis0/sonic-db/database-config.json
        if args.namespace is not None:
            if not SonicDBConfig.isGlobalInit():
                SonicDBConfig.initializeGlobalConfig()
        else:
            if not SonicDBConfig.isInit():
                SonicDBConfig.initialize()

        if socket_path:
            dbmgtr = DBMigrator(namespace, socket=socket_path)
        else:
            dbmgtr = DBMigrator(namespace)

        result = getattr(dbmgtr, operation)()
        if result:
            print(str(result))

    except Exception as e:
        log.log_error('Caught exception: ' + str(e))
        traceback.print_exc()
        print(str(e))
        parser.print_help()
        sys.exit(1)


if __name__ == "__main__":
    main()
