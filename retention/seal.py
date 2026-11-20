#!/usr/bin/env python3
"""把本人核准且主責去敏的乙候選接到當日封版。只寫收據，不開原件。"""
import argparse
import json
import os
from pathlib import Path

from transfer import Refused, json_object, pin_matches, pinned_json, read_bytes, sha, sync_directory, write_receipt


def promote(inventory, proposals, approved):
    paths = approved['files']
    if not isinstance(paths, dict) or not all(
        isinstance(name, str) and all(part not in {'', '.', '..'} for part in name.split('/'))
        and pin_matches(pin) for name, pin in paths.items()
    ):
        raise Refused('乙候選核准清單須填相對原機根的路徑及當天 SHA-256')
    rows = {row['path']: row for row in inventory['entries']}
    if len(rows) != len(inventory['entries']):
        raise Refused('當日清冊路徑重複')
    candidates = {proposal['path']: proposal for proposal in proposals}
    if len(candidates) != len(proposals):
        raise Refused('候選索引路徑重複')
    for name, pin in paths.items():
        row = rows.get('/' + name, {})
        proposal = candidates.get('/' + name, {})
        if (row.get('category') != 'W' or row.get('kind') != 'file' or row.get('unique_file') is not True
                or proposal.get('proposed') != 'B' or proposal.get('kind') != 'file'
                or any(row.get(key) != proposal.get(key) for key in ('group', 'bytes', 'mtime', 'mode'))
                or (proposal.get('expectedSha256') and proposal['expectedSha256'] != pin)
                or (row.get('sha256') and row['sha256'] != pin)):
            raise Refused('候選缺件、分類／當日 metadata 漂移或 SHA 不符')
        rows['/' + name] = {**row, 'category': 'B', 'sha256': pin,
                            'hash_status': 'approved-candidate-pin',
                            'reason': 'OPS-33 乙候選已單獨核准；封包仍需重驗實際 bytes'}
    return {**inventory, 'entries': list(rows.values())}


def validate_approved_selection(inventory, a, b, catalogs):
    if any(not row['path'].startswith('/') for row in inventory['entries']):
        raise Refused('封版清冊需要原機絕對路徑')
    rows = {row['path'][1:]: row for row in inventory['entries']}
    if len(rows) != len(inventory['entries']):
        raise Refused('封版清冊路徑重複')
    if not a or not catalogs <= b.keys() or a.keys() & b.keys():
        raise Refused('清單缺甲類、缺清冊或選檔索引，或甲乙路徑重複')
    for category, files in (('A', a), ('B', b)):
        for name, pin in files.items():
            if any(part in {'', '.', '..'} for part in name.split('/')) or not pin_matches(pin):
                raise Refused('選檔路徑越界或 SHA 不符格式')
            if category == 'B' and name in catalogs:
                continue
            row = rows.get(name, {})
            if row.get('category') != category or row.get('unique_file') is not True or row.get('kind') != 'file':
                raise Refused('選檔和當日清冊類別不符')
            if row.get('sha256') != pin:
                raise Refused('選檔 SHA 與當日封版清冊不符')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for option in ('day-inventory', 'selection', 'approved-candidates', 'output'):
        parser.add_argument('--' + option, required=True, type=Path)
    for option in ('day-inventory-pin', 'selection-pin', 'approved-candidates-pin'):
        parser.add_argument('--' + option, required=True)
    args = parser.parse_args()
    try:
        inventory = pinned_json(args.day_inventory, args.day_inventory_pin)
        if inventory.get('schema') != 'ops31-retention-v1':
            raise Refused('需要當日 OPS-31 格式清冊')
        approved = pinned_json(args.approved_candidates, args.approved_candidates_pin)
        raw = read_bytes(args.selection)
        if sha(raw) != args.selection_pin:
            raise Refused('候選索引與獨立 SHA 不符')
        sealed = promote(inventory, [json_object(line) for line in raw.splitlines()], approved)
        sealed['schema'] = 'ops33-sealed-retention-v1'
        if 'totals' in sealed:
            sealed['unsealedInventoryTotals'] = sealed.pop('totals')
        sealed['selectedCandidateSeal'] = {
            'dayInventorySha256': args.day_inventory_pin,
            'selectionSha256': args.selection_pin,
            'approvedCandidatesSha256': args.approved_candidates_pin,
            'promotedFiles': len(approved['files']),
        }
        os.umask(0o077)
        args.output.mkdir(mode=0o700)
        pin = write_receipt(args.output / 'inventory.json', sealed)
        with (args.output / 'SHA256SUMS').open('x') as stream:
            stream.write(f'{pin}  inventory.json\n')
            stream.flush()
            os.fsync(stream.fileno())
        sync_directory(args.output)
        print(f'PASS：{len(approved["files"])} 筆已核准的乙候選可進當日封版')
    except (OSError, ValueError, TypeError, KeyError) as exc:
        parser.exit(1, f'封版停止：{exc}\n')


if __name__ == '__main__':
    main()
