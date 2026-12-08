"""Report safe Qwen connectivity outcomes and run independent groups fail-fast."""
import json
import math
import os
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path


KNOWN_CODES = {
    "AccessDenied", "AccountOverdue", "Arrearage", "BadRequest", "DataInspectionFailed",
    "Forbidden", "InsufficientBalance", "InsufficientQuota", "InternalError", "InvalidApiKey",
    "InvalidParameter", "InvalidRequest", "ModelNotFound", "ModelUnavailable", "QuotaExceeded",
    "RateLimitExceeded", "RequestTimeOut", "Throttling", "Throttling.AllocationQuota",
    "Throttling.RateQuota", "Unauthorized", "insufficient_quota", "invalid_api_key",
    "model_not_found", "rate_limit_exceeded",
}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def probe():
    endpoint, token = (os.environ.get(k, "").strip() for k in ("ZVEC_GREP_ENDPOINT", "ZVEC_GREP_API_KEY"))
    if not token or not endpoint or urllib.parse.urlsplit(endpoint).scheme != "https":
        raise SystemExit("Qwen configuration requires both a key and an HTTPS endpoint")
    data = {"model":"qwen3.7-text-embedding", "input":["HTTP request"], "dimensions":1024, "encoding_format":"float"}
    req = urllib.request.Request(endpoint, data=json.dumps(data).encode(), headers={
        "Authorization":"Bearer " + token, "Content-Type":"application/json",
    })
    try:
        with urllib.request.build_opener(NoRedirect).open(req, timeout=60) as response:
            status = response.status
            value = json.load(response)["data"][0]["embedding"]
            if len(value) != 1024 or not all(isinstance(x, (float,int)) and math.isfinite(x) for x in value):
                raise ValueError("embedding shape")
    except urllib.error.HTTPError as exc:
        try:
            error = json.loads(exc.read(16384))
            code = error.get("error", error).get("code")
        except (TypeError, ValueError, AttributeError):
            code = None
        raise SystemExit(f"Qwen probe: HTTP {exc.code}, provider={code if isinstance(code, str) and code in KNOWN_CODES else 'unlisted'}")
    except (TimeoutError, urllib.error.URLError, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        raise SystemExit("Qwen transport failed: " + type(reason).__name__)
    except (ValueError, IndexError, KeyError, TypeError):
        raise SystemExit("Qwen returned a response without a valid 1024-dimensional vector")
    print(f"Qwen probe: HTTP {status}, 1024 finite values")


def summarize_failure(paths):
    statuses, codes = set(), set()
    for path in paths:
        if path.is_file():
            with path.open("rb") as f:
                f.seek(max(0, path.stat().st_size - 256000))
                data = f.read().decode(errors="replace")
            statuses.update(re.findall(r"\bstatus=([1-5]\d\d)\b", data))
            codes.update(set(re.findall(r"\bproviderCode=([A-Za-z0-9_.-]{1,60})\b", data)) & KNOWN_CODES)
    return f"HTTP={','.join(sorted(statuses)) or 'unavailable'} provider={','.join(sorted(codes)) or 'unlisted'}"


def rank(command):
    def option(name):
        return Path(command[command.index(name) + 1])
    tasks, work, out = option("--tasks"), option("--work"), option("--out")
    groups = {}
    for t in json.loads(tasks.read_text())["tasks"]:
        groups.setdefault(t["group"], []).append(t["key"])
    for group, keys in groups.items():
        if subprocess.run([sys.executable, *command, "--keys", *keys]).returncode:
            logs = list((work / group).glob("*.log"))
            for key in keys:
                logs.extend((out / key).glob("*.log"))
            raise SystemExit(f"{group} failed; {summarize_failure(logs)}")


if __name__ == "__main__":
    if sys.argv[1:] == ["probe"]:
        probe()
    elif sys.argv[1:2] == ["rank"]:
        rank(sys.argv[2:])
    else:
        raise SystemExit("usage: remote-check.py probe | rank RUN_SCRIPT RUN_ARGUMENTS...")
