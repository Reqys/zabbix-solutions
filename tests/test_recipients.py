"""Tests for who gets which email (plan_recipients / in_working_hours).

Run from the repository root:  python tests/test_recipients.py
"""
import os, sys, tempfile, datetime as dt

TMP = tempfile.mkdtemp()
os.environ["LOG_FILE"] = os.path.join(TMP, "test.log")
os.environ["CUSTOMERS_INI_PATH"] = os.path.join(TMP, "customers.ini")
os.environ["EMAIL_LANGUAGE"] = "tr"
with open(os.environ["CUSTOMERS_INI_PATH"], "w", encoding="utf-8") as f:
    f.write("""[team]
to = soc-noc@co.com
min_severity = warning

[customer_a]
to = noc@a.com
cc = it@a.com
bcc = audit@co.com
language = en
min_severity = high
working_hours = 1-5,09:00-18:00

[customer_b]
to = noc@b.com
""")
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import zabbix_graph_email as z

class FakeNow(dt.datetime):
    value = None
    @classmethod
    def now(cls, tz=None):
        return cls.value
z.datetime = FakeNow

MONDAY = dt.date(2026, 11, 30)
MONDAY -= dt.timedelta(days=MONDAY.isoweekday() - 1)

def at(day, hour, minute=0):  # day 1 = Monday ... 7 = Sunday
    d = MONDAY + dt.timedelta(days=day - 1)
    FakeNow.value = FakeNow(d.year, d.month, d.day, hour, minute)

failures = 0
def check(name, got, **expected):
    global failures
    bad = {k: (got[k], v) for k, v in expected.items() if got[k] != v}
    print(("FAIL " if bad else "ok   ") + name + (f"  {bad}" if bad else ""))
    failures += bool(bad)

HIGH, AVERAGE, INFO = 4, 3, 1
at(1, 10)   # Monday 10:00
check("customer, in hours, High -> customer + team in CC", z.plan_recipients("customer_a", HIGH),
      to=["noc@a.com"], cc=["it@a.com", "soc-noc@co.com"], bcc=["audit@co.com"], language="en")
check("customer, Average (below its High) -> team only", z.plan_recipients("customer_a", AVERAGE),
      to=["soc-noc@co.com"], cc=[], bcc=[], language="tr", notes=["customer_a skipped: below high"])
at(6, 10)   # Saturday
check("customer, weekend -> team only", z.plan_recipients("customer_a", HIGH),
      to=["soc-noc@co.com"], cc=[], notes=["customer_a skipped: outside working hours (1-5,09:00-18:00)"])
at(1, 18)   # Monday 18:00, end is exclusive
check("customer, 18:00 sharp -> team only", z.plan_recipients("customer_a", HIGH), to=["soc-noc@co.com"])
at(1, 8, 59)
check("customer, 08:59 -> team only", z.plan_recipients("customer_a", HIGH), to=["soc-noc@co.com"])
at(1, 10)
check("customer without limits, Information (below team) -> customer only",
      z.plan_recipients("customer_b", INFO), to=["noc@b.com"], cc=[], notes=["team skipped: below warning"])
check("unknown customer -> team only", z.plan_recipients("nobody", HIGH),
      to=["soc-noc@co.com"], notes=["customer 'nobody' is not in customers.ini"])
check("unknown customer, Information -> nobody", z.plan_recipients("nobody", INFO), to=[])
check("host without {$CUSTOMER_ID} (Zabbix passes the macro text) -> team only",
      z.plan_recipients("{$CUSTOMER_ID}", HIGH),
      to=["soc-noc@co.com"], cc=[], notes=["host has no {$CUSTOMER_ID}, sent to the team"])
check("address given (escalation/team) -> only that", z.plan_recipients("lead@co.com, boss@co.com", INFO),
      to=["lead@co.com", "boss@co.com"], cc=[], bcc=[])
at(6, 11)   # Saturday 11:00
check("working hours with two periods (Saturday 11:00)",
      {"r": z.in_working_hours("1-5,09:00-18:00;6,10:00-14:00", FakeNow.value)}, r=True)
for bad in ("high-ish", "1-5 09:00-18:00"):
    try:
        z.parse_severity(bad, "x") if bad == "high-ish" else z.in_working_hours(bad, FakeNow(2026, 12, 1, 10))
        print("FAIL no error for", bad); failures += 1
    except z.AlertError as e:
        print("ok   clear error:", e)
print("FAILURES:", failures)
sys.exit(failures)
