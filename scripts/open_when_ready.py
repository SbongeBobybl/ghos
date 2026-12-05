from __future__ import annotations
import sys
from browser_launcher import open_browser, wait_until_ready

def main() -> int:
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8000
    if not wait_until_ready(port):
        print("Platform did not become ready; browser was not opened", file=sys.stderr)
        return 1
    return 0 if open_browser(f"http://127.0.0.1:{port}/#/overview") else 2

if __name__ == "__main__":
    raise SystemExit(main())
