"""Command line for v2: python -m opspilot.v2 <seed|serve|retrieval>"""
import argparse
import sys

from ..config import Settings

LOCAL = {"127.0.0.1", "localhost", "::1"}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m opspilot.v2")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("seed", help="load the synthetic sample data into the local workspace")
    retrieval = commands.add_parser("retrieval", help="score search and abstention on the labelled set")
    retrieval.add_argument("--check", action="store_true", help="exit with an error if a dev floor is missed")
    retrieval.add_argument("--tune", action="store_true", help="choose the threshold from dev rows and print it")
    retrieval.add_argument("--out", help="result file (default evals/results/retrieval.json)")
    serve = commands.add_parser("serve", help="start the FastAPI back end")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8001)
    args = parser.parse_args(argv)
    if args.command == "retrieval":  # before the settings: no .env, no model, no database
        from . import retrieval_eval

        return retrieval_eval.main(args.check, args.tune, args.out)
    settings = Settings.from_env()

    if args.command == "seed":
        from .service import InboxService

        service = InboxService(settings)
        if not service.seed("local", only_if_new=True):
            print("The local workspace already has data. Delete opspilot-inbox.db to start again.")
            return 1
        print(f"Seeded the local workspace ({service.engine} engine). Now run: python -m opspilot.v2 serve")
        return 0

    if args.host not in LOCAL and not (settings.token or settings.demo):
        print("Set OPSPILOT_TOKEN before listening on a non-local address", file=sys.stderr)
        return 2
    import uvicorn  # only needed to serve

    from .app import create_app

    print(f"OpsPilot v2 ({settings.provider}) on http://{args.host}:{args.port}  (API docs: /api/docs)")
    uvicorn.run(create_app(settings), host=args.host, port=args.port, log_level="info")
    return 0


if __name__ == "__main__":
    sys.exit(main())
