import AppKit
import XCTest
@testable import RecorderCore

final class TapeMeetMenuBarIconTests: XCTestCase {
    func testBadgeColorSemanticsForAllStates() {
        XCTAssertNil(TapeMeetMenuBarIcon.badgeColor(for: .idle))
        for icon in RecorderIcon.allCases where icon != .idle {
            XCTAssertNotNil(TapeMeetMenuBarIcon.badgeColor(for: icon), "Non-idle state \(icon) must expose a semantic badge color")
        }
    }

    func testMenuBarIconAssetHasTransparentBackground() throws {
        // Locate Resources/MenuBarIcon.png relative to the test source file so this runs both via `swift test` and Xcode.
        let fileURL = URL(fileURLWithPath: #filePath)
        let repoRecorderRoot = fileURL
            .deletingLastPathComponent() // RecorderCoreTests
            .deletingLastPathComponent() // Tests
            .deletingLastPathComponent() // apps/recorder
        let iconURL = repoRecorderRoot.appendingPathComponent("Resources/MenuBarIcon.png")
        let img = try XCTUnwrap(NSImage(contentsOf: iconURL), "Missing Resources/MenuBarIcon.png")
        let cg = try XCTUnwrap(img.cgImage(forProposedRect: nil, context: nil, hints: nil))
        let rep = NSBitmapImageRep(cgImage: cg)

        let corner = try XCTUnwrap(rep.colorAt(x: 0, y: 0)?.usingColorSpace(.sRGB))
        XCTAssertLessThan(corner.alphaComponent, 0.05, "MenuBarIcon.png background must be transparent for macOS template rendering")

        var glyphPixels = 0
        for y in 0 ..< rep.pixelsHigh {
            for x in 0 ..< rep.pixelsWide {
                if let c = rep.colorAt(x: x, y: y)?.usingColorSpace(.sRGB), c.alphaComponent > 0.5 {
                    glyphPixels += 1
                }
            }
        }
        XCTAssertGreaterThan(glyphPixels, 400, "MenuBarIcon.png should contain visible TapeMeet cassette glyph strokes")
        XCTAssertLessThan(glyphPixels, (rep.pixelsWide * rep.pixelsHigh) / 2, "MenuBarIcon.png must not be a filled solid square")

        for icon in RecorderIcon.allCases {
            let rendered = TapeMeetMenuBarIcon.render(brand: img, icon: icon, isDev: false)
            XCTAssertGreaterThan(rendered.size.width, 0)
            XCTAssertGreaterThan(rendered.size.height, 0)
            let devRendered = TapeMeetMenuBarIcon.render(brand: img, icon: icon, isDev: true)
            XCTAssertFalse(devRendered.isTemplate)
        }
    }
}
