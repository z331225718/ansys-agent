"""离线原始 TDR 曲线，覆盖同窗峰谷、方向、噪声与回退后的出发版。"""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1]), *sys.path]):
    import tdr_flatness as tf


def signal(peak=4, valley=3, shift=0, offset=0):
    def triangle(i, center):
        return max(0, 1-abs(i-center)/10)
    return [(i, 90+offset+peak*triangle(i,20+shift)-valley*triangle(i,60)) for i in range(81)]


def measure(p, version="A", noise=.05, resolution=1):
    return tf.analyze(p, [0,80], 90, .05, version, noise, resolution)


class FlatnessTests(unittest.TestCase):
    def setUp(self):
        self.a = signal()
        self.base = measure(self.a)
        self.focus = dict(self.base["targets"][0],baseVersion="A")
        self.task = dict(rounds=[dict(number=0, version="A",verified=True,tdrFlatness=self.base)],
                         resumeVersion="A",frozenValues={"目标差分阻抗":90})

    def result(self, b, **options):
        return tf.compare(self.base, measure(b,"B"), self.focus, self.a, b, **options)

    def test_both_in_band(self):
        self.assertEqual([(f["aim"],f["timePs"],f["outside"]) for f in self.base["targets"]],
                         [("压峰",20,False),("抬谷",60,False)])
        self.assertEqual(self.base["metrics"]["spanOhm"],7)
        self.assertAlmostEqual(self.base["metrics"]["biasOhm"],10/81)
        self.assertAlmostEqual(self.base["metrics"]["rmsErrorOhm"]**2,
                               sum((z-90)**2 for x,z in self.a)/81)

    def test_platforms_noise_endpoints_and_bias(self):
        p = [(i,v) for i,v in enumerate([90,93,93,93,92.98,92.99,90,87,90,95])]
        m = tf.analyze(p, [0,9], 90, .05, "A", noise=.05)
        self.assertEqual([f["timePs"] for f in m["targets"]],[2,7])
        self.assertEqual(m["metrics"]["highOhm"],95)
        biased = measure(signal(0,0,offset=5))
        self.assertFalse(biased["targets"])
        self.assertEqual(biased["metrics"]["rippleOhm"],0)
        self.assertEqual(biased["metrics"]["biasOhm"],5)
        self.assertFalse(measure(signal(.03,.04))["targets"])
        self.assertFalse(measure(self.a, resolution=32)["targets"])

    def test_irregular_time_weight_and_clipping(self):
        m = tf.analyze([(-1,999),(0,90),(1,94),(4,90),(8,1)],[0,4],90,.05,"A")
        self.assertEqual((m["metrics"]["meanOhm"],m["metrics"]["rippleOhm"]),(92,2))
        self.assertIsNone(measure([(0,90),(80,94)]))
        self.assertIsNone(measure(self.a[1:]))
        self.assertIsNone(tf.window_for({},dict(tdrWindow="20 ns")))
        self.assertEqual(tf.window_for({},dict(tdrWindow="-10–80 ps")),[-10,80])

    def test_comparison(self):
        for b, code in [(signal(2),"improved"),(signal(3.98),"unchanged"),
                        (signal(4,1),"miss"),(signal(3,1),"miss"),
                        (signal(5),"worse"),(signal(1,4),"tradeoff"),
                        (signal(4,3,1),"unchanged"),(signal(0,3,offset=1.8),"tradeoff")]:
            with self.subTest(code=code):
                self.assertEqual(self.result(b)["code"],code)
        self.assertEqual(self.result(signal(1),dip=True)["code"],"dip")
        self.assertEqual(self.result(self.a[:5]+self.a[6:])["code"],"unknown")
        self.assertEqual(self.result(signal(2))["delta"]["spanOhm"],-2)

    def test_valley_and_incomplete_measurements(self):
        b = signal(4,1)
        f = dict(self.base["targets"][1], baseVersion="A")
        self.assertEqual(tf.compare(self.base,measure(b,"B"),f,self.a,b)["code"],"improved")
        for kwargs in [dict(noise=None),dict(resolution=None)]:
            self.assertEqual(tf.compare(measure(self.a,**kwargs),measure(b,"B",**kwargs),f,self.a,b)["code"],"review")
        self.assertEqual(tf.compare(self.base,measure(b,"B"),dict(f,inferred=True),self.a,b)["code"],"unbound")

    def test_overshoot_and_changed_grid(self):
        b = signal(1)
        b[21] = (21,84)
        self.assertEqual(self.result(b)["code"],"worse")
        b[30] = (30.1,90)
        self.assertEqual(self.result(b)["code"],"unknown")

    def test_smaller_neighbor_can_worsen_even_if_all_global_metrics_improve(self):
        def with_trough(p,d):
            return [(x,z-d*max(0,1-abs(x-40)/5)) for x,z in p]
        a = with_trough(self.a,1)
        b = with_trough(signal(1),2)
        before, after = measure(a), measure(b,"B")
        f = next(f for f in before["targets"] if f["feature"]=="peak")
        result = tf.compare(before, after, dict(f,baseVersion="A"), a, b)
        self.assertEqual(before["metrics"]["lowOhm"],after["metrics"]["lowOhm"])
        self.assertLess(result["delta"]["rippleOhm"],0)
        self.assertLess(result["delta"]["spanOhm"],0)
        self.assertEqual((result["code"],result["affectedPs"]),("tradeoff",40))

    def test_direction_uses_current_base_and_explicit_exception(self):
        expand = dict(kind="antiPad",beforeMil=8,afterMil=9)
        with self.assertRaisesRegex(ValueError,"首要目标"):
            tf.bind(self.task,{},expand,automatic=True)
        with self.assertRaisesRegex(ValueError,"动作与压峰"):
            tf.bind(self.task,dict(tdrFocus=self.focus["key"]),expand)
        tf.bind(self.task,dict(tdrFocus=self.base["targets"][1]["key"]),expand,automatic=True)
        self.assertEqual(expand["tdrFocus"]["aim"],"抬谷")
        add = dict(kind="nfp",beforeMil=0,afterMil=10)
        tf.bind(self.task,dict(tdrFocus=self.focus["key"]),add,automatic=True)
        self.assertEqual(add["tdrFocus"]["aim"],"压峰")
        with self.assertRaisesRegex(ValueError,"首要目标是抬谷"):
            self.task["rounds"][0]["tdrFlatness"] = measure(signal(1,3))
            tf.bind(self.task,{},add,automatic=True)
        self.task["rounds"][0]["tdrFlatness"] = self.base
        other = measure(signal(5),"B")
        other["response"] = dict(version="B",code="worse")
        self.task["rounds"].append(dict(number=1,version="B",tdrFlatness=other,verified=True))
        plan = tf.plan(self.task)
        self.assertEqual((plan["version"],plan["lastTrial"]["version"]),("A","B"))
        self.task["resumeVersion"] = "B"
        with self.assertRaisesRegex(ValueError,"出发版"):
            tf.bind(self.task,dict(tdrFocus=self.focus["key"]),add)
        self.task["roundStart"] = 1
        self.assertFalse(tf.plan(self.task)["available"])
