import AudioTapLib
import XCTest
@testable import RecorderCore

final class CaptionRouterTests: XCTestCase {
    private func buf(_ v: Float, n: Int = 1600) -> LiveAudioBuffer {
        LiveAudioBuffer(samples: [Float](repeating: v, count: n), channelCount: 1, sampleRate: 16000, hostTime: 0)
    }

    /// 用扬声器开会时：对方在说话，麦克风收到的同一句话不再送给字幕（避免「对方」「我」各出一遍）。
    func testMicIsMutedForCaptionsWhileRemoteIsSpeaking() {
        let r = CaptionRouter()
        var meGot: [Float] = []
        r.set(.remote, { _ in })
        r.set(.me, { meGot += $0.samples })
        let remote = r.provider(for: .remote)()!, me = r.provider(for: .me)()!
        remote(buf(0.2))                      // 对方出声
        XCTAssertTrue(r.remoteIsActive)
        me(buf(0.3))
        XCTAssertEqual(meGot.count, 1600, "时间轴保留（同样长度）")
        XCTAssertEqual(meGot.max(), 0, "对方出声时我这一路送静音")
    }

    func testMicPassesThroughWhenRemoteIsQuiet() {
        let r = CaptionRouter()
        var meGot: [Float] = []
        r.set(.remote, { _ in })
        r.set(.me, { meGot += $0.samples })
        r.provider(for: .remote)()!(buf(0.0005))   // 对方几乎没声音
        r.provider(for: .me)()!(buf(0.3))
        XCTAssertEqual(meGot.max(), 0.3)
    }

    func testGateCanBeTurnedOff() {
        let r = CaptionRouter()
        r.echoGate = false
        var meGot: [Float] = []
        r.set(.remote, { _ in })
        r.set(.me, { meGot += $0.samples })
        r.provider(for: .remote)()!(buf(0.2))
        r.provider(for: .me)()!(buf(0.3))
        XCTAssertEqual(meGot.max(), 0.3)
    }

    func testNoSinkMeansNoProvider() {
        XCTAssertNil(CaptionRouter().provider(for: .me)())
    }
}
