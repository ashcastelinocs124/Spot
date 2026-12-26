import logging
import os
import sys
from pathlib import Path

from aiohttp import web

from .demo import fill
from .server import HERE, make_app
from .shop import Shop

ROOT = Path(__file__).parent.parent


def load_env(path):
    """Read NAME=value lines. Real environment variables win."""
    if path.exists():
        for line in path.read_text().splitlines():
            name, sep, value = line.strip().partition("=")
            if sep and not name.startswith("#"):
                os.environ.setdefault(name.strip(), value.strip().strip("\"'"))


def main():
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    logging.getLogger("aiohttp.access").setLevel(logging.WARNING)
    load_env(ROOT / ".env")
    key = os.environ.get("OPENAI_API_KEY", "").strip()
    port = int(os.environ.get("PORT", "8000"))
    demo = "--demo" in sys.argv[1:]
    data = ROOT / "data"
    if demo:  # made-up orders, kept well away from the real ones
        port, data = port + 1, data / "demo"
        data.mkdir(parents=True, exist_ok=True)
        (data / "spot.db").unlink(missing_ok=True)
        shop = Shop(data / "spot.db", HERE / "menu.json")
        fill(shop)
        shop.close()
        print("\nDemo mode, with made-up orders. Your real orders are not touched.")
    if not key:
        print(
            "\nOPENAI_API_KEY is missing, so Spot can't take orders yet.\n"
            f"Add a line OPENAI_API_KEY=your-key to {ROOT / '.env'}, then start Spot again.\n"
        )
    print(
        f"Customers: http://localhost:{port}\nBarista:   http://localhost:{port}/barista\n"
        f"Analytics: http://localhost:{port}/analytics\nPress Ctrl+C to stop."
    )
    base_url = (
        os.environ.get("OPENAI_BASE_URL", "https://api.openai.com").removesuffix("/").removesuffix("/v1")
    )
    web.run_app(
        make_app(data, key, base_url, demo=demo, live="--live" in sys.argv[1:]),
        host="127.0.0.1",
        port=port,
        print=None,
    )


if __name__ == "__main__":
    main()
