import Foundation
@testable import RecorderCore
import XCTest

/// 设置项与模型协议映射：实时识别引擎和精译模型的选项落到正确的连接参数上。
final class SettingsCatalogTests: XCTestCase {
    func defaults() -> UserDefaults { UserDefaults(suiteName: "settings-catalog-\(UUID().uuidString)")! }

    func testLiveBackendUsesOpenAIRealtimeWithoutDelay() {
        let d = defaults()
        d.set("live", forKey: "captionRealtimeBackend")
        let s = RealtimeSettings.load(d)
        XCTAssertEqual(s.model, "gpt-live-transcribe")
        XCTAssertEqual(s.path, "/openai/v1/realtime?intent=transcription")
        XCTAssertEqual(s.rate, 24000)
        XCTAssertNil(s.delay)
    }

    func testWhisperDelayAndMaiDefaults() {
        let d = defaults()
        XCTAssertEqual(RealtimeSettings.load(d).model, "mai-transcribe-2-streaming")
        XCTAssertEqual(RealtimeSettings.load(d).language, "zh")
        d.set("whisper", forKey: "captionRealtimeBackend")
        d.set("minimal", forKey: "captionDelay")
        XCTAssertEqual(RealtimeSettings.load(d).delay, "minimal")
    }

    func testAutoLanguageSendsNoHint() {
        let d = defaults()
        d.set("", forKey: "captionLanguage")
        XCTAssertNil(RealtimeSettings.load(d).language)
        d.set("en", forKey: "captionLanguage")
        XCTAssertEqual(RealtimeSettings.load(d).language, "en")
    }

    func testReasoningEffortPerModel() {
        XCTAssertEqual(TranslationSettings.effort(for: "gpt-5.4-mini"), "none")
        XCTAssertNil(TranslationSettings.effort(for: "gpt-41-nano"))
        XCTAssertNil(TranslationSettings.effort(for: "gpt-chat-latest"))
        XCTAssertEqual(TranslationSettings.effort(for: "gpt-5.9-future"), "none")
        XCTAssertEqual(Set(TranslationSettings.llmModels.map(\.id)).count, TranslationSettings.llmModels.count)
        XCTAssertEqual(TranslationSettings.llmModels.first?.id, TranslationSettings.defaultLLMModel)
        XCTAssertEqual(TranslationSettings.effort(for: "gpt-6.2-sol"), "low")
        XCTAssertNil(TranslationSettings.effort(for: "gpt-6.1-sol"))
        XCTAssertEqual(TranslationSettings.effort(for: "gpt-6-luna-new"), "none")
    }

    func testClaudeAndOpenAIRequestShape() throws {
        let ep = "https://demo-foundry.cognitiveservices.azure.com/openai/v1"
        XCTAssertEqual(CaptionTranslator.llmURL(model: "claude-sonnet-5-5", endpoint: ep)?.absoluteString,
                       "https://demo-foundry.cognitiveservices.azure.com/anthropic/v1/messages")
        XCTAssertEqual(CaptionTranslator.llmURL(model: "gpt-5.4-mini", endpoint: ep + "/")?.absoluteString,
                       "https://demo-foundry.cognitiveservices.azure.com/openai/v1/chat/completions")
        XCTAssertEqual(CaptionTranslator.llmURL(model: "gpt-6-sol-new", endpoint: ep + "/")?.absoluteString,
                       ep + "/chat/completions")
        XCTAssertNil(CaptionTranslator.llmURL(model: "gpt-5.4-mini", endpoint: ""),
                     "空 endpoint 不得生成无效 URL")

        let s = CaptionTranslator.llmBody(model: "claude-sonnet-5-5", system: "S", user: "U")
        XCTAssertEqual((s["thinking"] as? [String: String])?["type"], "between_tools")
        XCTAssertEqual(s["system"] as? String, "S")
        XCTAssertNil(s["reasoning_effort"])
        XCTAssertEqual((CaptionTranslator.llmBody(model: "claude-haiku-5-5-dz", system: "S", user: "U")["thinking"] as? [String: String])?["type"], "disabled")
        let g = CaptionTranslator.llmBody(model: "gpt-6.2-sol", system: "S", user: "U")
        XCTAssertEqual(g["reasoning_effort"] as? String, "low")
        XCTAssertNil(g["thinking"])

        XCTAssertEqual(CaptionTranslator.llmText(["content": [["type": "thinking", "thinking": ""], ["type": "text", "text": "Hi"]],
                                                  "stop_reason": "end_turn"]), "Hi")
        XCTAssertNil(CaptionTranslator.llmText(["content": [], "stop_reason": "refusal"]))
        XCTAssertEqual(CaptionTranslator.llmText(["choices": [["message": ["content": "Yo"]]]]), "Yo")
    }
}
