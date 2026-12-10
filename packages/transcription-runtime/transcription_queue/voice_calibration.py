"""FAR / FRR / EER calibration for speaker matching.

The runtime has to decide, at some similarity threshold, whether two embeddings
are the same person. Picking that number by feel is how a system ends up
confidently attributing one person's words to another, so this module measures
it instead and records how the measurement was made.

Three rates, using the usual definitions and an "accept when score >=
threshold" rule:

* **FAR** — false accept rate: impostor pairs scored at or above the threshold.
* **FRR** — false reject rate: genuine pairs scored below it.
* **EER** — the rate where the two cross. A single comparable number for how
  separable a population is, independent of where the threshold is put.

The operating threshold is deliberately *not* the EER point. At the EER the two
errors are equally likely, but they are not equally costly here: a false accept
writes one person's words into another person's profile and pollutes their
voiceprint on the next enrolment, while a false reject only leaves a speaker
unlabelled for a human to fix. So the operating point is chosen at a target FAR
and reported alongside the EER it was measured against.

`synthetic_population` generates the fixture from a seeded PRNG so a
calibration run is reproducible byte-for-byte. Nothing in this module reads a
real voiceprint; it is a measuring instrument, not a store.

That distinction is load-bearing. A threshold measured on synthetic Gaussian
embeddings is useful for testing the methodology, but it is **not** a validated
operating point for the real WeSpeaker model. Runtime callers must therefore go
through ``runtime_operating_point``: reports without meeting-disjoint,
real-model provenance degrade to a deliberately conservative threshold instead
of letting a fixture number masquerade as production calibration.
"""

from __future__ import annotations

import json
import math
import os
import random
from pathlib import Path
from typing import Any, Iterable, Sequence

from .durable_io import replace_durably
from .core import PermanentError
from .people_store import MAX_EMBEDDING_DIM, _finite_floats

CALIBRATION_SCHEMA_VERSION = 1
OPERATING_POINT_SCHEMA_VERSION = 1

#: Default operating point. A false accept is the costlier error (see the
#: module docstring), so the threshold is set at a FAR an order of magnitude
#: below a typical EER rather than at the crossing point.
DEFAULT_TARGET_FAR = 0.01

#: Provenance labels are explicit strings because they are meant to survive JSON
#: round-trips and be read by health/status surfaces. "Synthetic" is never
#: runtime-calibrated; "meeting_disjoint_real_model" is the minimum bar for a
#: threshold that may auto-name speech without pretending same-meeting samples
#: prove generalisation.
PROVENANCE_SYNTHETIC_GAUSSIAN = "synthetic_gaussian"
PROVENANCE_MEETING_DISJOINT_REAL_MODEL = "meeting_disjoint_real_model"

#: Until a real, meeting-disjoint benchmark exists, the safest similarity
#: threshold is the one that rejects every non-perfect comparison. False rejects
#: leave speakers unlabelled for a human; false accepts misattribute speech and
#: can poison future enrolments.
UNCALIBRATED_SIMILARITY_THRESHOLD = 1.0

#: Bounds on a fixture, so a typo in a calibration script cannot spin for hours
#: building a population with a quadratic number of impostor pairs.
MAX_SPEAKERS = 500
MAX_SAMPLES_PER_SPEAKER = 50


# --- scoring ----------------------------------------------------------------


def cosine_similarity(left: Sequence[float], right: Sequence[float]) -> float:
    """Cosine similarity, validated.

    Reuses `people_store._finite_floats` rather than re-implementing the
    non-finite check: a second validator is a second place for NaN to slip
    through, and NaN in a similarity score makes every threshold comparison
    silently False.
    """
    a = _finite_floats(left, "embedding")
    b = _finite_floats(right, "embedding")
    if len(a) != len(b):
        raise PermanentError("embedding dimensions disagree")
    norm_a = math.sqrt(sum(value * value for value in a))
    norm_b = math.sqrt(sum(value * value for value in b))
    if norm_a <= 0.0 or norm_b <= 0.0:
        # A zero vector has no direction. Scoring it 0.0 would quietly make an
        # all-zero embedding a mediocre match for everybody.
        raise PermanentError("embedding has no magnitude")
    dot = sum(x * y for x, y in zip(a, b))
    # Clamp: accumulated floating-point error can push an identical pair a hair
    # above 1.0, and a caller comparing against a threshold would read that as
    # a perfect match.
    return max(-1.0, min(1.0, dot / (norm_a * norm_b)))


def _rates_input(scores: Iterable[float], field: str) -> list[float]:
    values = [float(score) for score in scores]
    if not values:
        # A rate over zero comparisons is not 0.0, it is unmeasured. Returning
        # 0.0 would let a calibration report claim a perfect FAR from no data.
        raise PermanentError(f"no {field} scores to measure")
    if any(not math.isfinite(value) for value in values):
        raise PermanentError(f"invalid {field} score")
    return values


def false_accept_rate(impostor_scores: Iterable[float], threshold: float) -> float:
    """Fraction of impostor pairs that would be accepted at ``threshold``."""
    values = _rates_input(impostor_scores, "impostor")
    return sum(1 for value in values if value >= threshold) / len(values)


def false_reject_rate(genuine_scores: Iterable[float], threshold: float) -> float:
    """Fraction of genuine pairs that would be rejected at ``threshold``."""
    values = _rates_input(genuine_scores, "genuine")
    return sum(1 for value in values if value < threshold) / len(values)


def _candidate_thresholds(genuine: list[float], impostor: list[float]) -> list[float]:
    """Every threshold at which the decision can change, plus one above all
    scores so "reject everything" is reachable."""
    points = sorted(set(genuine) | set(impostor))
    step = max(abs(points[-1]), 1.0) * 1e-9
    return points + [points[-1] + step]


def roc_points(genuine: Iterable[float],
               impostor: Iterable[float]) -> list[tuple[float, float, float]]:
    """``(threshold, far, frr)`` at every threshold where the decision changes."""
    g = _rates_input(genuine, "genuine")
    i = _rates_input(impostor, "impostor")
    return [(t, false_accept_rate(i, t), false_reject_rate(g, t))
            for t in _candidate_thresholds(g, i)]


def equal_error_rate(genuine: Iterable[float],
                     impostor: Iterable[float]) -> tuple[float, float]:
    """``(eer, threshold)`` where FAR and FRR cross.

    FAR falls and FRR rises with the threshold, so the crossing is found by
    scanning the candidate thresholds and taking the point where the two are
    closest; where the curves step past each other between two candidates, the
    reported EER is the smaller of the two bracketing maxima. That is the
    conventional discrete-sample EER and is exact for separable data (0.0)
    rather than an interpolation artefact.
    """
    curve = roc_points(genuine, impostor)
    best = min(curve, key=lambda point: (abs(point[1] - point[2]),
                                         max(point[1], point[2]), point[0]))
    threshold, far, frr = best
    return (far + frr) / 2.0 if far != frr else far, threshold


def threshold_for_far(genuine: Iterable[float], impostor: Iterable[float],
                      target_far: float) -> float:
    """Lowest threshold whose measured FAR is at or below ``target_far``.

    Lowest, not highest: among thresholds that meet the FAR budget, the one
    that rejects the fewest genuine pairs is the right trade.
    """
    if isinstance(target_far, bool) or not isinstance(target_far, (int, float)):
        raise PermanentError("invalid target_far")
    target = float(target_far)
    if not math.isfinite(target) or not 0.0 <= target <= 1.0:
        raise PermanentError("invalid target_far")
    curve = roc_points(genuine, impostor)
    for threshold, far, _ in curve:
        if far <= target:
            return threshold
    return curve[-1][0]


# --- synthetic fixtures -----------------------------------------------------


def synthetic_population(
    *,
    seed: int,
    speakers: int,
    samples_per_speaker: int,
    dimension: int,
    within_speaker_noise: float = 0.3,
) -> list[list[list[float]]]:
    """A reproducible population of synthetic embeddings.

    Each speaker gets a random direction on the unit sphere; each of their
    samples is that direction plus Gaussian noise, renormalised. Larger
    ``within_speaker_noise`` makes the speakers harder to tell apart, which is
    what lets a test assert that a worse population yields a worse EER instead
    of just asserting a number.

    Driven by an explicitly seeded `random.Random`, never the global RNG, so a
    calibration run reproduces exactly and cannot be perturbed by unrelated
    code that happened to call `random` first.
    """
    if not isinstance(seed, int) or isinstance(seed, bool):
        raise PermanentError("invalid seed")
    if not 1 <= speakers <= MAX_SPEAKERS:
        raise PermanentError("invalid speaker count")
    if not 1 <= samples_per_speaker <= MAX_SAMPLES_PER_SPEAKER:
        raise PermanentError("invalid sample count")
    if not 2 <= dimension <= MAX_EMBEDDING_DIM:
        raise PermanentError("invalid dimension")
    if (isinstance(within_speaker_noise, bool)
            or not isinstance(within_speaker_noise, (int, float))
            or not math.isfinite(within_speaker_noise)
            or within_speaker_noise < 0):
        raise PermanentError("invalid within_speaker_noise")

    rng = random.Random(seed)
    population: list[list[list[float]]] = []
    for _ in range(speakers):
        identity = _unit(rng.gauss(0.0, 1.0) for _ in range(dimension))
        samples = []
        for _ in range(samples_per_speaker):
            noisy = [value + within_speaker_noise * rng.gauss(0.0, 1.0)
                     for value in identity]
            samples.append(_unit(noisy))
        population.append(samples)
    return population


def _unit(values: Iterable[float]) -> list[float]:
    vector = [float(value) for value in values]
    norm = math.sqrt(sum(value * value for value in vector))
    if norm <= 0.0:
        # Astronomically unlikely from a Gaussian draw, but a zero vector would
        # blow up cosine_similarity later, far away from here.
        vector = [1.0] + [0.0] * (len(vector) - 1)
        norm = 1.0
    return [value / norm for value in vector]


def score_population(
    population: Sequence[Sequence[Sequence[float]]],
) -> tuple[list[float], list[float]]:
    """``(genuine_scores, impostor_scores)`` for every pair in the population.

    Genuine pairs are the within-speaker pairs; impostor pairs are every
    cross-speaker pair. Each unordered pair is scored once, so a rate is a
    fraction of distinct comparisons rather than double-counting.
    """
    genuine: list[float] = []
    impostor: list[float] = []
    for index, samples in enumerate(population):
        for i in range(len(samples)):
            for j in range(i + 1, len(samples)):
                genuine.append(cosine_similarity(samples[i], samples[j]))
        for other in population[index + 1:]:
            for mine in samples:
                for theirs in other:
                    impostor.append(cosine_similarity(mine, theirs))
    return genuine, impostor


# --- the calibration run ----------------------------------------------------


def calibrate(
    *,
    seed: int,
    speakers: int,
    samples_per_speaker: int,
    dimension: int,
    within_speaker_noise: float = 0.3,
    target_far: float = DEFAULT_TARGET_FAR,
) -> dict[str, Any]:
    """Measure a population and choose an operating threshold from the result.

    The returned report carries the fixture parameters as well as the numbers,
    so the measurement can be re-run and checked rather than taken on trust.
    It contains no vectors, which makes it safe to attach to a bug report.
    """
    population = synthetic_population(
        seed=seed, speakers=speakers, samples_per_speaker=samples_per_speaker,
        dimension=dimension, within_speaker_noise=within_speaker_noise)
    genuine, impostor = score_population(population)
    if not genuine:
        raise PermanentError(
            "calibration needs at least two samples per speaker; "
            "with one there are no genuine pairs and FRR is undefined")
    if not impostor:
        raise PermanentError(
            "calibration needs at least two speakers; with one there are no "
            "impostor pairs and a reported FAR of 0 would be meaningless")

    eer, eer_threshold = equal_error_rate(genuine, impostor)
    operating = threshold_for_far(genuine, impostor, target_far)
    return {
        "schemaVersion": CALIBRATION_SCHEMA_VERSION,
        "calibrationProvenance": {
            "kind": PROVENANCE_SYNTHETIC_GAUSSIAN,
            "embeddingModel": "synthetic-gaussian",
            "meetingDisjoint": False,
            "validatedForRuntime": False,
            "note": (
                "Synthetic fixture only. This report proves the FAR/FRR/EER "
                "method is reproducible; it is not a calibrated operating "
                "point for the shipped embedding model."
            ),
        },
        "fixture": {
            "seed": seed,
            "speakers": speakers,
            "samplesPerSpeaker": samples_per_speaker,
            "dimension": dimension,
            "withinSpeakerNoise": within_speaker_noise,
        },
        "genuinePairs": len(genuine),
        "impostorPairs": len(impostor),
        "eer": eer,
        "eerThreshold": eer_threshold,
        "targetFar": float(target_far),
        "operatingThreshold": operating,
        "operatingFar": false_accept_rate(impostor, operating),
        "operatingFrr": false_reject_rate(genuine, operating),
    }


# --- the real-model run -----------------------------------------------------


def _labelled_samples(samples: Any) -> list[tuple[str, str, list[float]]]:
    """Validate ``(speaker, meeting, vector)`` triples for a real-model run.

    Everything here is rejected loudly rather than dropped. A calibration that
    silently skipped malformed rows would report a FAR measured on a smaller,
    quieter corpus than the operator believes they supplied, and the number
    would still look authoritative in the report.
    """
    if not isinstance(samples, (list, tuple)) or not samples:
        raise PermanentError("invalid samples")
    if len(samples) > MAX_SPEAKERS * MAX_SAMPLES_PER_SPEAKER:
        raise PermanentError("invalid samples")
    out: list[tuple[str, str, list[float]]] = []
    dimension: int | None = None
    for row in samples:
        if not isinstance(row, (list, tuple)) or len(row) != 3:
            raise PermanentError("invalid samples")
        speaker, meeting, vector = row
        for label, field in ((speaker, "speaker"), (meeting, "meeting")):
            if not isinstance(label, str) or not label.strip():
                raise PermanentError(f"invalid {field}")
        values = _finite_floats(list(vector) if isinstance(vector, tuple) else vector,
                                "embedding")
        if dimension is None:
            dimension = len(values)
        elif len(values) != dimension:
            # Mixed dimensions mean two different models, and cosine similarity
            # across them is not a number anyone should threshold on.
            raise PermanentError("invalid embedding dimension")
        out.append((speaker.strip(), meeting.strip(), values))
    return out


def score_meeting_disjoint(
    samples: Sequence[tuple[str, str, Sequence[float]]],
) -> tuple[list[float], list[float]]:
    """``(genuine_scores, impostor_scores)`` where no pair shares a meeting.

    This is the difference between a benchmark and a flattering one. Two
    samples of the same voice recorded in the same meeting share the room, the
    microphone, the gain, and the background noise; an embedding model picks up
    all of that, so same-meeting genuine pairs score high for reasons that have
    nothing to do with speaker identity. Calibrating on them yields a threshold
    that works beautifully until the person joins from somewhere else.

    Impostor pairs are held to the same rule for the mirror-image reason: two
    different speakers in one meeting share those same channel conditions, so
    their similarity is inflated too, and keeping them would make the FAR read
    worse than the deployment it is meant to describe. Both sides are measured
    across meetings, so the reported rates describe recognising a voice in a
    session the model has not heard it in — which is the only case that matters.
    """
    rows = _labelled_samples(samples)
    genuine: list[float] = []
    impostor: list[float] = []
    for i in range(len(rows)):
        speaker_a, meeting_a, vector_a = rows[i]
        for j in range(i + 1, len(rows)):
            speaker_b, meeting_b, vector_b = rows[j]
            if meeting_a == meeting_b:
                continue
            score = cosine_similarity(vector_a, vector_b)
            (genuine if speaker_a == speaker_b else impostor).append(score)
    return genuine, impostor


def calibrate_embeddings(
    *,
    samples: Sequence[tuple[str, str, Sequence[float]]],
    embedding_model: str,
    target_far: float = DEFAULT_TARGET_FAR,
    corpus: str | None = None,
) -> dict[str, Any]:
    """Measure real embeddings and produce a report the runtime will accept.

    This is the only function that can mint
    ``meeting_disjoint_real_model`` provenance, and it earns it: the corpus is
    scored by `score_meeting_disjoint`, so the label cannot be attached to
    numbers that were not measured that way. Before this existed the gate in
    `runtime_operating_point` demanded a provenance nothing in the tree could
    produce, which meant automatic speaker naming was not conservative — it was
    unreachable, with no path to ever turning it on.

    ``embedding_model`` must name the actual model and version. It is what a
    future reader compares against the model they are running, and the report
    is worthless for that if it says something vague. The report holds counts
    and rates only, never vectors, so it is safe to attach to a bug report even
    though it was derived from real voices.
    """
    if not isinstance(embedding_model, str) or not embedding_model.strip():
        raise PermanentError("invalid embedding_model")
    model = embedding_model.strip()
    if model == "synthetic-gaussian":
        # The gate rejects this string by name; failing here says why, instead
        # of producing a report that is quietly ignored at runtime.
        raise PermanentError(
            "embedding_model must name the real model, not the synthetic fixture")
    if corpus is not None and (not isinstance(corpus, str) or not corpus.strip()):
        raise PermanentError("invalid corpus")

    rows = _labelled_samples(samples)
    genuine, impostor = score_meeting_disjoint(rows)
    if not genuine:
        raise PermanentError(
            "calibration needs the same speaker recorded in at least two "
            "meetings; without that there are no cross-meeting genuine pairs "
            "and FRR is undefined")
    if not impostor:
        raise PermanentError(
            "calibration needs two speakers in different meetings; without "
            "that there are no cross-meeting impostor pairs and a reported "
            "FAR of 0 would be meaningless")

    eer, eer_threshold = equal_error_rate(genuine, impostor)
    operating = threshold_for_far(genuine, impostor, target_far)
    speakers = sorted({speaker for speaker, _, _ in rows})
    meetings = sorted({meeting for _, meeting, _ in rows})
    return {
        "schemaVersion": CALIBRATION_SCHEMA_VERSION,
        "calibrationProvenance": {
            "kind": PROVENANCE_MEETING_DISJOINT_REAL_MODEL,
            "embeddingModel": model,
            "meetingDisjoint": True,
            "validatedForRuntime": True,
            "note": (
                "Measured on real embeddings with every genuine and impostor "
                "pair drawn from different meetings."
            ),
        },
        "fixture": {
            "corpus": corpus.strip() if corpus else "",
            "speakers": len(speakers),
            "meetings": len(meetings),
            "samples": len(rows),
            "dimension": len(rows[0][2]),
        },
        "genuinePairs": len(genuine),
        "impostorPairs": len(impostor),
        "eer": eer,
        "eerThreshold": eer_threshold,
        "targetFar": float(target_far),
        "operatingThreshold": operating,
        "operatingFar": false_accept_rate(impostor, operating),
        "operatingFrr": false_reject_rate(genuine, operating),
    }


# --- what a runtime matcher is allowed to use -------------------------------


def runtime_operating_point(report: dict[str, Any] | None) -> dict[str, Any]:
    """Return the threshold a runtime matcher may use, with provenance.

    The failure this prevents is subtle: a JSON report with a plausible
    ``operatingThreshold`` can be copied from the synthetic tests into runtime
    config and look authoritative. We accept a report only when it says it came
    from a meeting-disjoint benchmark using the real embedding model; everything
    else is reported as uncalibrated and clamps to the conservative threshold.
    The returned object contains no vectors and is safe to expose in diagnostics.
    """
    if report is None:
        return _uncalibrated_operating_point(None, "no calibration report loaded")
    provenance = report.get("calibrationProvenance")
    if not _runtime_validated(provenance):
        return _uncalibrated_operating_point(
            provenance if isinstance(provenance, dict) else None,
            "calibration is not meeting-disjoint real-model provenance",
        )
    threshold = report.get("operatingThreshold")
    if isinstance(threshold, bool) or not isinstance(threshold, (int, float)):
        return _uncalibrated_operating_point(
            provenance,
            "calibrated report has no numeric operatingThreshold",
        )
    value = float(threshold)
    if not math.isfinite(value) or not -1.0 <= value <= 1.0:
        return _uncalibrated_operating_point(
            provenance,
            "calibrated report has an invalid operatingThreshold",
        )
    return {
        "schemaVersion": OPERATING_POINT_SCHEMA_VERSION,
        "calibrationStatus": "calibrated",
        "threshold": value,
        "acceptWhen": "cosine_similarity >= threshold",
        "sourceProvenance": provenance,
        "reason": "",
    }


def accepts_similarity(similarity: float, report: dict[str, Any] | None) -> bool:
    """Decision helper for callers that score with cosine similarity.

    It intentionally depends on ``runtime_operating_point`` instead of reading
    ``operatingThreshold`` directly, so an uncalibrated synthetic report cannot
    accidentally make auto-naming permissive.
    """
    if isinstance(similarity, bool) or not isinstance(similarity, (int, float)):
        raise PermanentError("invalid similarity")
    value = float(similarity)
    if not math.isfinite(value) or not -1.0 <= value <= 1.0:
        raise PermanentError("invalid similarity")
    point = runtime_operating_point(report)
    return value >= point["threshold"]


def _runtime_validated(provenance: Any) -> bool:
    return (
        isinstance(provenance, dict)
        and provenance.get("kind") == PROVENANCE_MEETING_DISJOINT_REAL_MODEL
        and provenance.get("meetingDisjoint") is True
        and provenance.get("validatedForRuntime") is True
        and isinstance(provenance.get("embeddingModel"), str)
        and bool(provenance["embeddingModel"].strip())
        and provenance.get("embeddingModel") != "synthetic-gaussian"
    )


def _uncalibrated_operating_point(
    provenance: dict[str, Any] | None,
    reason: str,
) -> dict[str, Any]:
    return {
        "schemaVersion": OPERATING_POINT_SCHEMA_VERSION,
        "calibrationStatus": "uncalibrated",
        "threshold": UNCALIBRATED_SIMILARITY_THRESHOLD,
        "acceptWhen": "cosine_similarity >= threshold",
        "sourceProvenance": provenance,
        "reason": reason,
    }


def write_calibration(path: Path | str, report: dict[str, Any]) -> None:
    """Persist a report owner-only.

    Owner-only even though it holds no vectors: it describes how readily this
    deployment's matcher can be fooled, which is not something to leave
    world-readable.
    """
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    body = json.dumps(report, ensure_ascii=False, indent=2,
                      sort_keys=True, allow_nan=False) + "\n"
    partial = destination.with_name("." + destination.name + ".partial")
    try:
        fd = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.write(fd, body.encode("utf-8"))
            os.fsync(fd)
        finally:
            os.close(fd)
        os.chmod(partial, 0o600)
        replace_durably(partial, destination)
    except OSError:
        partial.unlink(missing_ok=True)
        raise


def read_calibration(path: Path | str) -> dict[str, Any]:
    """Load a report, refusing anything that is not one.

    A corrupt file raises rather than yielding a partial dict: a caller that
    took a missing ``operatingThreshold`` as 0.0 would accept every impostor.
    """
    try:
        raw = Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise PermanentError("calibration report is unreadable") from exc
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise PermanentError("calibration report is corrupt") from exc
    if not isinstance(payload, dict) or "operatingThreshold" not in payload:
        raise PermanentError("calibration report is corrupt")
    return payload
