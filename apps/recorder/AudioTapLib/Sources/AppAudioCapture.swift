import CoreAudio
import Foundation
import os

private let logger = Logger(subsystem: "com.meetingtranscriber.audiotap", category: "AppAudioCapture")

/// Captures app audio via CATapDescription (macOS 14.2+, CoreAudio).
/// No Screen Recording permission needed — only Audio Capture.
/// Monitors default output device changes and recreates the tap when needed.
///
/// Most mutable state is serialized through `writeQueue` (`audiotap.writer`,
/// userInteractive QoS) or driven from the CoreAudio IOProc callback which
/// never overlaps with itself for a given tap. The two fields the main thread
/// and the IOProc genuinely touch concurrently — `actualSampleRate` and
/// `isRunning` — are instead `OSAllocatedUnfairLock`-backed so each access is
/// atomic. `@unchecked Sendable` reflects that this serialization is manual
/// rather than expressible to the compiler.
@available(macOS 14.2, *)
public class AppAudioCapture: @unchecked Sendable {
    /// `internal` (not `private`) so the cross-file `+PIDTranslation`
    /// extension can read it; it's not otherwise touched from outside.
    ///
    /// `var` rather than `let` because a deferred start re-enumerates the
    /// target bundle's process tree (`pidRefresh`) before each attach attempt —
    /// an Electron renderer that only spawns when the user joins a call is not
    /// in the snapshot taken at record time. Mutated on the main thread only
    /// (start / deferred-attach / device-restart paths), never from the IOProc,
    /// which does not read it.
    var pids: [pid_t]
    /// Re-enumerates the target app's PID set. `nil` = keep the initial
    /// snapshot. Called on the main thread from the deferred-attach path.
    private let pidRefresh: (() -> [pid_t])?
    /// `sampleRate` and `liveSink` are `internal` (not `private`) so the
    /// cross-file `+LiveSink` extension can populate the live buffer struct.
    let sampleRate: Int
    private let channels: Int
    private let outputFileDescriptor: Int32
    /// `internal` (not `private`) so the cross-file `+DebugLogging` extension
    /// can drive the throttled dBFS log line.
    let debugLogging: Bool
    let liveSinkProvider: LiveAudioSinkProvider
    /// Resamples + downmixes each captured buffer to 16 kHz mono in the IOProc
    /// (issue #379 follow-up — see `writeCapturedBuffer` in `+Resampling`).
    /// `internal` (not `private`) so that cross-file extension can reach it.
    /// `nil` only if a 16 kHz output format couldn't be built (not expected);
    /// the write then falls back to the raw native-rate path.
    let resampler: StreamingMonoResampler?
    /// Wall-clock anchoring so an output-device-restart gap becomes silence in
    /// the file instead of an under-run that drifts against the mic track (issue
    /// #379 follow-up — see `writeCapturedBuffer` in `+Resampling`). `internal`
    /// for that cross-file extension; touched only on `writeQueue`.
    var timelineAnchor = TimelineAnchor(rate: Int(speechSampleRate))
    private var aggregateID = AudioObjectID(kAudioObjectUnknown)
    private var tapID = AudioObjectID(kAudioObjectUnknown)
    private var procID: AudioDeviceIOProcID?
    /// Gates the IOProc callback (read on `writeQueue`), set on the start/stop
    /// path on the main thread. `isRunning = true` must follow `AudioDeviceStart`,
    /// so it can't be reordered ahead of the callback's read — hence an atomic lock.
    /// `internal` (not `private`) so the cross-file `+DeferredStart` extension
    /// can skip an attach attempt while a tap is already live.
    private let runningLock = OSAllocatedUnfairLock(initialState: false)
    var isRunning: Bool {
        get { runningLock.withLock { $0 } }
        set { runningLock.withLock { $0 = newValue } }
    }

    /// True while `start()` succeeded but no tap could be attached yet because
    /// the target app has never produced audio. A HAL process-object listener
    /// is armed and will attach the tap as soon as it does.
    private let waitingLock = OSAllocatedUnfairLock(initialState: false)
    /// Pause gate (see `+Resampling`): when set, the app track writes silence and skips the live sink.
    let gateLock = OSAllocatedUnfairLock(initialState: false)
    public var isWaitingForAppAudio: Bool { waitingLock.withLock { $0 } }
    /// `internal` setter for the cross-file `+DeferredStart` extension.
    func setWaitingForAppAudio(_ waiting: Bool) {
        waitingLock.withLock { $0 = waiting }
    }

    /// CoreAudio property address for the HAL's process-object list. Stored (not
    /// a local) because `AudioObjectAddPropertyListenerBlock` takes it `inout`
    /// and the same address must be handed back on remove. Driven by
    /// `+DeferredStart`, hence `internal`.
    var processObjectListAddress = AudioObjectPropertyAddress(
        mSelector: kAudioHardwarePropertyProcessObjectList,
        mScope: kAudioObjectPropertyScopeGlobal,
        mElement: kAudioObjectPropertyElementMain,
    )
    var processObjectListListener: AudioObjectPropertyListenerBlock?

    /// `internal` (with the listener block below) for the cross-file
    /// `+DeviceChange` extension that installs and tears them down.
    var outputListenerInstalled = false
    /// Stored listener block so we can pass the same instance to remove.
    var outputDeviceChangeListener: AudioObjectPropertyListenerBlock?
    private let writeQueue = DispatchQueue(
        label: "audiotap.writer", qos: .userInteractive,
    )

    /// `internal` (not `private`) so the cross-file `+DebugLogging` extension
    /// can drive the per-buffer RMS accumulator + dBFS report cadence.
    var debugRMS = DebugRMSReporter()
    var debugTotalBytes: UInt64 = 0
    let levelPublisher = LevelPublisher()

    /// Returns the instantaneous app-audio level in dBFS, decayed to -120 if
    /// no buffer arrived in the last 0.5 seconds (e.g. tap died, device
    /// unplugged) — without that, a stale reading would look like live audio.
    public var currentLevelDBFS: Double {
        levelPublisher.currentLevelDBFS
    }

    /// CoreAudio property address for default output device changes.
    /// `internal` for the cross-file `+DeviceChange` extension.
    var defaultOutputAddress = AudioObjectPropertyAddress(
        mSelector: kAudioHardwarePropertyDefaultOutputDevice,
        mScope: kAudioObjectPropertyScopeGlobal,
        mElement: kAudioObjectPropertyElementMain,
    )

    /// mach_absolute_time() of first audio callback.
    public private(set) var appFirstFrameTime: UInt64 = 0
    /// Actual sample rate of the aggregate device (may differ from requested).
    /// Touched by the IOProc (`writeQueue`) and the main thread (start/restart
    /// logs, restart event), so it is `OSAllocatedUnfairLock`-backed for atomic
    /// cross-thread access; `private(set)` keeps writes internal.
    private let actualSampleRateLock = OSAllocatedUnfairLock(initialState: 0)
    public private(set) var actualSampleRate: Int {
        get { actualSampleRateLock.withLock { $0 } }
        set { actualSampleRateLock.withLock { $0 = newValue } }
    }

    /// Actual channel count detected from first IOProc callback.
    public private(set) var actualChannels: Int = 0
    // `outputSampleRate` / `outputChannels` (the format actually written to the
    // fd, 16 kHz mono after the in-IOProc resample) live in `+Resampling`.

    private var didLogFormat = false
    /// Pure state machine that decides when/what to dispatch on device-change
    /// events. `internal` for the cross-file `+DeviceChange` extension.
    var deviceChangeCoordinator = OutputDeviceChangeCoordinator()

    /// - Parameters:
    ///   - pids: Process IDs to capture audio from. Pass the meeting app's
    ///     root PID plus its helper/renderer child PIDs for Electron-based
    ///     apps (Teams 2.x, Slack, Discord); pass a single-element array
    ///     for native Cocoa apps. Helpers whose `translatePIDToProcessObject`
    ///     lookup fails (no audio-object entry) are skipped silently.
    ///   - outputFileDescriptor: File descriptor to write raw PCM data to.
    ///   - sampleRate: Desired sample rate (default 48000).
    ///   - channels: Number of audio channels (default 2).
    ///   - debugLogging: When true, emit verbose forensic logs (process identity,
    ///     output device, periodic RMS energy of captured samples).
    ///   - liveSink: Fixed callback receiving a copy of each captured buffer.
    ///   - liveSinkProvider: Dynamic callback resolver for hosts that attach and
    ///     detach captions after capture starts. It is queried before copying
    ///     samples, so returning nil keeps the batch-only path allocation-free.
    ///   - pidRefresh: Optional re-enumeration of the target app's PID set,
    ///     consulted before each deferred attach attempt so helper processes
    ///     spawned after the recording started (Electron renderers created when
    ///     the user joins a call) are included. Nil = use `pids` as given.
    public init(
        pids: [pid_t],
        outputFileDescriptor: Int32,
        sampleRate: Int = 48000,
        channels: Int = 2,
        debugLogging: Bool = false,
        liveSink: LiveAudioSink? = nil,
        liveSinkProvider: LiveAudioSinkProvider? = nil,
        pidRefresh: (() -> [pid_t])? = nil,
        systemWide: Bool = false,
    ) {
        self.pids = pids
        self.outputFileDescriptor = outputFileDescriptor
        self.sampleRate = sampleRate
        self.channels = channels
        self.debugLogging = debugLogging
        self.liveSinkProvider = liveSinkProvider ?? { liveSink }
        self.pidRefresh = pidRefresh
        self.systemWide = systemWide
        resampler = StreamingMonoResampler(targetRate: Int(speechSampleRate))
    }

    /// Tap everything the Mac plays (all processes except this one) instead of
    /// a process list. Used for captions without recording, where there is no
    /// meeting app to target.
    let systemWide: Bool

    public var currentPIDs: [pid_t] { pids }

    /// Re-enumerate the target app's PID set, if a refresher was supplied.
    /// Main thread only (deferred-attach path). No-op when the refresher yields
    /// nothing or the same set, so the log stays quiet on repeat attempts.
    func refreshPIDs() {
        guard let pidRefresh else { return }
        let refreshed = pidRefresh()
        guard !refreshed.isEmpty, refreshed != pids else { return }
        logger.info("App audio: PID set refreshed \(self.pids) → \(refreshed)")
        pids = refreshed
    }

    /// Starts app audio capture.
    ///
    /// A target app that has never played a sound has no CoreAudio process
    /// object, so no tap can exist yet. That is not a failure: the session stays
    /// alive, a HAL process-object listener is armed, and the tap attaches the
    /// moment the app makes a sound. Every other failure still throws.
    public func start() throws {
        do {
            try startCapture()
        } catch let error as AppAudioTapError where error.isDeferrable {
            logger.warning(
                "App audio: \(error.localizedDescription, privacy: .public)",
            )
            beginWaitingForAudioProcessObjects()
        }
        installOutputDeviceChangeListener()
    }

    /// Query nominal sample rate from a CoreAudio device.
    private static func queryNominalSampleRate(deviceID: AudioObjectID) -> Int {
        var address = AudioObjectPropertyAddress(
            mSelector: kAudioDevicePropertyNominalSampleRate,
            mScope: kAudioObjectPropertyScopeGlobal,
            mElement: kAudioObjectPropertyElementMain,
        )
        var rate: Float64 = 0
        var size = UInt32(MemoryLayout<Float64>.size)
        let status = AudioObjectGetPropertyData(deviceID, &address, 0, nil, &size, &rate)
        if status != noErr {
            logger.warning("queryNominalSampleRate failed (status: \(status))")
            return 0
        }
        return Int(rate)
    }

    /// Query physical stream format sample rate from a CoreAudio device.
    private static func queryStreamSampleRate(deviceID: AudioObjectID) -> Int {
        var address = AudioObjectPropertyAddress(
            mSelector: kAudioStreamPropertyPhysicalFormat,
            mScope: kAudioObjectPropertyScopeOutput,
            mElement: kAudioObjectPropertyElementMain,
        )
        var asbd = AudioStreamBasicDescription()
        var size = UInt32(MemoryLayout<AudioStreamBasicDescription>.size)
        let status = AudioObjectGetPropertyData(deviceID, &address, 0, nil, &size, &asbd)
        if status != noErr {
            // Not all devices support this query — non-fatal
            return 0
        }
        return Int(asbd.mSampleRate)
    }

    /// Query the tap's own format — most authoritative source for tap data rate.
    /// Uses kAudioTapPropertyFormat which returns the ASBD the tap delivers.
    private static func queryTapSampleRate(tapID: AudioObjectID) -> Int {
        guard tapID != kAudioObjectUnknown else { return 0 }
        var address = AudioObjectPropertyAddress(
            mSelector: kAudioTapPropertyFormat,
            mScope: kAudioObjectPropertyScopeGlobal,
            mElement: kAudioObjectPropertyElementMain,
        )
        var asbd = AudioStreamBasicDescription()
        var size = UInt32(MemoryLayout<AudioStreamBasicDescription>.size)
        let status = AudioObjectGetPropertyData(tapID, &address, 0, nil, &size, &asbd)
        if status != noErr {
            logger.warning("queryTapSampleRate failed (status: \(status))")
            return 0
        }
        return Int(asbd.mSampleRate)
    }

    /// Query the actual measured sample rate from a running device.
    /// Only valid after AudioDeviceStart — returns the hardware-measured rate.
    private static func queryActualSampleRate(deviceID: AudioObjectID) -> Int {
        var address = AudioObjectPropertyAddress(
            mSelector: kAudioDevicePropertyActualSampleRate,
            mScope: kAudioObjectPropertyScopeGlobal,
            mElement: kAudioObjectPropertyElementMain,
        )
        var rate: Float64 = 0
        var size = UInt32(MemoryLayout<Float64>.size)
        let status = AudioObjectGetPropertyData(deviceID, &address, 0, nil, &size, &rate)
        if status != noErr { return 0 }
        return Int(rate)
    }

    /// Query, cross-validate, and return the best available sample rate for a device.
    /// Priority: tap format > nominal rate > stream format > requested rate.
    private static func resolveActualSampleRate(
        deviceID: AudioObjectID,
        tapID: AudioObjectID,
        requestedRate: Int,
    ) -> Int {
        // Query the tap directly first — most authoritative. Only cross-validate
        // nominal + stream when the tap has no rate, preserving the original
        // short-circuit (no extra hardware queries when the tap answers).
        let tapRate = queryTapSampleRate(tapID: tapID)
        let nominalRate = tapRate > 0 ? 0 : queryNominalSampleRate(deviceID: deviceID)
        let streamRate = tapRate > 0 ? 0 : queryStreamSampleRate(deviceID: deviceID)

        let decision = SampleRateQuery.chooseRate(
            tapRate: tapRate, nominalRate: nominalRate, streamRate: streamRate, requestedRate: requestedRate,
        )

        switch decision.source {
        case .tap:
            if decision.differsFromRequested {
                logger.warning("Tap rate \(tapRate) Hz differs from requested \(requestedRate) Hz")
            }
            logger.info("Using tap format rate: \(tapRate) Hz")
            return decision.rate

        case .requestedFallback:
            logger.warning("Cannot query sample rate, using requested \(requestedRate) Hz")
            return decision.rate

        case .mismatchPreferNominal:
            // Prefer nominal over stream — stream on output scope can return BT HFP rate
            logger.warning("Rate mismatch: nominal=\(nominalRate), stream=\(streamRate) — using nominal rate (stream scope may reflect BT HFP)")

        case .consistent, .onlyNominal, .onlyStream:
            break
        }

        // Cross-validated rungs (consistent / mismatch / onlyNominal / onlyStream):
        // flag when the queried rate the ladder picked differs from requested.
        if decision.differsFromRequested {
            logger.warning("Aggregate device rate \(decision.rate) Hz differs from requested \(requestedRate) Hz")
        }
        return decision.rate
    }

    // swiftlint:disable:next function_body_length
    func startCapture() throws {
        let translated = systemWide
            ? Self.translatePID(getpid()).map { [(pid: getpid(), audioObjectID: $0)] } ?? []
            : try translatePIDs()
        let processObjectIDs = translated.map(\.audioObjectID)

        // Always log at info level with exe names so a "silent _app.wav"
        // report can be triaged without the user toggling Verbose Audio
        // Logging first — process names like "MSTeams Helper (Renderer)"
        // make issue-#84-style failures actionable.
        let tapSummary = translated.map { "\(getExecutableName(pid: $0.pid))(\($0.pid))" }.joined(separator: ", ")
        logger.info(
            "App audio tap: \(translated.count) PID(s) [\(tapSummary, privacy: .public)]",
        )

        if debugLogging {
            for entry in translated {
                let bundleID = getProcessBundleID(entry.audioObjectID) ?? "?"
                let exeName = getExecutableName(pid: entry.pid)
                logger.info(
                    "[debug] Tap target: pid=\(entry.pid, privacy: .public) exe=\(exeName, privacy: .public) bundle=\(bundleID, privacy: .public) audioObjectID=\(entry.audioObjectID, privacy: .public)",
                )
            }
        }

        // Get default output device UID
        guard let systemOutputUID = getDefaultOutputDeviceUID() else {
            throw NSError(
                domain: "audiotap", code: -1,
                userInfo: [NSLocalizedDescriptionKey: "Cannot get default output device UID"],
            )
        }
        logger.info("System output device: \(systemOutputUID)")

        if debugLogging {
            let deviceName = getDefaultOutputDeviceName() ?? "?"
            let transport = getDefaultOutputDeviceTransportType() ?? "?"
            let deviceRate = getDefaultOutputDeviceSampleRate() ?? 0
            logger.info(
                "[debug] Default output device: name=\(deviceName, privacy: .public) uid=\(systemOutputUID, privacy: .public) transport=\(transport, privacy: .public) rate=\(deviceRate, privacy: .public)",
            )
        }

        // Create CATapDescription for the target process(es). For Electron
        // apps this covers the helper tree so the renderer holding the audio
        // handle is included; for native apps the array is a single PID.
        // System-wide: everything except this process (processObjectIDs is
        // our own object, or empty if we have never played a sound).
        let tap = systemWide
            ? CATapDescription(stereoGlobalTapButExcludeProcesses: processObjectIDs)
            : CATapDescription(stereoMixdownOfProcesses: processObjectIDs)
        tap.uuid = UUID()
        tap.name = "MeetingTranscriber-tap"
        tap.isPrivate = true
        tap.muteBehavior = .unmuted

        var newTapID = AudioObjectID(kAudioObjectUnknown)
        let tapStatus = AudioHardwareCreateProcessTap(tap, &newTapID)
        guard tapStatus == noErr else {
            let hint = Self.describeTapError(tapStatus)
            logger.error(
                "Failed to create process tap (pids=\(self.pids, privacy: .public)): \(hint, privacy: .public)",
            )
            throw NSError(
                domain: "audiotap", code: Int(tapStatus),
                userInfo: [NSLocalizedDescriptionKey: hint],
            )
        }
        tapID = newTapID
        logger.info("Created process tap: \(self.tapID)")

        if debugLogging {
            let tapRate = Self.queryTapSampleRate(tapID: tapID)
            logger.info(
                "[debug] Tap format: rate=\(tapRate, privacy: .public) Hz, tapID=\(self.tapID, privacy: .public)",
            )
        }

        // Create aggregate device with the tap. The name embeds the root PID
        // (first entry) — purely cosmetic for `system_profiler SPAudioDataType`.
        let nameTag = pids.first.map(String.init) ?? "0"
        let desc: [String: Any] = [
            kAudioAggregateDeviceNameKey as String: "audiotap-\(nameTag)",
            kAudioAggregateDeviceUIDKey as String: UUID().uuidString,
            kAudioAggregateDeviceMainSubDeviceKey as String: systemOutputUID,
            kAudioAggregateDeviceIsPrivateKey as String: true,
            kAudioAggregateDeviceTapAutoStartKey as String: true,
            kAudioAggregateDeviceSubDeviceListKey as String: [
                [kAudioSubDeviceUIDKey as String: systemOutputUID],
            ],
            kAudioAggregateDeviceTapListKey as String: [
                [
                    kAudioSubTapUIDKey as String: tap.uuid.uuidString,
                    kAudioSubTapDriftCompensationKey as String: true,
                ],
            ],
        ]

        var newAggregateID = AudioObjectID(kAudioObjectUnknown)
        let aggStatus = AudioHardwareCreateAggregateDevice(
            desc as CFDictionary, &newAggregateID,
        )
        guard aggStatus == noErr else {
            AudioHardwareDestroyProcessTap(tapID)
            throw NSError(
                domain: "audiotap", code: Int(aggStatus),
                userInfo: [
                    NSLocalizedDescriptionKey:
                        "Failed to create aggregate device (status: \(aggStatus))",
                ],
            )
        }
        aggregateID = newAggregateID
        logger.info("Created aggregate device: \(self.aggregateID)")

        // Set up IOProc to read audio data and write to file descriptor
        let fd = outputFileDescriptor
        var newProcID: AudioDeviceIOProcID?
        let ioProcStatus = AudioDeviceCreateIOProcIDWithBlock(
            &newProcID, aggregateID, writeQueue,
        ) { [weak self] _, inInputData, inInputTime, _, _ in
            guard let self, self.isRunning else { return }
            let abl = inInputData.pointee

            // Log format on first callback
            if !self.didLogFormat {
                self.didLogFormat = true
                // Only record the very first frame time — not after device restarts.
                // MicCaptureHandler uses the same guard. Without this, a device change
                // mid-recording overwrites the timestamp, corrupting the micDelay
                // calculation and producing a mix.wav at 2× duration (see #99).
                if self.appFirstFrameTime == 0 {
                    self.appFirstFrameTime = mach_absolute_time()
                }
                self.actualChannels = Int(abl.mBuffers.mNumberChannels)

                // Device is running — query the measured actual rate
                let measuredRate = Self.queryActualSampleRate(deviceID: self.aggregateID)
                if measuredRate > 0, measuredRate != self.actualSampleRate {
                    logger.warning(
                        "Measured rate \(measuredRate) Hz differs from cached \(self.actualSampleRate) Hz — updating",
                    )
                    self.actualSampleRate = measuredRate
                }

                let ch = max(self.actualChannels, 1)
                let frames = Int(abl.mBuffers.mDataByteSize) / (MemoryLayout<Float>.size * ch)
                logger.info(
                    "Audio format: \(self.actualSampleRate) Hz, \(self.actualChannels)ch, \(abl.mNumberBuffers) buffers, \(frames) frames/buffer",
                )
            }

            // CATapDescription delivers interleaved float32. Resample + downmix
            // to 16 kHz mono AT CAPTURE (writeCapturedBuffer, +Resampling),
            // rebuilding the converter on a mid-recording rate change so a
            // device swap can't time-warp the file the way a single post-hoc
            // resample did (issue #379 follow-up). The live sink is fed the SAME
            // resampled 16 kHz mono buffer from inside writeCapturedBuffer, so
            // the app doesn't resample a second time. RMS/level still read the
            // raw buffer below.
            guard let data = abl.mBuffers.mData else { return }
            let byteCount = Int(abl.mBuffers.mDataByteSize)
            let hostTicks = Self.hostTicks(from: inInputTime)
            self.writeCapturedBuffer(fd: fd, data: data, byteCount: byteCount, hostTicks: hostTicks)

            self.accumulateDebugRMS(data: data, byteCount: byteCount)
            self.publishCurrentLevel()
            self.maybeReportDebugRMS()
        }

        guard ioProcStatus == noErr, let validProcID = newProcID else {
            AudioHardwareDestroyAggregateDevice(aggregateID)
            AudioHardwareDestroyProcessTap(tapID)
            throw NSError(
                domain: "audiotap", code: Int(ioProcStatus),
                userInfo: [
                    NSLocalizedDescriptionKey:
                        "Failed to create IOProc (status: \(ioProcStatus))",
                ],
            )
        }
        procID = validProcID

        // Resolve and store the sample rate BEFORE starting the device — value
        // ordering, not race-safety (the field's lock handles cross-thread
        // access, see its declaration). Writing the resolved value first lets
        // the IOProc's first-callback measured-rate correction layer on top
        // instead of a post-start write clobbering it. Resolving is valid
        // pre-start: `resolveActualSampleRate` reads only the tap format and the
        // device's nominal/stream-format properties; the one started-device
        // query (kAudioDevicePropertyActualSampleRate) lives in the IOProc.
        actualSampleRate = Self.resolveActualSampleRate(
            deviceID: aggregateID, tapID: tapID, requestedRate: sampleRate,
        )

        let startStatus = AudioDeviceStart(aggregateID, procID)
        guard startStatus == noErr else {
            AudioHardwareDestroyAggregateDevice(aggregateID)
            AudioHardwareDestroyProcessTap(tapID)
            throw NSError(
                domain: "audiotap", code: Int(startStatus),
                userInfo: [
                    NSLocalizedDescriptionKey:
                        "Failed to start audio device (status: \(startStatus))",
                ],
            )
        }

        isRunning = true

        logger.info("Audio capture started (PIDs \(self.pids), rate: \(self.actualSampleRate) Hz)")
    }

    func stopCapture() {
        isRunning = false

        if debugLogging {
            logger.info(
                "[debug] App audio capture stopping: totalBytes=\(self.debugTotalBytes, privacy: .public)",
            )
        }

        if let procID {
            AudioDeviceStop(aggregateID, procID)
            AudioDeviceDestroyIOProcID(aggregateID, procID)
            self.procID = nil
        }
        // Drain pending IOProc blocks before the caller closes the fd —
        // AudioDeviceStop doesn't synchronize against blocks already dispatched
        // onto writeQueue, so without this barrier a late buffer could write
        // to a closed/recycled fd.
        writeQueue.sync {}
        if aggregateID != kAudioObjectUnknown {
            AudioHardwareDestroyAggregateDevice(aggregateID)
            aggregateID = AudioObjectID(kAudioObjectUnknown)
        }
        if tapID != kAudioObjectUnknown {
            AudioHardwareDestroyProcessTap(tapID)
            tapID = AudioObjectID(kAudioObjectUnknown)
        }
        didLogFormat = false
    }

    public func stop() {
        stopCapture()
        removeProcessObjectListListener()
        if outputListenerInstalled, let listener = outputDeviceChangeListener {
            AudioObjectRemovePropertyListenerBlock(
                AudioObjectID(kAudioObjectSystemObject),
                &defaultOutputAddress,
                DispatchQueue.main,
                listener,
            )
            outputDeviceChangeListener = nil
            outputListenerInstalled = false
        }
        logger.info("Audio capture stopped")
    }
}
