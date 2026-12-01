"""CLI for independent stage iteration and end-to-end public-data processing."""
import argparse
import json
from pathlib import Path

from .common import read_json, write_json
from .pipeline import (DEFAULT_PROTOCOL, generate_stage, load_case, prepare_stage,
                       protocol_from, run, selection_stage, verify)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("run", "stage1", "stage2"):
        sub = commands.add_parser(name)
        sub.add_argument("--output", required=True, type=Path)
        sub.add_argument("--protocol", type=Path)
        sub.add_argument("--case", required=True, type=Path) if name != "stage2" else sub.add_argument("--manifest", required=True, type=Path)
        if name != "stage1":
            sub.add_argument("--provider", type=Path)
            sub.add_argument("--allow-model-command", action="store_true")
    sub = commands.add_parser("stage3")
    sub.add_argument("--stage2", required=True, type=Path)
    sub.add_argument("--output", required=True, type=Path)
    sub = commands.add_parser("verify")
    sub.add_argument("--run", required=True, type=Path)
    sub = commands.add_parser("default-protocol")
    sub.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    try:
        if args.command == "default-protocol":
            write_json(args.output, DEFAULT_PROTOCOL)
            result = {"written": str(args.output)}
        elif args.command == "verify":
            result = verify(args.run)
        elif args.command == "stage3":
            result = selection_stage(args.stage2, args.output)
        else:
            protocol = protocol_from(args.protocol)
            if args.command == "stage1":
                result = prepare_stage(load_case(args.case), args.output, protocol["stage1"])
            else:
                provider = read_json(args.provider) if args.provider else None
                if protocol["arm"] == "structured" and provider is None:
                    raise ValueError("Structured generation needs an explicitly configured model command")
                if args.command == "run":
                    result = run(load_case(args.case), protocol, provider, args.output, args.allow_model_command)
                else:
                    result = generate_stage(args.manifest, args.output, protocol, provider, args.allow_model_command)
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0 if result.get("status") not in ("stopped", "partial") else 2
    except (ValueError, RuntimeError, OSError, KeyError, TypeError) as error:
        parser.exit(2, type(error).__name__ + ": " + str(error) + "\n")


if __name__ == "__main__":
    raise SystemExit(main())
