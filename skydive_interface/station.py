"""Launch from the Biyi checkout with SkyDive on PYTHONPATH."""

import argparse
import uvicorn
from skydive_interface.server import create_app
from skydive_interface.sg100 import Simulation


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8780)
    parser.add_argument("--hardware", action="store_true")
    parser.add_argument("--ip")
    parser.add_argument("--serial")
    parser.add_argument("--sdk-dir")
    parser.add_argument("--feedback-map")
    parser.add_argument("--head-serial")
    parser.add_argument("--wrist-serial")
    args = parser.parse_args()
    if args.hardware:
        if not (args.ip and args.serial and args.sdk_dir):
            parser.error("Hardware requires --ip, --serial and --sdk-dir")
        from skydive_interface.sg100_live import Hardware

        adapter = Hardware(
            args.ip,
            args.serial,
            args.sdk_dir,
            args.feedback_map,
            args.head_serial,
            args.wrist_serial,
        )
    else:
        adapter = Simulation()
    uvicorn.run(create_app(adapter), host="127.0.0.1", port=args.port, access_log=False)


if __name__ == "__main__":
    main()
