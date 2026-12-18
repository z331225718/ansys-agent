"""在性状可控的只读 EDB 替身上核对阻抗计算和导入预检，不启动 Ansys。"""
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1]), *sys.path]):
    import fast_edb
    from impedance_calc.stackup import parse_stackup_xml
    import model_inputs
    import stackup_source


def material(er, sigma, loss=0):
    return NS(permittivity=er, conductivity=sigma, permeability=1, dielectric_loss_tangent=loss,
              magnetic_loss_tangent=0, dielectric_material_model=None)


def board():
    library = {"copper": material(0, 5.8e7), "FR&4": material(4.2, 0, .014)}
    layers = {
        "TOP": NS(type="signal", thickness=35e-6, material="COPPER", dielectric_fill="FR&4",
                  roughness_enabled=True, get_roughness_model=lambda face: NS(roughness=1.2e-6)),
        "D1": NS(type="dielectric", thickness=90e-6, material="FR&4"),
        "L02_GND": NS(type="signal", thickness=17.5e-6, material="COPPER", dielectric_fill=None,
                      roughness_enabled=False)
    }
    stack = NS(mode="Laminate", layers=layers, signal_layers=["TOP", "L02_GND"])
    return NS(isreadonly=True, stackup=stack, materials=NS(materials=library),
              edb_value=lambda mm: NS(ToDouble=lambda: float(mm.removesuffix("mm")) / 1000))


class StackupSourceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.output = Path(temp.name) / "stack.xml"
        self.db = board()

    def test_calculator_and_workbench_share_one_file(self):
        signals = stackup_source.export(self.db, self.output)
        raw = self.output.read_bytes()
        self.assertEqual(signals, ["TOP", "L02_GND"])
        doc = parse_stackup_xml(raw)
        self.assertEqual(doc.warnings, [])
        self.assertEqual([l.name for l in doc.conductors], signals)
        self.assertEqual(doc.auto_references("TOP"), (None, "L02_GND"))
        self.assertEqual(doc.layers[0].roughness_um, (1.2, 1.2, 1.2))
        self.assertEqual(doc.layers[0].fill_material, "FR&4")
        self.assertEqual(doc.materials["FR&4"].loss_tangent_value, .014)
        self.assertEqual(doc.materials["COPPER"].conductivity_value, 5.8e7)
        self.assertAlmostEqual(doc.total_thickness_m, .0001425)
        counts = model_inputs.stackup_counts(model_inputs.parse_xml(raw), len(signals))
        self.assertEqual(counts, dict(entries=3, signal=2, dielectric=1))
        verified = fast_edb._stackup(self.db, dict(path=self.output))
        self.assertAlmostEqual(verified["stackupReadback"]["thickness_m"], doc.total_thickness_m)

    def test_only_external_zero_thickness_air_placeholders_are_omitted(self):
        air = NS(type="dielectric", thickness=0, material="Air")
        self.db.stackup.layers = {"air1": air, **self.db.stackup.layers, "air2": air}
        stackup_source.export(self.db, self.output)
        doc = parse_stackup_xml(self.output.read_bytes())
        self.assertEqual([l.name for l in doc.layers], ["TOP", "D1", "L02_GND"])
        self.assertEqual(len(self.db.stackup.layers), 5)

    def test_incomplete_or_ambiguous_data_never_exports(self):
        for change in (
            lambda db: setattr(db, "isreadonly", False),
            lambda db: setattr(db.stackup, "mode", "MultiZone"),
            lambda db: db.stackup.signal_layers.reverse(),
            lambda db: setattr(db.stackup.layers["D1"], "thickness", 0),
            lambda db: setattr(db.stackup.layers["TOP"], "thickness", float("nan")),
            lambda db: setattr(db.stackup.layers["TOP"], "dielectric_fill", "missing"),
            lambda db: db.materials.materials.update(COPPER=material(0, 1)),
            lambda db: setattr(db.materials.materials["FR&4"], "permittivity", 0),
            lambda db: setattr(db.materials.materials["FR&4"], "dielectric_material_model", object()),
        ):
            with self.subTest(change=change):
                db = board()
                change(db)
                with self.assertRaises(ValueError):
                    stackup_source.export(db, self.output)
                self.assertFalse(self.output.exists())

    def test_never_overwrites_or_writes_inside_aedb(self):
        self.output.write_bytes(b"original")
        with self.assertRaises(FileExistsError):
            stackup_source.export(self.db, self.output)
        self.assertEqual(self.output.read_bytes(), b"original")
        source = self.output.parent / "source.aedb"
        source.mkdir()
        with self.assertRaisesRegex(ValueError, "AEDB"):
            stackup_source.export(self.db, source / "stack.xml")
        self.assertFalse(list(source.iterdir()))
