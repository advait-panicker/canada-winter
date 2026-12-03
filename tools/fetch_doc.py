"""Pull the group's "Winter Break" Google Doc as Markdown and show what changed.

No login or browser: uses the doc's public export URL.

  python tools/fetch_doc.py

Writes `Winter Break (doc).md` in the project root and prints a diff against the
previous pull, so you only read what changed.
"""
import difflib
import pathlib
import sys
import urllib.request

DOC_ID = "1VeWkfd8kUwye7qI7iD8YfHLBbN9QQCaIgKMV4qZOj8Q"
URL = f"https://docs.google.com/document/d/{DOC_ID}/export?format=md"
ROOT = pathlib.Path(__file__).resolve().parent.parent
OUT = ROOT / "Winter Break (doc).md"


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    req = urllib.request.Request(URL, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=60) as r:
        text = r.read().decode("utf-8")
    old = OUT.read_text(encoding="utf-8") if OUT.exists() else ""
    if text == old:
        print("No changes since the last pull.")
        return
    OUT.write_text(text, encoding="utf-8")
    if not old:
        print(f"First pull: saved {OUT.name} ({len(text.splitlines())} lines).")
        return
    diff = difflib.unified_diff(old.splitlines(), text.splitlines(), "previous", "now", lineterm="", n=1)
    print("\n".join(diff))


if __name__ == "__main__":
    main()
