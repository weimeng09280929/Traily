"""Import authorized local journal channel data as an atomic JSON batch."""
import argparse
import json
import sqlite3
from pathlib import Path
from core.workspace.channel_evaluation import import_rows

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input",type=Path)
    parser.add_argument("--database",type=Path)
    args=parser.parse_args()
    try:
        print(json.dumps(import_rows(args.input,args.database),ensure_ascii=False))
    except (ValueError,OSError,sqlite3.Error) as exc:
        parser.exit(2,str(exc)+"\n")

if __name__=="__main__":
    main()
