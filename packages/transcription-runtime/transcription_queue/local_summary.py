"""The local meeting summary: ``<stem>_summary.md`` beside the recordings.

A port of the macOS ``MeetingSummary`` (2.56): one markdown file per meeting in
the user's output folder, with no Obsidian-specific syntax. Its order is

    frontmatter → 一图流 image → 谁说了多少 → AI 总结 / 待办 / 章节 → 全文

The transcript part reuses what the queue already produced — the provider
response the note body was rendered from — so the speakers here are the same
"Speaker N" the canonical note carries, renamed 说话人N. When the capture still
has its separate microphone and system tracks, the speaker whose phrases are
loudest on the microphone is shown as 我.

Everything here is additive and best effort: the caller wraps it so that a
summary failure never fails a transcription. Logs carry counts only, never
meeting content.
"""

from __future__ import annotations

import array
import datetime as _dt
import json
import math
import operator
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from .timed_transcript import _span, numbered_transcript_segments

POST_TRANSCRIPT_SCHEMA = "aimeetings-post-transcript/1"
ME = "我"
SPEAKER_PREFIX = "说话人"
FULL_TEXT_HEADING = "## 全文（会后转写，说话人由模型自动区分）"

# Envelope resolution for telling the microphone apart. Fine enough for a
# phrase (seconds long), coarse enough to stay cheap over a long meeting.
ENVELOPE_RATE = 2000
ENVELOPE_BIN_SECONDS = 0.1
# The microphone speaker must clearly stand out: its median share of microphone
# energy has to exceed one half and beat every other speaker by this margin.
ME_MIN_SHARE = 0.5
ME_MARGIN = 0.2
ME_MIN_PHRASES = 2


# --- configuration ---------------------------------------------------------


def settings(config: Mapping[str, Any]) -> dict[str, Any]:
    raw = config.get("local_summary")
    return dict(raw) if isinstance(raw, Mapping) else {}


def enabled(config: Mapping[str, Any]) -> bool:
    return bool(settings(config).get("enabled", False)) and output_dir(config) is not None


def output_dir(config: Mapping[str, Any]) -> Path | None:
    """``local_summary.output_dir``, else the configured ``vault_root``.

    On Windows the App writes ``vault_root`` as the user's output folder
    (``文档\\AIME`` unless they picked another), so that is the default.
    """
    from .core import expand_path

    for value in (settings(config).get("output_dir"), config.get("vault_root")):
        if isinstance(value, str) and value.strip():
            return Path(expand_path(value.strip()))
    return None


def recording_stem(manifest_path: str | os.PathLike[str]) -> str:
    """The recording's file stem, e.g. ``20261209_101500``.

    Captures are named ``<stem>_meta.json`` and the audio beside them
    ``<stem>_mix.wav`` etc., so the stem is the manifest name minus the sidecar
    suffix. Intake manifests use ``<stem>.intake.json``.
    """
    raw = os.fspath(manifest_path)
    # Handle both POSIX '/' and Windows '\' separators when tested or run cross-platform.
    name = re.split(r"[\\/]", raw)[-1] if raw else ""
    for suffix in ("_meta.json", ".intake.json", ".json"):
        if name.lower().endswith(suffix):
            return name[: -len(suffix)] or "meeting"
    return Path(name).stem or "meeting"


def index_path(config: Mapping[str, Any], source_hash: str) -> Path:
    return Path(config["state_dir"]) / "local-summary" / f"{source_hash}.json"


# --- transcript rows ---------------------------------------------------------


def transcript_rows(response: Any, body: str = "") -> list[dict[str, Any]]:
    """Provider phrases as ``{"start", "end", "speaker", "text"}``.

    ``speaker`` is the same 1-based number the note body prints. Falls back to
    the rendered body (``**Speaker N:** text`` lines, no timing) when the
    response carries no phrases — chunked responses are merged as text.
    """
    rows: list[dict[str, Any]] = []
    for raw, text, number in numbered_transcript_segments(response):
        if not text:
            continue
        span = _span(raw)
        rows.append({
            "start": span[0] / 1000.0 if span else None,
            "end": span[1] / 1000.0 if span else None,
            "speaker": number,
            "text": text,
        })
    if rows:
        return rows
    pattern = re.compile(r"^\*\*Speaker (?P<id>[^:*\n]+?):\*\*\s*(?P<text>.*)$")
    labels: dict[str, int] = {}
    for line in (body or "").splitlines():
        line = line.strip()
        if not line or line.startswith("```"):
            continue
        match = pattern.match(line)
        if match:
            label = match.group("id").strip()
            number = labels.setdefault(label, len(labels) + 1)
            text = match.group("text").strip()
            if text:
                rows.append({"start": None, "end": None, "speaker": number, "text": text})
        elif not line.startswith("*["):
            rows.append({"start": None, "end": None, "speaker": None, "text": line})
    return rows


def speaker_labels(rows: Sequence[Mapping[str, Any]], me: int | None = None) -> dict[int, str]:
    """``{provider number: display name}``: 我 for ``me``, others 说话人1, 2…

    The remaining speakers are renumbered in order of first appearance so the
    list never skips a number because one of them turned out to be 我.
    """
    labels: dict[int, str] = {}
    for row in rows:
        number = row.get("speaker")
        if not isinstance(number, int) or number in labels:
            continue
        if number == me:
            labels[number] = ME
        else:
            labels[number] = f"{SPEAKER_PREFIX}{sum(1 for v in labels.values() if v != ME) + 1}"
    return labels


def post_segments(rows: Sequence[Mapping[str, Any]], labels: Mapping[int, str]) -> list[dict[str, Any]]:
    """Rows in the macOS ``<stem>_post_transcript.json`` segment shape."""
    out = []
    for row in rows:
        number = row.get("speaker")
        who = labels.get(number, SPEAKER_PREFIX) if isinstance(number, int) else "对方"
        start = row.get("start")
        out.append({
            "at": round(float(start), 3) if isinstance(start, (int, float)) else 0.0,
            "me": who == ME,
            "who": who,
            "text": str(row.get("text") or ""),
        })
    return out


# --- 谁说了多少 ------------------------------------------------------------------


def _is_cjk(char: str) -> bool:
    return 0x4E00 <= ord(char) <= 0x9FFF


def weight(text: str) -> int:
    """CJK characters plus non-CJK words, as ``SpeakerShare.weight``."""
    cjk = sum(1 for char in text if _is_cjk(char))
    rest = "".join(" " if _is_cjk(char) else char for char in text)
    latin = len([word for word in re.split(r"[^\w]|_", rest) if word])
    return cjk + latin


def speaker_share(segments: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """``[{name, chars, share, first, lines}]``, the biggest talker first."""
    acc: dict[str, dict[str, Any]] = {}
    for segment in segments:
        text = str(segment.get("text") or "")
        amount = weight(text)
        if amount <= 0:
            continue
        name = str(segment.get("who") or "对方")
        at = float(segment.get("at") or 0.0)
        entry = acc.setdefault(name, {"name": name, "chars": 0, "share": 0.0, "first": at, "lines": 0})
        entry["chars"] += amount
        entry["lines"] += 1
        entry["first"] = min(entry["first"], at)
    total = sum(entry["chars"] for entry in acc.values())
    entries = list(acc.values())
    for entry in entries:
        entry["share"] = entry["chars"] / total if total else 0.0
    entries.sort(key=lambda entry: (-entry["chars"], entry["first"]))
    return entries


# --- 我 -----------------------------------------------------------------------


def energy_envelope(path: Path, config: Mapping[str, Any]) -> list[float] | None:
    """RMS per ``ENVELOPE_BIN_SECONDS`` of ``path`` (mono), or ``None``."""
    from .core import resolve_tool

    ffmpeg = resolve_tool(dict(config), "ffmpeg")
    if not ffmpeg:
        return None
    command = [ffmpeg, "-v", "error", "-i", str(path), "-vn", "-ac", "1",
               "-ar", str(ENVELOPE_RATE), "-f", "s16le", "-"]
    per_bin = max(1, int(ENVELOPE_RATE * ENVELOPE_BIN_SECONDS))
    envelope: list[float] = []
    carry = array.array("h")
    try:
        with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as process:
            assert process.stdout is not None
            pending = b""
            while True:
                block = process.stdout.read(1 << 18)
                if not block:
                    break
                block = pending + block
                if len(block) % 2:
                    pending, block = block[-1:], block[:-1]
                else:
                    pending = b""
                samples = array.array("h")
                samples.frombytes(block)
                if sys.byteorder == "big":
                    samples.byteswap()
                carry.extend(samples)
                whole = len(carry) // per_bin * per_bin
                for start in range(0, whole, per_bin):
                    window = carry[start:start + per_bin]
                    envelope.append(math.sqrt(sum(map(operator.mul, window, window)) / per_bin) / 32768.0)
                del carry[:whole]
            if process.wait() != 0:
                return None
    except (OSError, ValueError):
        return None
    if carry:
        envelope.append(math.sqrt(sum(map(operator.mul, carry, carry)) / len(carry)) / 32768.0)
    return envelope or None


def _window_mean(envelope: Sequence[float], start: float, end: float) -> float | None:
    if end <= 0:
        return None
    first = max(0, int(start / ENVELOPE_BIN_SECONDS))
    last = min(len(envelope), max(first + 1, int(math.ceil(end / ENVELOPE_BIN_SECONDS))))
    if first >= last:
        return None
    window = envelope[first:last]
    return sum(window) / len(window)


def detect_me(rows: Sequence[Mapping[str, Any]], mic: Sequence[float], app: Sequence[float],
              mic_delay_seconds: float = 0.0) -> int | None:
    """The speaker number whose phrases sit on the microphone, or ``None``.

    For each timed phrase, the microphone's share of the energy on both tracks
    is measured over the phrase's span. ``mic_delay_seconds`` is the capture's
    ``micDelaySeconds`` (first mic frame minus first app frame), so mix time
    ``t`` is microphone time ``t - delay``. The speaker with the highest median
    share is 我 only when that share is above one half and clearly above every
    other speaker's; otherwise nobody is, because a wrong 我 is worse than none.
    """
    shares: dict[int, list[float]] = {}
    for row in rows:
        number, start, end = row.get("speaker"), row.get("start"), row.get("end")
        if not isinstance(number, int) or not isinstance(start, (int, float)) or not isinstance(end, (int, float)):
            continue
        if end <= start:
            continue
        mic_level = _window_mean(mic, start - mic_delay_seconds, end - mic_delay_seconds)
        app_level = _window_mean(app, start, end)
        if mic_level is None or app_level is None or mic_level + app_level <= 1e-6:
            continue
        shares.setdefault(number, []).append(mic_level / (mic_level + app_level))
    medians = {
        number: sorted(values)[len(values) // 2]
        for number, values in shares.items()
        if len(values) >= ME_MIN_PHRASES
    }
    if not medians:
        return None
    ranked = sorted(medians.items(), key=lambda item: -item[1])
    best, best_share = ranked[0]
    if best_share <= ME_MIN_SHARE:
        return None
    if len(ranked) > 1 and best_share - ranked[1][1] < ME_MARGIN:
        return None
    return best


# --- markdown -------------------------------------------------------------------


def _q(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ") + '"'


def _clock(seconds: float) -> str:
    total = max(0, int(seconds))
    return f"{total // 3600:02d}:{total % 3600 // 60:02d}:{total % 60:02d}"


def local_start(started: str) -> _dt.datetime | None:
    if not started:
        return None
    try:
        value = _dt.datetime.fromisoformat(started.replace("Z", "+00:00"))
    except ValueError:
        return None
    if value.tzinfo is not None:
        value = value.astimezone()
    return value


def markdown(*, title: str, app: str, started: str, stem: str, body: str,
             segments: Sequence[Mapping[str, Any]], overview: bool) -> str:
    when = local_start(started)
    day = when.strftime("%Y-%m-%d") if when else ""
    time = when.strftime("%H:%M") if when else ""
    title = title.strip() or app.strip() or "会议"
    out = ["---", f"title: {_q(title)}", f"date: {day}", f"start: {_q(time)}", f"app: {_q(app)}",
           f"recording: {_q(stem)}", "transcript: post-transcript", "generated_by: TapeMeet", "---", "",
           f"# {title}", ""]
    byline = " · ".join(part for part in (f"{day} {time}".strip(), app.strip()) if part)
    if byline:
        out += [byline, ""]
    if overview:
        out += [f"![一图流]({stem}_overview.png)", ""]
    share = speaker_share(segments)
    if len(share) > 1:
        out += ["## 谁说了多少", ""]
        for entry in share:
            out.append(f"- {entry['name']}：{int(round(entry['share'] * 100))}%（{entry['lines']} 句）")
        out.append("")
    text = (body or "").strip()
    if text:
        out += [text, ""]
    out += [FULL_TEXT_HEADING, ""]
    last: str | None = None
    for segment in segments:
        who = str(segment.get("who") or "对方")
        if who != last:
            out += ["", f"**{who}** `{_clock(float(segment.get('at') or 0.0))}`  "]
        out.append(str(segment.get("text") or ""))
        last = who
    return "\n".join(out) + "\n"


# --- files ---------------------------------------------------------------------


def _write(text: str, destination: Path) -> None:
    from .core import atomic_text

    atomic_text(text, destination)


def write_post_transcript(directory: Path, stem: str, segments: Sequence[Mapping[str, Any]],
                          *, me_detected: bool) -> Path:
    path = directory / f"{stem}_post_transcript.json"
    _write(json.dumps({
        "schema": POST_TRANSCRIPT_SCHEMA,
        "stem": stem,
        "me_detected": me_detected,
        "segments": list(segments),
    }, ensure_ascii=False, indent=1), path)
    return path


def load_post_transcript(directory: Path, stem: str) -> list[dict[str, Any]] | None:
    try:
        value = json.loads((directory / f"{stem}_post_transcript.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    rows = value.get("segments") if isinstance(value, dict) else None
    if not isinstance(rows, list):
        return None
    segments = [
        {"at": float(row.get("at") or 0.0) if isinstance(row.get("at"), (int, float)) else 0.0,
         "me": bool(row.get("me")), "who": str(row.get("who") or "对方"), "text": row["text"]}
        for row in rows
        if isinstance(row, dict) and isinstance(row.get("text"), str)
    ]
    return segments or None


def render(config: Mapping[str, Any], record: Mapping[str, Any]) -> Path | None:
    """(Re)write ``<stem>_summary.md`` from an index ``record``."""
    directory = Path(str(record["dir"]))
    stem = str(record["stem"])
    segments = load_post_transcript(directory, stem)
    if not segments:
        return None
    overview = (directory / f"{stem}_overview.png").is_file()
    text = markdown(title=str(record.get("title") or ""), app=str(record.get("app") or ""),
                    started=str(record.get("started") or ""), stem=stem,
                    body=str(record.get("ai_body") or ""), segments=segments, overview=overview)
    path = directory / f"{stem}_summary.md"
    _write(text, path)
    return path


def load_record(config: Mapping[str, Any], source_hash: str) -> dict[str, Any] | None:
    try:
        value = json.loads(index_path(config, source_hash).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) and value.get("dir") and value.get("stem") else None


def save_record(config: Mapping[str, Any], source_hash: str, record: Mapping[str, Any]) -> None:
    path = index_path(config, source_hash)
    _write(json.dumps(dict(record), ensure_ascii=False), path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def write_from_transcription(config: Mapping[str, Any], *, source_hash: str, manifest_path: str,
                             metadata: Mapping[str, Any], response: Any, body: str,
                             staged: Mapping[str, Path] | None = None) -> Path | None:
    """Write ``<stem>_post_transcript.json`` and ``<stem>_summary.md``.

    Called once a transcription has been published. A later AI summary
    rewrites the markdown through :func:`update_ai_body` with the same rows.
    """
    if not enabled(config):
        return None
    directory = output_dir(config)
    assert directory is not None
    rows = transcript_rows(response, body)
    if not rows:
        return None
    me = None
    staged = staged or {}
    if staged.get("mic") and staged.get("app"):
        mic = energy_envelope(Path(staged["mic"]), config)
        app = energy_envelope(Path(staged["app"]), config)
        if mic and app:
            delay = metadata.get("micDelaySeconds")
            delay = float(delay) if isinstance(delay, (int, float)) and not isinstance(delay, bool) else 0.0
            me = detect_me(rows, mic, app, delay)
    labels = speaker_labels(rows, me)
    segments = post_segments(rows, labels)
    stem = recording_stem(manifest_path)
    directory.mkdir(parents=True, exist_ok=True)
    write_post_transcript(directory, stem, segments, me_detected=me is not None)
    previous = load_record(config, source_hash) or {}
    record = {
        "dir": str(directory),
        "stem": stem,
        "title": str(metadata.get("title") or ""),
        "app": str(metadata.get("appName") or metadata.get("app") or ""),
        "started": str(metadata.get("startedAt") or metadata.get("recordedAt") or metadata.get("recorded_at") or ""),
        # A re-transcription keeps an AI summary that was already written.
        "ai_body": str(previous.get("ai_body") or "") if previous.get("stem") == stem else "",
    }
    save_record(config, source_hash, record)
    path = render(config, record)
    print(f"local summary written: {len(segments)} segment(s), {len(set(labels.values()))} speaker(s), "
          f"me={'yes' if me is not None else 'no'}", file=sys.stderr)
    return path


def update_ai_body(config: Mapping[str, Any], source_hash: str, ai_body: str) -> Path | None:
    """Put the AI 总结 / 待办 / 章节 section into an existing summary."""
    record = load_record(config, source_hash)
    if record is None:
        return None
    record["ai_body"] = ai_body.strip()
    save_record(config, source_hash, record)
    return render(config, record)


def speakers_json(config: Mapping[str, Any], source_hash: str) -> list[dict[str, Any]]:
    """谁说了多少 in the companion-file shape (``SpeakerShare.json``)."""
    record = load_record(config, source_hash)
    if record is None:
        return []
    segments = load_post_transcript(Path(str(record["dir"])), str(record["stem"])) or []
    return [
        {"name": entry["name"], "tier": "me" if entry["name"] == ME else "unknown", "chars": entry["chars"],
         "share": round(entry["share"], 3), "first": int(entry["first"]), "lines": entry["lines"]}
        for entry in speaker_share(segments)
    ]


def transcript_for_prompt(config: Mapping[str, Any], source_hash: str, limit: int = 200_000) -> str:
    """``[HH:MM:SS] 说话人N: text`` lines for the companion prompt."""
    record = load_record(config, source_hash)
    if record is None:
        return ""
    segments = load_post_transcript(Path(str(record["dir"])), str(record["stem"])) or []
    lines = [f"[{_clock(segment['at'])}] {segment['who']}: {segment['text']}" for segment in segments]
    text = "\n".join(lines)
    return text[:limit]
