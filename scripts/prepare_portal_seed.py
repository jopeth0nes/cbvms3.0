"""Create a fresh offline seed bundle for an empty student portal."""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.portal_seed import prepare


if __name__ == '__main__':
    parser = argparse.ArgumentParser(__doc__)
    parser.add_argument('--database', type=Path, required=True, help='Campus SQLite backup file')
    parser.add_argument('--output', type=Path, required=True, help='New private output directory')
    args = parser.parse_args()
    print(json.dumps(prepare(args.database, args.output)))
