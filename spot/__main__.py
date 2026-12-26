import logging
import os
from pathlib import Path

from aiohttp import web

from .server import make_app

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
    if not key:
        print(
            "\nOPENAI_API_KEY is missing, so Spot can't take orders yet.\n"
            f"Add a line OPENAI_API_KEY=your-key to {ROOT / '.env'}, then start Spot again.\n"
        )
    print(
        f"Customers: http://localhost:{port}\nBarista:   http://localhost:{port}/barista\nPress Ctrl+C to stop."
    )
    base_url = (
        os.environ.get("OPENAI_BASE_URL", "https://api.openai.com").removesuffix("/").removesuffix("/v1")
    )
    web.run_app(make_app(ROOT / "data", key, base_url), host="127.0.0.1", port=port, print=None)


if __name__ == "__main__":
    main()
