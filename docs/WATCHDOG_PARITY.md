# Recording watchdog policy and parity

This is the canonical numeric fixture for the Windows `WatchdogPolicy` and its
`WatchdogParityTests`. The values below are reconstructed from the implementations
that are present in this public source tree, not from removed applications.
All time values are seconds; level values are dBFS.

The public Mac reference is `apps/recorder`. It is **not** the former
`apps/macos/app/MeetingTranscriber` implementation mentioned in older comments.
Android and that former Mac application's watchdog sources are not included here,
so this document does not claim that their implementations match these defaults.
The verified public-Mac differences are recorded below rather than hidden by the
word “parity”.

## Canonical Windows defaults

Keep the first two cells of each row in the form `NAME` and a numeric value.
The existing .NET tests parse these cells and check all eleven constants; changing
this table without changing the policy, or omitting the fixture, must fail tests.

| Constant | Value | Meaning / checked-in source |
| --- | --- | --- |
| `START_CONFIRMATIONS` | 2 | Consecutive positive observations before confirming a meeting; `WatchdogPolicy.StartConfirmations`, also the default in the public Mac detectors. |
| `REDETECT_COOLDOWN_SECONDS` | 5 | Declared redetection cooldown; `WatchdogPolicy.RedetectCooldown`, also the public Mac detectors' cooldown. See the Windows wiring caveat below. |
| `END_GRACE_SECONDS` | 60 | Declared end grace, `WatchdogPolicy.EndGrace`; the public Mac recorder currently uses 8 seconds, not 60. See the Windows wiring caveat below. |
| `POLL_INTERVAL_SECONDS` | 3 | `WatchdogPolicy.PollInterval`, used by `RecordingCoordinator`; the public Mac recorder checks meeting end every third 1-second recording tick. |
| `SILENCE_THRESHOLD_DBFS` | -60 | A channel at or below this level is silent; `WatchdogPolicy.SilenceThresholdDbfs` and `SilentRecordingMonitor` defaults. |
| `SPEECH_THRESHOLD_DBFS` | -50 | A channel at or above this level clears a Windows silence episode; `WatchdogPolicy.SpeechThresholdDbfs` and `SilentRecordingMonitor` defaults. |
| `SILENCE_WARNING_SECONDS` | 90 | Warning window, deliberately shorter than the stop window; `WatchdogPolicy.SilenceWarning` and `SilentRecordingMonitor` defaults. |
| `SILENCE_AUTO_STOP_SECONDS` | 600 | Default symmetric-silence stop window; `WatchdogPolicy.SilenceAutoStop` and `AppSettings.SilenceAutoStopSeconds`. |
| `SILENCE_AUTO_STOP_MIN_SECONDS` | 120 | Lower limit for a configured silence stop window; `WatchdogPolicy.SilenceAutoStopMin` and `AppSettings.Validate`. |
| `SILENCE_AUTO_STOP_MAX_SECONDS` | 7200 | Upper limit for a configured silence stop window; `WatchdogPolicy.SilenceAutoStopMax` and `AppSettings.Validate`. |
| `MAX_RECORDING_SECONDS` | 14400 | Default four-hour recording ceiling; `WatchdogPolicy.MaxRecording` and `AppSettings.MaxRecordingSeconds`. |

Sources:

- [Windows policy and pure watchdog](../apps/windows/src/AIMeetings.Detection/RecordingWatchdog.cs)
- [Windows silence warning monitor](../apps/windows/src/AIMeetings.Audio/AudioCore.cs)
- [Windows settings defaults and validation](../apps/windows/src/App/AppSettings.cs)
- [Windows coordinator wiring](../apps/windows/src/App/RecordingCoordinator.cs)
- [Windows detector debounce](../apps/windows/src/AIMeetings.Detection/MeetingDetector.cs)

### Stop vocabulary and Windows watchdog behavior

These are the four canonical `RecordingStopReason` names. Listing a name is not a
claim that every client currently emits it.

| Stop reason | Meaning |
| --- | --- |
| `AppExited` | The meeting application's process disappeared. |
| `MeetingEnded` | The meeting detection signal stayed absent long enough to end the recording. |
| `SilenceTimeout` | Both audio channels remained in a silence episode for the configured stop window. |
| `MaxDurationExceeded` | The recording reached its configured duration ceiling. |

`RecordingWatchdog.Observe` checks the duration ceiling first, so a recording that
is both over-long and silent reports `MaxDurationExceeded`. Both channels must be
at or below -60 dBFS to start a silence episode. Speech on either channel at or
above -50 dBFS clears it. Levels between those thresholds neither start nor clear
an episode; an existing episode survives the hysteresis band. A configured silence
window is clamped to 120–7200 seconds. Resetting the watchdog forgets the episode.
`RecordingCoordinator` applies this watchdog to automatic, not manual, recordings.

The constants guard is not a wiring test. In the current Windows detector,
`StopConfirmations` defaults to three negative polls rather than a timer using
`EndGrace`. `RedetectCooldown` is declared in the policy but not enforced by
`MeetingDetector.Reset`. A green parity test must not be reported as proof that
those declared constants control the application's effective end/cooldown timing.

## Verified public Mac behavior

- [MeetingDetector.swift](../apps/recorder/Sources/RecorderCore/MeetingDetector.swift)
  defaults to two confirmations and a five-second cooldown.
  [PowerAssertionDetector.swift](../apps/recorder/Sources/RecorderCore/PowerAssertionDetector.swift)
  independently uses the same values.
- [SantRecorderApp.swift](../apps/recorder/Sources/SantRecorder/SantRecorderApp.swift),
  `schedule` / `tick`, polls every five seconds while idle and every second while
  recording. The meeting-end check runs every third recording tick. An absent
  meeting starts `endedSince`; an active meeting clears it, and eight seconds of
  absence stops the recording. The stale nearby comment is not the policy.
- [RecorderIcon.swift](../apps/recorder/Sources/RecorderCore/RecorderIcon.swift),
  `RecorderStatus`, uses a signal level **above** -50 dBFS, a 20-second silent-status
  window, and a separate -80 dBFS / 30-second app-track-dead indicator. These are
  status/tap-recovery rules, not the Windows symmetric-silence watchdog.
- The available public Mac `tick` implementation has no corresponding 600-second
  symmetric-silence auto-stop, configurable 120–7200-second clamp, four-hour
  duration ceiling, or four-case `RecordingStopReason` enum. Its automatic-stop
  notifications use descriptive text. Do not invent those missing policies or
  copy private application fixtures into this public tree to claim alignment.

Restoring this document repairs the missing canonical test input; it does not
change runtime policy or erase the documented platform differences.
