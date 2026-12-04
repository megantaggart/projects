"""Agent-side NAS-only MR60BHA2 ESPHome preflight; --identify reads metadata only.

Run in an ordinary-user Linux zero-swap scope. This never subscribes to sensor
states/logs, opens serial, provides device time, or installs/updates firmware.
"""

import argparse
import asyncio
from contextlib import redirect_stderr, redirect_stdout
import json
import logging
import os
from pathlib import Path
import sys
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from healthdb import radar_esphome
from healthdb.storage import data_root, require_nas_path


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--identify", action="store_true", help="Explicit metadata-only API contact after NAS profile gates")
    args = parser.parse_args(argv)
    # This must precede private profile reads or dependency imports.
    radar_esphome.protect_runtime()
    logs = require_nas_path(data_root() / "devices" / "mr60bha2" / "identification")
    logs.mkdir(parents=True, exist_ok=True)
    log = require_nas_path(logs / (uuid4().hex + "-diagnostic.log"))
    with log.open("x", encoding="utf-8") as handle:
        logging.basicConfig(force=True, stream=handle, level=logging.WARNING)
        with redirect_stdout(handle), redirect_stderr(handle):
            try:
                result = (asyncio.run(radar_esphome.identify_from_profile()) if args.identify
                          else radar_esphome.preflight())
            except Exception as error:
                handle.write(type(error).__name__ + ": " + str(error) + "\n")
                result = {"status": "metadata_check_failed", "details_saved_on_nas": True,
                          "health_capture_enabled": False}
        handle.flush()
        os.fsync(handle.fileno())
    print(json.dumps(result, sort_keys=True))
    return 0 if result["status"] in ("metadata_preflight_ready", "metadata_saved_on_nas") else 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print('{"status":"metadata_check_interrupted"}')
        raise SystemExit(130)
    except Exception:
        # NAS/runtime failures never include a path, target, key or exception text.
        print('{"status":"metadata_check_failed","details_saved_on_nas":false}')
        raise SystemExit(1)
