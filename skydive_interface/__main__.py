import argparse
from importlib import import_module

import uvicorn

from .adapter import Capabilities, RobotAdapter
from .server import create_app


def main():
    parser = argparse.ArgumentParser(description="SkyDive Robot Use Agent Interface")
    parser.add_argument("--port", type=int, default=8780)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--adapter", metavar="MODULE:FACTORY",
                        help="Python adapter factory. Omit for the built-in simulator.")
    parser.add_argument("--sg100-library", help="Explicit read-only bridge library path")
    parser.add_argument("--sg100-port", help="Explicit SG100 serial port")
    parser.add_argument("--sg100-baud", type=int, default=1_000_000)
    parser.add_argument("--realman-host", help="Explicit read-only RealMan JSON host")
    parser.add_argument("--realman-port", type=int, default=8080)

    args = parser.parse_args()
    adapter = None
    if args.adapter:
        module, sep, name = args.adapter.partition(":")
        if not module or not sep or not name:
            parser.error("Use --adapter module:factory")
        adapter = getattr(import_module(module), name)()
        if not isinstance(adapter, RobotAdapter) or not isinstance(adapter.capabilities, Capabilities):
            parser.error("Adapter factory must return a RobotAdapter with Capabilities")
    if bool(args.sg100_library) != bool(args.sg100_port): parser.error("Specify both --sg100-library and --sg100-port")
    reader = None
    realman_reader = None
    try:
        if args.sg100_library:
            import ctypes; from .sg100_sdk_reader import SG100ReadOnly;
            reader = SG100ReadOnly(ctypes.CDLL(args.sg100_library), args.sg100_port, args.sg100_baud)
            reader.connect()
        if args.realman_host:
            from .realman_json_reader import create_reader
            realman_reader = create_reader(args.realman_host, args.realman_port)

        uvicorn.run(create_app(adapter, reader, realman_reader), host=args.host, port=args.port, access_log=False)
    finally:
        if reader is not None: reader.close()
        if realman_reader is not None: realman_reader.close()


if __name__ == "__main__":
    main()
