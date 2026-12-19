"""Initialize the client-owned character pack from official CN data.

Fetches the official CN master database and unit icon bundles through the
pinned ``pcr-data`` package and writes ``assets/character-pack``.  Nothing is
shipped with the release; the pack is rebuilt when the database version or the
curated overrides change.
"""
import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from pcr_maa.character.dataset import (CharacterDataError, initialize_pack_sync,
                                       pack_status)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, help='checkout or player root (default: repository root)')
    parser.add_argument('--data-dir', type=Path, help='pcr-data cache directory (default: PCR_DATA_DIR or ~/.pcr_data)')
    parser.add_argument('--update', action='store_true', help='check the latest online database version first')
    parser.add_argument('--force', action='store_true', help='rebuild a pack that already exists')
    parser.add_argument('--status', action='store_true', help='show local status only; never touches the network')
    parser.add_argument('--json', action='store_true', help='emit one JSON object per line for the GUI pipe')
    args = parser.parse_args(argv)
    if args.status:
        print(json.dumps(pack_status(args.root), ensure_ascii=False, indent=(None if args.json else 2)))
        return 0

    def progress(stage, done, total):
        if args.json:
            print(json.dumps({'kind': 'progress', 'stage': stage, 'done': done, 'total': total},
                             ensure_ascii=False), flush=True)
            return
        label = '完成' if stage == 'done' else '[' + stage + ']'
        print(f'{label} {done}/{total}', flush=True)

    try:
        result = initialize_pack_sync(args.root, data_dir=args.data_dir, update=args.update,
                                      force=args.force, progress=progress)
    except CharacterDataError as error:
        if args.json:
            state = pack_status(args.root)
            print(json.dumps({'kind': 'error', 'reason': error.reason, 'detail': error.detail,
                              'localReady': bool(state.get('initialized'))},
                             ensure_ascii=False), flush=True)
            return 1
        print('角色数据初始化失败：' + str(error), file=sys.stderr)
        return 1
    except Exception as error:
        if args.json:
            state = pack_status(args.root)
            print(json.dumps({'kind': 'error', 'reason': 'character_data_unexpected',
                              'detail': type(error).__name__ + ': ' + str(error),
                              'localReady': bool(state.get('initialized'))},
                             ensure_ascii=False), flush=True)
            return 1
        raise
    if args.json:
        print(json.dumps({'kind': 'result', **result}, ensure_ascii=False), flush=True)
        return 0
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
