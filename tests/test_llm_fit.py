import unittest
from unittest.mock import MagicMock, patch

from smartprofiler.llm import FitThresholds, OllamaBackend, compare_models, estimate_fit
from smartprofiler.llm.backends import LLMBackend
from smartprofiler.llm.compare import COLUMNS, Comparison, ModelResult
from smartprofiler.llm.fit import (FAILED, NOT_INSTALLED, RISKY, SAFE, TIGHT, WONT_FIT, FitReport, FitResult,
                                   _mb, assess, fits_when_idle, from_comparison)

MB = 1024 * 1024
GB = 1024


def comparison(*rows):
    results = []
    for kw in rows:
        row = {k: None for k, _, _ in COLUMNS}
        row.update(kw)
        results.append(ModelResult(kw["model"], row=row))
    return Comparison(results)


def fake_vm(total_mb, available_mb):
    return MagicMock(total=total_mb * MB, available=available_mb * MB)


class TestAssess(unittest.TestCase):
    def test_levels(self):
        self.assertEqual(assess(4096)[0], SAFE)
        self.assertEqual(assess(2048)[0], SAFE)        # boundary is inclusive
        self.assertEqual(assess(2047)[0], TIGHT)
        self.assertEqual(assess(1024)[0], TIGHT)
        self.assertEqual(assess(1023)[0], RISKY)
        self.assertEqual(assess(240)[0], RISKY)          # the real 8 GB laptop case

    def test_reasons_mention_the_number(self):
        self.assertIn("240 MB", assess(240)[1])
        self.assertIn("1.50 GB", assess(1536)[1])

    def test_says_when_just_under_a_limit(self):
        self.assertIn("Just under the 1.00 GB needed for 'tight'", assess(1000)[1])
        self.assertIn("Just under the 2.00 GB needed for 'safe'", assess(2000)[1])
        self.assertNotIn("Just under", assess(500)[1])    # clearly risky
        self.assertNotIn("Just under", assess(1500)[1])   # clearly tight
        self.assertNotIn("Just under", assess(4096)[1])   # safe
        t = FitThresholds(safe_mb=8000, tight_mb=4000)
        self.assertIn("Just under the 3.91 GB needed for 'tight'", assess(3900, thresholds=t)[1])

    def test_heavy_swapping_is_risky_even_with_free_memory(self):
        verdict, reason = assess(4096, swap_growth_mb=512)
        self.assertEqual(verdict, RISKY)
        self.assertIn("swapped 512 MB", reason)

    def test_light_swapping_downgrades_safe_to_tight(self):
        self.assertEqual(assess(4096, swap_growth_mb=50)[0], TIGHT)
        self.assertEqual(assess(500, swap_growth_mb=50)[0], RISKY)  # never upgrades

    def test_no_swap_is_neutral(self):
        self.assertEqual(assess(4096, swap_growth_mb=0)[0], SAFE)
        self.assertEqual(assess(4096, swap_growth_mb=None)[0], SAFE)

    def test_custom_thresholds(self):
        t = FitThresholds(safe_mb=8000, tight_mb=4000, swap_mb=1000)
        self.assertEqual(assess(5000, thresholds=t)[0], TIGHT)
        self.assertEqual(assess(3000, thresholds=t)[0], RISKY)
        self.assertEqual(assess(9000, swap_growth_mb=500, thresholds=t)[0], TIGHT)


class TestFitFromComparison(unittest.TestCase):
    def test_verdicts_and_recommendation(self):
        c = comparison(
            dict(model="big", tokens_per_sec=20.0, model_size_mb=6000, min_available_mb=300),
            dict(model="mid", tokens_per_sec=38.0, model_size_mb=2400, min_available_mb=2500),
            dict(model="small", tokens_per_sec=60.0, model_size_mb=1400, min_available_mb=3500),
        )
        report = c.fit_report()
        verdicts = {r.model: r.verdict for r in report.results}
        self.assertEqual(verdicts, {"big": RISKY, "mid": SAFE, "small": SAFE})
        self.assertEqual(report.safe_models(), ["mid", "small"])
        self.assertEqual(report.best().model, "mid")       # largest safe
        self.assertEqual(report.fastest().model, "small")  # fastest safe
        self.assertEqual(report.recommendation(),
                         "Recommended: mid (the largest model that fits comfortably). Fastest: small (60 tokens/s).")

    def test_no_fastest_line_when_it_is_the_same_model(self):
        report = comparison(dict(model="only", tokens_per_sec=40.0, model_size_mb=1000,
                                 min_available_mb=3000)).fit_report()
        self.assertEqual(report.recommendation(), "Recommended: only (the largest model that fits comfortably).")

    def test_prefers_tight_when_nothing_is_safe(self):
        report = comparison(
            dict(model="a", tokens_per_sec=50.0, min_available_mb=500),
            dict(model="b", tokens_per_sec=30.0, min_available_mb=1200),
        ).fit_report()
        self.assertEqual(report.best().model, "b")
        self.assertEqual(report.recommendation(), "Recommended: b (it fits, but closing other apps helps).")

    def test_nothing_fits(self):
        report = comparison(dict(model="a", min_available_mb=100)).fit_report()
        self.assertIsNone(report.best())
        self.assertIn("No model fits comfortably", report.recommendation())

    def test_errors(self):
        report = comparison(
            dict(model="huge", error="model requires more system memory (5.6 GiB) than is available (3.1 GiB)"),
            dict(model="typo", error="Ollama returned HTTP 404: model 'typo' not found"),
            dict(model="down", error="Could not reach Ollama at http://localhost:11434. Is it running?"),
            dict(model="untracked", tokens_per_sec=40.0),
        ).fit_report()
        verdicts = {r.model: r.verdict for r in report.results}
        self.assertEqual(verdicts, {"huge": WONT_FIT, "typo": NOT_INSTALLED, "down": FAILED, "untracked": FAILED})
        self.assertIsNone(report.best())

    def test_failed_models_show_no_memory_figures(self):
        report = comparison(dict(model="huge", error="out of memory", free_before_mb=9000,
                                 min_available_mb=8900, swap_growth_mb=5)).fit_report()
        r = report.results[0]
        self.assertEqual((r.free_before_mb, r.lowest_free_mb, r.swap_growth_mb), (None, None, None))

    def test_swap_from_comparison(self):
        report = comparison(dict(model="a", min_available_mb=5000, swap_growth_mb=700)).fit_report()
        self.assertEqual(report.results[0].verdict, RISKY)

    def test_table_and_text(self):
        report = comparison(
            dict(model="llama3.2", tokens_per_sec=38.4, model_size_mb=2442, free_before_mb=3374, min_available_mb=240),
            dict(model="llama3.2:1b", tokens_per_sec=62.7, model_size_mb=1448, min_available_mb=2600),
        ).fit_report()
        text = str(report)
        self.assertIn("Will it fit?", text)
        self.assertIn("measured while each model ran", text)
        self.assertIn("❌ risky", text)
        self.assertIn("✅ safe", text)
        self.assertIn("240 MB", text)
        self.assertIn("Recommended: llama3.2:1b", text)
        self.assertNotIn("Swap", report.table())  # empty columns are dropped
        lines = report.table().splitlines()
        # every row lines up when emoji count as two columns
        from smartprofiler.llm.fit import _width
        self.assertEqual(len({_width(line) for line in lines}), 1)

    def test_rows_are_plain_dicts(self):
        rows = comparison(dict(model="a", min_available_mb=3000)).fit_report().rows()
        self.assertEqual(rows[0]["verdict"], SAFE)
        self.assertFalse(rows[0]["estimated"])


class InstalledBackend(LLMBackend):
    name = "fake"

    def __init__(self, model, installed, loaded=()):
        super().__init__(model)
        self._installed, self._loaded = installed, list(loaded)

    def generate(self, prompt, options=None):
        return iter(())

    def chat(self, messages, options=None):
        return iter(())

    def installed_models(self):
        return self._installed

    def loaded_models(self):
        return self._loaded


INSTALLED = [
    {"name": "llama3.2:latest", "size_mb": 2019.0},
    {"name": "llama3.2:1b", "size_mb": 1240.0},
    {"name": "llama3.1:8b", "size_mb": 4700.0},
    {"name": "llama3.1:70b", "size_mb": 40000.0},
]


class TestEstimateFit(unittest.TestCase):
    def estimate(self, models=None, available=4096, total=8192, loaded=(), **kwargs):
        with patch("smartprofiler.llm.fit.psutil.virtual_memory", return_value=fake_vm(total, available)):
            return estimate_fit(models, backend_factory=lambda m: InstalledBackend(m, INSTALLED, loaded), **kwargs)

    def test_all_installed_models_smallest_first(self):
        report = self.estimate()
        self.assertTrue(report.estimated)
        self.assertEqual([r.model for r in report.results],
                         ["llama3.2:1b", "llama3.2:latest", "llama3.1:8b", "llama3.1:70b"])
        verdicts = {r.model: r.verdict for r in report.results}
        # 4096 free: 1b needs ~1488 -> 2608 left (safe); 3b ~2423 -> 1673 (tight);
        # 8b ~5640 -> more than is free but less than the machine (risky: it swaps);
        # 70b is bigger than the machine (won't fit).
        self.assertEqual(verdicts, {"llama3.2:1b": SAFE, "llama3.2:latest": TIGHT,
                                    "llama3.1:8b": RISKY, "llama3.1:70b": WONT_FIT})
        self.assertIn("8.00 GB in total", report.results[3].reason)
        self.assertIn("only 4.00 GB is free: loading it would push other apps to swap",
                      report.results[2].reason)
        self.assertEqual(report.results[2].lowest_free_mb, 0)
        self.assertEqual(report.recommendation(),
                         "Recommended: llama3.2:1b (the largest model that fits comfortably).")

    def test_more_than_free_but_less_than_the_machine_is_risky(self):
        # The case from an 8 GB laptop with apps open: 1.58 GB free, llama3.2 needs ~2.3 GB.
        report = self.estimate(["llama3.2"], available=1618, total=8192)
        result = report.results[0]
        self.assertEqual(result.verdict, RISKY)
        self.assertIn("Needs about 2.37 GB but only 1.58 GB is free", result.reason)
        self.assertIn("Close some apps first", result.reason)
        self.assertNotIn("in total", result.reason)

    def test_bigger_than_the_machine_wont_fit_however_much_is_free(self):
        report = self.estimate(["llama3.1:8b"], available=6000, total=6144)
        self.assertEqual(report.results[0].verdict, WONT_FIT)
        self.assertIn("6.00 GB in total", report.results[0].reason)

    def test_estimate_wording_is_about_the_future(self):
        report = self.estimate(available=2500)
        reasons = " ".join(r.reason for r in report.results)
        self.assertNotIn("fell to", reasons)
        self.assertNotIn("Leaves", reasons)
        self.assertIn("Would leave only about", reasons)

    def test_measured_wording_is_about_the_past(self):
        self.assertIn("fell to 240 MB", assess(240)[1])
        self.assertIn("Would leave only about 240 MB", assess(240, estimated=True)[1])
        self.assertIn("Should leave about 3.00 GB", assess(3072, estimated=True)[1])

    def test_estimate_math(self):
        r = self.estimate(["llama3.2:1b"]).results[0]
        self.assertAlmostEqual(r.model_memory_mb, 1240 * 1.2)
        self.assertAlmostEqual(r.lowest_free_mb, 4096 - 1240 * 1.2)
        r = self.estimate(["llama3.2:1b"], overhead=1.5).results[0]
        self.assertAlmostEqual(r.model_memory_mb, 1860)

    def test_names_without_tag_match_latest(self):
        report = self.estimate(["llama3.2"])
        self.assertEqual(report.results[0].model, "llama3.2:latest")

    def test_not_installed(self):
        r = self.estimate(["qwen3:4b"]).results[0]
        self.assertEqual(r.verdict, NOT_INSTALLED)
        self.assertIn("ollama pull qwen3:4b", r.reason)

    def test_loaded_model_is_not_counted_twice(self):
        r = self.estimate(["llama3.2"], available=2600, loaded=["llama3.2:latest"]).results[0]
        self.assertEqual(r.verdict, SAFE)  # 2600 free already includes its memory being in use
        self.assertIn("Already loaded", r.reason)

    def test_note_about_other_loaded_models(self):
        report = self.estimate(["llama3.2:1b"], loaded=["mistral:7b"])
        self.assertTrue(any("mistral:7b is loaded" in n for n in report.notes))
        self.assertIn("estimated from download sizes", str(report))

    def test_unknown_size(self):
        backend = InstalledBackend("x", [{"name": "x:latest", "size_mb": None}])
        with patch("smartprofiler.llm.fit.psutil.virtual_memory", return_value=fake_vm(8192, 4096)):
            r = estimate_fit(["x"], backend_factory=lambda m: backend).results[0]
        self.assertEqual(r.verdict, FAILED)

    def test_engine_not_running(self):
        report = self.estimate(models=None)
        empty = InstalledBackend("", [])
        with patch("smartprofiler.llm.fit.psutil.virtual_memory", return_value=fake_vm(8192, 4096)):
            report = estimate_fit(backend_factory=lambda m: empty)
        self.assertEqual(report.results, [])
        self.assertIn("No model fits", report.recommendation())


class TestOllamaInstalledModels(unittest.TestCase):
    def test_parses_api_tags(self):
        session = MagicMock()
        tags = MagicMock(status_code=200)
        tags.json.return_value = {"models": [
            {"name": "llama3.2:latest", "size": 2019 * MB,
             "details": {"parameter_size": "3.2B", "quantization_level": "Q4_K_M"}},
            {"model": "bare:1b"},
        ]}
        session.get.return_value = tags
        models = OllamaBackend("x", session=session).installed_models()
        self.assertEqual(session.get.call_args.args[0], "http://localhost:11434/api/tags")
        self.assertEqual(models[0], {"name": "llama3.2:latest", "size_mb": 2019.0,
                                     "parameter_size": "3.2B", "quantization": "Q4_K_M"})
        self.assertEqual(models[1]["name"], "bare:1b")
        self.assertIsNone(models[1]["size_mb"])

    def test_unreachable(self):
        session = MagicMock()
        session.get.side_effect = OSError("refused")
        self.assertEqual(OllamaBackend("x", session=session).installed_models(), [])

    def test_bad_json(self):
        session = MagicMock()
        session.get.return_value = MagicMock(status_code=200)
        session.get.return_value.json.return_value = ["not", "a", "dict"]
        self.assertEqual(OllamaBackend("x", session=session).installed_models(), [])


class TestCompareRecordsFitInputs(unittest.TestCase):
    def test_free_before_and_swap_columns(self):
        from tests.test_llm_compare import FakeBackend
        result = compare_models(["small"], ["a"], progress=None, settle_s=0,
                                backend_factory=lambda m: FakeBackend(m, [], set()))
        row = result.rows()[0]
        self.assertGreater(row["free_before_mb"], 0)
        self.assertIn("swap_growth_mb", row)
        self.assertEqual(result.fit_report().results[0].model, "small")


class TestFormatting(unittest.TestCase):
    def test_mb(self):
        self.assertEqual(_mb(None), "-")
        self.assertEqual(_mb(240), "240 MB")
        self.assertEqual(_mb(999), "999 MB")
        self.assertEqual(_mb(999.6), "0.98 GB")   # never "1000 MB" next to "1.0 GB"
        self.assertEqual(_mb(1000), "0.98 GB")
        self.assertEqual(_mb(1024), "1.00 GB")
        self.assertEqual(_mb(1030), "1.01 GB")
        self.assertEqual(_mb(2442), "2.38 GB")
        self.assertEqual(_mb(16 * 1024), "16.0 GB")

    def test_values_either_side_of_a_limit_look_different(self):
        below, above = assess(1000, estimated=True), assess(1030, estimated=True)
        self.assertEqual((below[0], above[0]), (RISKY, TIGHT))
        self.assertIn("0.98 GB", below[1])
        self.assertIn("1.01 GB", above[1])

    def test_empty_report(self):
        report = FitReport([], total_memory_mb=8192)
        self.assertIn("8.00 GB", str(report))

    def test_report_with_only_failures_keeps_why_column(self):
        report = FitReport([FitResult("a", FAILED, "Not measured: boom")], total_memory_mb=8192)
        self.assertIn("Not measured: boom", report.table())


class TestAdvice(unittest.TestCase):
    """Close some apps, or use a smaller model? It depends on whether the model
    would fit on this machine with nothing else open."""

    def estimate(self, models=None, available=4096, total=8192):
        with patch("smartprofiler.llm.fit.psutil.virtual_memory", return_value=fake_vm(total, available)):
            return estimate_fit(models, backend_factory=lambda m: InstalledBackend(m, INSTALLED))

    def measured(self, total, **row):
        with patch("smartprofiler.llm.fit.psutil.virtual_memory", return_value=fake_vm(total, 0)):
            return from_comparison(comparison(dict(model="m", tokens_per_sec=30.0, **row))).results[0]

    def test_fits_when_idle(self):
        # 8 GB machine, ~3 GB for the system: up to ~4 GB of model leaves the 1 GB 'tight' needs.
        self.assertTrue(fits_when_idle(2423, 8192))
        self.assertTrue(fits_when_idle(4096, 8192))
        self.assertFalse(fits_when_idle(4097, 8192))
        self.assertFalse(fits_when_idle(5640, 8192))
        self.assertTrue(fits_when_idle(5640, 16384))
        self.assertFalse(fits_when_idle(4096, 8192, FitThresholds(tight_mb=2048)))
        self.assertIsNone(fits_when_idle(None, 8192))

    def test_assess_advice(self):
        self.assertIn("prefer a smaller model.", assess(500)[1])
        self.assertIn("close some apps to free memory.", assess(500, close_apps=True)[1])
        self.assertNotIn("smaller", assess(500, close_apps=True)[1])
        self.assertIn("Expect slowdowns; close some apps", assess(3000, 512, close_apps=True)[1])
        self.assertIn("Expect slowdowns; prefer a smaller model", assess(3000, 512)[1])

    def test_busy_8gb_mac(self):
        # The run that prompted this: 2.31 GB free on an 8 GB laptop, every model risky.
        # (This fixture's llama3.2 needs ~2.37 GB; give it the same ~50 MB to spare.)
        report = self.estimate(["llama3.2:1b", "llama3.2"], available=2475, total=8192)
        self.assertEqual([r.verdict for r in report.results], [RISKY, RISKY])
        for r in report.results:
            self.assertTrue(r.fits_when_idle)
            self.assertIn("close some apps to free memory", r.reason)
            self.assertNotIn("smaller model", r.reason)
        self.assertEqual(report.recommendation(),
                         "No model fits comfortably with what's open right now. "
                         "Close some apps, or try a smaller model.")

    def test_too_big_for_this_machine_even_when_idle(self):
        # 8b needs ~5.5 GB: with 6 GB free it would leave ~400 MB, and closing
        # apps can't make an 8 GB machine much roomier.
        report = self.estimate(["llama3.1:8b"], available=6000, total=8192)
        r = report.results[0]
        self.assertEqual(r.verdict, RISKY)
        self.assertFalse(r.fits_when_idle)
        self.assertIn("prefer a smaller model", r.reason)
        self.assertEqual(report.recommendation(),
                         "No model fits comfortably on this machine. Try a smaller or more quantized model.")

    def test_short_of_free_memory_wording(self):
        fits = self.estimate(["llama3.2"], available=1618, total=8192).results[0]
        self.assertIn("would push other apps to swap. Close some apps first.", fits.reason)
        self.assertNotIn("smaller", fits.reason)
        too_big = self.estimate(["llama3.1:8b"], available=4096, total=8192).results[0]
        self.assertEqual(too_big.verdict, RISKY)
        self.assertIn("Prefer a smaller model: even with other apps closed", too_big.reason)

    def test_measured_advice(self):
        # llama3.2 on the 8 GB laptop: free memory fell to 716 MB, but the model is 2.4 GB.
        busy = self.measured(8192, model_size_mb=2442, min_available_mb=716)
        self.assertEqual(busy.verdict, RISKY)
        self.assertTrue(busy.fits_when_idle)
        self.assertIn("close some apps to free memory", busy.reason)
        big = self.measured(8192, model_size_mb=5640, min_available_mb=300)
        self.assertFalse(big.fits_when_idle)
        self.assertIn("prefer a smaller model", big.reason)
        unknown = self.measured(8192, min_available_mb=300)
        self.assertIsNone(unknown.fits_when_idle)
        self.assertIn("prefer a smaller model", unknown.reason)

    def test_a_fitting_model_still_wins(self):
        # The 'close apps' message is only for when nothing fits.
        report = self.estimate(["llama3.2:1b", "llama3.2"], available=3700, total=8192)
        self.assertTrue(report.recommendation().startswith("Recommended: llama3.2:1b"))


if __name__ == "__main__":
    unittest.main()


class TestSwapNotes(unittest.TestCase):
    def make(self, rows, run_order=None):
        c = comparison(*rows)
        if run_order:
            c.run_order = run_order
        return c.fit_report()

    def test_note_when_an_earlier_model_swapped(self):
        report = self.make([dict(model="llama3.2", min_available_mb=700, swap_growth_mb=1355),
                            dict(model="llama3.2:1b", min_available_mb=1100)])
        self.assertEqual(len(report.notes), 1)
        note = report.notes[0]
        self.assertIn("while llama3.2 ran, the system moved 1.32 GB", note)
        self.assertIn("(llama3.2:1b)", note)
        self.assertIn(note, str(report))

    def test_no_note_when_the_swapping_model_ran_last(self):
        # Shown first in the table, but run last (smallest first): nothing after it to distort.
        report = self.make([dict(model="llama3.2", min_available_mb=700, swap_growth_mb=1355),
                            dict(model="llama3.2:1b", min_available_mb=1100)],
                           run_order=["llama3.2:1b", "llama3.2"])
        self.assertEqual(report.notes, [])

    def test_no_note_for_small_swap(self):
        report = self.make([dict(model="a", min_available_mb=700, swap_growth_mb=100),
                            dict(model="b", min_available_mb=1100)])
        self.assertEqual(report.notes, [])

    def test_failed_later_models_are_not_mentioned(self):
        report = self.make([dict(model="a", min_available_mb=700, swap_growth_mb=900),
                            dict(model="b", error="model 'b' not found"),
                            dict(model="c", min_available_mb=1100)])
        self.assertIn("(c)", report.notes[0])
        self.assertNotIn("b,", report.notes[0])

    def test_uses_the_swap_threshold(self):
        rows = [dict(model="a", min_available_mb=700, swap_growth_mb=300), dict(model="b", min_available_mb=1100)]
        self.assertEqual(len(self.make(rows).notes), 1)
        report = comparison(*rows).fit_report(FitThresholds(swap_mb=500))
        self.assertEqual(report.notes, [])
