import sys, os, time
REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for p in (REPO, os.path.join(REPO, "member1_network"), os.path.join(REPO, "member3_rules_engine")):
    if p not in sys.path: sys.path.insert(0, p)

results = []
def check(section, name, cond, detail=""):
    results.append((section, name, bool(cond), detail))
    print(("PASS" if cond else "FAIL"), f"[{section}]", name, ("- " + str(detail) if detail else ""))

def wait_for(cond, timeout, step=0.05):
    end = time.time() + timeout
    while time.time() < end:
        if cond(): return True
        time.sleep(step)
    return cond()

def summary():
    p = sum(1 for r in results if r[2]); print(f"\n{p}/{len(results)} passed")
