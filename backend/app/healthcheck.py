import os
import sys
from http.client import HTTPConnection


def main() -> None:
    port = os.environ.get("UVICORN_PORT") or "8000"
    connection = HTTPConnection(f"127.0.0.1:{port}", timeout=5)
    connection.request("GET", "/healthz")
    sys.exit(connection.getresponse().status != 200)


if __name__ == "__main__":
    main()
