"""CLI entry point; close Master Control and stop all workers first."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from pipeline.privacy_revocation import main
if __name__ == '__main__':
    raise SystemExit(main())
