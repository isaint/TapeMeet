namespace AIMeetings.Detection;

/// <summary>
/// The built-in catalogue of conferencing apps, ported from the macOS
/// <c>MeetingPatterns.swift</c>. Title regexes are carried over verbatim where
/// they are platform-neutral; owner names are replaced by Windows process names.
/// </summary>
public static class MeetingPatterns
{
    /// <summary>
    /// Microsoft Teams. The classic client is Teams.exe, the current one is
    /// ms-teams.exe.
    ///
    /// The macOS original relies on an English-only idle list ("^Chat |",
    /// "^Calendar |", ...) to keep the main window from tripping detection. That
    /// does not survive contact with a localized client: on a Chinese install the
    /// chat window is titled
    /// "聊天 | Alex Chen | Microsoft | user@contoso.com | Microsoft Teams",
    /// which matches the meeting regex and matches no English idle pattern —
    /// i.e. it would record a private chat window. Recording a chat window is a
    /// privacy incident, so this port does not depend on knowing every locale's
    /// word for "Chat".
    ///
    /// Instead the meeting regex is made structural: a Teams *meeting* window is
    /// titled "&lt;topic&gt; | Microsoft Teams" with exactly one separator, whereas
    /// every main-window surface carries the navigation crumb trail and therefore
    /// two or more. The localized idle list is kept as well, as a cheap second
    /// line of defence.
    /// </summary>
    public static readonly MeetingPattern Teams = new(
        appName: "Microsoft Teams",
        processNames: ["Teams", "ms-teams", "msteams"],
        meetingPatterns:
        [
            // Exactly one " | " separator, and no email address in the title.
            @"^[^|]+\s\|\s(Microsoft Teams|Microsoft Teams \(work or school\))$",
            @"^Meeting in progress",
            @"^Meeting with\b",
        ],
        idlePatterns:
        [
            @"^Microsoft Teams$",
            @"^Microsoft Teams \(work or school\)$",
            // Any title carrying an email address is a chat/roster surface, never
            // a meeting window.
            @"[^\s|]+@[^\s|]+\.[A-Za-z]{2,}",
            // Two or more separators means the navigation crumb trail is present.
            @"\|.*\|",
            // English navigation surfaces, kept from the macOS original.
            @"^Chat \|", @"^Activity \|", @"^Calendar \|", @"^Teams \|",
            @"^Files \|", @"^Assignments \|", @"^Settings \|", @"^Calls \|",
            @"^People \|", @"^Notifications \|", @"^Communities \|", @"^Apps \|",
            // Simplified and traditional Chinese equivalents.
            @"^(聊天|动态|活动|日历|团队|文件|作业|设置|通话|人员|通知|社区|应用)\s*\|",
            @"^(聊天|動態|活動|行事曆|小組|檔案|作業|設定|通話|人員|通知|社群|應用程式)\s*\|",
            // Japanese, Korean, German, French, Spanish, Portuguese, Italian, Russian.
            @"^(チャット|最新情報|予定表|チーム|ファイル|設定|通話|ユーザー|通知)\s*\|",
            @"^(채팅|활동|일정|팀|파일|설정|통화|사용자|알림)\s*\|",
            @"^(Chat|Aktivität|Kalender|Dateien|Einstellungen|Anrufe|Personen|Benachrichtigungen)\s*\|",
            @"^(Conversation|Activité|Calendrier|Équipes|Fichiers|Paramètres|Appels|Personnes)\s*\|",
            @"^(Actividad|Calendario|Equipos|Archivos|Configuración|Llamadas|Personas)\s*\|",
            @"^(Atividade|Calendário|Equipes|Arquivos|Configurações|Chamadas|Pessoas)\s*\|",
            @"^(Attività|Calendario|Team|File|Impostazioni|Chiamate|Persone)\s*\|",
            @"^(Чат|Действия|Календарь|Команды|Файлы|Параметры|Звонки|Люди)\s*\|",
        ]);

    public static readonly MeetingPattern Zoom = new(
        appName: "Zoom",
        processNames: ["Zoom", "Zoom.us"],
        meetingPatterns: [@"^Zoom Meeting$", @"^Zoom Webinar$", @".+\s*-\s*Zoom$"],
        idlePatterns: [@"^Zoom$", @"^Zoom Workplace$", @"^Home$"]);

    public static readonly MeetingPattern Webex = new(
        appName: "Webex",
        processNames: ["CiscoCollabHost", "webexmta", "atmgr", "Webex"],
        meetingPatterns: [@".+\s*-\s*Webex$", @"^Meeting \|", @".+'s Personal Room"],
        idlePatterns: [@"^Webex$", @"^Cisco Webex Meetings$"]);

    /// <summary>
    /// 飞书 / Lark. Meeting windows carry a product suffix ("视频会议" / "飞书会议"
    /// / "Lark Meetings") or a bracketed "[会议]" prefix. Conservative on purpose:
    /// chat and main windows never count.
    /// </summary>
    public static readonly MeetingPattern Feishu = new(
        appName: "Feishu",
        processNames: ["Feishu", "Lark"],
        meetingPatterns: [@"视频会议", @"飞书会议", @"Lark Meetings?", @"Feishu Meetings?", @"\[会议\]"],
        idlePatterns: [@"^飞书$", @"^Lark$", @"^Feishu$", @"^消息$", @"^Messenger$"]);

    /// <summary>钉钉 / DingTalk. The main chat window ("钉钉") must stay idle.</summary>
    public static readonly MeetingPattern DingTalk = new(
        appName: "DingTalk",
        processNames: ["DingTalk", "DingtalkLauncher"],
        meetingPatterns: [@"视频会议", @"钉钉会议", @"DingTalk Meeting", @"会议中"],
        idlePatterns: [@"^钉钉$", @"^DingTalk$"]);

    /// <summary>
    /// 微信 / WeChat. Call windows carry weak titles, so on Windows the
    /// microphone-usage channel (<see cref="MicrophoneUsageDetector"/>) is the
    /// reliable signal and these titles are a best-effort supplement — exactly
    /// the role power assertions play on macOS.
    /// </summary>
    public static readonly MeetingPattern WeChat = new(
        appName: "WeChat",
        processNames: ["WeChat", "Weixin", "WeChatAppEx"],
        meetingPatterns: [@"(视频|语音)通话", @"通话中", @"正在通话", @"Voice Call", @"Video Call"],
        idlePatterns: [@"^微信$", @"^WeChat$"]);

    /// <summary>腾讯会议 / Tencent Meeting, and the VooV international build.</summary>
    public static readonly MeetingPattern TencentMeeting = new(
        appName: "TencentMeeting",
        processNames: ["WeMeetApp", "TencentMeeting", "VooVMeeting"],
        meetingPatterns:
        [
            @".+\s*-\s*腾讯会议$", @".+\s*-\s*Tencent Meeting$", @".+\s*-\s*VooV Meeting$",
            @"会议中", @"^腾讯会议\s*[-|·]\s*.+", @"快速会议",
        ],
        idlePatterns: [@"^腾讯会议$", @"^Tencent Meeting$", @"^VooV Meeting$", @"^登录$"]);

    /// <summary>
    /// Google Meet / any meeting joined in a browser. Opt-in, because matching
    /// browser tab titles is inherently broad.
    /// </summary>
    public static readonly MeetingPattern BrowserMeet = new(
        appName: "BrowserMeet",
        processNames: ["chrome", "msedge", "firefox"],
        meetingPatterns: [@"Meet\s*[-–|]\s*", @"^Meet\b", @"\bGoogle Meet\b", @"\bWhereby\b"],
        idlePatterns: [@"^New Tab", @"^Gmail\b"],
        optIn: true);

    /// <summary>
    /// Obsidian as a *recording trigger*: the user takes meeting notes there, so
    /// an open Obsidian window means "meeting in progress" for them. Opt-in only,
    /// matching the macOS <c>watchObsidian</c> default of false.
    /// </summary>
    public static readonly MeetingPattern Obsidian = new(
        appName: "Obsidian",
        processNames: ["Obsidian"],
        meetingPatterns: [@"^.+$"],
        optIn: true);

    /// <summary>
    /// Debug simulator for exercising the full pipeline without a real meeting,
    /// ported from the macOS <c>simulator</c> pattern. Opt-in, and deliberately
    /// allowed a small window so it can run unobtrusively during a test.
    /// Build and run it from <c>src/tools/MeetingSimulator</c>.
    /// </summary>
    public static readonly MeetingPattern Simulator = new(
        appName: "MeetingSimulator",
        processNames: ["MeetingSimulator"],
        meetingPatterns: [@"Simulator Meeting", @".+\s+\|\s+Microsoft Teams"],
        idlePatterns: [@"^Idle$"],
        minWindowWidth: 100,
        minWindowHeight: 100,
        optIn: true);

    public static readonly IReadOnlyList<MeetingPattern> All =
    [
        Teams, Zoom, Webex, Feishu, DingTalk, WeChat, TencentMeeting, BrowserMeet, Obsidian, Simulator,
    ];

    private static readonly Dictionary<string, MeetingPattern> ByName =
        All.ToDictionary(p => p.AppName, StringComparer.OrdinalIgnoreCase);

    public static MeetingPattern? ForAppName(string name) =>
        ByName.TryGetValue(name, out var p) ? p : null;

    /// <summary>Patterns enabled by default, i.e. everything not marked opt-in.</summary>
    public static IReadOnlyList<MeetingPattern> Defaults =>
        [.. All.Where(p => !p.OptIn)];
}
