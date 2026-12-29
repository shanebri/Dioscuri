"""Gallery entries for the public page, taken from GitHub issues the owner has approved.

    python3 gallery.py review EVENT.json REPLY.md   # one issue event: add or remove an entry
    python3 gallery.py collect                      # write site/gallery.json from gallery/*.json

The issue text comes from a stranger. It is parsed as data, raced on the models here
(so the result on the card is ours, not the submitter's claim), and saved as it was
when the owner approved it. Later edits to the issue change nothing.
"""

import calendar
import json
import os
from pathlib import Path
import re
import sys
import tempfile
import time

HERE = Path(__file__).resolve().parent
ENTRIES = HERE / "gallery"
SITE = HERE / "site"
LIMIT = 60000
INTRO = "Submitted from the Bring your own .pio page. Please leave the text below as it is."
SECTION = re.compile(r"^### ([^\n]+)\n+(`{3,})[a-z]*\n(.*?)\n\2[ \t]*$", re.M | re.S)
TEXT = dict(title=80, by=60, about=400, link=300, license=60, program=80)


class Rejected(Exception):
    """The issue is not a usable submission. The message is shown to the submitter."""


def parse(body):
    """Issue text to its fields. Anything outside the expected sections is refused, so nothing
    can hide from the person approving it (in an HTML comment, for example)."""
    body = (body or "").replace("\r\n", "\n")
    sections = {}
    for name, _, content in SECTION.findall(body):
        if name in sections:
            raise Rejected(f"There are two sections called {name}.")
        sections[name] = content
    if SECTION.sub("", body).replace(INTRO, "", 1).strip():
        raise Rejected("There is text outside the sections the page wrote. Put extra remarks in a comment instead.")
    try:
        details = json.loads(sections.pop("Details"))
        source = sections.pop("Program")
    except KeyError as exc:
        raise Rejected(f"The {exc.args[0]} section is missing. Submit again from the page.") from exc
    except (ValueError, RecursionError) as exc:
        raise Rejected("The Details section is not valid JSON.") from exc
    if not isinstance(details, dict):
        raise Rejected("The Details section is not a JSON object.")
    host = {}
    for name, content in sections.items():
        if not name.startswith("File "):
            raise Rejected(f"Unknown section: {name}.")
        host[name[5:]] = content
    fields = {}
    for key, size in TEXT.items():
        value = details.get(key) or ""
        if not isinstance(value, str) or len(value) > size:
            raise Rejected(f"{key} must be text of at most {size} characters.")
        fields[key] = value.strip()
    if fields["link"] and not re.fullmatch(r"https://\S+", fields["link"]):
        raise Rejected("The link must start with https://")
    given, stim = details.get("settings") or {}, details.get("stimulus") or {}
    if not isinstance(given, dict) or not isinstance(stim, dict):
        raise Rejected("Settings and stimulus must be JSON objects.")
    if len(source) > LIMIT or len(host) > 12:
        raise Rejected("The submission is too large.")
    allowed = dict(tx=str, inputs=str, period=int, host_mode=str, ticks=int, align=bool)
    if any(k not in allowed or type(v) is not allowed[k] for k, v in stim.items()):
        raise Rejected("The stimulus has a field this page does not know.")
    return dict(fields, source=source, host=host, given=given, stim=stim)


def thumbnail(trace):
    """Two short traces for the card: the busiest output pin, on both chips."""
    if not trace:
        return []
    a, b = trace["a"], trace.get("b")
    if not trace["pins"]:
        return [[trace["inputs"][str(p["gpio"])][:160], ""] for p in trace["in_pins"][:1]]

    def flips(pin):
        return sum(x != y for x, y in zip(a[pin][:160], a[pin][1:160]))

    pins = sorted((str(p["gpio"]) for p in trace["pins"]), key=flips, reverse=True)[:2]
    at = max(0, trace["mismatches"][0][0] - 60) if trace["mismatches"] else 0
    return [[a[p][at:at + 160], b[p][at:at + 160] if b else ""] for p in pins]


def race(entry):
    """Run the submission on the same Python the page runs."""
    with tempfile.TemporaryDirectory() as folder:
        tools = Path(folder) / "tools"
        tools.mkdir()
        for name, text in json.loads((SITE / "python.json").read_text()).items():
            (tools / name).write_text(text)
        sys.path.insert(0, folder)
        try:
            from tools.pio_race import race_json

            request = dict(text=entry["source"], name=entry["program"] or None, settings=entry["given"], host=entry["host"])
            answer = json.loads(race_json(json.dumps({**request, **entry["stim"]})))
        except Exception as exc:  # any crash here is the submission's, and must not stop the reply
            raise Rejected(f"The race stopped with an error: {exc}") from exc
        finally:
            sys.path.remove(folder)
    if not answer["ok"]:
        raise Rejected(answer["error"])
    result = answer["result"]
    trace = result.get("trace")
    return dict(
        verdict=result["verdict"], ticks=trace["ticks"] if trace else 0, thumb=thumbnail(trace),
        bad=len(trace["mismatches"]) if trace and trace.get("b") is not None else None,
    )  # fmt: skip


def review(event):
    """Apply one issue event. Returns (changed, reply)."""
    issue = event["issue"]
    path = ENTRIES / f"{int(issue['number'])}.json"
    if event["action"] != "labeled":
        existed = path.exists()
        path.unlink(missing_ok=True)
        return existed, "Removed from the gallery." if existed and event["action"] == "unlabeled" else ""
    try:
        entry = parse(issue["body"])
        entry["result"] = race(entry)
    except Rejected as exc:
        reason = str(exc).replace("`", "'")[:600]
        return False, f"This could not be added to the gallery:\n\n```\n{reason}\n```\n"
    login = issue["user"]["login"]
    entry["by"] = f"{entry['by']} (@{login})" if entry["by"] else f"@{login}"
    entry["at"] = calendar.timegm(time.strptime(issue["created_at"], "%Y-%m-%dT%H:%M:%SZ")) * 1000
    ENTRIES.mkdir(exist_ok=True)
    path.write_text(json.dumps(entry, indent=1) + "\n")
    return True, "Added to the gallery. It appears on the page within a few minutes. To have it removed, ask here."


def collect(repository):
    entries = {f"issue{int(p.stem):06}": json.loads(p.read_text()) for p in ENTRIES.glob("*.json")}
    (SITE / "gallery.json").write_text(json.dumps(dict(repository=repository, entries=entries)))
    return len(entries)


if __name__ == "__main__":
    if sys.argv[1] == "review":
        changed, reply = review(json.loads(Path(sys.argv[2]).read_text()))
        Path(sys.argv[3]).write_text(reply)
        with open(os.environ.get("GITHUB_OUTPUT", os.devnull), "a") as out:
            out.write(f"changed={str(changed).lower()}\n")
    elif sys.argv[1] == "collect":
        print(collect(os.environ["GITHUB_REPOSITORY"]), "entries")
