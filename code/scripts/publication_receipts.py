"""Terminal receipts for the paired publication controller, under its activation lock."""
import json
import re

RECEIPTS_TO_KEEP = 20
_REQUEST = re.compile(r"tfi-pair-publish-[0-9a-f]{32}")
_RESULT = re.compile(_REQUEST.pattern + r"-result\.json")


def managed_request(root, request, receipt):
    return (request.parent == root / "runtime" and _REQUEST.fullmatch(request.stem)
            and request.suffix == ".json" and not request.is_symlink()
            and receipt == request.with_name(request.stem + "-result.json"))


def compact(result):
    receipt = {key: result[key] for key in ("ok", "commit", "requested_commit", "components",
                                            "quiesced", "error", "release_event") if key in result}
    if "health" in result:
        # health() returns only after the deployment and all responding owners pass.
        receipt["health"] = {name: {"ok": value.get("ok", True)} for name, value in result["health"].items()}
    return receipt


def rotate(directory, newest):
    history = [p for p in directory.glob("tfi-pair-publish-*-result.json")
               if _RESULT.fullmatch(p.name) and p != newest and not p.is_symlink() and p.is_file()]
    history.sort(key=lambda p: (p.stat().st_mtime_ns, p.name), reverse=True)
    for path in history[RECEIPTS_TO_KEEP - 1:]:
        # A crash after receipt publication can leave a successful input waiting
        # for acknowledgment. Finish only the matching, terminal request.
        request = path.with_name(path.name.removesuffix("-result.json") + ".json")
        if request.is_file() and not request.is_symlink():
            saved = json.loads(path.read_text())
            if saved.get("ok") is True:
                pending = json.loads(request.read_text())
                if (pending.get("receipt") == str(path) and pending.get("commit")
                        and pending["commit"] == saved.get("requested_commit")):
                    request.unlink()
        path.unlink()
