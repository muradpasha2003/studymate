"""docs/openapi.json must be what the app actually serves.

It was six paths behind: 21 in the file, 27 in the app, so anyone handed it as the API
contract was reading a document that did not describe the service.

    python -m pytest tests/test_openapi_current.py      # fails when it has drifted
    python tests/test_openapi_current.py --write        # regenerate it from the app
"""

import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DOC = os.path.join(ROOT, "docs", "openapi.json")


def served():
    if ROOT not in sys.path:
        sys.path.insert(0, ROOT)
    from studymate.app import app

    return app.openapi()


def committed():
    with open(DOC, encoding="utf-8") as f:
        return json.load(f)


def differences(live, doc):
    out = []
    live_paths, doc_paths = set(live.get("paths", {})), set(doc.get("paths", {}))
    for p in sorted(live_paths - doc_paths):
        out.append("in the app, not in the file: " + p)
    for p in sorted(doc_paths - live_paths):
        out.append("in the file, not in the app: " + p)
    for p in sorted(live_paths & doc_paths):
        if live["paths"][p] != doc["paths"][p]:
            out.append("described differently: " + p)
    if live.get("components") != doc.get("components"):
        out.append("components differ (schemas, parameters or security)")
    if not out and live != doc:
        out.append("the documents differ outside paths and components")
    return out


def test_docs_openapi_json_matches_the_app():
    problems = differences(served(), committed())
    assert not problems, (
        "docs/openapi.json no longer describes the app:\n  "
        + "\n  ".join(problems)
        + "\nFix with: python3 tests/test_openapi_current.py --write"
    )


if __name__ == "__main__":
    live = served()
    if "--write" in sys.argv:
        # indent=1 is the file's existing convention: it keeps a regeneration to the lines that
        # actually changed instead of reindenting every line and burying the difference.
        with open(DOC, "w", encoding="utf-8") as f:
            f.write(json.dumps(live, indent=1, ensure_ascii=False) + "\n")
        print("wrote " + os.path.relpath(DOC, ROOT))
        raise SystemExit(0)
    problems = differences(live, committed())
    for p in problems:
        print(" -", p)
    raise SystemExit(1 if problems else 0)
