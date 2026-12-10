// swift-tools-version: 6.0
// AIME (Public Edition) — macOS meeting recorder, live captions, translation, screen reader & AI companion.
import PackageDescription

let package = Package(
    name: "SantRecorder",
    platforms: [.macOS("14.2")],
    dependencies: [
        .package(path: "AudioTapLib"),
    ],
    targets: [
        // WebRTC AEC3 echo cancellation (BSD), prebuilt static framework; rebuild via Vendor/aec3/build.sh
        .binaryTarget(name: "AimeAECC", path: "Vendor/aec3/AimeAECC.xcframework"),
        .target(
            name: "RecorderCore",
            dependencies: [.product(name: "AudioTapLib", package: "AudioTapLib"), "AimeAECC"],
            path: "Sources/RecorderCore",
            swiftSettings: [.swiftLanguageMode(.v5)]
        ),
        .executableTarget(
            name: "SantRecorder",
            dependencies: ["RecorderCore", .product(name: "AudioTapLib", package: "AudioTapLib")],
            path: "Sources/SantRecorder",
            swiftSettings: [.swiftLanguageMode(.v5)]
        ),
        .executableTarget(
            name: "rec-smoke",
            dependencies: ["RecorderCore"],
            path: "Sources/rec-smoke",
            swiftSettings: [.swiftLanguageMode(.v5)]
        ),
        .executableTarget(name: "detect-probe", dependencies: ["RecorderCore"], path: "Sources/detect-probe",
                          swiftSettings: [.swiftLanguageMode(.v5)]),
        .executableTarget(name: "iconshot", dependencies: ["RecorderCore"], path: "Sources/iconshot",
                          swiftSettings: [.swiftLanguageMode(.v5)]),
        .executableTarget(name: "screen-probe", dependencies: ["RecorderCore"], path: "Sources/screen-probe",
                          swiftSettings: [.swiftLanguageMode(.v5)]),
        .executableTarget(name: "aec-probe", dependencies: ["RecorderCore"], path: "Sources/aec-probe",
                          swiftSettings: [.swiftLanguageMode(.v5)]),
        .executableTarget(name: "live-probe", dependencies: ["RecorderCore"], path: "Sources/live-probe",
                          swiftSettings: [.swiftLanguageMode(.v5)]),
        .executableTarget(name: "ab-probe", dependencies: ["RecorderCore"], path: "Sources/ab-probe",
                          swiftSettings: [.swiftLanguageMode(.v5)]),
        .testTarget(
            name: "RecorderCoreTests",
            dependencies: ["RecorderCore"],
            path: "Tests/RecorderCoreTests",
            swiftSettings: [.swiftLanguageMode(.v5)]
        ),
    ]
)
