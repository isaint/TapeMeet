"""Model presets for summarisation and realtime captions, as declared data.

The shipped template used to say `"model": "YOUR-SUMMARY-MODEL"`. A placeholder
is not a default: it means every install fails its first summary with a gateway
error naming a model that does not exist, and the user has no way to learn from
the product which models this feature was actually built and tested against.
`/v1/models` does not close that gap — it lists whatever the gateway is willing
to serve right now, so it is empty exactly when the user most needs guidance
(gateway unreachable, credential not yet entered), and it cannot say which of
several hundred model ids is appropriate for a meeting summary.

So the catalogue lives here, offline and declared. `tests/test_summary_presets.py`
asserts the shipped templates only ever name an id from this table, which is why
the JSON and this module cannot drift into disagreeing about what ships.

These are *gateway* model ids: the summary path goes through LiteLLM
(`/v1/chat/completions`), so the id travelling on the wire is whatever the
gateway maps to the underlying deployment. An operator whose gateway uses other
names overrides `ai_draft.model`; nothing here is enforced against the gateway.
"""

from __future__ import annotations

from dataclasses import dataclass

__all__ = [
    "ModelPreset",
    "SUMMARY_PRESETS",
    "REALTIME_PRESETS",
    "DEFAULT_SUMMARY_MODEL",
    "summary_preset_ids",
    "realtime_preset_ids",
    "preset_catalogue",
    "is_placeholder_model",
]


@dataclass(frozen=True)
class ModelPreset:
    """One offered model, with the reason a user would pick it."""

    model: str
    label: str
    # Why this one rather than the other. Shown in settings, because "gpt-5.6"
    # and "claude-sonnet-5" tell a user nothing about which to choose.
    rationale: str
    # False when this repository has never exercised the id against a live
    # gateway. Shipping an unverified id as if it were verified is how a user
    # ends up debugging our optimism instead of their configuration.
    verified: bool = False


# Requirement 8 names GPT-5.6 and Sonnet-5 for summaries. Both are offered
# rather than one being imposed: meeting minutes are a judgement task and the
# two models fail differently, so the choice belongs to the user.
SUMMARY_PRESETS: tuple[ModelPreset, ...] = (
    ModelPreset(
        model="gpt-5.6",
        label="GPT-5.6",
        rationale="结构化纪要与待办抽取；长会议下段落切分更稳定。",
    ),
    ModelPreset(
        model="claude-sonnet-5",
        label="Claude Sonnet 5",
        rationale="长转录摘要与发言人观点归纳；更少臆造未说过的结论。",
    ),
)

# The realtime caption path is a different front door (Azure/LiteLLM
# `/v1/realtime`), so its models are listed separately. Putting them in one
# table would invite a settings screen to offer a summary model to the caption
# session, which fails at connect time with an unhelpful gateway error.
REALTIME_PRESETS: tuple[ModelPreset, ...] = (
    ModelPreset(
        model="gpt-live-transcribe",
        label="GPT Live Transcribe",
        rationale="转录专用，按时长计费；实时字幕的默认选择。",
    ),
    ModelPreset(
        model="gpt-4o-transcribe-diarize",
        label="GPT-4o Transcribe (diarize)",
        rationale="带说话人分离的实时转录；当前模板使用的模型。",
        verified=True,
    ),
)

DEFAULT_SUMMARY_MODEL = SUMMARY_PRESETS[0].model


def summary_preset_ids() -> tuple[str, ...]:
    return tuple(preset.model for preset in SUMMARY_PRESETS)


def realtime_preset_ids() -> tuple[str, ...]:
    return tuple(preset.model for preset in REALTIME_PRESETS)


def preset_catalogue() -> dict[str, object]:
    """The wire form served to settings UIs."""
    return {
        "summary": [
            {
                "model": preset.model,
                "label": preset.label,
                "rationale": preset.rationale,
                "verified": preset.verified,
            }
            for preset in SUMMARY_PRESETS
        ],
        "realtime": [
            {
                "model": preset.model,
                "label": preset.label,
                "rationale": preset.rationale,
                "verified": preset.verified,
            }
            for preset in REALTIME_PRESETS
        ],
        "default_summary_model": DEFAULT_SUMMARY_MODEL,
    }


def is_placeholder_model(value: object) -> bool:
    """True for the `YOUR-…` stand-ins a template must never ship again.

    Checked by test rather than by the runtime: a config that reaches the
    gateway with a placeholder should fail loudly there, not be silently
    rewritten to some model the user never chose.
    """
    if not isinstance(value, str):
        return True
    text = value.strip()
    return not text or text.upper().startswith("YOUR-") or "YOUR-" in text.upper()
