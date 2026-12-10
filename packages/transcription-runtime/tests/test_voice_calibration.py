"""FAR/FRR/EER calibration over synthetic voice embeddings.

The point of this module is that the speaker-matching threshold is *measured*
rather than picked by feel, so the tests are mostly about that claim holding:
the same seed reproduces the same numbers exactly, and two populations with
different separability produce different thresholds. A constant dressed up as a
measurement would pass neither.

Every vector here is synthetic and generated in-process. No real voiceprint,
vault or recording is read.
"""

from __future__ import annotations

import json
import math
import os
import shutil
import tempfile
import unittest
from pathlib import Path

from transcription_queue import voice_calibration as vc
from transcription_queue.core import PermanentError


class CosineTests(unittest.TestCase):

    def test_identical_vectors_score_one(self):
        self.assertAlmostEqual(vc.cosine_similarity([1.0, 2.0, 3.0], [1.0, 2.0, 3.0]), 1.0)

    def test_orthogonal_vectors_score_zero(self):
        self.assertAlmostEqual(vc.cosine_similarity([1.0, 0.0], [0.0, 1.0]), 0.0)

    def test_opposite_vectors_score_minus_one(self):
        self.assertAlmostEqual(vc.cosine_similarity([1.0, 0.0], [-1.0, 0.0]), -1.0)

    def test_scale_does_not_change_the_score(self):
        self.assertAlmostEqual(
            vc.cosine_similarity([1.0, 2.0], [10.0, 20.0]), 1.0)

    def test_result_is_clamped_to_the_valid_range(self):
        """Floating-point drift must not emit a similarity above 1.0; a caller
        comparing against a threshold would treat that as a perfect match."""
        value = vc.cosine_similarity([1e-160, 1e-160], [1e-160, 1e-160])
        self.assertLessEqual(value, 1.0)
        self.assertGreaterEqual(value, -1.0)

    def test_mismatched_dimensions_are_refused(self):
        with self.assertRaises(PermanentError):
            vc.cosine_similarity([1.0, 2.0], [1.0, 2.0, 3.0])

    def test_non_finite_values_are_refused(self):
        for bad in ([float("nan"), 1.0], [float("inf"), 1.0]):
            with self.subTest(bad=bad):
                with self.assertRaises(PermanentError):
                    vc.cosine_similarity(bad, [1.0, 1.0])

    def test_a_zero_vector_is_refused_rather_than_scored(self):
        """Its direction is undefined; scoring it 0.0 would silently make an
        all-zero embedding a mediocre match for everybody."""
        with self.assertRaises(PermanentError):
            vc.cosine_similarity([0.0, 0.0], [1.0, 1.0])


class RateTests(unittest.TestCase):

    GENUINE = [0.9, 0.8, 0.7, 0.6]
    IMPOSTOR = [0.5, 0.4, 0.3, 0.2]

    def test_far_counts_impostors_accepted_at_or_above_the_threshold(self):
        self.assertEqual(vc.false_accept_rate(self.IMPOSTOR, 0.45), 0.25)
        self.assertEqual(vc.false_accept_rate(self.IMPOSTOR, 0.1), 1.0)
        self.assertEqual(vc.false_accept_rate(self.IMPOSTOR, 0.9), 0.0)

    def test_frr_counts_genuine_pairs_rejected_below_the_threshold(self):
        self.assertEqual(vc.false_reject_rate(self.GENUINE, 0.65), 0.25)
        self.assertEqual(vc.false_reject_rate(self.GENUINE, 0.1), 0.0)
        self.assertEqual(vc.false_reject_rate(self.GENUINE, 1.0), 1.0)

    def test_far_is_non_increasing_and_frr_non_decreasing(self):
        thresholds = [i / 20 for i in range(-20, 21)]
        fars = [vc.false_accept_rate(self.IMPOSTOR, t) for t in thresholds]
        frrs = [vc.false_reject_rate(self.GENUINE, t) for t in thresholds]
        self.assertEqual(fars, sorted(fars, reverse=True))
        self.assertEqual(frrs, sorted(frrs))

    def test_empty_score_sets_are_refused(self):
        """A rate over zero comparisons is not 0.0, it is unmeasured."""
        with self.assertRaises(PermanentError):
            vc.false_accept_rate([], 0.5)
        with self.assertRaises(PermanentError):
            vc.false_reject_rate([], 0.5)


class EqualErrorRateTests(unittest.TestCase):

    def test_perfectly_separable_scores_give_a_zero_eer(self):
        eer, threshold = vc.equal_error_rate([0.9, 0.95], [0.1, 0.2])
        self.assertEqual(eer, 0.0)
        self.assertGreater(threshold, 0.2)
        self.assertLessEqual(threshold, 0.9)

    def test_identical_distributions_give_an_eer_near_one_half(self):
        scores = [0.5] * 8
        eer, _ = vc.equal_error_rate(list(scores), list(scores))
        self.assertGreaterEqual(eer, 0.4)
        self.assertLessEqual(eer, 0.6)

    def test_at_the_eer_threshold_the_two_rates_are_close(self):
        genuine = [0.9, 0.8, 0.7, 0.6, 0.55]
        impostor = [0.1, 0.2, 0.3, 0.5, 0.65]
        eer, threshold = vc.equal_error_rate(genuine, impostor)
        far = vc.false_accept_rate(impostor, threshold)
        frr = vc.false_reject_rate(genuine, threshold)
        self.assertLess(abs(far - frr), 0.25)
        self.assertLessEqual(eer, max(far, frr) + 1e-9)

    def test_eer_is_between_zero_and_one(self):
        eer, _ = vc.equal_error_rate([0.4, 0.6], [0.5, 0.55])
        self.assertGreaterEqual(eer, 0.0)
        self.assertLessEqual(eer, 1.0)


class ThresholdSelectionTests(unittest.TestCase):

    def test_threshold_for_a_target_far_actually_achieves_it(self):
        impostor = [i / 100 for i in range(100)]
        genuine = [0.9 + i / 1000 for i in range(50)]
        threshold = vc.threshold_for_far(genuine, impostor, target_far=0.05)
        self.assertLessEqual(vc.false_accept_rate(impostor, threshold), 0.05)

    def test_a_tighter_target_gives_a_stricter_threshold(self):
        impostor = [i / 100 for i in range(100)]
        genuine = [0.9 + i / 1000 for i in range(50)]
        loose = vc.threshold_for_far(genuine, impostor, target_far=0.20)
        tight = vc.threshold_for_far(genuine, impostor, target_far=0.01)
        self.assertGreater(tight, loose)

    def test_an_out_of_range_target_is_refused(self):
        for bad in (-0.1, 1.5, float("nan"), "low", None):
            with self.subTest(bad=bad):
                with self.assertRaises(PermanentError):
                    vc.threshold_for_far([0.9], [0.1], target_far=bad)


class SyntheticPopulationTests(unittest.TestCase):

    def test_population_shape_is_what_was_asked_for(self):
        population = vc.synthetic_population(
            seed=7, speakers=5, samples_per_speaker=4, dimension=16)
        self.assertEqual(len(population), 5)
        self.assertTrue(all(len(samples) == 4 for samples in population))
        self.assertTrue(all(len(vector) == 16
                            for samples in population for vector in samples))

    def test_population_is_deterministic_for_a_seed(self):
        first = vc.synthetic_population(seed=7, speakers=3, samples_per_speaker=3,
                                        dimension=8)
        second = vc.synthetic_population(seed=7, speakers=3, samples_per_speaker=3,
                                         dimension=8)
        self.assertEqual(first, second)

    def test_a_different_seed_gives_different_vectors(self):
        first = vc.synthetic_population(seed=7, speakers=3, samples_per_speaker=3,
                                        dimension=8)
        second = vc.synthetic_population(seed=8, speakers=3, samples_per_speaker=3,
                                         dimension=8)
        self.assertNotEqual(first, second)

    def test_vectors_are_finite_and_non_degenerate(self):
        population = vc.synthetic_population(
            seed=3, speakers=4, samples_per_speaker=3, dimension=12)
        for samples in population:
            for vector in samples:
                self.assertTrue(all(math.isfinite(v) for v in vector))
                self.assertGreater(sum(v * v for v in vector), 0.0)

    def test_same_speaker_samples_are_closer_than_cross_speaker_ones(self):
        """Sanity check on the generator itself: a fixture where impostors
        scored as high as genuine pairs would make every downstream number
        meaningless."""
        population = vc.synthetic_population(
            seed=11, speakers=6, samples_per_speaker=4, dimension=32,
            within_speaker_noise=0.25)
        genuine, impostor = vc.score_population(population)
        self.assertGreater(sum(genuine) / len(genuine),
                           sum(impostor) / len(impostor))


class CalibrationTests(unittest.TestCase):

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="aimeetings-calibration-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def test_calibration_is_reproducible_to_the_bit(self):
        """The requirement is a measurement, and a measurement nobody can
        repeat is an anecdote."""
        first = vc.calibrate(seed=1234, speakers=8, samples_per_speaker=4,
                             dimension=32, within_speaker_noise=0.3)
        second = vc.calibrate(seed=1234, speakers=8, samples_per_speaker=4,
                              dimension=32, within_speaker_noise=0.3)
        self.assertEqual(first, second)

    def test_reported_rates_are_reproducible_at_the_reported_threshold(self):
        result = vc.calibrate(seed=1234, speakers=8, samples_per_speaker=4,
                              dimension=32, within_speaker_noise=0.3)
        population = vc.synthetic_population(
            seed=1234, speakers=8, samples_per_speaker=4, dimension=32,
            within_speaker_noise=0.3)
        genuine, impostor = vc.score_population(population)
        self.assertAlmostEqual(
            vc.false_accept_rate(impostor, result["operatingThreshold"]),
            result["operatingFar"], places=12)
        self.assertAlmostEqual(
            vc.false_reject_rate(genuine, result["operatingThreshold"]),
            result["operatingFrr"], places=12)

    def test_threshold_is_measured_not_hardcoded(self):
        """Two populations with different separability must not produce the
        same operating threshold. A constant would."""
        tight = vc.calibrate(seed=99, speakers=8, samples_per_speaker=4,
                             dimension=32, within_speaker_noise=0.1)
        loose = vc.calibrate(seed=99, speakers=8, samples_per_speaker=4,
                             dimension=32, within_speaker_noise=0.9)
        self.assertNotEqual(tight["operatingThreshold"],
                            loose["operatingThreshold"])
        self.assertLess(tight["eer"], loose["eer"])

    def test_a_noisier_population_has_a_worse_eer(self):
        clean = vc.calibrate(seed=5, speakers=8, samples_per_speaker=4,
                             dimension=32, within_speaker_noise=0.15)
        noisy = vc.calibrate(seed=5, speakers=8, samples_per_speaker=4,
                             dimension=32, within_speaker_noise=1.2)
        self.assertLess(clean["eer"], noisy["eer"])

    def test_result_records_how_it_was_measured(self):
        result = vc.calibrate(seed=1234, speakers=8, samples_per_speaker=4,
                              dimension=32, within_speaker_noise=0.3)
        self.assertEqual(result["calibrationProvenance"], {
            "kind": vc.PROVENANCE_SYNTHETIC_GAUSSIAN,
            "embeddingModel": "synthetic-gaussian",
            "meetingDisjoint": False,
            "validatedForRuntime": False,
            "note": (
                "Synthetic fixture only. This report proves the FAR/FRR/EER "
                "method is reproducible; it is not a calibrated operating "
                "point for the shipped embedding model."
            ),
        })
        self.assertEqual(result["fixture"], {
            "seed": 1234, "speakers": 8, "samplesPerSpeaker": 4,
            "dimension": 32, "withinSpeakerNoise": 0.3})
        self.assertEqual(result["genuinePairs"], 8 * (4 * 3 // 2))
        self.assertGreater(result["impostorPairs"], 0)

    def test_operating_point_always_respects_the_far_budget(self):
        result = vc.calibrate(seed=1234, speakers=8, samples_per_speaker=4,
                              dimension=32, within_speaker_noise=0.3)
        self.assertLessEqual(result["operatingFar"], result["targetFar"])

    def test_operating_point_is_stricter_than_eer_when_the_budget_is_tighter(self):
        """The default target FAR is tighter than a typical EER, because
        falsely attributing speech to the wrong named person is the costlier
        error here: it writes another person's words into their profile."""
        result = vc.calibrate(seed=1234, speakers=8, samples_per_speaker=4,
                              dimension=32, within_speaker_noise=0.3)
        self.assertLess(result["targetFar"], result["eer"])
        self.assertGreaterEqual(result["operatingThreshold"], result["eerThreshold"])

    def test_operating_point_may_be_looser_than_eer_on_an_easy_population(self):
        """Documents the other branch, which is easy to assert away wrongly.

        When the population is separable enough that the EER is already below
        the FAR budget, the budget is met at a *lower* threshold than the
        crossing point, and taking the stricter one would reject genuine pairs
        for no gain. An earlier version of this test asserted "operating point
        is always at least as strict as the EER point" and only passed because
        the one fixture it used happened to have a large EER.
        """
        result = vc.calibrate(seed=1234, speakers=12, samples_per_speaker=5,
                              dimension=64, within_speaker_noise=0.1)
        self.assertLess(result["eer"], result["targetFar"])
        self.assertLessEqual(result["operatingThreshold"], result["eerThreshold"])
        self.assertLessEqual(result["operatingFar"], result["targetFar"])

    def test_a_tight_far_budget_on_a_poor_population_costs_genuine_matches(self):
        """Worth pinning: on a weakly separable population a 1% FAR budget
        rejects most genuine pairs. That is the trade being made, and it should
        be visible in the report rather than discovered in production."""
        result = vc.calibrate(seed=1234, speakers=12, samples_per_speaker=5,
                              dimension=64, within_speaker_noise=0.3)
        self.assertLessEqual(result["operatingFar"], 0.01)
        self.assertGreater(result["operatingFrr"], 0.5)

    def test_report_round_trips_through_json(self):
        result = vc.calibrate(seed=1234, speakers=6, samples_per_speaker=3,
                              dimension=16, within_speaker_noise=0.3)
        path = self.tmp / "calibration.json"
        vc.write_calibration(path, result)
        self.assertEqual(vc.read_calibration(path), result)
        if os.name != "nt":
            self.assertEqual(oct(path.stat().st_mode & 0o777), "0o600")

    def test_report_holds_no_vectors(self):
        """A calibration report is a summary, not a biometric artefact, so it
        is safe to attach to a bug report."""
        result = vc.calibrate(seed=1234, speakers=6, samples_per_speaker=3,
                              dimension=16, within_speaker_noise=0.3)
        for key, value in result.items():
            with self.subTest(key=key):
                self.assertNotIsInstance(value, list)
        self.assertTrue(all(not isinstance(v, list)
                            for v in result["fixture"].values()))

    def test_synthetic_report_is_not_a_runtime_validated_threshold(self):
        """The fixture proves the calibration method, not the shipped model's
        operating point. Runtime use must say that plainly and clamp to the
        conservative threshold."""
        report = vc.calibrate(seed=1234, speakers=6, samples_per_speaker=3,
                              dimension=16, within_speaker_noise=0.3)
        point = vc.runtime_operating_point(report)

        self.assertEqual(point["calibrationStatus"], "uncalibrated")
        self.assertEqual(point["threshold"], vc.UNCALIBRATED_SIMILARITY_THRESHOLD)
        self.assertEqual(point["sourceProvenance"]["kind"],
                         vc.PROVENANCE_SYNTHETIC_GAUSSIAN)
        self.assertFalse(vc.accepts_similarity(0.999999, report))

    def test_missing_report_is_conservative_at_runtime(self):
        point = vc.runtime_operating_point(None)
        self.assertEqual(point["calibrationStatus"], "uncalibrated")
        self.assertEqual(point["threshold"], 1.0)
        self.assertFalse(vc.accepts_similarity(0.9, None))

    def test_meeting_disjoint_real_model_report_may_set_runtime_threshold(self):
        report = vc.calibrate(seed=1234, speakers=6, samples_per_speaker=3,
                              dimension=16, within_speaker_noise=0.3)
        report["calibrationProvenance"] = {
            "kind": vc.PROVENANCE_MEETING_DISJOINT_REAL_MODEL,
            "embeddingModel": "wespeaker-v2",
            "meetingDisjoint": True,
            "validatedForRuntime": True,
            "dataset": "fixture-name-redacted",
        }
        report["operatingThreshold"] = 0.82

        point = vc.runtime_operating_point(report)
        self.assertEqual(point["calibrationStatus"], "calibrated")
        self.assertEqual(point["threshold"], 0.82)
        self.assertTrue(vc.accepts_similarity(0.83, report))
        self.assertFalse(vc.accepts_similarity(0.81, report))

    def test_reading_a_corrupt_report_is_refused(self):
        path = self.tmp / "calibration.json"
        path.write_text("{not json", encoding="utf-8")
        with self.assertRaises(PermanentError):
            vc.read_calibration(path)

    def test_a_population_too_small_to_measure_is_refused(self):
        """One speaker yields no impostor pairs, so FAR is undefined; a report
        claiming FAR=0 from that would be worse than no report."""
        with self.assertRaises(PermanentError):
            vc.calibrate(seed=1, speakers=1, samples_per_speaker=4, dimension=8)
        with self.assertRaises(PermanentError):
            vc.calibrate(seed=1, speakers=4, samples_per_speaker=1, dimension=8)


class MeetingDisjointCalibrationTests(unittest.TestCase):
    """The real-model path.

    Everything here scores hand-built unit vectors rather than audio: what is
    under test is the pairing rule and the provenance it earns, not the
    embedding model. No voiceprint, vault or recording is read.
    """

    @staticmethod
    def _vector(angle, jitter=0.0):
        # The third coordinate is deliberately non-zero so that
        # test_the_report_carries_no_voice_vectors is checking for coordinates
        # that could not also appear as a rate.
        return vc._unit([math.cos(angle) + jitter, math.sin(angle),
                         0.31 + jitter])

    def _corpus(self):
        """Two speakers, two meetings each. Speaker identity dominates the
        angle; the meeting adds a small offset, as channel conditions would."""
        rows = []
        for speaker, base in (("ann", 0.2), ("bo", 1.4)):
            for meeting, offset in (("m1", 0.0), ("m2", 0.05)):
                for k in range(2):
                    rows.append((speaker, meeting,
                                 self._vector(base + offset + 0.01 * k)))
        return rows

    def test_no_pair_is_scored_inside_one_meeting(self):
        rows = [
            ("ann", "m1", self._vector(0.0)),
            ("ann", "m1", self._vector(0.01)),
            ("ann", "m2", self._vector(0.02)),
            ("bo", "m1", self._vector(1.4)),
        ]
        genuine, impostor = vc.score_meeting_disjoint(rows)
        # ann's two m1 samples each pair with her m2 sample; bo is only in m1,
        # so his single cross-meeting partner is ann's m2 sample.
        self.assertEqual(2, len(genuine))
        self.assertEqual(1, len(impostor))

    def test_a_speaker_heard_in_only_one_meeting_contributes_no_genuine_pair(self):
        """The failure this prevents: a corpus that looks large but proves
        nothing about recognising a voice in a session the model has not heard
        it in."""
        rows = [
            ("ann", "m1", self._vector(0.0)),
            ("ann", "m1", self._vector(0.01)),
            ("bo", "m2", self._vector(1.4)),
        ]
        genuine, _ = vc.score_meeting_disjoint(rows)
        self.assertEqual([], genuine)

    def test_a_corpus_with_no_cross_meeting_genuine_pair_is_refused(self):
        rows = [
            ("ann", "m1", self._vector(0.0)),
            ("bo", "m2", self._vector(1.4)),
        ]
        with self.assertRaises(PermanentError):
            vc.calibrate_embeddings(samples=rows, embedding_model="wespeaker_v2")

    def test_a_corpus_with_only_one_speaker_is_refused(self):
        rows = [
            ("ann", "m1", self._vector(0.0)),
            ("ann", "m2", self._vector(0.02)),
        ]
        with self.assertRaises(PermanentError):
            vc.calibrate_embeddings(samples=rows, embedding_model="wespeaker_v2")

    def test_the_report_is_accepted_by_the_runtime_gate(self):
        """The whole reason this function exists: before it, the gate demanded
        a provenance nothing in the tree could produce, so automatic naming was
        unreachable rather than merely conservative."""
        report = vc.calibrate_embeddings(
            samples=self._corpus(), embedding_model="wespeaker_v2@1.0",
            corpus="internal-standup-2026")
        point = vc.runtime_operating_point(report)
        self.assertEqual("calibrated", point["calibrationStatus"])
        self.assertEqual(report["operatingThreshold"], point["threshold"])
        self.assertLess(point["threshold"], vc.UNCALIBRATED_SIMILARITY_THRESHOLD)

    def test_the_report_names_the_model_it_measured(self):
        report = vc.calibrate_embeddings(
            samples=self._corpus(), embedding_model="  wespeaker_v2@1.0  ")
        self.assertEqual("wespeaker_v2@1.0",
                         report["calibrationProvenance"]["embeddingModel"])
        self.assertEqual(2, report["fixture"]["speakers"])
        self.assertEqual(2, report["fixture"]["meetings"])
        self.assertEqual(8, report["fixture"]["samples"])

    def test_the_synthetic_model_name_cannot_be_laundered_into_provenance(self):
        with self.assertRaises(PermanentError):
            vc.calibrate_embeddings(samples=self._corpus(),
                                    embedding_model="synthetic-gaussian")
        for bad in ("", "   ", None, 7):
            with self.assertRaises(PermanentError):
                vc.calibrate_embeddings(samples=self._corpus(),
                                        embedding_model=bad)

    def test_the_report_carries_no_voice_vectors(self):
        """It is derived from real voices, so it has to stay safe to attach to
        a bug report."""
        report = vc.calibrate_embeddings(
            samples=self._corpus(), embedding_model="wespeaker_v2@1.0")
        blob = json.dumps(report)
        for _, _, vector in self._corpus():
            for value in vector:
                self.assertNotIn(repr(value), blob)

    def test_a_malformed_row_is_refused_rather_than_skipped(self):
        good = ("ann", "m1", self._vector(0.0))
        for bad in (
            ("ann", "m2"),
            ("", "m2", self._vector(0.1)),
            ("ann", "  ", self._vector(0.1)),
            ("ann", "m2", []),
            ("ann", "m2", [0.1, float("nan"), 0.2]),
            ("ann", "m2", [0.1, True, 0.2]),
            ("ann", "m2", "not a vector"),
            "not a row",
        ):
            with self.assertRaises(PermanentError):
                vc.score_meeting_disjoint([good, bad])

    def test_mixed_dimensions_mean_two_models_and_are_refused(self):
        rows = [
            ("ann", "m1", [1.0, 0.0, 0.0]),
            ("ann", "m2", [1.0, 0.0]),
        ]
        with self.assertRaises(PermanentError):
            vc.score_meeting_disjoint(rows)

    def test_an_empty_corpus_is_refused(self):
        for bad in ([], (), None, "rows"):
            with self.assertRaises(PermanentError):
                vc.score_meeting_disjoint(bad)


if __name__ == "__main__":
    unittest.main()
