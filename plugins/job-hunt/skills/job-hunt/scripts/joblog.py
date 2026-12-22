#!/usr/bin/env python3
"""Application log: one CSV that prevents duplicates and gives honest counts.

  joblog.py LOG check  --company X [--role Y --location Z --url U --ref R]
  joblog.py LOG add    --company X --role Y --status STATUS [--sent YYYY-MM-DD --url
                       --ref --closes --location --pay --fit --source --proof --cv
                       --letter --answers --notes]
                       [--another]   (log it although it looks like a duplicate)
  joblog.py LOG update ID [--status ...] [--notes ...]   (notes are appended)
  joblog.py LOG list   [--status STATUS]
  joblog.py selftest

LOG is the path of the CSV; it is created on first add.
`check` lists earlier entries for the company. Exit codes: 0 = nothing similar,
1 = possible duplicate (or, without --role/--url/--ref, the company is known),
2 = error. Logging an application from the past? Give its date with --sent.
"""

import argparse
import csv
import datetime
import io
import os
import re
import sys
import tempfile
import unicodedata

STATUSES = [
    "lead",
    "submitted",
    "unconfirmed",
    "manual",
    "skipped",
    "rejected",
    "interview",
    "offer",
    "withdrawn",
]
# these set the sent date; an interview alone doesn't (a recruiter may have called first)
SENT = {"submitted", "unconfirmed"}
NOT_SENT = {"lead", "manual", "skipped"}
FIELDS = [
    "id",
    "date",
    "sent",
    "company",
    "role",
    "status",
    "ref",
    "closes",
    "location",
    "pay",
    "fit",
    "source",
    "url",
    "cv",
    "letter",
    "answers",
    "proof",
    "notes",
]
LEGAL = {
    "bv",
    "nv",
    "ltd",
    "limited",
    "inc",
    "llc",
    "gmbh",
    "ag",
    "sa",
    "plc",
    "srl",
    "sas",
}


def norm(s):
    s = unicodedata.normalize("NFKD", (s or "").casefold())
    s = "".join(c for c in s if not unicodedata.combining(c) and c not in ".'\u2019")
    words = re.findall(r"\w[\w+#]*", s)  # keep C++ and C# apart
    return " ".join(w for w in words if w not in LEGAL) or s.strip()


def same_url(a, b):
    a, b = ((x or "").strip().rstrip("/") for x in (a, b))
    return bool(a) and a == b


def same_ref(a, b):
    a, b = ((x or "").strip().casefold() for x in (a, b))
    return bool(a) and a == b


def load(path):
    if not os.path.exists(path):
        return []
    try:
        with open(path, newline="", encoding="utf-8-sig") as f:
            text = f.read()
    except UnicodeDecodeError:
        sys.exit(fail(f"{path} is not UTF-8. Save it as 'CSV UTF-8' and try again."))
    head = text.split("\n", 1)[0]
    # spreadsheets in many countries save with semicolons
    delim = ";" if head.count(";") > head.count(",") else ","
    raw = list(csv.DictReader(io.StringIO(text, newline=""), delimiter=delim))
    if raw and not {"id", "company", "role", "status"} <= set(raw[0]):
        sys.exit(fail(f"{path} is not an application log (columns are missing)."))
    rows = []
    seen = set()
    for n, x in enumerate(raw, 1):
        if any((v or "").strip() for v in x.pop(None, [])):
            sys.exit(
                fail(
                    f"{path}, entry {n}: more values than columns. "
                    "Fix that row first; nothing was changed."
                )
            )
        if not any(isinstance(v, str) and v.strip() for v in x.values()):
            continue
        num = (x.get("id") or "").strip()
        if not (num.isascii() and num.isdigit()) or num in seen:
            sys.exit(
                fail(
                    f"{path}, entry {n} ({x.get('company')}): id '{num}' is missing, "
                    "wrong or used twice. Fix that row first; nothing was changed."
                )
            )
        seen.add(num)
        x["id"] = num
        # undo the guard that save() puts before formula characters
        # and keep any columns the person added themselves
        keys = FIELDS + [k for k in x if k and k not in FIELDS]
        rows.append({k: re.sub(r"^'(?=[=+\-@\t\r])", "", x.get(k) or "") for k in keys})
    return rows


def fail(msg):
    print(msg, file=sys.stderr)
    return 2


def save(path, rows):
    folder = os.path.dirname(os.path.abspath(path))
    os.makedirs(folder, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=folder, suffix=".tmp")
    with os.fdopen(fd, "w", newline="", encoding="utf-8-sig") as f:
        extra = dict.fromkeys(k for x in rows for k in x if k not in FIELDS)
        w = csv.DictWriter(f, FIELDS + list(extra), restval="")
        w.writeheader()
        for x in rows:
            # values come from web pages: stop a spreadsheet running them as formulas
            w.writerow(
                {k: "'" + v if v[:1] in tuple("=+-@\t\r") else v for k, v in x.items()}
            )
    os.replace(tmp, path)


def matches(rows, company):
    c = norm(company)
    # whole-word containment, so "NHS" finds "NHS (Leeds Trust)"
    return [
        r
        for r in rows
        if f" {c} " in f" {norm(r['company'])} "
        or f" {norm(r['company'])} " in f" {c} "
    ]


def similar(r, o):
    """Possible duplicate. Reference numbers decide when both are known."""
    if r["ref"] and o.ref:
        return same_ref(r["ref"], o.ref)
    if o.role and norm(r["role"]) != norm(o.role):
        return False  # one careers page often serves several jobs
    places = norm(r["location"]), norm(o.location)
    return same_url(r["url"], o.url) or (
        bool(o.role) and (not all(places) or places[0] == places[1])
    )


def related(rows, o):
    known = matches(rows, o.company)
    return [
        r
        for r in rows
        if r in known or same_url(r["url"], o.url) or same_ref(r["ref"], o.ref)
    ]


def show(r):
    place = f" ({r['location']})" if r["location"] else ""
    return f"#{r['id']} {r['sent'] or r['date']} [{r['status']}] {r['role']} - {r['company']}{place}"


def stamp(r):
    if r["status"] in SENT and not r["sent"]:
        r["sent"] = datetime.date.today().isoformat()


def day(s):
    return datetime.date.fromisoformat(s).isoformat() if s else ""


def main(argv):
    if argv == ["selftest"]:
        return selftest()
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument("log")
    sub = p.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check")
    c.add_argument("--company", required=True)
    for f in ("role", "location", "url", "ref"):
        c.add_argument("--" + f, default="")
    extra = [f for f in FIELDS if f not in ("id", "date", "company", "role", "status")]
    a = sub.add_parser("add")
    a.add_argument("--company", required=True)
    a.add_argument("--role", required=True)
    a.add_argument("--status", choices=STATUSES, required=True)
    a.add_argument("--another", action="store_true")
    u = sub.add_parser("update")
    u.add_argument("id")
    u.add_argument("--status", choices=STATUSES)
    for f in extra:
        kind = day if f == "sent" else str
        a.add_argument("--" + f, default="", type=kind)
        u.add_argument("--" + f, type=kind)
    ls = sub.add_parser("list")
    ls.add_argument("--status", choices=STATUSES)
    o = p.parse_args(argv)
    rows = load(o.log)

    if o.cmd == "check":
        hits = related(rows, o)
        dup = [r for r in hits if similar(r, o)]
        for r in hits:
            print(show(r) + ("  <- POSSIBLE DUPLICATE" if r in dup else ""))
        if not hits:
            print("clear")
        return 1 if dup or (hits and not (o.role or o.url or o.ref)) else 0

    if o.cmd == "add":
        dup = [r for r in related(rows, o) if similar(r, o)]
        if dup and not o.another:
            print(
                "possible duplicate: use update, or --another if it's a different job: "
                + show(dup[0]),
                file=sys.stderr,
            )
            return 1
        r = {f: getattr(o, f, "") for f in FIELDS}
        r["id"] = str(max((int(x["id"]) for x in rows), default=0) + 1)
        r["date"] = datetime.date.today().isoformat()
        stamp(r)
        rows.append(r)
        save(o.log, rows)
        print(show(r))

    if o.cmd == "update":
        r = next((x for x in rows if x["id"] == o.id), None)
        if not r:
            return fail(f"no entry #{o.id}")
        if r["status"] == "unconfirmed" and o.status in NOT_SENT:
            r["sent"] = ""  # it turned out never to have gone out
        for f in ["status"] + extra:
            v = getattr(o, f)
            if v is None:
                continue
            if f == "notes" and r["notes"]:
                v = f"{r['notes']} | {datetime.date.today()}: {v}"
            r[f] = v
        stamp(r)
        save(o.log, rows)
        print(show(r))

    if o.cmd == "list":
        for r in rows:
            if not o.status or r["status"] == o.status:
                print(show(r))
        counts = {s: sum(r["status"] == s for r in rows) for s in STATUSES}
        print("--- " + ", ".join(f"{s}: {n}" for s, n in counts.items() if n))
        waiting = sum(r["status"] == "unconfirmed" for r in rows)
        print(
            f"applications sent: {sum(bool(r['sent']) and r['status'] != 'unconfirmed' for r in rows)}"
            + (
                f" (plus {waiting} unconfirmed: check these before sending more)"
                if waiting
                else ""
            )
        )
    return 0


def selftest():
    with tempfile.TemporaryDirectory() as d:
        log = os.path.join(d, "sub", "log.csv")

        def run(*a):
            return main([log, *a])

        def add(company, role, status, *a):
            return run(
                "add", "--company", company, "--role", role, "--status", status, *a
            )

        assert run("check", "--company", "Acme") == 0
        assert (
            add("Acme (Anvils) B.V.", "Nurse", "submitted", "--location", "Leeds") == 0
        )
        assert run("check", "--company", "acme") == 1
        assert run("check", "--company", "Ac") == 0
        assert run("check", "--company", "acme", "--role", "Cook") == 0
        assert run("check", "--company", "acme", "--role", "nurse") == 1
        assert add("Acme (Anvils)", "nurse", "lead") == 1
        assert (
            add("Acme", "Nurse", "lead", "--location", "York", "--url", "http://x/1/")
            == 0
        )
        assert add("Other name", "Nurse", "lead", "--url", "http://x/1") == 1
        assert (
            run("check", "--company", "Acme", "--role", "Cook", "--url", "http://x/1")
            == 0
        )
        assert add("Zürich & Co", "Cook", "manual", "--notes", '=1+1, "a"\nb') == 0
        assert run("check", "--company", "ZURICH", "--role", "cook") == 1
        assert run("update", "1", "--status", "interview", "--notes", "call") == 0
        assert run("update", "3", "--status", "withdrawn") == 0
        assert run("update", "9", "--status", "offer") == 2
        rows = load(log)
        assert [bool(r["sent"]) for r in rows] == [True, False, False]
        assert rows[2]["notes"].startswith("=1+1")
        with open(log, encoding="utf-8-sig") as f:
            assert "'=1+1" in f.read()
        # reference numbers beat titles; C++ is not C#; a crash mid-send leaves a trace
        assert add("Hosp", "Nurse", "unconfirmed", "--ref", "A-1") == 0
        assert run("check", "--company", "Hosp", "--role", "Nurse", "--ref", "A-2") == 0
        assert run("check", "--company", "Agency", "--role", "RN", "--ref", "a-1") == 1
        assert add("Agency", "RN", "lead", "--ref", "a-1") == 1
        assert not same_ref("REQ-AG-123", "REQ-123")
        assert (
            run("update", "4", "--status", "manual") == 0 and not load(log)[3]["sent"]
        )
        assert add("Dev", "C++ Developer", "lead", "--notes", "a\u2028b") == 0
        assert (
            add("Dev", "C# Developer", "lead") == 0
            and load(log)[4]["notes"] == "a\u2028b"
        )
        # as saved by a spreadsheet: semicolons, extra column, empty row
        with open(log, "w", encoding="utf-8-sig") as f:
            f.write("id;company;role;status;mine\n4;Bö;Cook;lead;x\n;;;;\n")
        assert add("New", "Cook", "lead") == 0 and [r["id"] for r in load(log)] == [
            "4",
            "5",
        ]
        assert load(log)[0]["mine"] == "x"
        # a damaged row stops everything instead of disappearing
        with open(log, "a", encoding="utf-8") as f:
            f.write("X,2026-01-01,,A,Cook,submitted\n")
        before = open(log, encoding="utf-8").read()
        try:
            add("Z", "Cook", "lead")
            raise AssertionError("damaged row accepted")
        except SystemExit as e:
            assert e.code == 2 and open(log, encoding="utf-8").read() == before
    print("selftest ok")
    return 0


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main(sys.argv[1:]))
