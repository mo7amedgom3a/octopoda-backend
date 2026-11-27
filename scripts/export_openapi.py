"""Write the OpenAPI schema to openapi.json (consumed by the frontend codegen)."""

import json
import sys
from pathlib import Path

from app.main import create_app


def main() -> None:
    out = Path(sys.argv[1] if len(sys.argv) > 1 else "openapi.json")
    out.write_text(json.dumps(create_app().openapi(), indent=2))
    print(f"wrote {out}")


if __name__ == "__main__":
    main()
