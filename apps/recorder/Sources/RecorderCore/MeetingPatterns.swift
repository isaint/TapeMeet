import CoreGraphics

/// Pattern definition for detecting active meetings via window titles.
struct AppMeetingPattern: Equatable {
    let appName: String
    let ownerNames: [String]
    let meetingPatterns: [String]
    let idlePatterns: [String]
    let minWindowWidth: CGFloat
    let minWindowHeight: CGFloat

    init(
        appName: String,
        ownerNames: [String],
        meetingPatterns: [String],
        idlePatterns: [String] = [],
        minWindowWidth: CGFloat = 200,
        minWindowHeight: CGFloat = 200,
    ) {
        self.appName = appName
        self.ownerNames = ownerNames
        self.meetingPatterns = meetingPatterns
        self.idlePatterns = idlePatterns
        self.minWindowWidth = minWindowWidth
        self.minWindowHeight = minWindowHeight
    }
}

extension AppMeetingPattern {
    static let teams = AppMeetingPattern(
        appName: "Microsoft Teams",
        ownerNames: ["Microsoft Teams", "Microsoft Teams (work or school)"],
        meetingPatterns: [
            #".+\s+\|\s+Microsoft Teams"#,
        ],
        idlePatterns: [
            #"^Microsoft Teams$"#,
            #"^Microsoft Teams \(work or school\)$"#,
            #"^Chat \|"#,
            #"^Activity \|"#,
            #"^Calendar \|"#,
            #"^Teams \|"#,
            #"^Files \|"#,
            #"^Assignments \|"#,
            #"^Settings \|"#,
            #"^Calls \|"#,
            #"^People \|"#,
            #"^Notifications \|"#,
        ],
    )

    static let zoom = AppMeetingPattern(
        appName: "Zoom",
        ownerNames: ["zoom.us"],
        meetingPatterns: [
            #"^Zoom Meeting$"#,
            #"^Zoom Webinar$"#,
            #".+\s*-\s*Zoom$"#,
        ],
        idlePatterns: [
            #"^Zoom$"#,
            #"^Zoom Workplace$"#,
            #"^Home$"#,
        ],
    )

    static let webex = AppMeetingPattern(
        appName: "Webex",
        ownerNames: ["Webex", "Cisco Webex Meetings"],
        meetingPatterns: [
            #".+\s*-\s*Webex$"#,
            #"^Meeting \|"#,
            #".+'s Personal Room"#,
        ],
        idlePatterns: [
            #"^Webex$"#,
            #"^Cisco Webex Meetings$"#,
        ],
    )

    /// 飞书 / Lark. The domestic build ships as "飞书" with process/owner name
    /// "Feishu" or "Lark"; the international build is "Lark". Meeting windows
    /// are separate windows titled with the meeting topic plus a product suffix
    /// ("视频会议" / "飞书会议" / "Lark Meetings"), or a bracketed "[会议]"
    /// prefix. Conservative on purpose: chat/main windows (idle patterns) never
    /// count — mis-recording a chat window is a privacy incident, a missed
    /// detection is not.
    static let feishu = AppMeetingPattern(
        appName: "Feishu",
        ownerNames: ["Lark", "Feishu", "飞书"],
        meetingPatterns: [
            #"视频会议"#,
            #"飞书会议"#,
            #"Lark Meetings?"#,
            #"Feishu Meetings?"#,
            #"\[会议\]"#,
        ],
        idlePatterns: [
            #"^飞书$"#,
            #"^Lark$"#,
            #"^Feishu$"#,
            #"^消息$"#,
            #"^Messenger$"#,
        ],
    )

    /// 钉钉 / DingTalk. Meeting windows are titled "视频会议" / "钉钉会议" /
    /// "DingTalk Meeting" (or topic + 会议中); the main/chat window is just
    /// "钉钉" or "DingTalk" and must stay idle.
    static let dingtalk = AppMeetingPattern(
        appName: "DingTalk",
        ownerNames: ["DingTalk", "钉钉", "钉钉会议与直播", "Tblive"],   // 2.30.1：8.x 会议窗口属于内置 Tblive.app
        meetingPatterns: [
            #"视频会议"#,
            #"钉钉会议"#,
            #"DingTalk Meeting"#,
            #"会议中"#,
        ],
        idlePatterns: [
            #"^钉钉$"#,
            #"^DingTalk$"#,
        ],
    )

    /// 微信 / WeChat. Call windows carry weak titles ("语音通话" / "视频通话" /
    /// "通话中"); most calls are only reliably visible via the power-assertion
    /// channel (`PowerAssertionDetector`), so these title patterns are a
    /// best-effort supplement. The main/chat window ("微信" / "WeChat") is idle.
    static let wechat = AppMeetingPattern(
        appName: "WeChat",
        ownerNames: ["WeChat", "微信"],
        meetingPatterns: [
            #"(视频|语音)通话"#,
            #"通话中"#,
            #"正在通话"#,
            #"Voice Call"#,
            #"Video Call"#,
        ],
        idlePatterns: [
            #"^微信$"#,
            #"^WeChat$"#,
        ],
    )

    /// 腾讯会议 / Tencent Meeting (domestic, owner "TencentMeeting" / "腾讯会议")
    /// and VooV Meeting (international build). In-meeting windows are titled
    /// with the meeting topic plus a product suffix, or generic "腾讯会议" 会中
    /// titles like "会议中". The main panel / login window is titled just
    /// "腾讯会议" / "VooV Meeting" and must stay idle.
    static let tencentMeeting = AppMeetingPattern(
        appName: "TencentMeeting",
        ownerNames: ["TencentMeeting", "腾讯会议", "VooV Meeting", "VooVMeeting"],
        meetingPatterns: [
            #".+\s*-\s*腾讯会议$"#,
            #".+\s*-\s*Tencent Meeting$"#,
            #".+\s*-\s*VooV Meeting$"#,
            #"会议中"#,
            #"^腾讯会议\s*[-|·]\s*.+"#,
            #"快速会议"#,
        ],
        idlePatterns: [
            #"^腾讯会议$"#,
            #"^Tencent Meeting$"#,
            #"^VooV Meeting$"#,
            #"^登录$"#,
        ],
    )

    /// Obsidian as a *recording trigger*: the user takes meeting notes in
    /// Obsidian, so an open Obsidian window means "meeting in progress" for
    /// them. Any titled Obsidian window counts (titles look like
    /// "note - vault - Obsidian v1.x"); there is no idle state. Opt-in only:
    /// `AppSettings.watchObsidian` defaults to *false* because Obsidian is also
    /// a general note-taking app — auto-recording ordinary note sessions would
    /// be a privacy surprise. Detected via window titles (`MeetingDetector`),
    /// not power assertions (Obsidian holds none during editing).
    static let obsidian = AppMeetingPattern(
        appName: "Obsidian",
        ownerNames: ["Obsidian"],
        meetingPatterns: [
            #"^.+$"#,
        ],
    )

    /// Debug simulator for testing the full pipeline without a real meeting app.
    /// Run: cd tools/meeting-simulator && swift run
    static let simulator = AppMeetingPattern(
        appName: "MeetingSimulator",
        ownerNames: ["meeting-simulator"],
        meetingPatterns: [
            #"Simulator Meeting"#,
        ],
        minWindowWidth: 100,
        minWindowHeight: 100,
    )

    static let all: [AppMeetingPattern] = [teams, zoom, webex, feishu, dingtalk, wechat, tencentMeeting, obsidian, simulator]

    static let byName: [String: AppMeetingPattern] = {
        var dict: [String: AppMeetingPattern] = [:]
        for p in all {
            dict[p.appName.lowercased()] = p
        }
        return dict
    }()

    /// Lookup pattern by app name (case-insensitive).
    static func forAppName(_ name: String) -> AppMeetingPattern? {
        byName[name.lowercased()]
    }
}
