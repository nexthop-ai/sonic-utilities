# Copyright 2026 Nexthop Systems Inc. All rights reserved.
# SPDX-License-Identifier: Apache-2.0

import re
from collections import namedtuple

from utilities_common.router_interface_conflicts import key_parts

PREFIX_TABLE = 'PREFIX'

_BOUND = r'([0-9]|[1-9][0-9]|1[01][0-9]|12[0-8])'
_RANGE = re.compile(r'exact|' + _BOUND + r'\.\.' + _BOUND)

# Copied from sonic-routing-policy-sets.yang as libyang reports it, apart from
# whitespace: the rule plan_prefix_low_bound_raises acts on.
LOW_BOUND_MUST = ("current() = 'exact' or "
                  "number(substring-before(current(), '..')) >= number(substring-after(../ip_prefix, '/'))")


def _masklength_range_leaves(sy):
    model = sy.confDbYangMap.get(PREFIX_TABLE)
    if model is None:
        return []
    return [leaf for entry in model['container'].children() for leaf in entry.children()
            if leaf.keyword() == 'leaf' and leaf.name() == 'masklength_range']


def models_refuse_malformed_masklength_range(sy):
    """
    Whether the loaded models (a SonicYang) give the PREFIX masklength_range a
    pattern, on the leaf or through its typedef, and with it the musts
    masklength_range_refusal mirrors. Older models type it as a plain string
    and accept any value.
    """
    return any(any(leaf.type().pattern_details()) for leaf in _masklength_range_leaves(sy))


def _without_whitespace(xpath):
    return ''.join(xpath.split())


def models_refuse_low_bound_below_prefix_length(sy):
    """
    Whether the loaded models (a SonicYang) carry LOW_BOUND_MUST on the PREFIX
    masklength_range, however the model lays it out over lines and spaces.
    Older models accept a low bound below the prefix length.
    """
    must = _without_whitespace(LOW_BOUND_MUST)
    return any(must in map(_without_whitespace, leaf.must_conditions()) for leaf in _masklength_range_leaves(sy))


def masklength_range_refusal(ip_prefix, masklength_range):
    """
    Why a model that refuses malformed ranges refuses masklength_range on
    ip_prefix, or None when it accepts it: 'exact', or <low>..<high> with each
    bound 0 to 128, low <= high, high at least the prefix length, and high at
    most 32 for an IPv4 prefix.
    """
    if not _RANGE.fullmatch(masklength_range):
        return "is not 'exact' or <low>..<high> with bounds 0 to 128"
    if masklength_range == 'exact':
        return None
    low, high = (int(bound) for bound in masklength_range.split('..'))
    if low > high:
        return "has a low bound above its high bound"
    length = ip_prefix.partition('/')[2]
    if length.isdigit() and high < int(length):
        return "has a high bound below the prefix length"
    if ':' not in ip_prefix and high > 32:
        return "has a high bound above 32 for an IPv4 prefix"
    return None


def prefix_row_refusal(key):
    """
    masklength_range_refusal for a PREFIX row's key, which ends in its
    ip_prefix and masklength_range with or without a sequence number before
    them; None for a key of any other shape.
    """
    if not isinstance(key, tuple) or len(key) < 3:
        return None
    return masklength_range_refusal(key[-2], key[-1])


def split_malformed_prefix_rows(config):
    """
    Split out each PREFIX row whose masklength_range prefix_row_refusal
    refuses, for models that pass models_refuse_malformed_masklength_range.

    config is one scope of a config file with '|'-joined keys, or CONFIG_DB
    tables with tuple keys; removed keeps each key as it was given. Returns
    (kept, removed, reasons). removed holds each dropped row in full, so it
    stays recoverable.
    """
    entries = config.get(PREFIX_TABLE)
    if not isinstance(entries, dict):
        return config, {}, []
    refused = [(key, reason) for key in sorted(entries)
               for reason in [prefix_row_refusal(tuple(key_parts(key)))] if reason]
    if not refused:
        return config, {}, []
    dropped = {key for key, _ in refused}
    kept = dict(config)
    kept[PREFIX_TABLE] = {key: value for key, value in entries.items() if key not in dropped}
    removed = {PREFIX_TABLE: {key: entries[key] for key, _ in refused}}
    reasons = ["{}|{} dropped: its masklength_range {}".format(PREFIX_TABLE, '|'.join(key_parts(key)), reason)
               for key, reason in refused]
    return kept, removed, reasons


def raised_masklength_range(ip_prefix, masklength_range):
    """
    The range masklength_range becomes with its low bound raised to the prefix
    length of ip_prefix, or None when nothing needs raising. Only a range
    masklength_range_refusal accepts is raised. A prefix shorter than ip_prefix
    cannot fall inside it, so the raised range matches exactly what the
    original did.
    """
    if masklength_range == 'exact' or masklength_range_refusal(ip_prefix, masklength_range):
        return None
    length = ip_prefix.partition('/')[2]
    low, high = masklength_range.split('..')
    if not length.isdigit() or int(low) >= int(length):
        return None
    return '{}..{}'.format(int(length), high)


# One PREFIX row's repair. A moved row has the key and entry it is written as;
# a dropped row has raised_key and raised_entry None.
PrefixRaise = namedtuple('PrefixRaise', ['key', 'raised_key', 'raised_entry', 'reason', 'conflicts'])


def _action(row):
    return row.get('action', 'permit')


def plan_prefix_low_bound_raises(entries):
    """
    A PrefixRaise for each PREFIX row whose masklength_range low bound is below
    the prefix length: the range is part of the key, so the row moves to the
    key with the bound raised. It is dropped instead when the entries already
    hold that key, or a row raised earlier in key order takes it: both rows
    match the same prefixes and the key holds one. conflicts is True when the
    row keeping the key has a different action.

    entries maps '|'-joined or tuple keys to rows; raised_key takes the same form.
    """
    holders = dict(entries)
    plan = []
    for key in sorted(entries):
        parts = key_parts(key)
        if len(parts) < 3:
            continue
        masklength_range = raised_masklength_range(parts[-2], parts[-1])
        if masklength_range is None:
            continue
        raised_parts = parts[:-1] + [masklength_range]
        raised_key = tuple(raised_parts) if isinstance(key, tuple) else '|'.join(raised_parts)
        name = '{}|{}'.format(PREFIX_TABLE, '|'.join(parts))
        raised_name = '{}|{}'.format(PREFIX_TABLE, '|'.join(raised_parts))
        if raised_key in holders:
            action, kept_action = _action(entries[key]), _action(holders[raised_key])
            reason = '{} dropped: with its low bound raised to the prefix length it is {}, which the config ' \
                     'already holds'.format(name, raised_name)
            if action != kept_action:
                reason += ' with action {} rather than {}'.format(kept_action, action)
            plan.append(PrefixRaise(key, None, None, reason, action != kept_action))
        else:
            raised_entry = dict(entries[key])
            # A key leaf written as a field overrides the key.
            if 'masklength_range' in raised_entry:
                raised_entry['masklength_range'] = masklength_range
            holders[raised_key] = raised_entry
            plan.append(PrefixRaise(key, raised_key, raised_entry,
                                    '{} moved to {}: a masklength_range low bound below the prefix length '
                                    'matches nothing more'.format(name, raised_name), False))
    return plan


def raise_prefix_low_bounds(config):
    """
    Apply plan_prefix_low_bound_raises to one scope of a config, for models
    that pass models_refuse_low_bound_below_prefix_length.

    config is one scope of a config file with '|'-joined keys, or CONFIG_DB
    tables with tuple keys. Returns (kept, raised, reasons). raised holds each
    moved or dropped row in full under its original key, so it stays
    recoverable.
    """
    entries = config.get(PREFIX_TABLE)
    if not isinstance(entries, dict):
        return config, {}, []
    plan = plan_prefix_low_bound_raises(entries)
    if not plan:
        return config, {}, []
    moved = {repair.key for repair in plan}
    rows = {key: value for key, value in entries.items() if key not in moved}
    rows.update((repair.raised_key, repair.raised_entry) for repair in plan if repair.raised_key is not None)
    kept = dict(config)
    kept[PREFIX_TABLE] = rows
    return kept, {PREFIX_TABLE: {key: entries[key] for key in moved}}, [repair.reason for repair in plan]
