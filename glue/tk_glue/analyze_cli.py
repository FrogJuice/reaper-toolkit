"""python -m tk_glue.analyze_cli <file> [--block N] [--out stats.json]"""
import argparse, json, sys
from .analysis import analyze_file

def main(argv=None):
    ap = argparse.ArgumentParser(description="Streaming track stats (analysis core v1)")
    ap.add_argument("file"); ap.add_argument("--block", type=int, default=65536); ap.add_argument("--out")
    a = ap.parse_args(argv)
    s = json.dumps(analyze_file(a.file, a.block), indent=1)
    (open(a.out, "w").write(s) if a.out else sys.stdout.write(s + "\n"))

if __name__ == "__main__":
    main()
