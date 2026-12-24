"""Chronological synthetic replay. Run from via-workbench with python tests/replay_memory.py."""
from copy import deepcopy
import json
from unittest.mock import patch

import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import test_memory_host as http

f = http.fixture
m, c = f.m, f.c


def replay():
    counts = {key:[0,0] for key in ("knownMiss", "duplicate", "falseBlock", "unsupported")}
    queries = empty = unevaluable = 0

    def score(out, labels):
        nonlocal queries, empty, unevaluable
        queries += 1
        empty += int(not out["ranked"] and not out["duplicates"])
        for key, label in labels.items():
            if label is None:
                unevaluable += 1
                # A positive on an unlabeled candidate still needs contemporaneous support.
                if key in out["ranked"] and any(x["key"]==key and x["reason"]=="improved"
                                                for x in out["matches"]):
                    counts["unsupported"][0] += 1
                    counts["unsupported"][1] += 1
                continue
            reasons = {x["reason"] for x in out["matches"] if x["key"] == key}
            positive = "improved" in reasons and key in out["ranked"]
            repeat = key in out["duplicates"]
            relocate = "relocate" in reasons and not positive
            for metric, denom, error in (
                ("knownMiss",label=="miss",relocate),
                ("duplicate",label=="duplicate",repeat),
                ("falseBlock",label in {"neutral","support"},repeat or relocate),
                ("unsupported",positive,label!="support")):
                counts[metric][1] += int(denom)
                counts[metric][0] += int(denom and error)

    for scenario in ("worse","miss","improved"):
        h = http.Host()
        try:
            h.setUp()
            x = h.f
            with patch.object(http.host,"NATIVE",http.channel(h.reader)):
                # Baseline only. No later solve, winner or labels in query.
                q = deepcopy(h.q)
                before = h.post(q)
                score(before, {"one":None})
                assert not before["matches"] and before["ranked"] == ["one"]
                lock = h.post(dict(q, action="memoryLock", ctx=before["ctx"], requestId="plan", key="one"))
                x.h.trial(lockId=lock["lockId"], afterMil=7)
                x.h.dispatch()
                peak, scale = {"worse":(109,1.05),"miss":(106,1.05),"improved":(103,.95)}[scenario]
                body, folder = x.data(peak,scale)
                if scenario == "miss":
                    points = f.curve(106)
                    points[50][1] += 3
                    (folder/"Diff1_TDR.csv").write_text("Time [ps],TDRZ(Diff1) [ohm]\n"+
                        "".join(f"{i},{v}\n" for i,v in points),encoding="ascii")
                f.auto.act(x.wb,"autoRecord",**body)
                t = x.task()
                # Freeze actual resume identity, then generate the next candidate set.
                row, = [r for r in t["rounds"] if r["version"] == t["resumeVersion"]]
                x.base = m.sample(t,row)
                start = 7 if scenario=="improved" else 8
                assert row["number"] == int(start==7)
                x.snap.update(version=row["version"],entryHash=row["entryHash"],grid=x.base["grid"])
                g = x.snap["geometry"]["L2"]
                g.update(beforeMm=c.mm(start,"mil"),clearances={})
                choices = [7,6,9] if scenario=="worse" else [6,9]
                rows = []
                for end in choices:
                    p = dict(x.p,beforeMil=start,afterMil=end)
                    sig = c.action(c.parts(p),x.snap["layers"])
                    if sig not in g["clearances"]:
                        rows.append(dict(key=str(end),parts=[p]))
                        g["clearances"][sig] = ".11"
                q.update(caseRevision=http.cases.version(h.wb.read(),h.ident), candidates=rows)
                result = h.post(q)
                # Independent synthetic oracle: 8->7 already dispatched, +3 at 50 ps
                # missed by 10 ps; 106->103 with smaller S amplitudes supports shrinking.
                # Separate synthetic validation traces, never sent to inspect or register.
                control = f.curve(103 if start==7 else 106)
                measured = f.curve({"worse":110,"miss":106,"improved":101}[scenario])
                if scenario=="miss":
                    measured[50][1] += 4
                anchor = max(range(len(control)),key=lambda i:abs(control[i][1]-measured[i][1]))
                label = ("miss" if abs(anchor-40)>6 else
                         "support" if measured[40][1]<control[40][1] else "neutral")
                labels = {"6":label,"9":None}
                if scenario=="worse":
                    sub = t["rounds"][-1]["submission"]
                    assert sub["baseVersion"]==row["version"] and sub["queueReportHash"]
                    assert (sub["adjustment"]["beforeMil"],sub["adjustment"]["afterMil"])==(8,7)
                    labels["7"]="duplicate"
                score(result, labels)
                if scenario=="worse":
                    assert result["ranked"]==["9","6"]
                if scenario=="improved":
                    assert result["estimateMm"] is None
                if scenario=="miss":
                    with patch.object(http.host,"NATIVE",None):
                        score(h.post(q),{r["key"]:None for r in rows})
        finally:
            h.doCleanups()
    return dict(queries=queries,empty=empty,unevaluable=unevaluable,metrics={
        k:dict(numerator=n,denominator=d,rate=n/d if d else None) for k,(n,d) in counts.items()})


def calibration():
    out = {}
    for peak in (105.11,105.10,105.09):
        response = dict(neighbors=[],dip=False)
        loc,_ = m.compare(f.curve(106),f.curve(peak),f.target(),response)
        sample = dict(verified=True,joint=False,location=loc,response=response,
                      topologyBefore="a",topologyAfter="a",parts=c.parts(f.candidate()))
        out[f"{106-peak:.2f}"] = c.secant(sample,c.parts(f.candidate(9,10))[0],
                                          dict(stepMm=".1",minMm=".1",limitMm=".4"),.3)
    return out


if __name__=="__main__":
    with patch.object(http.serve.Handler,"log_message"):
        print(json.dumps(dict(synthetic=replay(),real=None,noiseSweep=calibration()),indent=2))
