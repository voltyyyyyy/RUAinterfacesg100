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
    args = parser.parse_args()
    adapter = None
    if args.adapter:
        module, sep, name = args.adapter.partition(":")
        if not module or not sep or not name:
            parser.error("Use --adapter module:factory")
        adapter = getattr(import_module(module), name)()
        if not isinstance(adapter, RobotAdapter) or not isinstance(adapter.capabilities, Capabilities):
            parser.error("Adapter factory must return a RobotAdapter with Capabilities")
    uvicorn.run(create_app(adapter), host=args.host, port=args.port, access_log=False)


if __name__ == "__main__":
    main()
