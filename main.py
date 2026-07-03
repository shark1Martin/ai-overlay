"""Entry point: launch the assistant's web UI.

    python main.py            -> http://127.0.0.1:8300
    python main.py --port N   -> custom port
"""

import argparse

import uvicorn


def main() -> None:
    parser = argparse.ArgumentParser(description="Desktop assistant web UI")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8300)
    args = parser.parse_args()
    print(f"Desktop Assistant UI: http://{args.host}:{args.port}")
    uvicorn.run("webui.app:app", host=args.host, port=args.port)


if __name__ == "__main__":
    main()
