import argparse
import json
import logging
import time

from . import db


def main():
    p = argparse.ArgumentParser(prog="tenure")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("migrate")
    h = sub.add_parser("hire", help="create an employee from a role template and run its evals")
    h.add_argument("template")
    h.add_argument("--id")
    e = sub.add_parser("evals", help="re-run an employee's evals")
    e.add_argument("employee")
    sub.add_parser("worker")
    m = sub.add_parser("monitor")
    m.add_argument("--loop", action="store_true")
    sub.add_parser("status")
    a = p.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    db.migrate()
    if a.cmd == "hire":
        from .factory import hire
        print_eval(hire(a.template, a.id))
    elif a.cmd == "evals":
        from . import evals
        print_eval(evals.run(a.employee))
    elif a.cmd == "worker":
        from .worker import Worker
        Worker().run()
    elif a.cmd == "monitor":
        from . import monitor
        while True:
            for msg in monitor.check():
                print("ALERT", msg)
            if not a.loop:
                break
            time.sleep(60)
    elif a.cmd == "status":
        from .api import status
        print(json.dumps(status(), indent=2, default=str))


def print_eval(r: dict):
    for x in r["results"]:
        mark = "pass" if x["passed"] else "FAIL"
        print(f"  {mark}  {x['case']}" + ("" if x["passed"] else f"  ({'; '.join(x['why'])})"))
    print(f"{r['employee']} v{r['version']}: {r['passed']}/{r['cases']} passed, "
          f"${r['cost_usd']:.4f}, {r['seconds']}s"
          + ("  -> promoted to supervised" if r["promoted"] else ""))
