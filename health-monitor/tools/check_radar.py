"""Run a passive MR60BHA2 preparation capture on the NAS agent; deploy nothing."""

import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from healthdb.radar_mr60bha2 import capture_from_profile, preflight_profile


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", type=Path, help="Generic NAS profile path; defaults to devices/mr60bha2/profile.json")
    parser.add_argument("--capture", action="store_true", help="Capture only after all physical gates in the NAS profile are confirmed")
    parser.add_argument("--seconds", type=float, help="Bounded capture duration; otherwise use NAS profile")
    args = parser.parse_args(argv)
    result = (capture_from_profile(args.profile, seconds=args.seconds) if args.capture
              else preflight_profile(args.profile))
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print(json.dumps({"status": "capture_interrupted"}), file=sys.stderr)
        sys.exit(130)
    except Exception as error:
        # Detailed payloads and measurements belong only on NAS.
        print(json.dumps({"status": "capture_failed", "error_type": type(error).__name__}), file=sys.stderr)
        sys.exit(1)
