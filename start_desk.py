"""One-command launcher for AlphaDesk Paper Trading + Web Dashboard."""

from __future__ import annotations

import uvicorn


def main() -> None:
    print("Iniciando AlphaDesk Trading Lab en http://127.0.0.1:8787 (solo Paper Trading)...")
    uvicorn.run("backend.server:app", host="127.0.0.1", port=8787, reload=False)


if __name__ == "__main__":
    main()
