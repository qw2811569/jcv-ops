"""Validate the two ordered IMAP release descriptions before future SSH use.

This is parameter validation only. It neither proves owner approval nor verifies
archive bytes; native receipts and package validation remain mandatory.
"""
from copy import deepcopy
from datetime import date
import re

LEGACY_BASE = '7ac2b61667b36be241ae4e14e2e7503c12a8d74a496e106fbc8cb236a5365291'
RETIRED_LEDGER = '51baaa55fb782ca3d5e53fbef35a671fe6fa9c1e26a0794a7c39a8ac38255bb0'
PRE_ENTRY_FIX_SOURCE = '4c98f3a2defe9b652a281ae5484b23968e1825fa'


def require(value, reason):
    if not value:
        raise ValueError(reason)


def digest(value, key, length=64):
    require(isinstance(value, str) and re.fullmatch('[a-f0-9]{' + str(length) + '}', value)
            and value != '0' * length, 'missing_or_invalid:' + key)
    return value


def validate_profile(plan, profile):
    require(profile in {'c09', 'ledger'}, 'unknown_profile')
    require(isinstance(plan, dict) and plan.get('schema') == 'imap.ops11-ordered-release-plan/v1', 'plan_schema')
    release = plan.get(profile, {})
    require(isinstance(release, dict), 'profile_schema')
    release = deepcopy(release)
    for key in ['candidateSha256', 'manifestSha256', 'baselineSha256', 'rollbackSha256']:
        digest(release.get(key), profile + '.' + key)
    require(release['candidateSha256'] != RETIRED_LEDGER, 'retired_ledger_bundle')
    require(release['candidateSha256'] != release['baselineSha256'], 'candidate_is_baseline')
    require(release['rollbackSha256'] == release['baselineSha256'], 'rollback_must_match_baseline')
    point = release.get('restorePoint')
    require(isinstance(point, str) and re.fullmatch(r'/opt/jcv-imap/backups/ops11-[A-Za-z0-9+_-]+', point),
            'missing_or_invalid:' + profile + '.restorePoint')
    day = release.get('deploymentDate')
    require(isinstance(day, str) and re.fullmatch(r'\d{4}-\d{2}-\d{2}', day), 'deployment_date_required')
    date.fromisoformat(day)
    if profile == 'c09':
        require(release['baselineSha256'] == LEGACY_BASE, 'c09_baseline_mismatch')
        require(release.get('ledgerEnabled') is False, 'c09_must_not_enable_ledger')
        return release  # C09 can proceed while ledger/JC-58 package is pending.
    c09 = validate_profile(plan, 'c09')
    require(release.get('ledgerEnabled') is True, 'ledger_profile_required')
    require(release['baselineSha256'] == c09['candidateSha256'], 'ledger_must_build_on_c09')
    require(release['restorePoint'] != c09['restorePoint'], 'fresh_post_c09_restore_point_required')
    digest(release.get('sourceCommit'), 'ledger.sourceCommit', 40)
    digest(release.get('entrypointFixCommit'), 'ledger.entrypointFixCommit', 40)
    require(release['sourceCommit'] != PRE_ENTRY_FIX_SOURCE, 'await_jc58_source')
    require(release.get('lineageBaseCommit') == PRE_ENTRY_FIX_SOURCE, 'lineage_source_mismatch')
    return release


def allowed_actions(profile):
    require(profile in {'c09', 'ledger'}, 'unknown_profile')
    return {'stage', 'activate', 'rollback'} | ({'daily'} if profile == 'ledger' else set())
