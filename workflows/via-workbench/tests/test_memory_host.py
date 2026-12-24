"""Offline HTTP, isolated signer and native-reader fixtures. No solver or personal keys."""
import json
import sys
from pathlib import Path
import threading
import unittest
from unittest.mock import patch
from http.client import HTTPConnection

import test_memory_v1 as fixture
with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1]), *sys.path]):
    import serve
    import memory_host as host
    import memory_v1 as m
    import case_control as cases
    import sync


def channel(fn):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    key = Ed25519PrivateKey.generate()
    def exchange(challenge, payload):
        result = fn(challenge["op"], payload)
        return result, key.sign(host.canonical([challenge, result]))
    return key.public_key(), exchange


class Host(unittest.TestCase):
    def setUp(self):
        f = self.f = fixture.Integration()
        f.setUp()
        self.addCleanup(f.doCleanups)
        self.wb, self.ident = f.wb, f.h.ident
        db = self.wb.read()
        db["revision"] = 19
        db["caseVersions"][self.ident] = 7
        self.wb._save_records(db)
        s = self.server = serve.WorkbenchServer(0)
        s.workbench = self.wb
        self.addCleanup(s.server_close)
        thread = threading.Thread(target=s.serve_forever,args=(.01,),daemon=True)
        thread.start()
        self.addCleanup(thread.join, 2)
        self.addCleanup(s.shutdown)
        self.q = dict(action="memoryQuery",id=self.ident,caseRevision=7,target=f.target,
                      evidenceIds=["source"],candidates=[dict(key="one",parts=[f.p])])
        self.create = dict(action="correctionCreate",id=self.ident,caseRevision=7,requestId="new",
                           scope=m.scope(f.t),trigger=dict(feature="peak",role="exit"),
                           check="verifyReturn",kind="constraint")

    def post(self,b,status=200,**headers):
        conn = HTTPConnection(*self.server.server_address,timeout=5)
        try:
            h = {"Content-Type":"application/json","X-Via-Workbench":"1",
                 "X-Via-Selection":"task/"+self.ident,**headers}
            conn.request("POST","/api/memory",json.dumps(b).encode(),h)
            r = conn.getresponse()
            out = json.loads(r.read())
            self.assertEqual(r.status,status,out)
            return out
        finally:
            conn.close()

    def test_contract(self):
        before = self.wb.file.read_bytes()
        self.assertEqual(self.post(self.q)["checks"],["补证据"])
        self.post(dict(self.q,caseRevision=6),409)
        self.post(self.q,403,**{"X-Via-Selection":"task/other"})
        self.post(dict(self.q,snapshot=self.f.snap),400)
        self.post(dict(self.q,proof={}),400)
        self.post(dict(self.q,candidates=[dict(key="x",unit="mm",parts=[dict(self.f.p,unit="mil")])]),400)
        self.assertEqual(sync.call(self.server.server_port,self.q,memory=True)["caseRevision"],7)
        self.assertEqual(self.wb.file.read_bytes(),before)
        state = sync.call(self.server.server_port,dict(action="note",id=self.ident,revision=19,detail="offline"))
        self.assertEqual(state["revision"],20)
        self.assertNotIn("memoryV1",state["task"])
        self.assertEqual(sync.summary(state)["caseRevision"],8)

    def test_confirmation(self):
        self.server.dsh, self.server.host_key = True,"shared"
        def post(b,status=200):
            return self.post(b,status,**{"X-Via-Host":"shared"})
        before = self.wb.file.read_bytes()
        post(self.create,403)
        for op in host.OPS:
            post(dict(self.create,action=op,confirmed=True),403)
        ch = channel(lambda op,p:dict(actor="secure-user",approved=True))
        signed = []
        def capture(*args):
            signed.append(ch[1](*args))
            return signed[-1]
        with patch.object(host,"PANEL",(ch[0],capture)):
            post(dict(self.create,scope=dict(self.create["scope"],cycleId=99)),403)
            self.assertEqual(before,self.wb.file.read_bytes())
            first = post(self.create)
            post(self.create,403)
            listing = dict(action="correctionList",id=self.ident,caseRevision=8)
            self.assertTrue(post(listing)["events"][0]["active"])
            self.assertNotIn("secure-user",json.dumps(post(listing)))
            with patch.object(host,"PANEL",(ch[0],lambda *a:signed[0])):
                post(dict(self.create,requestId="other",caseRevision=8),403)
            for i,op in enumerate(("correctionDisable","correctionRevoke")):
                if i:
                    first = post(dict(self.create,requestId="second",caseRevision=9))
                post(dict(listing,action=op,scope=self.create["scope"],correctionId=first["correctionId"],
                          requestId=op,caseRevision=8+2*i,reason="private"))
                out = post(dict(listing,caseRevision=9+2*i))
                self.assertFalse(any(e["active"] for e in out["events"]))
                self.assertNotIn("private",json.dumps(out))
        self.assertNotIn("correctionsV1",self.wb.state()["task"])

    def test_cancel_expire_and_changed_revision(self):
        before = self.wb.file.read_bytes()
        with patch.object(host,"PANEL",channel(lambda op,p:dict(actor="user",approved=False))):
            self.post(self.create,403)
        with patch.object(host,"PANEL",channel(lambda op,p:dict(actor="user",approved=True))), \
                patch.object(host,"time") as clock:
            clock.time.side_effect=[0,61]
            self.post(self.create,403)
        self.assertEqual(before,self.wb.file.read_bytes())
        def change(op,p):
            sync.call(self.server.server_port,dict(action="note",id=self.ident,revision=19,detail="changed"))
            return dict(actor="user",approved=True)
        with patch.object(host,"PANEL",channel(change)):
            self.post(self.create,409)
        self.assertNotIn("correctionsV1",self.f.task())

    def test_claim(self):
        db=self.wb.read()
        db["claims"][self.ident]=dict(owner="owner",digest=cases._digest("a"*64))
        self.wb.write(db)
        self.server.dsh,self.server.host_key=True,"shared"
        q=dict(self.q,caseRevision=8)
        self.post(q,403)
        self.post(dict(q,claimKey="b"*64),403,**{"X-Via-Task":self.ident,"X-Via-Host":"shared"})
        self.post(dict(q,claimKey="a"*64),200,**{"X-Via-Task":self.ident,"X-Via-Host":"shared"})

    def reader(self,op,p):
        f=self.f
        if op=="inspect":
            return dict(f.snap,raw=f.base["raw"],receiptHash=f.base["receiptHash"])
        result=dict(entryHash=p["entryHash"],conditions=f.snap["conditions"],baseHash=f.ctx["baseHash"],
                    dependencies={},topology="a"*64,extraChanges=[],parts=[f.p])
        if op=="record":
            result.update(intentId=p["intentId"],receiptHash=p["receiptHash"],baseReceiptHash=f.base["receiptHash"],
                          baseConditions=f.snap["conditions"],raw=dict(baseTdr=f.base["raw"]["trialTdr"],
                          baseS4p=f.base["raw"]["trialS4p"],trialTdr=p["trialTdr"],trialS4p=p["trialS4p"]))
        return result

    def run_trial(self):
        before=self.wb.file.read_bytes()
        out=self.post(self.q)
        self.assertEqual(out["ranked"],["one"])
        self.assertEqual(before,self.wb.file.read_bytes())
        b=dict(self.q,action="memoryLock",ctx=out["ctx"],requestId="lock",key="one")
        lock=self.post(b)
        self.assertEqual(lock,self.post(b))
        self.post(dict(b,key="two"),409)
        self.assertEqual(m.active(self.f.task())["plannedHash"],self.f.key)
        self.f.h.trial(lockId=lock["lockId"], afterMil=7)
        self.f.h.dispatch()
        self.f.record(109,1.05)
        t=self.f.task()
        return m.sample(t,t["rounds"][-1])

    def test_signed_readback(self):
        with patch.object(host,"NATIVE",channel(self.reader)):
            s=self.run_trial()
            self.assertTrue(s["verified"],s["reason"])
            self.assertEqual(s["location"]["verdict"],"hit")
            self.assertEqual(s["response"]["featureAfterOhm"],109)
            out=self.post(dict(self.q,caseRevision=cases.version(self.wb.read(),self.ident)))
            self.assertEqual(out["duplicates"],["one"])

    def test_replay_and_noise_boundary(self):
        import replay_memory
        with patch.object(serve.Handler,"log_message"):
            out=replay_memory.replay()
        self.assertEqual([out[k] for k in ("queries","empty","unevaluable")],[7,1,8])
        self.assertEqual([v["rate"] for v in out["metrics"].values()],[1,1,0,0])
        self.assertEqual(replay_memory.calibration(),{"0.89":None,"0.90":None,"0.91":"0.254"})

    def test_extra_change(self):
        def changed(op,p):
            data=self.reader(op,p)
            if op=="record":
                data["extraChanges"]=["move"]
            return data
        with patch.object(host,"NATIVE",channel(changed)):
            self.assertFalse(self.run_trial()["verified"])
